#!/usr/bin/env python3
"""Explicit protected export, archival deletion, and receipt recording for one sealed program root (U7-P4).

    oc.sh archive_sealed "[ap:P]" [--apply]
    oc.sh archive_sealed "[ap:P]" --record-receipt FILE [--apply]

Dry run by default. Attests role:primary via aligned I-3 (or kernel-attested job:oc-archive-daily
for confirmed_delete), checks Room.program(P).lifecycle == "sealed", zero active
Room.marks(kind="keep", subject="program:[ap:P]"), and zero open sessions in
Room.open_sessions(program=P, live=False) (including OpenCode process == "not known"), runs a
non-deduplicated cache refresh, distinguishes positive archived=True (already_archived, exit 0)
from unreadable (source_not_found, exit 1) and transient (source_transient_error, exit 1),
exports verified using -retry-N without overwriting kept files, verifies a witness
non-deduplicated refresh + comparable() check, deletes strictly via oc_freeze.archive_delete with
unconditional verified_export, and records operations.program_archives (basis='confirmed_delete')
in one short Store transaction outside SQLite I/O. With --record-receipt FILE, verifies FILE via
nexus_adapter.read_archive_export and hashes its bytes outside SQLite, then writes
operations.program_archives (basis='operator_observed') on --apply.

Also exports the shared verified-export and comparison helpers consumed by oc_carry_forward.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import defaultdict
import hashlib
import html
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from typing import Any, Mapping, Sequence

import anchor_ids
import nexus_adapter
import oc_archive_cut as cut
import oc_freeze
import oc_seal_status as status
from oc_archive_cut import subtree_ids, title as inventory_title, unix_time
from workflowy_invocation import ReplyTooLarge

__all__ = [
    "Hold",
    "SealedArchiveRefused",
    "comparable",
    "core_of",
    "error_line",
    "export_sealed_root",
    "main",
    "name_of",
    "newest_modified",
    "parent_id",
    "read_export_file",
    "record_sealed_receipt",
    "records_of",
    "retry_path",
    "title_of",
    "write_export",
]

_AP_RE = re.compile(r"^(?:\[ap:([A-Za-z0-9]{3,})\]|ap:([A-Za-z0-9]{3,})|([A-Za-z0-9]{6}))$", re.ASCII)


class Hold(RuntimeError):
    """A verified export or subtree check did not establish safety; nothing deleted."""


class SealedArchiveRefused(Hold):
    """Typed refusal for explicit sealed-program archiving."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


# -----------------------------------------------------------------------------
# Shared verified-export and comparison helpers (consumed by oc_carry_forward)
# -----------------------------------------------------------------------------


def _canonical_program(value: Any) -> tuple[str, str]:
    if not isinstance(value, str):
        raise SealedArchiveRefused("invalid_argument", f"malformed program handle: {value!r}")
    match = _AP_RE.fullmatch(value.strip())
    if match is None:
        raise SealedArchiveRefused("invalid_argument", f"malformed program handle: {value!r}")
    core = next(part for part in match.groups() if part).upper()
    return f"[ap:{core}]", core


def name_of(node: Mapping[str, Any]) -> str:
    return html.unescape(str(node.get("name") or "")).strip()


def core_of(node: Mapping[str, Any]) -> str | None:
    match = anchor_ids.leading_ap(name_of(node))
    return match[1].upper() if match else None


def title_of(node: Mapping[str, Any]) -> str:
    return " ".join(inventory_title({"name": name_of(node)}).split())


def parent_id(node: Mapping[str, Any]) -> Any:
    return node.get("parent_id", node.get("parentId"))


def error_line(error: BaseException | Any) -> str:
    return " ".join(str(error).split())[:500] or type(error).__name__


def retry_path(path: Path) -> Path:
    """Return path if unused, else <stem>-retry-N<suffix>; never unlinks or overwrites an existing export."""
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


def read_export_file(path: str | Path) -> dict[str, Any]:
    """Decode one verified archive export file through nexus_adapter."""
    try:
        export = nexus_adapter.read_archive_export(path)
    except nexus_adapter.NexusAdapterError as error:
        raise Hold(f"the verified export cannot be read ({error})") from None
    return {"archive": export.archive, "nodes": export.nodes}


def records_of(payload: Any, root_id: str) -> dict[str, dict[str, Any]]:
    """Return {id: record} for one complete, duplicate-free, connected subtree."""
    if isinstance(payload, dict) and "archive" in payload:
        try:
            rows = nexus_adapter.parse_archive_export(payload).nodes
        except nexus_adapter.NexusAdapterError as error:
            raise Hold(f"the export cannot be decoded ({error})") from None
    else:
        rows = payload.get("nodes") if isinstance(payload, dict) else None
    if not isinstance(payload, dict) or payload.get("error") or payload.get("success") is False or not isinstance(rows, list):
        raise Hold("no complete subtree records returned")
    records = {row["id"]: row for row in rows if isinstance(row, dict) and row.get("id")}
    children: dict[Any, list[str]] = defaultdict(list)
    for key, row in records.items():
        children[parent_id(row)].append(key)
    if (
        root_id not in records
        or parent_id(records[root_id]) in records
        or len(records) != len(rows)
        or len(set(subtree_ids(root_id, children))) != len(records)
    ):
        raise Hold("subtree records are missing, duplicated or disconnected")
    return records


def newest_modified(records: Mapping[str, Mapping[str, Any]]) -> float:
    clocks = [
        unix_time(row.get("modifiedAt") or row.get("modified_at") or row.get("modified"))
        for row in records.values()
    ]
    newest = max((value for value in clocks if value is not None), default=None)
    if newest is None:
        raise Hold("the subtree has no modification clock")
    return newest


def comparable(records: Mapping[str, Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """Compare canonical API fields, ignoring local Workflowy cache aliases."""
    aliases = {"nm", "no", "ch", "children", "cp", "completed_flag", "created", "modified", "parentId"}
    return {
        ident: {
            **{key: value for key, value in row.items() if key not in aliases},
            "parent_id": parent_id(row),
            "name": row.get("name", row.get("nm")) or "",
            "note": row.get("note", row.get("no")) or "",
            "completed": bool(row.get("completed") or row.get("completedAt") or row.get("cp")),
            "completedAt": row.get("completedAt"),
        }
        for ident, row in records.items()
    }


async def write_export(
    wf: Any,
    root_id: str,
    target: Any,
    local: Path,
    *,
    archive_name: str | None = None,
) -> dict[str, Any]:
    """Run node.export and verify verified=True, node_id, file presence, and exact byte size."""
    if os.path.lexists(local):
        raise Hold(f"{local.name} already exists; never overwritten")
    params: dict[str, Any] = {"node_handle": root_id, "output_file": str(target)}
    if archive_name is not None:
        params["archive_name"] = archive_name
    ack = await cut.jcall(wf, "node", "export", params)
    if (
        ack.get("verified") is not True
        or type(ack.get("node_count")) is not int
        or ack.get("node_id") != root_id
        or not local.is_file()
        or ack.get("bytes_written") != local.stat().st_size
    ):
        raise Hold("the export was not verified for this root and file")
    return ack


async def _witness_records(wf: Any, root_id: str, *, library_dir: str | Path | None = None) -> dict[str, dict[str, Any]]:
    """Read current cached subtree records for post-refresh comparison without writing to final archive dir."""
    try:
        raw = await wf.call("node", "export", {"node_handle": root_id})
        data = json.loads(raw)
        return records_of(data, root_id)
    except ReplyTooLarge:
        lib_root = Path(library_dir if library_dir is not None else cut.oc_history_settings.load().library_dir) / "workflowy"
        lib_root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=lib_root, prefix=".sealed-witness-") as folder:
            local = Path(folder) / "witness.json"
            target = cut.workflowy_folder(library_dir) / local.parent.name / local.name
            ack = await write_export(wf, root_id, target, local)
            data = read_export_file(local)
            if len(data.get("nodes", ())) != ack["node_count"]:
                raise Hold("the subtree witness file and its receipt disagree")
            return records_of(data, root_id)


# -----------------------------------------------------------------------------
# Room checks (lifecycle == 'sealed', zero active keep mark, zero open sessions)
# -----------------------------------------------------------------------------


def _check_room_sealed_and_unkept(prog_handle: str, *, room: Any = None, store: Any = None) -> dict[str, Any]:
    from engine.room import Room

    opened = Room.open() if (room is None and store is None) else None
    active = room if room is not None else (Room.over(store) if store is not None else opened)
    try:
        prog_ans = active.program(prog_handle, live=False)
        if not isinstance(prog_ans, dict) or prog_ans.get("ok") is not True or prog_ans.get("error"):
            err = prog_ans.get("error") if isinstance(prog_ans, dict) and isinstance(prog_ans.get("error"), dict) else {}
            code = (prog_ans.get("code") if isinstance(prog_ans, dict) else None) or err.get("code") or "room_unavailable"
            msg = (prog_ans.get("message") if isinstance(prog_ans, dict) else None) or err.get("message") or str(prog_ans)
            raise SealedArchiveRefused(str(code), f"Room.program({prog_handle}): {msg}")
        pdata = prog_ans.get("data")
        if not isinstance(pdata, dict):
            raise SealedArchiveRefused("room_unavailable", f"Room.program({prog_handle}) returned non-dict data")

        lifecycle = pdata.get("lifecycle")
        if lifecycle is None:
            raise SealedArchiveRefused("not_recorded", f"program {prog_handle} lifecycle is not recorded")
        if lifecycle != "sealed":
            raise SealedArchiveRefused(
                "program_not_sealed",
                f"program {prog_handle} lifecycle is {lifecycle!r}, expected 'sealed'",
            )

        # Paginate Room.marks(kind="keep", subject=f"program:{prog_handle}") fail-closed.
        subject = f"program:{prog_handle}"
        cursor: str | None = None
        while True:
            page = active.marks(kind="keep", subject=subject, limit=100, cursor=cursor)
            if not isinstance(page, dict) or page.get("ok") is not True or page.get("error"):
                err = page.get("error") if isinstance(page, dict) and isinstance(page.get("error"), dict) else {}
                code = (page.get("code") if isinstance(page, dict) else None) or err.get("code") or "marks_unreadable"
                msg = (page.get("message") if isinstance(page, dict) else None) or err.get("message") or str(page)
                raise SealedArchiveRefused(str(code), f"Room.marks(keep, {subject}): {msg}")
            items = page.get("items") or ()
            if items:
                raise SealedArchiveRefused(
                    "program_kept",
                    f"program {prog_handle} carries an active keep mark in Room.marks",
                )
            if not page.get("has_more"):
                break
            cursor = page.get("next_cursor")
            if not cursor:
                raise SealedArchiveRefused("marks_unreadable", "Room.marks signalled has_more without next_cursor")

        # Check Room.open_sessions(program=prog_handle, live=False) fail-closed
        # (paging to completion if paginated; refusing any close_requested_at IS NULL row,
        # including OpenCode process == 'not known').
        sess_cursor: str | None = None
        seen_cursors: set[str] = set()
        while True:
            if sess_cursor is None:
                sess_page = active.open_sessions(program=prog_handle, live=False)
            else:
                sess_page = active.open_sessions(program=prog_handle, live=False, cursor=sess_cursor)
            if not isinstance(sess_page, dict) or sess_page.get("ok") is not True or sess_page.get("error"):
                err = (
                    sess_page.get("error")
                    if isinstance(sess_page, dict) and isinstance(sess_page.get("error"), dict)
                    else {}
                )
                code = (
                    (sess_page.get("code") if isinstance(sess_page, dict) else None)
                    or err.get("code")
                    or "open_sessions_unreadable"
                )
                msg = (
                    (sess_page.get("message") if isinstance(sess_page, dict) else None)
                    or err.get("message")
                    or str(sess_page)
                )
                raise SealedArchiveRefused(str(code), f"Room.open_sessions({prog_handle}): {msg}")
            raw_items = sess_page.get("items")
            if raw_items is None:
                sess_items: list[Any] = []
            elif isinstance(raw_items, (list, tuple)):
                sess_items = list(raw_items)
            else:
                raise SealedArchiveRefused(
                    "open_sessions_unreadable",
                    f"Room.open_sessions({prog_handle}) returned non-list items",
                )
            for row in sess_items:
                if not isinstance(row, dict):
                    raise SealedArchiveRefused(
                        "open_sessions_unreadable",
                        f"Room.open_sessions({prog_handle}) returned malformed session row",
                    )
                if row.get("close_requested_at") is None:
                    sid = row.get("id") or "<unknown>"
                    raise SealedArchiveRefused(
                        "program_has_open_sessions",
                        f"program {prog_handle} still has open session {sid} (close_requested_at IS NULL)",
                    )
            if not sess_page.get("has_more"):
                break
            next_cursor = sess_page.get("next_cursor")
            if not isinstance(next_cursor, str) or not next_cursor or next_cursor in seen_cursors:
                raise SealedArchiveRefused(
                    "open_sessions_unreadable",
                    f"Room.open_sessions({prog_handle}) signalled has_more without an advancing next_cursor",
                )
            seen_cursors.add(next_cursor)
            sess_cursor = next_cursor

        return pdata
    finally:
        if opened is not None:
            opened.store.close()


# -----------------------------------------------------------------------------
# Writable Store opener and operations.program_archives publication (F8 §11:88)
# -----------------------------------------------------------------------------


def _open_writable_store(store: Any = None, room: Any = None) -> tuple[Any, Any]:
    """Return (writable_store, opened_store_to_close) without writing through a read-only Store."""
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
    return active_store, opened_store


def _attest_unit_archive_actor(env: Mapping[str, Any] | None, *, act: str) -> str:
    from engine import identity
    from engine.identity import IdentityRefused

    try:
        unit_kind, bare_unit = identity.attested_unit(environ=env)
        actors = identity.load_non_session_actors()
    except IdentityRefused as error:
        raise SealedArchiveRefused(error.code, error.message) from None
    actor_row = actors.get(f"{bare_unit}.service")
    if actor_row is None or act not in actor_row["acts"]:
        raise SealedArchiveRefused(
            "act_not_listed",
            f"{unit_kind}:{bare_unit} does not list act {act!r} in config/field_ownership.toml",
        )
    return f"{unit_kind}:{bare_unit}"


def _record_program_archive_row(
    *,
    store: Any,
    room: Any,
    program: str,
    archive_path: str,
    archive_sha256: str,
    basis: str,
    attested_actor: bool = False,
    act: str | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Record one verified whole-program archive row in operations.program_archives in one short tx."""
    from engine.operations import schema as operations_schema
    from engine.operations.store import record_program_archive
    from engine.state import StateRefused

    active_store, opened_store = _open_writable_store(store, room)
    try:
        operations_schema.ensure(active_store)
        try:
            return record_program_archive(
                active_store,
                program=program,
                archive_path=archive_path,
                archive_sha256=archive_sha256,
                basis=basis,
                attested_actor=attested_actor,
                act=act,
                env=env,
                now=now,
            )
        except StateRefused as error:
            raise SealedArchiveRefused(error.code, error.message) from None
    finally:
        if opened_store is not None:
            opened_store.close()


# -----------------------------------------------------------------------------
# Explicit sealed-root protected export & archive_delete
# -----------------------------------------------------------------------------


# @beacon[
#   id=oc-archive-sealed@export_sealed_root,
#   slice_labels=opc-archive,opc-history,
#   kind=ast,
#   comment=Explicit protected export and deletion of one sealed program root: attests role:primary via aligned I-3 (or attested daily-job actor), enforces Room.program lifecycle=='sealed', zero active Room.marks(kind='keep'), and zero unclosed sessions in Room.open_sessions(program=P, live=False) fail-closed (including OpenCode process=='not known', paging if paginated) without any private lock, runs non-deduplicated cache.refresh + oc_seal_status.read_root (positive archived=True exits 0 as already_archived with zero CH-P-16 echo and zero store writes; unreadable refuses source_not_found; transient refuses source_transient_error), checks NEXUS freeze register pins/register integrity, computes canonical <stem>.json directly before retry_path (-retry-1/-retry-2) without overwriting kept files, runs witness cache.refresh + comparable() check, deletes strictly via oc_freeze.archive_delete keeping the verified file on refusal or lost reply, then outside SQLite hashes local_path and records operations.program_archives (basis='confirmed_delete') in one short Store transaction.,
# ]
async def export_sealed_root(
    wf: Any,
    program: str,
    *,
    apply: bool = False,
    room: Any = None,
    store: Any = None,
    env: Mapping[str, Any] | None = None,
    library_dir: str | Path | None = None,
    actor: str | None = None,
    attested_actor: bool = False,
    archive_act: str | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Archive one explicitly named sealed program root fail-closed."""
    prog_handle, core = _canonical_program(program)
    eff_act = (archive_act or "archive_program") if attested_actor else None
    if actor is not None:
        who = actor
    elif attested_actor:
        who = _attest_unit_archive_actor(env, act=eff_act or "archive_program")
    else:
        who = cut.attest_caller(
            required_seats=("role:primary",),
            store=(store if store is not None else getattr(room, "store", None)),
            env=env,
        )
    pdata = _check_room_sealed_and_unkept(prog_handle, room=room, store=store)

    await cut.cache_refresh(wf)
    root = await status.read_root(wf, prog_handle)

    if root["error"] is None and root["archived"] is True:
        return {
            "outcome": "already_archived",
            "program": prog_handle,
            "core": core,
            "id": root.get("id"),
            "by": who,
        }
    if root["error"] == "unreadable":
        raise SealedArchiveRefused(
            "source_not_found",
            f"program root {prog_handle} not found in live Workflowy or mounted archives",
        )
    if root["error"] == "transient":
        raise SealedArchiveRefused(
            "source_transient_error",
            f"program root {prog_handle} read failed: {root.get('detail')}",
        )
    if root["error"] is not None:
        raise SealedArchiveRefused(str(root["error"]), f"program root {prog_handle}: {root.get('detail')}")

    root_id = str(root["id"])
    try:
        st = await oc_freeze.status(wf, root_id)
    except oc_freeze.FreezeUnavailable as error:
        raise SealedArchiveRefused("freeze_unavailable", str(error)) from None
    if st.get("success") is not True:
        raise SealedArchiveRefused("freeze_status_failed", f"node.freeze.status({root_id}) failed: {st.get('error')}")
    reg = st.get("register")
    if reg is not None and (not isinstance(reg, dict) or reg.get("readable") is False):
        raise SealedArchiveRefused("freeze_register_unreadable", f"freeze register unreadable for {root_id}")
    if st.get("pins"):
        raise SealedArchiveRefused("pinned_target", f"program {prog_handle} ({root_id}) has active pins in freeze register")
    if st.get("registered_without_mark"):
        raise SealedArchiveRefused(
            "freeze_register_mismatch",
            f"program {prog_handle} ({root_id}) has registered_without_mark anomalies",
        )

    raw_frozen = st.get("frozen_roots") or []
    if raw_frozen:
        frozen_ids = [
            str(r.get("root") or r.get("handle"))
            for r in raw_frozen
            if isinstance(r, dict) and (r.get("root") or r.get("handle"))
        ]
        if len(frozen_ids) != len(raw_frozen):
            raise SealedArchiveRefused("freeze_register_mismatch", "malformed frozen_roots entry")
        try:
            await oc_freeze.check_frozen(wf, frozen_ids)
        except oc_freeze.ArchiveRefused as error:
            raise SealedArchiveRefused("contested_or_unverified_frozen_root", str(error)) from None

    prog_title = str(pdata.get("title") or title_of(root) or prog_handle)
    archive_name, _base_win, base_local = cut.canonical_archive_target(
        {"title": prog_title, "ap_id": prog_handle, "uuid": root_id},
        None,
        library_dir=library_dir,
    )
    local_path = retry_path(base_local)
    win_path = cut.workflowy_folder(library_dir) / local_path.name

    if not apply:
        return {
            "outcome": "would_archive",
            "program": prog_handle,
            "core": core,
            "id": root_id,
            "title": prog_title,
            "file": str(win_path),
            "local_file": str(local_path),
            "by": who,
        }

    local_path.parent.mkdir(parents=True, exist_ok=True)
    installed = False
    outcome = "started"
    try:
        with tempfile.TemporaryDirectory(dir=local_path.parent, prefix=".sealed-export-") as folder:
            temp_local = Path(folder) / local_path.name
            temp_win = cut.workflowy_folder(library_dir) / temp_local.parent.name / local_path.name
            ack = await write_export(wf, root_id, temp_win, temp_local, archive_name=archive_name)
            exported_records = records_of(read_export_file(temp_local), root_id)
            if ack["node_count"] != len(exported_records):
                raise SealedArchiveRefused(
                    "export_count_mismatch",
                    f"exported {ack['node_count']} nodes; expected {len(exported_records)}",
                )
            os.link(str(temp_local), str(local_path))
            installed = True
            outcome = "staged"

        # Witness non-deduplicated refresh + comparable() check before archival delete.
        await cut.cache_refresh(wf)
        witness = await _witness_records(wf, root_id, library_dir=library_dir)
        if (
            len(witness) != len(exported_records)
            or newest_modified(witness) != newest_modified(exported_records)
            or comparable(witness) != comparable(exported_records)
        ):
            raise SealedArchiveRefused(
                "subtree_changed_after_export",
                f"refreshed subtree for {prog_handle} differs from verified export; nothing deleted",
            )

        # Point of no unlink: once archive_delete is invoked, keep the verified export file on disk.
        outcome = "exported_not_deleted"
        try:
            del_ack = await oc_freeze.archive_delete(wf, root_id, export=str(win_path))
        except oc_freeze.ArchiveRefused as error:
            raise SealedArchiveRefused(
                "exported_not_deleted",
                f"{error}; verified export kept untouched at {local_path}",
            ) from None
        detail = del_ack.get("detail") if isinstance(del_ack.get("detail"), dict) else del_ack
        if not isinstance(detail, dict) or detail.get("deleted_id") not in (root_id, None):
            raise SealedArchiveRefused(
                "exported_not_deleted",
                f"node.delete receipt did not match {root_id}; verified export kept untouched at {local_path}",
            )

        outcome = "archived"
        archive_sha256 = hashlib.sha256(local_path.read_bytes()).hexdigest()
        archive_row = _record_program_archive_row(
            store=store,
            room=room,
            program=prog_handle,
            archive_path=str(local_path),
            archive_sha256=archive_sha256,
            basis="confirmed_delete",
            attested_actor=attested_actor,
            act=eff_act,
            env=env,
            now=now,
        )
        from workflowy_read import archive_states

        states = await archive_states(wf)
        return {
            "outcome": outcome,
            "program": prog_handle,
            "core": core,
            "id": root_id,
            "title": prog_title,
            "file": str(win_path),
            "local_file": str(local_path),
            "nodes": ack["node_count"],
            "bytes_written": ack.get("bytes_written"),
            "nodes_sha256": ack.get("nodes_sha256"),
            "archive_sha256": archive_sha256,
            "program_archive": archive_row,
            "archive_states": states,
            "by": who,
        }
    except BaseException:
        if installed and outcome not in ("archived", "exported_not_deleted"):
            local_path.unlink(missing_ok=True)
        raise


# @beacon[
#   id=oc-archive-sealed@record_sealed_receipt,
#   slice_labels=opc-archive,opc-history,
#   kind=ast,
#   comment=Explicit primary receipt recording (oc.sh archive_sealed [ap:P] --record-receipt FILE [--apply]): attests role:primary via aligned I-3, checks Room.program lifecycle=='sealed', zero active keep marks, and zero open sessions, translates FILE via nexus_adapter.windows_to_wsl, verifies it via nexus_adapter.read_archive_export and hashes its bytes strictly outside SQLite, and writes operations.program_archives (basis='operator_observed') in one short Store transaction on --apply (idempotent on exact repeat, refuses already_archived on conflict, zero CH-P-16 read_root check).,
# ]
def record_sealed_receipt(
    program: str,
    receipt_file: str | Path,
    *,
    apply: bool = False,
    room: Any = None,
    store: Any = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Verify an existing export file outside SQLite and record basis='operator_observed' in program_archives."""
    prog_handle, core = _canonical_program(program)
    if not isinstance(receipt_file, (str, os.PathLike)) or not str(os.fspath(receipt_file)).strip():
        raise SealedArchiveRefused("invalid_argument", f"receipt_file must be a non-empty path, got {receipt_file!r}")

    who = cut.attest_caller(
        required_seats=("role:primary",),
        store=(store if store is not None else getattr(room, "store", None)),
        env=env,
    )
    _check_room_sealed_and_unkept(prog_handle, room=room, store=store)

    local_path = nexus_adapter.windows_to_wsl(receipt_file)
    try:
        exported = nexus_adapter.read_archive_export(local_path)
    except nexus_adapter.NexusAdapterError as error:
        raise SealedArchiveRefused(error.code, error.message) from None
    try:
        archive_sha256 = hashlib.sha256(local_path.read_bytes()).hexdigest()
    except OSError as error:
        raise SealedArchiveRefused("unreadable", f"cannot read {local_path}: {error}") from None

    if not apply:
        return {
            "outcome": "would_record_receipt",
            "program": prog_handle,
            "core": core,
            "local_file": str(local_path),
            "archive_sha256": archive_sha256,
            "nodes": exported.node_count,
            "basis": "operator_observed",
            "by": who,
        }

    row = _record_program_archive_row(
        store=store,
        room=room,
        program=prog_handle,
        archive_path=str(local_path),
        archive_sha256=archive_sha256,
        basis="operator_observed",
        attested_actor=False,
        env=env,
        now=now,
    )
    return {
        "outcome": "recorded_receipt",
        "program": prog_handle,
        "core": core,
        "local_file": str(local_path),
        "archive_sha256": archive_sha256,
        "nodes": exported.node_count,
        "basis": "operator_observed",
        "program_archive": row,
        "by": who,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="oc.sh archive_sealed",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("program", help="sealed program handle [ap:CORE]")
    parser.add_argument("--apply", action="store_true", help="export verified and delete (default: dry run)")
    parser.add_argument("--library-dir", type=Path, default=None, help="explicit ManagerLibrary directory")
    parser.add_argument(
        "--record-receipt",
        type=str,
        default=None,
        metavar="FILE",
        help="verify an existing export file and record operator_observed in operations.program_archives",
    )
    args = parser.parse_args(argv)

    async def _run():
        from oc_view import Workflowy

        async with Workflowy() as wf:
            return await export_sealed_root(wf, args.program, apply=args.apply, library_dir=args.library_dir)

    try:
        if args.record_receipt is not None:
            result = record_sealed_receipt(args.program, args.record_receipt, apply=args.apply)
        else:
            result = asyncio.run(_run())
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        return 0
    except (SealedArchiveRefused, Hold, cut.CutRefused, ValueError, RuntimeError, OSError) as error:
        print(f"archive_sealed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
