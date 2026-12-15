#!/usr/bin/env python3
"""Daily Workflowy archive step (job:oc-archive-daily, U7-P5 / U7-P3 / U7-P4).

    oc.sh archive_daily               dry run: preview open-program cuts, due sealed archives, and clean calls
    oc.sh archive_daily --apply       apply as attested job:oc-archive-daily and send one Mail receipt to role:inbox
    oc.sh archive_daily --status      print systemd's own facts for oc-archive-daily.{timer,service} (display only)

Runs strictly in order:
  1. Open/halted programs' registered frozen roots not overlapping any Room.open_sessions(program=P)
     socket (every close_requested_at IS NULL session holds, including OpenCode process='not known').
  2. Due sealed programs (Room lifecycle=='sealed', no active Room.marks(kind='keep'), past sealed_at retention).
  3. oc_dev_artifacts.clean for each archived sealed program (recording dev_roots_pending_design_rev until F2 locks).
  4. One Mail.send receipt to role:inbox reporting exact facts and judging nothing.
  5. Count-based retention over archive/daily/daily-*.json reports by deterministic filename order.
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from typing import Any, Callable, Mapping, Sequence

import oc_archive_cut as cut
import oc_archive_sealed as sealed
import oc_freeze
import oc_seal_status as status

__all__ = [
    "DEFAULT_DAILY_REPORTS_KEEP",
    "DEFAULT_SEALED_RETENTION_SECONDS",
    "DailyArchiveRefused",
    "attest_daily_job",
    "format_receipt_body",
    "main",
    "prune_daily_reports",
    "report_dir",
    "run_daily",
    "systemd_status",
    "write_daily_report",
]

DEFAULT_DAILY_REPORTS_KEEP = 30
DEFAULT_SEALED_RETENTION_SECONDS: dict[str, int] = {
    "full": 7 * 86400,
    "quick": 2 * 86400,
}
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
    kept: set[str] = set()
    cursor: str | None = None
    while True:
        page = room.marks(kind="keep", limit=100, cursor=cursor)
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
    page = room.open_sessions(program=program_handle, live=False)
    if not isinstance(page, dict) or page.get("ok") is not True or page.get("error"):
        err = page.get("error") if isinstance(page, dict) and isinstance(page.get("error"), dict) else {}
        raise DailyArchiveRefused(
            "open_sessions_unreadable",
            f"Room.open_sessions({program_handle}) failed: {err.get('message') or page}",
        )
    return list(page.get("items") or ())


def _default_dev_clean(program_handle: str, *, apply: bool = False) -> dict[str, Any]:
    import oc_dev_artifacts

    return oc_dev_artifacts.clean(program_handle, apply=apply)


def _retention_window(kind: str | None, overrides: Mapping[str, float] | None) -> float:
    table = dict(DEFAULT_SEALED_RETENTION_SECONDS)
    if overrides:
        table.update(overrides)
    if kind in table:
        return float(table[kind])
    return float(table["full"])


def format_receipt_body(report: Mapping[str, Any]) -> str:
    """Format exact facts read during the daily run; reports facts and judges nothing."""
    lines = [
        f"archive_daily · {'APPLY' if report.get('apply') else 'DRY RUN'} · started {report.get('started')}",
    ]
    ledger_hold = report.get("ledger_hold")
    if ledger_hold:
        lines.append(
            f"ledger_hold: {ledger_hold['code']} at offset {ledger_hold.get('offset')} "
            f"(line {ledger_hold.get('line')}): run oc.sh archive_cut ledger-repair"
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
    lines.append(f"sealed ({len(sealed_rows)} due program(s)):")
    for item in sealed_rows:
        lines.append(
            f"  {item.get('program')}: outcome={item.get('outcome')}"
            + (f" file={item['file']}" if item.get("file") else "")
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


async def _plan_and_cut_open_program(
    wf: Any,
    prog_row: Mapping[str, Any],
    *,
    room: Any,
    apply: bool,
    actor: str | None,
    ledger: str | Path | None,
    library_dir: str | Path | None,
    ledger_hold: dict[str, Any] | None,
    cut_fn: Callable[..., Any],
    export_cut_fn: Callable[..., Any],
) -> dict[str, Any]:
    prog_handle = str(prog_row["id"])
    row: dict[str, Any] = {
        "program": prog_handle,
        "title": prog_row.get("title"),
        "outcome": "no_frozen_roots",
        "eligible_roots": [],
        "moved_roots": [],
        "held_roots": [],
        "export": None,
    }

    # Read open sessions fail-closed; EVERY close_requested_at IS NULL session holds (including OpenCode not known).
    try:
        open_sessions = _room_open_sessions(room, prog_handle)
    except DailyArchiveRefused as error:
        row["outcome"] = "held"
        row["held_roots"].append({"root": prog_handle, "reason": error.code, "detail": error.message})
        return row

    try:
        st = await oc_freeze.status(wf, prog_handle)
    except Exception as error:  # noqa: BLE001
        row["outcome"] = "held"
        row["held_roots"].append({"root": prog_handle, "reason": "freeze_status_failed", "detail": str(error)[:200]})
        return row
    if st.get("success") is not True:
        row["outcome"] = "held"
        row["held_roots"].append({"root": prog_handle, "reason": "freeze_status_failed", "detail": str(st.get("error"))[:200]})
        return row
    reg = st.get("register")
    if reg is not None and (not isinstance(reg, dict) or reg.get("readable") is False):
        row["outcome"] = "held"
        row["held_roots"].append({"root": prog_handle, "reason": "freeze_register_unreadable"})
        return row
    if st.get("registered_without_mark"):
        row["outcome"] = "held"
        row["held_roots"].append({"root": prog_handle, "reason": "freeze_register_mismatch"})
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
            row["held_roots"].append({"root": prog_handle, "reason": "pin_ancestry_unreadable", "detail": str(pid)})
            return row

    # Identify outer frozen roots (no enclosing frozen root) and check holds for each.
    root_entries: list[tuple[str, dict[str, Any], set[str]]] = []
    for entry in raw_frozen:
        rid = str(entry.get("root") or entry.get("handle"))
        try:
            r_rows = await status.ancestors_via_verb(wf, rid)
        except Exception as error:  # noqa: BLE001
            row["held_roots"].append({"root": rid, "reason": "ancestry_unreadable", "detail": str(error)[:200]})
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
            row["held_roots"].append({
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
            row["held_roots"].append({
                "root": rid,
                "reason": "open_session",
                "session_id": holding_sess["session_id"],
                "socket": holding_sess["socket"],
                "process": holding_sess["process"],
            })
            continue

        holding_pin = next((pid for pid, p_anc in pin_ancestries if rid in p_anc), None)
        if holding_pin is not None:
            row["held_roots"].append({"root": rid, "reason": "pin", "detail": holding_pin})
            continue

        if entry.get("contested"):
            row["held_roots"].append({"root": rid, "reason": "contested_freeze"})
            continue

        try:
            await oc_freeze.check_frozen(wf, [rid])
        except oc_freeze.ArchiveRefused as error:
            row["held_roots"].append({"root": rid, "reason": "contested_freeze", "detail": str(error)[:200]})
            continue

        if ledger_hold is not None:
            row["held_roots"].append({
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

    if not apply:
        row["outcome"] = "would_cut"
        return row

    # Cut eligible roots into recorded archive_cut_dock if present, else create one local Dock beside program root.
    cut_dock = prog_row.get("archive_cut_dock")
    try:
        if cut_dock:
            cut_res = await cut_fn(
                wf,
                prog_handle,
                eligible,
                target=str(cut_dock),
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
            )
        row["moved_roots"] = list(cut_res.get("moved") or ())
        dock_id = cut_res.get("dock")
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
    except (cut.CutRefused, oc_freeze.ArchiveRefused) as error:
        row["outcome"] = "held"
        for rid in eligible:
            row["held_roots"].append({"root": rid, "reason": "refused_delete", "detail": str(error)[:200]})
    return row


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
    retention_seconds: Mapping[str, float] | None = None,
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
    """Execute one daily archive step: open-program cuts -> due sealed archives -> dev clean -> Mail receipt."""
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
        "schema": "archive-daily-receipt/2",
        "started": started_iso,
        "apply": bool(apply),
        "actor": actor,
        "ledger_hold": None,
        "cuts": [],
        "sealed": [],
        "dev_clean": [],
        "mail": None,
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
                apply=apply,
                actor=actor,
                ledger=ledger,
                library_dir=library_dir,
                ledger_hold=ledger_hold,
                cut_fn=active_cut,
                export_cut_fn=active_export_cut,
            )
            report["cuts"].append(cut_row)

        # Step 2: Due sealed programs (lifecycle == 'sealed', not kept, past sealed_at retention).
        for prow in programs:
            if prow.get("lifecycle") != "sealed":
                continue
            prog_handle = str(prow["id"])
            if prog_handle in kept_programs:
                continue
            sealed_at = prow.get("sealed_at")
            if not isinstance(sealed_at, (int, float)) or isinstance(sealed_at, bool):
                continue
            window = _retention_window(prow.get("kind"), retention_seconds)
            if (started_ts - float(sealed_at)) < window:
                continue

            try:
                sealed_res = await active_export_sealed(
                    wf,
                    prog_handle,
                    apply=apply,
                    room=active_room,
                    library_dir=library_dir,
                    actor=actor or "job:oc-archive-daily",
                )
            except (sealed.SealedArchiveRefused, sealed.Hold, cut.CutRefused, oc_freeze.ArchiveRefused) as error:
                report["sealed"].append({
                    "program": prog_handle,
                    "outcome": "held",
                    "detail": str(error)[:300],
                })
                continue

            report["sealed"].append(sealed_res)

            # Step 3: dev_artifacts clean for each archived (or would-archive) sealed program.
            if sealed_res.get("outcome") in ("archived", "would_archive"):
                try:
                    clean_res = active_clean_dev(prog_handle, apply=apply)
                    report["dev_clean"].append({
                        "program": prog_handle,
                        "status": "cleaned" if apply else "would_clean",
                        "result": clean_res,
                    })
                except Exception as error:  # noqa: BLE001 — handle ONLY dev_roots_pending_design_rev cleanly
                    code = getattr(error, "code", None)
                    if code == "dev_roots_pending_design_rev" or "dev_roots_pending_design_rev" in str(error):
                        report["dev_clean"].append({
                            "program": prog_handle,
                            "status": "pending_design_rev",
                            "code": "dev_roots_pending_design_rev",
                            "detail": str(error)[:200],
                        })
                    else:
                        raise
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
    folder = report_dir(daily_dir)
    report_path, pruned = write_daily_report(started_dt, report, folder=folder, keep=keep_reports)
    report["report_path"] = str(report_path)
    report["pruned_reports"] = pruned
    return report


# @beacon[
#   id=oc-archive-daily@main,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=CLI entrypoint for oc.sh archive_daily ([--apply] | --status): dry run by default, --apply attests job:oc-archive-daily and runs open-program cuts (holding every Room.open_sessions socket including OpenCode not known), due sealed program archiving, dev_artifacts clean, one Mail.send receipt to role:inbox, and filename-order report retention; --status prints systemd's own facts for oc-archive-daily.{timer,service} only.,
# ]
def main(argv: Sequence[str] | None = None) -> int:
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
