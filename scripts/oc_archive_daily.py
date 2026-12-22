#!/usr/bin/env python3
"""Daily Workflowy archive step (job:oc-archive-daily, U7-P5 / U7-P3 / U7-P4).

    oc.sh archive_daily               dry run: preview open-program cuts, due sealed archives, and clean calls
    oc.sh archive_daily --apply       apply as attested job:oc-archive-daily and send one Mail receipt to role:inbox
    oc.sh archive_daily --status      print systemd's own facts for oc-archive-daily.{timer,service} (display only)

Runs strictly in order:
  1. Open/halted programs' registered outer frozen roots: a missing socket holds every outer frozen root
     except the current holder of program:{P}; a recorded socket holds only on ancestry overlap either way.
     Room.running_sessions(program=P) supplies the recorded running population, including unknown process reports.
  2. Due sealed programs (Room lifecycle=='sealed', no active Room.marks(kind='keep'), past sealed_at retention).
  3. oc_dev_artifacts.clean for each archived sealed program (first-class dev_roots cleanup under Design F2 §3.9.10).
  4. One Mail.send receipt to role:inbox reporting exact facts and judging nothing.
  5. Count-based retention over archive/daily/daily-*.json reports by deterministic filename order.
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import hashlib
import inspect
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import tomllib
from typing import Any, Callable, Mapping, Sequence

import oc_archive_cut as cut
import oc_archive_sealed as sealed
import oc_freeze
import oc_seal_status as status

__all__ = [
    "DEFAULT_ARCHIVE_CONFIG_PATH",
    "DEFAULT_DAILY_REPORTS_KEEP",
    "DailyArchiveRefused",
    "VALID_PROGRAM_KINDS",
    "attest_daily_job",
    "format_receipt_body",
    "main",
    "prune_daily_reports",
    "read_latest_daily_receipt",
    "read_sealed_retention_window",
    "report_dir",
    "run_daily",
    "systemd_status",
    "write_daily_report",
]

DEFAULT_DAILY_REPORTS_KEEP = 30
DAILY_RECEIPT_SCHEMA = "archive-daily-receipt/2"
DEFAULT_ARCHIVE_CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "archive.toml"
VALID_PROGRAM_KINDS: frozenset[str] = frozenset({"full", "quick"})
_SYSTEMD_PROPERTIES = (
    "Id",
    "ActiveState",
    "SubState",
    "Result",
    "NextElapseUSecRealtime",
    "LastTriggerUSec",
)


class DailyArchiveRefused(RuntimeError):
    """Typed refusal for archive_daily admission or status read."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


def report_dir(base_dir: str | Path | None = None) -> Path:
    if base_dir is not None:
        return Path(base_dir)
    return cut.ledger_path().parent / "daily"


# @beacon[
#   id=oc-archive-daily@read_latest_daily_receipt,
#   slice_labels=opc-archive,
#   kind=ast,
#   comment=Reads the newest completed applied /2 daily receipt for writer continuity and census; skips explicit previews or unfinished reports, distinguishes absence from read failure, and never falls back past an unreadable or unsupported candidate.,
# ]
def read_latest_daily_receipt(folder: str | Path) -> dict[str, Any] | None:
    """Read the one writer's applied /2 snapshot; a failed candidate is not an empty predecessor."""
    folder = Path(folder)
    try:
        if not folder.is_dir():
            return None
        paths = sorted(folder.glob("daily-*.json"), reverse=True)
    except OSError as error:
        raise DailyArchiveRefused("json_unreadable", f"{folder}: {error}") from error
    for path in paths:
        try:
            with path.open(encoding="utf-8") as stream:
                report = json.load(stream)
        except (OSError, UnicodeDecodeError, ValueError) as error:
            raise DailyArchiveRefused("json_unreadable", f"{path}: {error}") from error
        if not isinstance(report, dict):
            raise DailyArchiveRefused("json_unreadable", f"{path}: expected JSON object")
        if report.get("schema") != DAILY_RECEIPT_SCHEMA:
            raise DailyArchiveRefused(
                "json_unreadable", f"{path}: unexpected archive receipt schema {report.get('schema')!r}",
            )
        if report.get("apply") is False:
            continue
        if report.get("apply") is not True:
            raise DailyArchiveRefused("json_unreadable", f"{path}: applied receipt flag is not recorded")
        if not report.get("finished"):
            continue
        if not all(isinstance(report.get(key), list) for key in ("cuts", "sealed")):
            raise DailyArchiveRefused("json_unreadable", f"{path}: expected cuts and sealed arrays")
        return report
    return None


def _recorded_hold_start(
    previous: tuple[str, Mapping[str, Any]] | None,
    *,
    apply: bool,
    now_fn: Callable[[], float],
) -> Any:
    """Copy a recorded held start, null included; only an owner exit or legacy first recording begins."""
    if previous is None:
        return None
    kind, row = previous
    held = bool(row.get("held_roots")) or row.get("outcome") == "held"
    if held and "first_held" in row:
        return row["first_held"]
    no_hold = (
        kind == "cuts"
        and row.get("held_roots") == []
        and row.get("outcome") in {"no_frozen_roots", "cut", "archived"}
    ) or (
        kind == "sealed"
        and (
            row.get("outcome") in {"archived", "already_archived"}
            or (row.get("outcome") == "skipped" and row.get("reason") in {"keep", "not_due"})
        )
    )
    if apply and (held or no_hold):
        return datetime.fromtimestamp(float(now_fn()), tz=timezone.utc).isoformat()
    return None


def attest_daily_job(
    *,
    cgroup_file: str | os.PathLike[str] | None = None,
    ns_link: str | os.PathLike[str] | None = None,
    environ: Mapping[str, Any] | None = None,
    config_path: str | os.PathLike[str] | None = None,
) -> str:
    """Attest job:oc-archive-daily strictly via Linux cgroup-v2 I-13 attested_unit."""
    from engine.identity import IdentityRefused, attested_unit

    try:
        kind, bare_unit = attested_unit(
            cgroup_file=cgroup_file,
            ns_link=ns_link,
            environ=environ,
            config_path=config_path,
        )
    except IdentityRefused as error:
        raise DailyArchiveRefused(error.code, error.message) from None
    actor = f"{kind}:{bare_unit}"
    if actor != "job:oc-archive-daily":
        raise DailyArchiveRefused(
            "not_attested",
            f"archive_daily --apply requires job:oc-archive-daily, got {actor!r}",
        )
    return actor


def systemd_status(*, runner=subprocess.run) -> dict[str, dict[str, str]]:
    """Read systemd's own unit facts for oc-archive-daily.{timer,service} (display only; zero subprocess time limit)."""
    units = ("oc-archive-daily.timer", "oc-archive-daily.service")
    cmd = [
        "systemctl",
        "show",
        *units,
        "-p",
        ",".join(_SYSTEMD_PROPERTIES),
        "--no-pager",
    ]
    proc = runner(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise DailyArchiveRefused("systemd_status_failed", f"systemctl show failed (rc={proc.returncode}): {detail}")

    parsed: dict[str, dict[str, str]] = {}
    blocks = [block for block in proc.stdout.strip().split("\n\n") if block.strip()]
    for block in blocks:
        row: dict[str, str] = {}
        for line in block.splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                row[key.strip()] = value.strip()
        unit_id = row.get("Id")
        if unit_id:
            parsed[unit_id] = row
    return parsed


def format_systemd_status(facts: Mapping[str, Mapping[str, str]]) -> str:
    lines: list[str] = []
    for unit in ("oc-archive-daily.timer", "oc-archive-daily.service"):
        row = facts.get(unit) or {}
        parts = [f"{k}={row.get(k, '')}" for k in _SYSTEMD_PROPERTIES if k != "Id"]
        lines.append(f"{unit}: " + " · ".join(parts))
    return "\n".join(lines)


def _room_all_programs(room: Any) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        page = room.programs(limit=100, cursor=cursor, include_sealed=True, live=False)
        if not isinstance(page, dict) or page.get("ok") is not True or page.get("error"):
            err = page.get("error") if isinstance(page, dict) and isinstance(page.get("error"), dict) else {}
            raise DailyArchiveRefused(
                "room_unavailable",
                f"Room.programs failed: {err.get('message') or page}",
            )
        items.extend(page.get("items") or ())
        if not page.get("has_more"):
            return items
        cursor = page.get("next_cursor")
        if not cursor:
            raise DailyArchiveRefused("room_unavailable", "Room.programs signalled has_more without next_cursor")


def _room_program_keeps(room: Any) -> set[str]:
    """Read program Keep subjects selected at Room, retaining canonical-handle validation."""
    kept: set[str] = set()
    cursor: str | None = None
    while True:
        page = room.marks(kind="keep", subject_prefix="program:", limit=100, cursor=cursor)
        if not isinstance(page, dict) or page.get("ok") is not True or page.get("error"):
            err = page.get("error") if isinstance(page, dict) and isinstance(page.get("error"), dict) else {}
            raise DailyArchiveRefused(
                "marks_unreadable",
                f"Room.marks(keep) failed: {err.get('message') or page}",
            )
        for row in page.get("items") or ():
            if not isinstance(row, dict):
                continue
            subject = row.get("subject")
            if isinstance(subject, str) and subject.startswith("program:[ap:") and subject.endswith("]"):
                kept.add(subject[len("program:"):])
        if not page.get("has_more"):
            return kept
        cursor = page.get("next_cursor")
        if not cursor:
            raise DailyArchiveRefused("marks_unreadable", "Room.marks signalled has_more without next_cursor")


def _room_open_sessions(room: Any, program_handle: str) -> list[dict[str, Any]]:
    page = room.running_sessions(program=program_handle, live=False)
    if not isinstance(page, dict) or page.get("ok") is not True or page.get("error"):
        err = page.get("error") if isinstance(page, dict) and isinstance(page.get("error"), dict) else {}
        raise DailyArchiveRefused(
            "open_sessions_unreadable",
            f"Room.running_sessions({program_handle}) failed: {err.get('message') or page}",
        )
    return list(page.get("items") or ())


def _room_archive_target(room: Any, program_handle: str) -> tuple[str | None, str | None, str | None]:
    """Read F8 Room.archive_target(P) fail-closed.

    Returns (dock_handle, error_code, error_detail):
    - recorded target: (dock, None, None)
    - absent target (code == 'not_found'): (None, None, None)
    - any other Room error or malformed payload: (None, code, detail)
    """
    ans = room.archive_target(program_handle)
    if not isinstance(ans, dict):
        return None, "archive_target_unreadable", f"Room.archive_target({program_handle}) returned non-dict"
    if ans.get("ok") is True and not ans.get("error"):
        data = ans.get("data")
        dock = data.get("dock") if isinstance(data, dict) else None
        if isinstance(dock, str) and dock.strip():
            return dock.strip(), None, None
        return (
            None,
            "archive_target_unreadable",
            f"Room.archive_target({program_handle}) returned malformed data: {data!r}",
        )
    err = ans.get("error") if isinstance(ans.get("error"), dict) else {}
    code = str(ans.get("code") or err.get("code") or "archive_target_unreadable")
    msg = str(ans.get("message") or err.get("message") or ans)
    if code == "not_found":
        return None, None, None
    return None, code, f"Room.archive_target({program_handle}): {msg}"


def _record_created_archive_target(
    program_handle: str,
    dock_handle: str,
    *,
    store: Any = None,
    room: Any = None,
    environ: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Record an acknowledged created target Dock in operations.archive_targets outside NEXUS I/O."""
    from engine.operations.store import set_archive_target
    from engine.state import StateRefused
    from engine.store import Store

    opened_store = None
    active_store = store
    if active_store is not None and getattr(active_store, "read_only", False):
        store_path = getattr(active_store, "path", None)
        opened_store = Store.open(store_path) if store_path is not None else Store.open()
        active_store = opened_store
    if active_store is None and room is not None:
        room_store = getattr(room, "store", None)
        if room_store is not None:
            if getattr(room_store, "read_only", False):
                room_path = getattr(room_store, "path", None)
                opened_store = Store.open(room_path) if room_path is not None else Store.open()
                active_store = opened_store
            else:
                active_store = room_store
    if active_store is None:
        opened_store = Store.open()
        active_store = opened_store
    try:
        try:
            return set_archive_target(
                active_store,
                program=program_handle,
                dock=dock_handle,
                attested_actor=True,
                act="archive_target",
                env=environ,
                now=now,
            )
        except StateRefused as error:
            raise cut.CutRefused(error.code, error.message) from None
    finally:
        if opened_store is not None:
            opened_store.close()


def _default_dev_clean(program_handle: str, *, apply: bool = False) -> dict[str, Any]:
    import oc_dev_artifacts

    return oc_dev_artifacts.clean(program_handle, apply=apply)


def read_sealed_retention_window(
    kind: Any,
    *,
    archive_config: str | Path | None = None,
) -> tuple[float | None, str | None, str | None]:
    """Read archive_sealed_after_days[kind] from config/archive.toml at the act (zero code default)."""
    if kind is None or not isinstance(kind, str) or kind not in VALID_PROGRAM_KINDS:
        return (
            None,
            "program_kind_not_recorded",
            f"program kind is not recorded or unknown: {kind!r}",
        )

    cfg_path = Path(archive_config) if archive_config is not None else DEFAULT_ARCHIVE_CONFIG_PATH
    try:
        raw_text = cfg_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return (
            None,
            f"sealed_retention_not_recorded:{kind}",
            f"archive retention config missing: {cfg_path}",
        )
    except OSError as error:
        return (
            None,
            f"sealed_retention_malformed:{kind}",
            f"archive retention config unreadable ({cfg_path}): {error}",
        )

    try:
        parsed = tomllib.loads(raw_text)
    except (tomllib.TOMLDecodeError, ValueError) as error:
        return (
            None,
            f"sealed_retention_malformed:{kind}",
            f"archive retention config malformed ({cfg_path}): {error}",
        )

    table = parsed.get("archive_sealed_after_days")
    if table is None:
        return (
            None,
            f"sealed_retention_not_recorded:{kind}",
            f"[archive_sealed_after_days] table missing in {cfg_path}",
        )
    if not isinstance(table, dict):
        return (
            None,
            f"sealed_retention_malformed:{kind}",
            f"[archive_sealed_after_days] is not a table in {cfg_path}",
        )
    if kind not in table:
        return (
            None,
            f"sealed_retention_not_recorded:{kind}",
            f"archive_sealed_after_days[{kind!r}] not recorded in {cfg_path}",
        )
    raw_days = table[kind]
    if type(raw_days) is not int or raw_days <= 0:
        return (
            None,
            f"sealed_retention_malformed:{kind}",
            f"archive_sealed_after_days[{kind!r}] must be a positive integer in {cfg_path}, got {raw_days!r}",
        )
    return float(raw_days * 86400), None, None


def format_receipt_body(report: Mapping[str, Any]) -> str:
    """Format observed archive decisions and continuity errors; reports facts and judges nothing."""
    lines = [
        f"archive_daily · {'APPLY' if report.get('apply') else 'DRY RUN'} · started {report.get('started')}",
    ]
    if report.get("continuity_error"):
        lines.append(f"continuity_error: {report['continuity_error']}")
    ledger_hold = report.get("ledger_hold")
    if ledger_hold:
        lines.append(
            f"ledger_hold: {ledger_hold['code']} at offset {ledger_hold.get('offset')} "
            f"(line {ledger_hold.get('line')}): operator must inspect or truncate damaged ledger before cutting"
        )
    cuts = report.get("cuts") or []
    lines.append(f"cuts ({len(cuts)} program(s)):")
    for item in cuts:
        prog = item.get("program")
        lines.append(
            f"  {prog}: outcome={item.get('outcome')} eligible={len(item.get('eligible_roots') or ())} "
            f"moved={len(item.get('moved_roots') or ())} held={len(item.get('held_roots') or ())}"
        )
        for held in item.get("held_roots") or ():
            reason = held.get("reason")
            extra = ""
            if reason == "open_session":
                extra = (
                    f" session={held.get('session_id')} socket={held.get('socket')} "
                    f"process={held.get('process')}"
                )
            elif held.get("detail"):
                extra = f" detail={held.get('detail')}"
            lines.append(f"    held root {held.get('root')}: {reason}{extra}")
    sealed_rows = report.get("sealed") or []
    lines.append(f"sealed ({len(sealed_rows)} program(s)):")
    for item in sealed_rows:
        pa = item.get("program_archive") if isinstance(item.get("program_archive"), Mapping) else None
        pa_sha = (pa.get("archive_sha256") if pa else None) or item.get("archive_sha256")
        pa_basis = pa.get("basis") if pa else None
        lines.append(
            f"  {item.get('program')}: outcome={item.get('outcome')}"
            + (f" reason={item['reason']}" if item.get("reason") else "")
            + (f" file={item['file']}" if item.get("file") else "")
            + (f" sha256={str(pa_sha)[:12]}" if pa and isinstance(pa_sha, str) and pa_sha else "")
            + (f" basis={pa_basis}" if pa and pa_basis else "")
            + (f" detail={item['detail']}" if item.get("detail") else "")
        )
    clean_rows = report.get("dev_clean") or []
    if clean_rows:
        lines.append(f"dev_artifacts_clean ({len(clean_rows)}):")
        for item in clean_rows:
            lines.append(
                f"  {item.get('program')}: status={item.get('status')}"
                + (f" code={item['code']}" if item.get("code") else "")
            )
    return "\n".join(lines)


def prune_daily_reports(folder: Path, *, keep: int = DEFAULT_DAILY_REPORTS_KEEP) -> list[str]:
    """Enforce count-based retention over archive/daily/daily-*.json in deterministic filename order."""
    if not isinstance(keep, int) or isinstance(keep, bool) or keep < 0:
        raise ValueError(f"keep must be a non-negative integer, got {keep!r}")
    if not folder.exists():
        return []
    published = sorted(
        path for path in folder.iterdir()
        if path.is_file() and path.name.startswith("daily-") and path.name.endswith(".json")
    )
    if keep == 0:
        to_remove = published
    elif len(published) > keep:
        to_remove = published[:-keep]
    else:
        to_remove = []
    removed: list[str] = []
    for path in to_remove:
        path.unlink(missing_ok=True)
        removed.append(path.name)
    return removed


def write_daily_report(
    started: datetime,
    report: Mapping[str, Any],
    *,
    folder: Path,
    keep: int = DEFAULT_DAILY_REPORTS_KEEP,
) -> tuple[Path, list[str]]:
    """Atomically write daily-<UTC>.json (unlink temp in finally) and enforce filename-order retention."""
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"daily-{started:%Y%m%dT%H%M%SZ}.json"
    staged: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=folder,
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as stream:
            staged = Path(stream.name)
            json.dump(report, stream, ensure_ascii=False, indent=1, default=str)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(staged, target)
        staged = None
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)
    pruned = prune_daily_reports(folder, keep=keep)
    return target, pruned


# @beacon[
#   id=oc-archive-daily@_plan_and_cut_open_program,
#   slice_labels=opc-archive,opc-trim,
#   kind=ast,
#   comment=Plans and applies the existing frozen-root cuts and protections using Room's recorded running sessions for socket holds, recording the current readable release before early returns and the program's nullable episode start at its first actual hold decision, including partial cuts.,
# ]
async def _plan_and_cut_open_program(
    wf: Any,
    prog_row: Mapping[str, Any],
    *,
    room: Any,
    store: Any,
    apply: bool,
    actor: str | None,
    environ: Mapping[str, Any] | None,
    now_fn: Callable[[], float],
    ledger: str | Path | None,
    library_dir: str | Path | None,
    ledger_hold: dict[str, Any] | None,
    cut_fn: Callable[..., Any],
    export_cut_fn: Callable[..., Any],
    previous: tuple[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Use recorded running sessions for socket holds; retain cut eligibility, release and hold-episode recording."""
    prog_handle = str(prog_row["id"])
    row: dict[str, Any] = {
        "program": prog_handle,
        "title": prog_row.get("title"),
        "outcome": "no_frozen_roots",
        "eligible_roots": [],
        "moved_roots": [],
        "held_roots": [],
        "export": None,
        "register_readable": False,
        "release": None,
    }

    def _hold(fact: dict[str, Any]) -> None:
        if not row["held_roots"]:
            row["first_held"] = _recorded_hold_start(previous, apply=apply, now_fn=now_fn)
        row["held_roots"].append(fact)

    # Read recorded running sessions fail-closed; socket overlap applies even when process is not known.
    try:
        open_sessions = _room_open_sessions(room, prog_handle)
    except DailyArchiveRefused as error:
        row["outcome"] = "held"
        _hold({"root": prog_handle, "reason": error.code, "detail": error.message})
        return row

    try:
        st = await oc_freeze.status(wf, prog_handle)
    except Exception as error:  # noqa: BLE001
        row["outcome"] = "held"
        _hold({"root": prog_handle, "reason": "freeze_status_failed", "detail": str(error)[:200]})
        return row
    if st.get("success") is not True:
        row["outcome"] = "held"
        _hold({"root": prog_handle, "reason": "freeze_status_failed", "detail": str(st.get("error"))[:200]})
        return row
    reg = st.get("register")
    if reg is not None and (not isinstance(reg, dict) or reg.get("readable") is False):
        row["outcome"] = "held"
        _hold({"root": prog_handle, "reason": "freeze_register_unreadable"})
        return row
    row.update(register_readable=True, release=st.get("release"))
    if st.get("registered_without_mark"):
        row["outcome"] = "held"
        _hold({"root": prog_handle, "reason": "freeze_register_mismatch"})
        return row

    raw_frozen = [r for r in (st.get("frozen_roots") or ()) if isinstance(r, dict) and (r.get("root") or r.get("handle"))]
    if not raw_frozen:
        return row

    # Resolve open-session sockets (both ancestry directions hold).
    session_sockets: list[dict[str, Any]] = []
    unresolved_sessions: list[dict[str, Any]] = []
    for sess in open_sessions:
        sock = sess.get("socket")
        if not isinstance(sock, str) or not sock.strip():
            if sess.get("seat") == f"program:{prog_handle}" and sess.get("holds_seat") is True:
                continue
            unresolved_sessions.append({
                "session_id": sess.get("id"),
                "socket": sock,
                "process": sess.get("process"),
                "detail": "open session has no recorded socket",
            })
            continue
        try:
            s_rows = await status.ancestors_via_verb(wf, sock)
        except Exception as error:  # noqa: BLE001
            unresolved_sessions.append({
                "session_id": sess.get("id"),
                "socket": sock,
                "process": sess.get("process"),
                "detail": str(error)[:200],
            })
            continue
        s_ids = [str(r["id"]) for r in s_rows]
        session_sockets.append({
            "session_id": sess.get("id"),
            "socket": sock,
            "socket_uuid": s_ids[-1],
            "ancestry": set(s_ids),
            "process": sess.get("process"),
        })

    # Resolve active pins under the program.
    pin_ancestries: list[tuple[str, set[str]]] = []
    for pin_row in st.get("pins") or ():
        pid = pin_row.get("node") or pin_row.get("handle") if isinstance(pin_row, dict) else str(pin_row)
        if not pid:
            continue
        try:
            p_rows = await status.ancestors_via_verb(wf, str(pid))
            pin_ancestries.append((str(pid), {str(r["id"]) for r in p_rows}))
        except Exception:  # noqa: BLE001 — unreadable pin holds the program fail-closed
            row["outcome"] = "held"
            _hold({"root": prog_handle, "reason": "pin_ancestry_unreadable", "detail": str(pid)})
            return row

    # Identify outer frozen roots (no enclosing frozen root) and check holds for each.
    root_entries: list[tuple[str, dict[str, Any], set[str]]] = []
    for entry in raw_frozen:
        rid = str(entry.get("root") or entry.get("handle"))
        try:
            r_rows = await status.ancestors_via_verb(wf, rid)
        except Exception as error:  # noqa: BLE001
            _hold({"root": rid, "reason": "ancestry_unreadable", "detail": str(error)[:200]})
            continue
        root_entries.append((rid, entry, {str(r["id"]) for r in r_rows}))

    all_frozen_ids = {rid for rid, _, _ in root_entries}
    outer_entries = [
        (rid, entry, r_anc)
        for rid, entry, r_anc in root_entries
        if not ((r_anc - {rid}) & all_frozen_ids)
    ]

    eligible: list[str] = []
    for rid, entry, r_anc in outer_entries:
        if unresolved_sessions:
            first_unres = unresolved_sessions[0]
            _hold({
                "root": rid,
                "reason": "open_session",
                "session_id": first_unres["session_id"],
                "socket": first_unres["socket"],
                "process": first_unres["process"],
                "detail": first_unres["detail"],
            })
            continue

        # Check live-session socket overlap in BOTH directions: socket at/inside rid OR socket above rid.
        holding_sess = None
        for s_info in session_sockets:
            if rid in s_info["ancestry"] or s_info["socket_uuid"] in r_anc:
                holding_sess = s_info
                break
        if holding_sess is not None:
            _hold({
                "root": rid,
                "reason": "open_session",
                "session_id": holding_sess["session_id"],
                "socket": holding_sess["socket"],
                "process": holding_sess["process"],
            })
            continue

        holding_pin = next((pid for pid, p_anc in pin_ancestries if rid in p_anc), None)
        if holding_pin is not None:
            _hold({"root": rid, "reason": "pin", "detail": holding_pin})
            continue

        if entry.get("contested"):
            _hold({"root": rid, "reason": "contested_freeze"})
            continue

        try:
            await oc_freeze.check_frozen(wf, [rid])
        except oc_freeze.ArchiveRefused as error:
            _hold({"root": rid, "reason": "contested_freeze", "detail": str(error)[:200]})
            continue

        if ledger_hold is not None:
            _hold({
                "root": rid,
                "reason": ledger_hold["code"],
                "detail": f"offset {ledger_hold.get('offset')}",
            })
            continue

        eligible.append(rid)

    row["eligible_roots"] = eligible
    if not eligible:
        row["outcome"] = "held" if row["held_roots"] else "no_frozen_roots"
        return row

    cut_dock, target_err_code, target_err_detail = _room_archive_target(room, prog_handle)
    if target_err_code is not None:
        row["outcome"] = "held"
        for rid in eligible:
            _hold({
                "root": rid,
                "reason": target_err_code,
                "detail": target_err_detail or "",
            })
        return row

    if cut_dock is not None:
        if apply:
            try:
                await cut.cache_refresh(wf)
            except (cut.CutRefused, cut.WorkflowyToolError, oc_freeze.ArchiveRefused) as error:
                row["outcome"] = "held"
                reason = getattr(error, "code", None) or "cache_refresh_failed"
                for rid in eligible:
                    _hold({
                        "root": rid,
                        "reason": str(reason),
                        "detail": str(error)[:200],
                    })
                return row
        target_state = await status.read_root(wf, cut_dock)
        t_err = target_state.get("error")
        t_arch = target_state.get("archived")
        if t_err is None and t_arch is False:
            row["target_dock"] = cut_dock
        elif t_err is None and t_arch is True:
            cut_dock = None
        else:
            if t_err == "unreadable":
                hold_code = "source_not_found"
                hold_detail = f"recorded target {cut_dock}: not found"
            elif t_err == "transient":
                hold_code = "source_transient_error"
                hold_detail = f"recorded target {cut_dock}: {target_state.get('detail')}"
            else:
                hold_code = str(t_err or "target_state_unreadable")
                hold_detail = f"recorded target {cut_dock}: {target_state.get('detail')}"
            row["outcome"] = "held"
            for rid in eligible:
                _hold({
                    "root": rid,
                    "reason": hold_code,
                    "detail": hold_detail[:200],
                })
            return row

    if not apply:
        row["outcome"] = "would_cut"
        return row

    # Cut eligible roots into Room.archive_target(P) when recorded; otherwise create one local Dock
    # via acknowledged dock.create and record its acknowledged handle in operations.archive_targets
    # in a short Store transaction outside NEXUS I/O.
    try:
        if cut_dock:
            cut_res = await cut_fn(
                wf,
                prog_handle,
                eligible,
                target=cut_dock,
                apply=True,
                room=room,
                ledger=ledger,
                actor=actor,
            )
        else:
            prog_node = await status.read_root(wf, prog_handle)
            parent_id = prog_node.get("parent_id")
            if not parent_id:
                raise cut.CutRefused("parent_missing", f"program {prog_handle} has no parent_id for cut Dock")

            recorded_target = False

            def _on_target_created(new_id: str, new_ap: str | None) -> None:
                nonlocal recorded_target
                handle = (new_ap or new_id or "").strip()
                if not handle:
                    raise cut.CutRefused(
                        "container_create_uncertain",
                        f"cut for {prog_handle} did not acknowledge a created target Dock handle",
                    )
                _record_created_archive_target(
                    prog_handle,
                    handle,
                    store=store,
                    room=room,
                    environ=environ,
                    now=float(now_fn()),
                )
                row["target_dock"] = handle
                recorded_target = True

            cut_res = await cut_fn(
                wf,
                prog_handle,
                eligible,
                create_target=True,
                parent=str(parent_id),
                name=f"{prog_row.get('title') or prog_handle} · earlier record",
                apply=True,
                room=room,
                ledger=ledger,
                actor=actor,
                on_target_created=_on_target_created,
            )
            if not recorded_target:
                ack_dock = cut_res.get("dock")
                ack_ap = cut_res.get("dock_ap")
                if not isinstance(ack_ap, str) or not ack_ap.strip():
                    ack_ap = None
                if not isinstance(ack_dock, str) or not ack_dock.strip():
                    ack_dock = ""
                _on_target_created(ack_dock, ack_ap)

        row["moved_roots"] = list(cut_res.get("moved") or ())
        dock_id = cut_res.get("dock") or cut_dock
        if dock_id and row["moved_roots"]:
            exp_res = await export_cut_fn(
                wf,
                str(dock_id),
                apply=True,
                ledger=ledger,
                library_dir=library_dir,
                actor=actor,
            )
            row["export"] = exp_res
            row["outcome"] = "archived" if exp_res.get("outcome") in ("archived", "already_archived") else "cut"
        else:
            row["outcome"] = "cut"
    except cut.CutRefused as error:
        row["outcome"] = "held"
        refusals = {item["uuid"]: item for item in (error.refusals or ())}
        stopped_detail = (
            "cut stopped before moves; refusal codes: "
            + ", ".join(dict.fromkeys(item["code"] for item in refusals.values()))
            if refusals else str(error)
        )
        for rid in eligible:
            refused = refusals.get(rid)
            _hold({
                "root": rid,
                "reason": refused["code"] if refused else "cut_stopped",
                "detail": refused["message"] if refused else stopped_detail,
            })
    except oc_freeze.ArchiveRefused as error:
        row["outcome"] = "held"
        reason = getattr(error, "code", None) or "refused_delete"
        for rid in eligible:
            _hold({"root": rid, "reason": str(reason), "detail": str(error)[:200]})
    return row


# @beacon[
#   id=oc-archive-daily@run_daily,
#   slice_labels=opc-archive,opc-trim,
#   kind=ast,
#   comment=Executes protected open cuts -> configured due sealed archives -> dev clean -> Mail -> atomic /2 receipt and retention; records current release, first holding acts and Keep/not-due decisions, carries timestamp or null from one applied predecessor, and exposes continuity errors without changing F8 target or export/delete protections.,
# ]
async def run_daily(
    wf: Any,
    *,
    apply: bool = False,
    room: Any = None,
    store: Any = None,
    mail: Any = None,
    ledger: str | Path | None = None,
    library_dir: str | Path | None = None,
    daily_dir: str | Path | None = None,
    keep_reports: int = DEFAULT_DAILY_REPORTS_KEEP,
    archive_config: str | Path | None = None,
    now_fn: Callable[[], float] = time.time,
    cut_fn: Callable[..., Any] | None = None,
    export_cut_fn: Callable[..., Any] | None = None,
    export_sealed_fn: Callable[..., Any] | None = None,
    clean_dev_fn: Callable[..., Any] | None = None,
    attested_actor: str | None = None,
    cgroup_file: str | os.PathLike[str] | None = None,
    ns_link: str | os.PathLike[str] | None = None,
    environ: Mapping[str, Any] | None = None,
    config_path: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Execute the existing archive sequence and publish its observed release and durable hold episodes."""
    from engine.room import Room
    from engine.store import Store

    actor: str | None = None
    if apply:
        actor = (
            attested_actor
            if attested_actor is not None
            else attest_daily_job(
                cgroup_file=cgroup_file,
                ns_link=ns_link,
                environ=environ,
                config_path=config_path,
            )
        )

    started_ts = float(now_fn())
    started_dt = datetime.fromtimestamp(started_ts, tz=timezone.utc)
    started_iso = started_dt.isoformat()

    report: dict[str, Any] = {
        "schema": DAILY_RECEIPT_SCHEMA,
        "started": started_iso,
        "apply": bool(apply),
        "actor": actor,
        "ledger_hold": None,
        "cuts": [],
        "sealed": [],
        "dev_clean": [],
        "mail": None,
    }
    folder = report_dir(daily_dir)
    previous_rows: dict[str, tuple[str, Mapping[str, Any]]] = {}
    try:
        previous_receipt = read_latest_daily_receipt(folder)
    except DailyArchiveRefused as error:
        report["continuity_error"] = str(error)
        previous_receipt = None
    if previous_receipt is not None:
        previous_rows = {
            item["program"]: (kind, item)
            for kind in ("cuts", "sealed")
            for item in previous_receipt[kind]
            if isinstance(item, Mapping) and isinstance(item.get("program"), str)
        }

    # Check cuts.jsonl integrity up front (never write over damage; report exact offset in receipt).
    ledger_hold: dict[str, Any] | None = None
    try:
        cut.ledger_read(ledger)
    except cut.LedgerError as error:
        ledger_hold = {"code": error.code, "offset": error.offset, "line": error.line, "detail": error.message}
        report["ledger_hold"] = ledger_hold

    active_cut = cut_fn or cut.apply_cut
    active_export_cut = export_cut_fn or cut.export_cut_dock
    active_export_sealed = export_sealed_fn or sealed.export_sealed_root
    active_clean_dev = clean_dev_fn or _default_dev_clean

    opened_room = Room.open() if room is None else None
    active_room = opened_room if opened_room is not None else room
    try:
        programs = _room_all_programs(active_room)
        kept_programs = _room_program_keeps(active_room)

        # Step 1: Open programs' frozen-root cut & protected export/delete.
        for prow in programs:
            if prow.get("lifecycle") != "open":
                continue
            cut_row = await _plan_and_cut_open_program(
                wf,
                prow,
                room=active_room,
                store=store,
                apply=apply,
                actor=actor,
                environ=environ,
                now_fn=now_fn,
                ledger=ledger,
                library_dir=library_dir,
                ledger_hold=ledger_hold,
                cut_fn=active_cut,
                export_cut_fn=active_export_cut,
                previous=previous_rows.get(str(prow["id"])),
            )
            report["cuts"].append(cut_row)

        # Step 2: Due sealed programs (lifecycle == 'sealed', not kept, past sealed_at retention).
        for prow in programs:
            if prow.get("lifecycle") != "sealed":
                continue
            prog_handle = str(prow["id"])
            if prog_handle in kept_programs:
                report["sealed"].append({"program": prog_handle, "outcome": "skipped", "reason": "keep"})
                continue
            sealed_at = prow.get("sealed_at")
            if not isinstance(sealed_at, (int, float)) or isinstance(sealed_at, bool):
                continue
            window, hold_reason, hold_detail = read_sealed_retention_window(
                prow.get("kind"),
                archive_config=archive_config,
            )
            if hold_reason is not None or window is None:
                report["sealed"].append({
                    "program": prog_handle,
                    "outcome": "held",
                    "reason": hold_reason or f"sealed_retention_not_recorded:{prow.get('kind')}",
                    "detail": hold_detail or "",
                    "first_held": _recorded_hold_start(
                        previous_rows.get(prog_handle), apply=apply, now_fn=now_fn,
                    ),
                })
                continue
            if (started_ts - float(sealed_at)) < window:
                report["sealed"].append({"program": prog_handle, "outcome": "skipped", "reason": "not_due"})
                continue

            try:
                sealed_kwargs: dict[str, Any] = {
                    "apply": apply,
                    "room": active_room,
                    "library_dir": library_dir,
                    "actor": actor or "job:oc-archive-daily",
                }
                extra_sealed_kwargs: dict[str, Any] = {
                    "store": store,
                    "env": environ,
                    "attested_actor": True,
                    "archive_act": "archive_program",
                    "now": started_ts,
                }
                try:
                    sealed_params = inspect.signature(active_export_sealed).parameters
                except (TypeError, ValueError):
                    sealed_params = {}
                accepts_var_kw = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in sealed_params.values())
                for key, value in extra_sealed_kwargs.items():
                    if accepts_var_kw or key in sealed_params:
                        sealed_kwargs[key] = value
                sealed_res = await active_export_sealed(wf, prog_handle, **sealed_kwargs)
            except (sealed.SealedArchiveRefused, sealed.Hold, cut.CutRefused, oc_freeze.ArchiveRefused) as error:
                held_entry: dict[str, Any] = {
                    "program": prog_handle,
                    "outcome": "held",
                    "detail": str(error)[:300],
                }
                err_code = getattr(error, "code", None)
                if err_code:
                    held_entry["reason"] = str(err_code)
                held_entry["first_held"] = _recorded_hold_start(
                    previous_rows.get(prog_handle), apply=apply, now_fn=now_fn,
                )
                report["sealed"].append(held_entry)
                continue

            if sealed_res.get("outcome") == "held":
                sealed_res["first_held"] = _recorded_hold_start(
                    previous_rows.get(prog_handle), apply=apply, now_fn=now_fn,
                )
            report["sealed"].append(sealed_res)

            # Step 3: dev_artifacts clean for each archived (or would-archive) sealed program.
            if sealed_res.get("outcome") in ("archived", "would_archive"):
                clean_res = active_clean_dev(prog_handle, apply=apply)
                report["dev_clean"].append({
                    "program": prog_handle,
                    "status": "cleaned" if apply else "would_clean",
                    "result": clean_res,
                })
    finally:
        if opened_room is not None:
            opened_room.store.close()

    # Step 4: One Mail.send receipt to role:inbox on --apply.
    body = format_receipt_body(report)
    body_sha = hashlib.sha256(body.encode("utf-8")).hexdigest()
    mail_key = f"archive-daily:{started_iso}:{body_sha}"
    report["receipt_body"] = body
    report["mail_key"] = mail_key

    if apply:
        opened_store = None
        active_mail = mail
        if active_mail is None:
            from engine.msg.store import Mail

            if store is None:
                opened_store = Store.open()
                active_mail = Mail(opened_store)
            else:
                active_mail = Mail(store)
        try:
            msg_row, created = active_mail.send(
                kind="notice",
                to="role:inbox",
                key=mail_key,
                body=body,
                act="notice",
                attested_actor=True,
                env=environ,
            )
            report["mail"] = {"id": msg_row.get("id") if isinstance(msg_row, dict) else None, "key": mail_key, "created": created}
        finally:
            if opened_store is not None:
                opened_store.close()

    report["finished"] = datetime.fromtimestamp(float(now_fn()), tz=timezone.utc).isoformat()

    # Step 5: Write daily report atomically and enforce filename-order count retention.
    report_path, pruned = write_daily_report(started_dt, report, folder=folder, keep=keep_reports)
    report["report_path"] = str(report_path)
    report["pruned_reports"] = pruned
    return report


# @beacon[
#   id=oc-archive-daily@main,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=CLI entrypoint for oc.sh archive_daily ([--apply] | --status): dry run by default, --apply attests job:oc-archive-daily and runs protected cuts, configured sealed archives, dev clean, one Mail receipt and report retention; only completed applied /2 receipts carry hold episodes and recorded Keep/not-due decisions, while previews remain observations; --status reads systemd facts only.,
# ]
def main(argv: Sequence[str] | None = None) -> int:
    """Run the existing CLI; completed applied receipts alone carry episode transitions."""
    parser = argparse.ArgumentParser(
        prog="oc.sh archive_daily",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="apply cuts, due sealed archives, clean, and Mail receipt")
    mode.add_argument("--status", action="store_true", help="print systemd facts for oc-archive-daily.{timer,service}")
    parser.add_argument("--ledger", type=Path, default=None, help="explicit cuts.jsonl path")
    parser.add_argument("--library-dir", type=Path, default=None, help="explicit ManagerLibrary directory")
    parser.add_argument("--daily-dir", type=Path, default=None, help="explicit archive/daily report directory")
    parser.add_argument("--archive-config", type=Path, default=None, help="explicit archive.toml path")
    parser.add_argument("--keep-reports", type=int, default=DEFAULT_DAILY_REPORTS_KEEP, help="daily reports to retain")
    args = parser.parse_args(argv)

    try:
        if args.status:
            facts = systemd_status()
            print(format_systemd_status(facts))
            return 0

        async def _run():
            from oc_view import Workflowy

            async with Workflowy() as wf:
                return await run_daily(
                    wf,
                    apply=args.apply,
                    ledger=args.ledger,
                    library_dir=args.library_dir,
                    daily_dir=args.daily_dir,
                    archive_config=args.archive_config,
                    keep_reports=args.keep_reports,
                )

        report = asyncio.run(_run())
        print(report["receipt_body"])
        print(f"report: {report['report_path']}")
        return 0
    except (DailyArchiveRefused, cut.CutRefused, sealed.SealedArchiveRefused, ValueError, RuntimeError, OSError) as error:
        print(f"archive_daily: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
