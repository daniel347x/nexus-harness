#!/usr/bin/env python3
"""carry_forward: carry open/Kept/explicit items out of an old Manager Session block, then archive the block (U7-P6).

    oc.sh carry_forward --from BLOCK (--to DOCK | --container DOCK) [--handles H... | --handles-none] [--apply]

Dry run by default. Attests role:primary via aligned I-3, runs a non-deduplicated cache refresh,
enumerates Room.programs and program:[ap:CORE] Room.marks(kind="keep") inside --from, collapses
nested auto/explicit selections to outermost maximal roots M (refusing overlap inside explicit
--handles), validates topology and NEXUS freeze register locks BEFORE dock.create or any move
(permitting #pinned and uncontested standalone #frozen roots; refusing enclosed or contested frozen),
requires explicit --handles or --handles-none on --container retries, verifies remainder programs
are sealed and unkept, exports verified with -retry-N (never unlinking kept exports), deletes
strictly via oc_freeze.archive_delete, and enforces deterministic filename-order count retention
over archive/carry/ receipts.
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
from typing import Any, Callable, Mapping, Sequence

import anchor_ids
import nexus_adapter
import oc_archive_cut as cut
import oc_archive_sealed as sealed
import oc_freeze
import oc_seal_status as status

__all__ = [
    "DEFAULT_CARRY_RECEIPTS_KEEP",
    "CarryRefused",
    "_room_marks",
    "archive_block",
    "carry",
    "main",
    "move_forward",
    "prune_carry_receipts",
    "receipt_dir",
    "write_receipt",
]

DEFAULT_CARRY_RECEIPTS_KEEP = 30
_PROGRAM_KEEP_RE = re.compile(r"^program:(\[ap:[A-Za-z0-9]{3,}\])$", re.ASCII)


class CarryRefused(RuntimeError):
    """Typed fail-closed refusal for carry_forward; zero partial mutations before refusal."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


def receipt_dir(base_dir: str | Path | None = None) -> Path:
    if base_dir is not None:
        return Path(base_dir)
    return cut.ledger_path().parent / "carry"


def library_folder(library_dir: str | Path | None = None) -> Path:
    base = Path(library_dir) if library_dir is not None else Path(cut.oc_history_settings.load().library_dir)
    return base / "workflowy"


def prune_carry_receipts(folder: Path, *, keep: int = DEFAULT_CARRY_RECEIPTS_KEEP) -> list[str]:
    """Enforce count-based retention over archive/carry/carry-*.json by deterministic filename order."""
    if not isinstance(keep, int) or isinstance(keep, bool) or keep < 0:
        raise ValueError(f"keep must be a non-negative integer, got {keep!r}")
    if not folder.exists():
        return []
    published = sorted(
        path for path in folder.iterdir()
        if path.is_file() and path.name.startswith("carry-") and path.name.endswith(".json")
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


def write_receipt(
    started: datetime,
    report: Mapping[str, Any],
    *,
    folder: Path | None = None,
    keep: int = DEFAULT_CARRY_RECEIPTS_KEEP,
) -> tuple[Path, list[str]]:
    """Atomically write carry-<UTC>[-dry].json (unlink temp in finally) and enforce filename-order retention."""
    target_dir = receipt_dir(folder)
    target_dir.mkdir(parents=True, exist_ok=True)
    suffix = "" if report.get("apply") else "-dry"
    target = target_dir / f"carry-{started:%Y%m%dT%H%M%SZ}{suffix}.json"
    staged: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=target_dir,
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
    pruned = prune_carry_receipts(target_dir, keep=keep)
    return target, pruned


# -----------------------------------------------------------------------------
# Room reads (programs + typed program:[ap:CORE] Keep marks ONLY)
# -----------------------------------------------------------------------------


def _room_all_programs(room: Any) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        page = room.programs(limit=100, cursor=cursor, include_sealed=True, live=False)
        if not isinstance(page, dict) or page.get("ok") is not True or page.get("error"):
            err = page.get("error") if isinstance(page, dict) and isinstance(page.get("error"), dict) else {}
            raise CarryRefused("room_unavailable", f"Room.programs failed: {err.get('message') or page}")
        items.extend(page.get("items") or ())
        if not page.get("has_more"):
            return items
        cursor = page.get("next_cursor")
        if not cursor:
            raise CarryRefused("room_unavailable", "Room.programs signalled has_more without next_cursor")


# @beacon[
#   id=oc-carry-forward@_room_marks,
#   slice_labels=opc-basic,opc-archive,opc-room-api,
#   kind=ast,
#   comment=Read active Keep marks with the program subject prefix selected at Room before hydration, then validate canonical AP handles. Preserve complete paging and visible failures without reading unrelated subject families or guessing Workflowy identities.,
# ]
def _room_marks(*, room: Any = None) -> set[str]:
    """Return canonical program Keep handles from the owner-selected program subject family."""
    from engine.room import Room

    opened = Room.open() if room is None else None
    active = opened if opened is not None else room
    try:
        kept: set[str] = set()
        cursor: str | None = None
        while True:
            page = active.marks(kind="keep", subject_prefix="program:", limit=100, cursor=cursor)
            if not isinstance(page, dict) or page.get("ok") is not True or page.get("error"):
                err = page.get("error") if isinstance(page, dict) and isinstance(page.get("error"), dict) else {}
                raise CarryRefused("marks_unreadable", f"Room.marks(keep) failed: {err.get('message') or page}")
            for row in page.get("items") or ():
                if not isinstance(row, dict):
                    continue
                subject = row.get("subject")
                if not isinstance(subject, str):
                    continue
                match = _PROGRAM_KEEP_RE.fullmatch(subject)
                if match is not None:
                    kept.add(match.group(1).upper().replace("[AP:", "[ap:"))
            if not page.get("has_more"):
                return kept
            cursor = page.get("next_cursor")
            if not cursor:
                raise CarryRefused("marks_unreadable", "Room.marks signalled has_more without next_cursor")
    finally:
        if opened is not None:
            opened.store.close()


# -----------------------------------------------------------------------------
# Ancestry, maximal-root collapse, and NEXUS lock validation
# -----------------------------------------------------------------------------


async def _resolve_live_node(wf: Any, handle: str, *, label: str) -> dict[str, Any]:
    root = await status.read_root(wf, handle)
    if root["error"] == "unreadable":
        raise CarryRefused("handle_not_found", f"{label} {handle}: not found")
    if root["error"] == "transient":
        raise CarryRefused("source_transient_error", f"{label} {handle}: {root.get('detail')}")
    if root["error"] is not None:
        raise CarryRefused(str(root["error"]), f"{label} {handle}: {root.get('detail')}")
    if root["archived"] is True:
        raise CarryRefused("handle_archived", f"{label} {handle}: archived (not live)")
    try:
        rows = await status.ancestors_via_verb(wf, handle)
    except (
        status.AncestorReadError,
        status.AncestorCycleError,
        status.AncestorDepthLimitError,
    ) as error:
        raise CarryRefused("ancestry_unreadable", f"{label} {handle}: {error}") from None
    chain = [str(r["id"]) for r in rows]
    uid = chain[-1]
    parent = chain[-2] if len(chain) >= 2 else None
    return {
        "handle": handle,
        "uuid": uid,
        "parent_id": parent,
        "chain": chain,
        "chain_set": set(chain),
        "name": root.get("name") or rows[-1].get("name") or "",
    }


def _collapse_maximal(
    items: Sequence[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Collapse nested handles deterministically to outermost maximal roots + explicit subsumed list."""
    # Deduplicate by uuid preserving first-seen source metadata (merging reasons).
    by_uuid: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for item in items:
        uid = item["uuid"]
        if uid not in by_uuid:
            by_uuid[uid] = {**item, "reasons": list(item.get("reasons") or ())}
            order.append(uid)
        else:
            for r in item.get("reasons") or ():
                if r not in by_uuid[uid]["reasons"]:
                    by_uuid[uid]["reasons"].append(r)

    unique = [by_uuid[uid] for uid in order]
    maximal: list[dict[str, Any]] = []
    subsumed: list[dict[str, Any]] = []
    for item in unique:
        # Find outermost strict ancestor in unique.
        outers = [
            other
            for other in unique
            if other["uuid"] != item["uuid"] and other["uuid"] in item["chain_set"]
        ]
        if outers:
            # Outermost ancestor has the shortest chain.
            outer = min(outers, key=lambda o: len(o["chain"]))
            subsumed.append({
                "handle": item["handle"],
                "uuid": item["uuid"],
                "subsumed_under": outer["handle"],
                "subsumed_under_uuid": outer["uuid"],
            })
        else:
            maximal.append(item)
    return maximal, subsumed


async def _validate_carry_locks(wf: Any, item: Mapping[str, Any]) -> None:
    """Enforce U7-P6 NEXUS lock predicate for one queued carry handle before dock.create / move."""
    uid = str(item["uuid"])
    handle = str(item["handle"])
    try:
        st = await oc_freeze.status(wf, uid)
    except oc_freeze.FreezeUnavailable as error:
        raise CarryRefused("freeze_unavailable", str(error)) from None
    if st.get("success") is not True:
        raise CarryRefused("freeze_status_failed", f"node.freeze.status({uid}) failed: {st.get('error')}")
    reg = st.get("register")
    if reg is not None and (not isinstance(reg, dict) or reg.get("readable") is False):
        raise CarryRefused("freeze_register_unreadable", f"freeze register unreadable for {uid}")

    enclosing = st.get("enclosing_frozen_roots") or []
    if enclosing:
        raise CarryRefused(
            "enclosed_by_frozen_root",
            f"handle {handle} ({uid}) lies inside enclosing frozen root(s): {enclosing}",
        )
    if st.get("registered_without_mark"):
        raise CarryRefused(
            "freeze_register_mismatch",
            f"handle {handle} ({uid}) has registered_without_mark anomalies",
        )

    # #pinned handles (with enclosing_frozen_roots == [] and registered_without_mark == []) are PERMITTED.
    # Standalone #frozen roots (enclosing_frozen_roots == []) require freeze.verify == "equal".
    frozen_roots = [
        str(r.get("root") or r.get("handle"))
        for r in (st.get("frozen_roots") or ())
        if isinstance(r, dict) and (r.get("root") or r.get("handle"))
    ]
    if uid in frozen_roots:
        try:
            await oc_freeze.check_frozen(wf, [uid])
        except oc_freeze.ArchiveRefused as error:
            raise CarryRefused(
                "contested_frozen_carry_handle",
                f"standalone frozen carry handle {handle} ({uid}) did not verify equal: {error}",
            ) from None


# -----------------------------------------------------------------------------
# Moves & verified remainder archiving
# -----------------------------------------------------------------------------


# @beacon[
#   id=oc-carry-forward@move_forward,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=Sequentially move each queued maximal carry handle into the container Dock via node.move (skipping handles already directly under container), stopping immediately on any failed or lost reply with zero deletions and printing container and confirmed/uncertain handles.,
# ]
async def move_forward(
    wf: Any,
    items: Sequence[Mapping[str, Any]],
    container_id: str,
    rows: list[dict[str, Any]],
    out=print,
) -> None:
    """Execute sequential moves for queued handles; skip already_in_container items."""
    confirmed: list[str] = []
    for item in items:
        uid = str(item["uuid"])
        handle = str(item["handle"])
        row: dict[str, Any] = {"handle": handle, "uuid": uid}
        rows.append(row)
        if item.get("status") == "already_in_container":
            row["outcome"] = "already_in_container"
            out(f"  already_in_container: {handle} ({uid})")
            continue
        try:
            await cut.jcall(
                wf,
                "node",
                "move",
                {"node_handle": uid, "parent_handle": container_id, "position": "bottom"},
            )
        except Exception as error:  # noqa: BLE001 — stop immediately, delete nothing
            row["outcome"] = f"move_failed: {sealed.error_line(error)[:300]}"
            raise CarryRefused(
                "move_failed",
                f"node.move failed for {handle} ({uid}) into container {container_id} "
                f"(confirmed moves: {confirmed}; nothing deleted): {sealed.error_line(error)[:250]}",
            ) from None
        row["outcome"] = "moved"
        row["moved_at"] = time.time()
        confirmed.append(uid)
        out(f"  moved: {handle} ({uid}) -> {container_id}")


async def _export_witness(wf: Any, from_id: str, *, library_dir: str | Path | None = None) -> dict[str, dict[str, Any]]:
    folder_root = library_folder(library_dir)
    folder_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder_root, prefix=".carry-witness-") as folder:
        local = Path(folder) / "block.json"
        target = cut.workflowy_folder(library_dir) / local.parent.name / local.name
        ack = await sealed.write_export(wf, from_id, target, local)
        records = sealed.records_of(sealed.read_export_file(local), from_id)
        if ack["node_count"] != len(records):
            raise CarryRefused(
                "export_count_mismatch",
                f"witness export declared {ack['node_count']} nodes but holds {len(records)}",
            )
        return records


def _rescan_exported_block(
    records: Mapping[str, Mapping[str, Any]],
    *,
    carried_uuids: set[str],
    remainder_program_uuids: Mapping[str, dict[str, Any]],
) -> list[str]:
    """Confirm zero carried handles and zero unsealed/kept program roots remain inside the exported block."""
    problems: list[str] = []
    ids = set(records)
    left_carried = sorted(carried_uuids & ids)
    if left_carried:
        problems.append("carried handle(s) still inside exported block: " + ", ".join(left_carried))
    for uid, pinfo in remainder_program_uuids.items():
        if uid not in ids:
            continue
        if pinfo.get("lifecycle") != "sealed":
            problems.append(
                f"unsealed remainder program {pinfo['program']} ({uid}): lifecycle={pinfo.get('lifecycle')!r}"
            )
        if pinfo.get("keep"):
            problems.append(f"kept remainder program {pinfo['program']} ({uid}) has active keep mark")
    return problems


# @beacon[
#   id=oc-carry-forward@archive_block,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=Verify every remainder Room program inside --from is sealed and unkept, write verified export using -retry-N without unlinking earlier kept exports, rescan exported records, run non-deduplicated witness cache.refresh + comparable() check, set outcome='exported_not_deleted', and delete strictly via oc_freeze.archive_delete keeping verified export on refusal or lost reply.,
# ]
async def archive_block(
    wf: Any,
    *,
    from_id: str,
    from_title: str,
    carried_uuids: set[str],
    remainder_programs: Sequence[dict[str, Any]],
    report: dict[str, Any],
    library_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Verify remainder programs, export verified (-retry-N), witness compare, and archive_delete."""
    # Pre-export remainder check in Room: every uncarried program inside --from must be sealed & unkept.
    remainder_by_uuid: dict[str, dict[str, Any]] = {}
    for pinfo in remainder_programs:
        uid = str(pinfo["uuid"])
        remainder_by_uuid[uid] = pinfo
        if pinfo.get("lifecycle") != "sealed":
            raise CarryRefused(
                "unsealed_remainder_program",
                f"remainder program {pinfo['program']} ({uid}) has lifecycle {pinfo.get('lifecycle')!r}, not 'sealed'",
            )
        if pinfo.get("keep"):
            raise CarryRefused(
                "kept_remainder_program",
                f"remainder program {pinfo['program']} ({uid}) carries an active keep mark",
            )

    folder_root = library_folder(library_dir)
    folder_root.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^a-z0-9]+", "-", (from_title or "block").lower()).strip("-") or "block"
    if len(slug) > 60:
        slug = slug[:60].rsplit("-", 1)[0]
    base_local = folder_root / f"carry-{slug}-{from_id[:8]}.json"
    final_local = sealed.retry_path(base_local)
    final_win = cut.workflowy_folder(library_dir) / final_local.name

    installed = False
    out = report["archive"] = {"file": str(final_win), "local_file": str(final_local), "outcome": "started"}
    try:
        with tempfile.TemporaryDirectory(dir=folder_root, prefix=".carry-export-") as folder:
            temp_local = Path(folder) / final_local.name
            temp_win = cut.workflowy_folder(library_dir) / temp_local.parent.name / final_local.name
            try:
                ack = await sealed.write_export(
                    wf, from_id, temp_win, temp_local, archive_name=from_title or from_id
                )
            except sealed.Hold as error:
                raise CarryRefused("export_not_verified", f"export did not verify: {error}") from None
            records = sealed.records_of(sealed.read_export_file(temp_local), from_id)
            if ack["node_count"] != len(records):
                raise CarryRefused(
                    "export_count_mismatch",
                    f"export declared {ack['node_count']} nodes but file holds {len(records)}",
                )
            problems = _rescan_exported_block(
                records,
                carried_uuids=carried_uuids,
                remainder_program_uuids=remainder_by_uuid,
            )
            if problems:
                raise CarryRefused("remainder_rescan_failed", "; ".join(problems))
            os.link(str(temp_local), str(final_local))
            installed = True
        out.update(
            outcome="installed",
            nodes=ack["node_count"],
            bytes_written=ack.get("bytes_written"),
            nodes_sha256=ack.get("nodes_sha256"),
            verified=ack.get("verified"),
        )

        # Witness non-deduplicated cache refresh + comparable() check.
        await cut.cache_refresh(wf)
        witness = await _export_witness(wf, from_id, library_dir=library_dir)
        if (
            len(witness) != len(records)
            or sealed.newest_modified(witness) != sealed.newest_modified(records)
            or sealed.comparable(witness) != sealed.comparable(records)
        ):
            raise CarryRefused(
                "block_changed_after_export",
                f"refreshed block {from_id} differs from verified export; nothing deleted",
            )

        # Point of no unlink: keep verified export on disk across any archive_delete refusal or lost reply.
        out["outcome"] = "exported_not_deleted"
        try:
            del_ack = await oc_freeze.archive_delete(wf, from_id, export=str(final_win))
        except oc_freeze.ArchiveRefused as error:
            raise CarryRefused(
                "exported_not_deleted",
                f"{error}; verified export kept untouched at {final_local}",
            ) from None
        except Exception as error:  # noqa: BLE001 — lost delete reply keeps export on disk
            raise CarryRefused(
                "exported_not_deleted",
                f"node.delete did not confirm ({sealed.error_line(error)[:250]}); verified export kept at {final_local}",
            ) from None
        detail = del_ack.get("detail") if isinstance(del_ack.get("detail"), dict) else del_ack
        if not isinstance(detail, dict) or detail.get("deleted_id") not in (from_id, None):
            raise CarryRefused(
                "exported_not_deleted",
                f"node.delete receipt did not match {from_id}; verified export kept at {final_local}",
            )
        out["outcome"] = "archived"
        from workflowy_read import archive_states

        out["archive_states"] = await archive_states(wf)
        return out
    except BaseException:
        if installed and out.get("outcome") not in ("archived", "exported_not_deleted"):
            final_local.unlink(missing_ok=True)
            out["outcome"] = "stopped_own_file_removed"
        raise


def _retry_command(from_handle: str, container_ref: str, maximal: Sequence[Mapping[str, Any]]) -> str:
    if not maximal:
        return f"oc.sh carry_forward --from {from_handle} --container {container_ref} --handles-none --apply"
    handles_part = " ".join(str(item["handle"]) for item in maximal)
    return f"oc.sh carry_forward --from {from_handle} --container {container_ref} --handles {handles_part} --apply"


# @beacon[
#   id=oc-carry-forward@carry,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=Explicit Room-backed carry_forward run: attests role:primary via aligned I-3, enforces mandatory --handles/--handles-none on --container retries, runs non-deduplicated cache.refresh and exact --from branch ordering (archived=True valid only as verified retry; unreadable refuses source_not_found), computes Room dry-run inventory + maximal-root collapse, validates topology and NEXUS freeze register locks before dock.create or any move, creates one local Dock with zero kind parameter, moves handles sequentially, and archives remainder via oc_freeze.archive_delete.,
# ]
async def carry(
    wf: Any,
    *,
    source: str,
    to: str | None = None,
    container: str | None = None,
    handles: Sequence[str] | None = None,
    handles_none: bool = False,
    apply: bool = False,
    room: Any = None,
    store: Any = None,
    env: Mapping[str, Any] | None = None,
    library_dir: str | Path | None = None,
    carry_dir: str | Path | None = None,
    keep_receipts: int = DEFAULT_CARRY_RECEIPTS_KEEP,
    actor: str | None = None,
    now_fn: Callable[[], float] = time.time,
    out=print,
) -> dict[str, Any]:
    """Execute one dry-run or apply carry_forward run and write its count-retained receipt."""
    if bool(to) == bool(container):
        raise CarryRefused("invalid_argument", "pass exactly one of --to or --container")
    explicit_handles = list(handles or ())
    if explicit_handles and handles_none:
        raise CarryRefused("invalid_argument", "cannot pass both --handles and --handles-none")

    # Mandatory explicit retry identity on --container (prevents vacuous already_archived exit 0).
    if container is not None and not explicit_handles and not handles_none:
        raise CarryRefused(
            "retry_requires_explicit_handles",
            "--container retry requires explicit --handles <h1 ...> or --handles-none",
        )

    who = (
        actor
        if actor is not None
        else cut.attest_caller(required_seats=("role:primary",), store=store, env=env)
    )

    started_dt = datetime.fromtimestamp(float(now_fn()), tz=timezone.utc).replace(microsecond=0)
    report: dict[str, Any] = {
        "started": started_dt.isoformat(),
        "apply": bool(apply),
        "by": who,
        "from": source,
        "to": to,
        "container": container,
        "explicit_handles": explicit_handles,
        "handles_none": bool(handles_none),
        "inventory": [],
        "maximal": [],
        "subsumed": [],
        "moves": [],
    }

    await cut.cache_refresh(wf)
    from_root = await status.read_root(wf, source)

    # Exact --from branch ordering:
    # 1) error is None and archived is True -> valid ONLY as verified retry with --container + explicit handles.
    if from_root["error"] is None and from_root["archived"] is True:
        if container is None:
            raise CarryRefused(
                "source_already_archived",
                f"--from {source} is already archived; pass --container and --handles/--handles-none to verify a retry",
            )
        dest_node = await _resolve_live_node(wf, container, label="container")
        container_id = dest_node["uuid"]
        verified_handles: list[dict[str, Any]] = []
        for h in explicit_handles:
            h_node = await _resolve_live_node(wf, h, label="carry handle")
            if h_node["parent_id"] != container_id:
                raise CarryRefused(
                    "handle_not_in_container",
                    f"handle {h} ({h_node['uuid']}) parent is {h_node['parent_id']!r}, not container {container_id}",
                )
            verified_handles.append({"handle": h, "uuid": h_node["uuid"], "status": "already_in_container"})
        report.update(outcome="already_archived", verified_handles=verified_handles)
        report["finished"] = datetime.fromtimestamp(float(now_fn()), tz=timezone.utc).replace(microsecond=0).isoformat()
        path, pruned = write_receipt(started_dt, report, folder=Path(carry_dir) if carry_dir else None, keep=keep_receipts)
        report["receipt_path"] = str(path)
        report["pruned_receipts"] = pruned
        out(f"carry_forward: {source} is already_archived (all {len(verified_handles)} handle(s) confirmed in {container_id})")
        return report

    # 2) error == 'unreadable' -> source_not_found (NEVER already_archived!).
    if from_root["error"] == "unreadable":
        raise CarryRefused("source_not_found", f"--from {source} resolved nowhere (not_found)")
    # 3) error == 'transient' -> source_transient_error.
    if from_root["error"] == "transient":
        raise CarryRefused("source_transient_error", f"--from {source} read failed: {from_root.get('detail')}")
    if from_root["error"] is not None:
        raise CarryRefused(str(from_root["error"]), f"--from {source}: {from_root.get('detail')}")

    # 4) Still live (archived is False): resolve --from and --to/--container.
    from_node = await _resolve_live_node(wf, source, label="--from")
    from_id = from_node["uuid"]
    from_title = sealed.title_of(from_root) or source

    dest_label = "--container" if container is not None else "--to"
    dest_handle = container if container is not None else str(to)
    dest_node = await _resolve_live_node(wf, dest_handle, label=dest_label)
    dest_id = dest_node["uuid"]

    # Topology check 1: --to / --container must NOT equal or lie inside --from (ancestor of --from IS legal!).
    if from_id in dest_node["chain_set"]:
        raise CarryRefused(
            "invalid_carry_topology",
            f"{dest_label} {dest_handle} ({dest_id}) equals or lies inside --from {source} ({from_id})",
        )

    # Read Room inventory & program:[ap:CORE] Keep marks fail-closed.
    from engine.room import Room

    opened_room = Room.open() if room is None else None
    active_room = opened_room if opened_room is not None else room
    try:
        all_programs = _room_all_programs(active_room)
        program_keeps = _room_marks(room=active_room)
    finally:
        if opened_room is not None:
            opened_room.store.close()

    # Enumerate Room programs sitting live inside --from.
    inventory_in_from: list[dict[str, Any]] = []
    auto_candidates: list[dict[str, Any]] = []
    seen_prog_handles: set[str] = set()
    for prow in all_programs:
        phandle = str(prow["id"])
        seen_prog_handles.add(phandle)
        pnode = await status.read_root(wf, phandle)
        if pnode["error"] == "unreadable" or pnode["archived"] is True:
            continue  # archived or absent unrelated program outside --from
        if pnode["error"] is not None:
            raise CarryRefused("program_read_failed", f"program {phandle}: {pnode['error']}: {pnode.get('detail')}")
        try:
            anc_rows = await status.ancestors_via_verb(wf, phandle)
        except Exception as error:  # noqa: BLE001
            raise CarryRefused("ancestry_unreadable", f"program {phandle}: {error}") from None
        chain = [str(r["id"]) for r in anc_rows]
        uid = chain[-1]
        if from_id not in set(chain) or uid == from_id:
            continue
        kept = phandle in program_keeps
        lifecycle = prow.get("lifecycle")
        inv_entry = {
            "program": phandle,
            "uuid": uid,
            "title": prow.get("title"),
            "lifecycle": lifecycle if lifecycle is not None else "not recorded",
            "raw_lifecycle": lifecycle,
            "keep": kept,
            "parent_id": chain[-2] if len(chain) >= 2 else None,
            "chain": chain,
            "chain_set": set(chain),
        }
        inventory_in_from.append(inv_entry)
        reasons = []
        if lifecycle == "open":
            reasons.append("lifecycle=open")
        if kept:
            reasons.append("Room.marks(keep)")
        if reasons:
            auto_candidates.append({
                "handle": phandle,
                "uuid": uid,
                "parent_id": inv_entry["parent_id"],
                "chain": chain,
                "chain_set": inv_entry["chain_set"],
                "reasons": reasons,
                "source": "auto",
            })

    # Also check any program:[ap:CORE] Keep mark whose program row is absent from Room.programs.
    for khandle in sorted(program_keeps - seen_prog_handles):
        knode = await status.read_root(wf, khandle)
        if knode["error"] == "unreadable" or knode["archived"] is True:
            continue
        if knode["error"] is not None:
            raise CarryRefused("program_read_failed", f"kept program {khandle}: {knode['error']}: {knode.get('detail')}")
        try:
            anc_rows = await status.ancestors_via_verb(wf, khandle)
        except Exception as error:  # noqa: BLE001
            raise CarryRefused("ancestry_unreadable", f"kept program {khandle}: {error}") from None
        chain = [str(r["id"]) for r in anc_rows]
        uid = chain[-1]
        if from_id not in set(chain) or uid == from_id:
            continue
        auto_candidates.append({
            "handle": khandle,
            "uuid": uid,
            "parent_id": chain[-2] if len(chain) >= 2 else None,
            "chain": chain,
            "chain_set": set(chain),
            "reasons": ["Room.marks(keep)"],
            "source": "auto",
        })

    # Validate explicit --handles E BEFORE collapsing with auto candidates:
    # duplicate or ancestor/descendant overlap WITHIN explicit --handles E MUST refuse overlapping_carry_handles!
    explicit_resolved: list[dict[str, Any]] = []
    seen_explicit_uuids: set[str] = set()
    for h in explicit_handles:
        h_node = await _resolve_live_node(wf, h, label="carry handle")
        uid = h_node["uuid"]
        if uid in seen_explicit_uuids:
            raise CarryRefused("overlapping_carry_handles", f"duplicate handle in --handles resolves to {uid}: {h}")
        seen_explicit_uuids.add(uid)
        explicit_resolved.append({**h_node, "reasons": ["explicit --handles"], "source": "explicit"})

    for left in explicit_resolved:
        for right in explicit_resolved:
            if left["uuid"] == right["uuid"]:
                continue
            if left["uuid"] in right["chain_set"]:
                raise CarryRefused(
                    "overlapping_carry_handles",
                    f"explicit --handles overlap: {left['handle']} ({left['uuid']}) is an ancestor of "
                    f"{right['handle']} ({right['uuid']})",
                )

    # Collapse auto candidates to maximal roots A_max, then union with explicit E and collapse to M.
    auto_max, auto_subsumed = _collapse_maximal(auto_candidates)
    maximal, cross_subsumed = _collapse_maximal([*auto_max, *explicit_resolved])
    subsumed = [*auto_subsumed, *cross_subsumed]

    # Per-handle ancestry, topology, disjointness, and NEXUS lock checks BEFORE dock.create and BEFORE any move.
    for item in maximal:
        uid = item["uuid"]
        if uid == from_id:
            raise CarryRefused("invalid_carry_handle", f"cannot carry --from root {source} itself")
        if uid in dest_node["chain_set"]:
            raise CarryRefused(
                "invalid_carry_topology",
                f"{dest_label} {dest_handle} ({dest_id}) equals or lies inside carry handle {item['handle']} ({uid})",
            )
        if from_id in item["chain_set"]:
            item["status"] = "queue"
        elif container is not None and item["parent_id"] == dest_id:
            item["status"] = "already_in_container"
        else:
            raise CarryRefused(
                "handle_not_in_block_or_container",
                f"handle {item['handle']} ({uid}) is neither inside --from {source} nor directly under --container {container}",
            )

    # Verify strict post-collapse disjointness across queued items.
    queued = [i for i in maximal if i["status"] == "queue"]
    for left in queued:
        for right in queued:
            if left["uuid"] != right["uuid"] and left["uuid"] in right["chain_set"]:
                raise CarryRefused(
                    "overlapping_carry_handles",
                    f"queued carry handles overlap: {left['handle']} and {right['handle']}",
                )

    # Validate NEXUS lock predicate for every queued item BEFORE dock.create / move.
    for item in queued:
        await _validate_carry_locks(wf, item)

    # Identify remainder programs (inside --from, neither in M nor inside any item of M).
    carried_uuid_set = {i["uuid"] for i in maximal}
    remainder_programs: list[dict[str, Any]] = []
    for inv in inventory_in_from:
        if inv["uuid"] in carried_uuid_set or (inv["chain_set"] & carried_uuid_set):
            continue
        remainder_programs.append({
            "program": inv["program"],
            "uuid": inv["uuid"],
            "lifecycle": inv["raw_lifecycle"],
            "keep": inv["keep"],
        })

    report["inventory"] = [
        {
            "program": inv["program"],
            "uuid": inv["uuid"],
            "title": inv["title"],
            "lifecycle": inv["lifecycle"],
            "keep": inv["keep"],
        }
        for inv in inventory_in_from
    ]
    report["maximal"] = [
        {"handle": i["handle"], "uuid": i["uuid"], "status": i["status"], "reasons": i["reasons"]}
        for i in maximal
    ]
    report["subsumed"] = subsumed
    report["remainder_programs"] = remainder_programs

    retry_hint = _retry_command(source, container or "<CREATED_CONTAINER>", maximal)
    report["retry_command"] = retry_hint

    out(f"carry_forward · {'APPLY' if apply else 'DRY RUN'} · --from {source} ({from_id[:8]})")
    for inv in report["inventory"]:
        out(f"  program {inv['program']} · lifecycle={inv['lifecycle']} · keep={inv['keep']}")
    for sub in subsumed:
        out(f"  subsumed: {sub['handle']} ({sub['uuid'][:8]}) subsumed_under {sub['subsumed_under']}")
    for m in report["maximal"]:
        out(f"  carry [{m['status']}]: {m['handle']} ({m['uuid'][:8]}) · {', '.join(m['reasons'])}")
    out(f"  retry: {retry_hint}")

    if not apply:
        report["outcome"] = "planned"
        report["finished"] = datetime.fromtimestamp(float(now_fn()), tz=timezone.utc).replace(microsecond=0).isoformat()
        path, pruned = write_receipt(started_dt, report, folder=Path(carry_dir) if carry_dir else None, keep=keep_receipts)
        report["receipt_path"] = str(path)
        report["pruned_receipts"] = pruned
        return report

    # All pre-checks passed. Create ONE local Anchor Dock under --to if needed (zero kind parameter, zero title reuse).
    box_id: str | None = dest_id if container is not None else None
    box_ap: str | None = container if container is not None else None
    if to is not None and maximal:
        topic = f"📦 Carried forward from {from_title} · {started_dt:%Y-%m-%d}"
        desc = f"Carried forward by oc.sh carry_forward --from {source} --to {to} --apply on {started_dt.isoformat()}."
        create_params = {
            "topic": topic,
            "description": desc,
            "parent_handle": dest_id,
            "local": True,
            "ap_id": "auto",
        }
        try:
            raw_reply = await wf.call("anchor", "dock.create", create_params)
            ack = json.loads(raw_reply)
        except Exception as error:  # noqa: BLE001 — lost create reply refuses with zero moves
            raise CarryRefused(
                "container_create_uncertain",
                f"anchor.dock.create reply lost or unreadable ({error}); inspect --to {to} via anchor.dock.peek "
                "and retry with --container <handle> if created or re-run --to if not",
            ) from None
        err = cut.tool_error(ack) if isinstance(ack, dict) else {}
        new_uuid = cut.created_id(ack) if isinstance(ack, dict) else None
        if not isinstance(ack, dict) or err or ack.get("success") is not True or not new_uuid:
            raise CarryRefused(
                "container_create_uncertain",
                f"anchor.dock.create failed or returned no UUID; inspect --to {to} via anchor.dock.peek "
                "and retry with --container <handle> if created or re-run --to if not",
            )
        box_id = str(new_uuid)
        box_ap = cut.created_ap_id(ack) or box_id
        report["container_created"] = {"uuid": box_id, "ap_id": box_ap}
        report["retry_command"] = _retry_command(source, box_ap, maximal)
        out(f"Created container Dock: {box_ap} ({box_id})")
        out(f"  retry: {report['retry_command']}")

    # Sequential moves for all items in M.
    if maximal:
        assert box_id is not None
        await move_forward(wf, maximal, box_id, report["moves"], out=out)

    # Verify remainder and archive --from via oc_freeze.archive_delete.
    await archive_block(
        wf,
        from_id=from_id,
        from_title=from_title,
        carried_uuids=carried_uuid_set,
        remainder_programs=remainder_programs,
        report=report,
        library_dir=library_dir,
    )
    report["outcome"] = "archived"
    report["finished"] = datetime.fromtimestamp(float(now_fn()), tz=timezone.utc).replace(microsecond=0).isoformat()
    path, pruned = write_receipt(started_dt, report, folder=Path(carry_dir) if carry_dir else None, keep=keep_receipts)
    report["receipt_path"] = str(path)
    report["pruned_receipts"] = pruned
    return report


# @beacon[
#   id=oc-carry-forward@main,
#   slice_labels=opc-basic,opc-archive,
#   kind=ast,
#   comment=CLI entrypoint for oc.sh carry_forward --from BLOCK (--to DOCK | --container DOCK) [--handles H... | --handles-none] [--apply]: dry run default with Room inventory, maximal-root selection, pre-create topology/lock validation, mandatory explicit retry identity on --container, protected archive_delete, and filename-order receipt retention.,
# ]
def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="oc.sh carry_forward",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--from", dest="source", required=True, metavar="HANDLE", help="source block handle")
    dest = parser.add_mutually_exclusive_group(required=True)
    dest.add_argument("--to", metavar="DOCK", help="destination Dock under which to create one carry container")
    dest.add_argument("--container", metavar="DOCK", help="existing carry container Dock for retry")
    sel = parser.add_mutually_exclusive_group()
    sel.add_argument("--handles", nargs="+", metavar="HANDLE", help="explicit handles to carry forward")
    sel.add_argument("--handles-none", action="store_true", help="explicitly declare an empty carry set on retry")
    parser.add_argument("--apply", action="store_true", help="move carried items and archive --from (default: dry run)")
    parser.add_argument("--library-dir", type=Path, default=None, help="explicit ManagerLibrary directory")
    parser.add_argument("--carry-dir", type=Path, default=None, help="explicit archive/carry receipt directory")
    parser.add_argument("--keep-receipts", type=int, default=DEFAULT_CARRY_RECEIPTS_KEEP, help="carry receipts to retain")
    args = parser.parse_args(argv)

    async def _run():
        from oc_view import Workflowy

        async with Workflowy() as wf:
            return await carry(
                wf,
                source=args.source,
                to=args.to,
                container=args.container,
                handles=args.handles,
                handles_none=args.handles_none,
                apply=args.apply,
                library_dir=args.library_dir,
                carry_dir=args.carry_dir,
                keep_receipts=args.keep_receipts,
            )

    try:
        report = asyncio.run(_run())
        print(f"receipt: {report.get('receipt_path')}")
        return 0
    except (CarryRefused, cut.CutRefused, sealed.SealedArchiveRefused, ValueError, RuntimeError, OSError) as error:
        print(f"carry_forward: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
