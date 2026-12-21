#!/usr/bin/env python3
"""Stateless, dry-run-by-default Manager client for one-time `programs.title` declaration.

Reads null-title programs strictly through `Room.programs(include_sealed=True, live=False)`,
resolves each selected root once off-transaction through NEXUS's non-raising typed
`anchor.point.resolve(ap_id=pid)` over `oc_common.WorkflowyHTTP` + full-envelope
`workflowy_invocation` error decoding (never `oc_seal_status.read_root` / `node.scry`),
extracts plain human titles deterministically, and declares each title through the single
Manager-only owner `scripts/engine/state/programs.py::declare_title`.

Removable in one clean follow-up commit after the Manager completes and verifies the pass.
"""
from __future__ import annotations

import argparse
import asyncio
from collections.abc import Callable, Mapping
import html
import json
from pathlib import Path
import re
import sqlite3
import sys
import time
from typing import Any

import anchor_ids
import oc_common
import oc_export_layout
import workflowy_invocation
import workflowy_read
from engine.identity import IdentityRefused, session_identity
from engine.room import Room
from engine.state import StateRefused, programs as state_programs
from engine.store import StaleBuildError, StateWakeSignalError, Store, StoreError

_ONLY_TAGS_RE = re.compile(r"^(?:#[\w-]+(?:\s+#[\w-]+)*)$")
_PROGRAM_PREFIX_RE = re.compile(r"^(?:QUICK\s+)?PROGRAM\s*[·:]\s*", re.I | re.ASCII)

_AUTH_ERROR_CODES = frozenset({
    "unauthorized",
    "no_authority",
    "not_holder",
    "act_not_listed",
    "no_identity",
    "several_identities",
    "identity_mismatch",
    "stale_generation",
    "binding_mismatch",
    "unknown_authority",
})


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise ValueError(message)


def _make_counts(mode: str) -> dict[str, int]:
    primary_key = "declared" if mode == "apply" else "would_declare"
    return {
        primary_key: 0,
        "already_same": 0,
        "skipped_not_found": 0,
        "skipped_ambiguous": 0,
        "skipped_source_unavailable": 0,
        "skipped_identity_mismatch": 0,
        "skipped_malformed_name": 0,
        "skipped_empty_title": 0,
        "skipped_conflict": 0,
        "skipped_program_not_found": 0,
    }


def _error_envelope(
    *,
    mode: str,
    as_of: float,
    error: str,
    detail: str,
    scanned_null_titles: int,
    counts: dict[str, int],
    items: list[dict[str, Any]],
    skipped: list[dict[str, Any]],
    aborted_at_program: str | None = None,
    committed_unacknowledged_program: str | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "ok": False,
        "mode": mode,
        "as_of": as_of,
        "scanned_null_titles": scanned_null_titles,
        "counts": counts,
        "items": items,
        "skipped": skipped,
        "error": error,
        "detail": detail,
    }
    if aborted_at_program is not None:
        out["aborted_at_program"] = aborted_at_program
    if committed_unacknowledged_program is not None:
        out["committed_unacknowledged_program"] = committed_unacknowledged_program
    return out


# @beacon[
#   id=oc-program-titles@resolve_program_root,
#   slice_labels=opc-program-core,opc-data-map,
#   kind=ast,
#   comment=Resolve one canonical [ap:CORE] program root via NEXUS anchor.point.resolve(ap_id=pid) over WorkflowyHTTP with full-envelope workflowy_invocation error decoding: returns typed ok/not_found/ambiguous/identity_mismatch/source_unavailable strictly from structured match_count, resolved_via, canonical AP/UUID fields, and documented archive provenance (zero node.scry or error-prose inference).,
# ]
async def resolve_program_root(wf: Any, pid: str) -> dict[str, Any]:
    """Resolve canonical `[ap:CORE]` via NEXUS `anchor.point.resolve(ap_id=pid)`.

    Returns one typed dict with `status` in:
      `'ok'`                 -> `{status, uuid, name, archived: bool, ap_id}`
      `'not_found'`          -> `{status, detail}`
      `'ambiguous'`          -> `{status, match_count, candidates: list[str], truncated: int, detail}`
      `'identity_mismatch'`  -> `{status, detail}`
      `'source_unavailable'` -> `{status, error_code: str | None, detail}`

    Never calls `oc_seal_status.read_root` / `node.scry` and never infers missing or
    ambiguous identity from error prose.
    """
    canon = anchor_ids.canonical_ap(pid)
    if canon is None or canon != pid:
        return {"status": "identity_mismatch", "detail": f"invalid canonical AP handle: {pid!r}"}
    expected_core = pid[4:-1]

    try:
        txt = await wf.call("anchor", "point.resolve", {"ap_id": pid})
    except Exception as exc:  # noqa: BLE001
        return {
            "status": "source_unavailable",
            "error_code": workflowy_invocation.tool_error_code(exc),
            "detail": f"{type(exc).__name__}: {exc}",
        }

    if not isinstance(txt, str):
        return {
            "status": "source_unavailable",
            "error_code": None,
            "detail": f"non-string reply from anchor.point.resolve: {type(txt).__name__}",
        }

    if isinstance(txt, workflowy_invocation.WorkflowyErrorText):
        err_txt = workflowy_invocation.tool_error(txt)
        return {
            "status": "source_unavailable",
            "error_code": workflowy_invocation.tool_error_code(txt),
            "detail": str(err_txt.get("message") if isinstance(err_txt, dict) and err_txt.get("message") else txt),
        }

    try:
        j = json.loads(txt)
    except (ValueError, TypeError) as exc:
        return {
            "status": "source_unavailable",
            "error_code": workflowy_invocation.tool_error_code(txt),
            "detail": f"non-JSON reply from anchor.point.resolve: {exc}",
        }

    if not isinstance(j, dict):
        return {
            "status": "source_unavailable",
            "error_code": None,
            "detail": f"non-object JSON reply from anchor.point.resolve: {type(j).__name__}",
        }

    err_obj = workflowy_invocation.tool_error(j)
    if err_obj or j.get("success") is not True:
        err_code = workflowy_invocation.tool_error_code(j)
        err_msg = err_obj.get("message") if isinstance(err_obj, dict) else None
        return {
            "status": "source_unavailable",
            "error_code": err_code,
            "detail": str(err_msg or f"success={j.get('success')!r}"),
        }

    mc = j.get("match_count")
    if type(mc) is not int or mc < 0:
        return {
            "status": "source_unavailable",
            "error_code": None,
            "detail": f"malformed match_count: {mc!r}",
        }

    candidates = j.get("candidates")
    if mc == 0:
        if isinstance(candidates, list) and len(candidates) == 0:
            return {"status": "not_found", "detail": "match_count=0"}
        return {
            "status": "source_unavailable",
            "error_code": None,
            "detail": "contradictory match_count=0 with non-empty or non-list candidates",
        }

    if mc > 1:
        cv = j.get("candidates_via")
        if isinstance(candidates, list) and len(candidates) >= 1 and cv in (None, "anchor_point"):
            cand_ids: list[str] = []
            for item in candidates:
                if isinstance(item, dict):
                    cid = item.get("uuid") or item.get("short")
                    if isinstance(cid, str) and cid:
                        cand_ids.append(cid)
            raw_trunc = j.get("truncated")
            truncated = raw_trunc if type(raw_trunc) is int and raw_trunc >= 0 else 0
            return {
                "status": "ambiguous",
                "match_count": mc,
                "candidates": cand_ids,
                "truncated": truncated,
                "detail": f"match_count={mc} duplicate AP carriers",
            }
        return {
            "status": "source_unavailable",
            "error_code": None,
            "detail": f"malformed ambiguous envelope: match_count={mc}, candidates_via={cv!r}",
        }

    # mc == 1: structural completeness check first (incomplete stays source_unavailable).
    resolved_uuid = j.get("resolved_uuid")
    name = j.get("name")
    resolved_via = j.get("resolved_via")
    ap_id = j.get("ap_id")
    uuid_field = j.get("uuid")
    if not (
        isinstance(resolved_uuid, str)
        and bool(resolved_uuid.strip())
        and isinstance(name, str)
        and isinstance(resolved_via, str)
        and isinstance(ap_id, str)
        and (uuid_field is None or uuid_field == resolved_uuid)
        and isinstance(candidates, list)
        and len(candidates) == 1
        and isinstance(candidates[0], dict)
        and candidates[0].get("uuid") == resolved_uuid
    ):
        return {
            "status": "source_unavailable",
            "error_code": None,
            "detail": "incomplete or inconsistent match_count=1 resolve envelope",
        }

    # mc == 1: AP-leg & canonical identity proof.
    if not (
        resolved_via == "anchor_point"
        and ap_id == pid
        and j.get("resolved_ap_id") == expected_core
        and candidates[0].get("ap_id") == pid
    ):
        return {
            "status": "identity_mismatch",
            "detail": (
                f"expected anchor_point/{pid}/{expected_core}, got "
                f"resolved_via={resolved_via!r}, ap_id={ap_id!r}, "
                f"resolved_ap_id={j.get('resolved_ap_id')!r}, "
                f"candidate_ap_id={candidates[0].get('ap_id')!r}"
            ),
        }

    # mc == 1: documented archive provenance (gates synthetic leading 📦 strip ONLY).
    archived_rows = j.get("archived")
    archive_warning = j.get("archive_warning")
    served_from_archive = (
        isinstance(archived_rows, list)
        and any(isinstance(r, dict) and r.get("uuid") == resolved_uuid for r in archived_rows)
    ) or (isinstance(archive_warning, str) and bool(archive_warning.strip()))

    return {
        "status": "ok",
        "uuid": resolved_uuid,
        "name": name,
        "archived": served_from_archive,
        "ap_id": pid,
    }


# @beacon[
#   id=oc-program-titles@extract_program_title,
#   slice_labels=opc-program-core,opc-data-map,
#   kind=ast,
#   comment=Deterministic 6-step display-title extractor from one Workflowy root name: unescapes HTML, rejects multiline and archive banners, proves own leading AP matches expected_ap, strips trailing #tags via oc_export_layout.TRAILING_TAGS, strips NEXUS's single archive 📦 only when archived=True, and removes leading emoji + PROGRAM/QUICK PROGRAM prefix.,
# ]
def extract_program_title(
    raw_name: str | None,
    *,
    expected_ap: str,
    archived: bool = False,
) -> tuple[str | None, str | None]:
    """Extract a clean single-line human program title from one Workflowy root name."""
    if not isinstance(raw_name, str):
        return (None, "malformed_name")
    text = html.unescape(raw_name)
    if "\n" in text or "\r" in text:
        return (None, "malformed_multiline")
    if workflowy_read.is_archive_banner(text.strip()):
        return (None, "archive_banner")

    match = anchor_ids.leading_ap(text)
    if match is None or f"[ap:{match[1].upper()}]" != expected_ap:
        return (None, "identity_mismatch")
    body = text[match.end():].strip()

    body = oc_export_layout.TRAILING_TAGS.sub("", body).strip()
    if _ONLY_TAGS_RE.fullmatch(body):
        body = ""

    if archived is True and body.startswith("📦"):
        body = body[len("📦"):].lstrip()

    after_emoji = anchor_ids.lstrip_leading_ws_and_emoji(body)
    prefix_match = _PROGRAM_PREFIX_RE.match(after_emoji)
    if prefix_match is not None:
        body = after_emoji[prefix_match.end():].strip()

    if not body or body == expected_ap:
        return (None, "empty_title")
    return (body, None)


def _drain_null_title_programs(
    room: Room,
    *,
    program: str | None,
    limit: int | None,
) -> tuple[list[str] | None, tuple[str, str] | None]:
    """Read null-title handles selected at Room, stopping at the already requested count before Workflowy work."""
    if program is not None:
        ans = room.program(program, live=False)
        if not ans.get("ok"):
            err = ans.get("error") or {}
            return None, (
                str(err.get("code") or "unknown_coverage"),
                str(err.get("message") or f"Room.program({program}) failed"),
            )
        data = ans.get("data") or {}
        if data.get("title") is None and isinstance(data.get("id"), str):
            return [data["id"]], None
        return [], None

    selected: list[str] = []
    cursor: str | None = None
    seen_cursors: set[str] = set()
    while True:
        if limit is not None and len(selected) >= limit:
            break
        page_limit = min(200, limit - len(selected)) if limit is not None else 200
        ans = room.programs(include_sealed=True, title_missing=True, live=False, limit=page_limit, cursor=cursor)
        if not ans.get("ok"):
            err = ans.get("error") or {}
            return None, (
                str(err.get("code") or "unknown_coverage"),
                str(err.get("message") or "Room.programs failed"),
            )
        for row in ans.get("items") or ():
            if isinstance(row.get("id"), str):
                selected.append(row["id"])
        if not ans.get("has_more"):
            break
        nxt = ans.get("next_cursor")
        if not isinstance(nxt, str) or not nxt or nxt in seen_cursors:
            return None, ("unknown_coverage", "Room.programs pagination cursor did not advance")
        seen_cursors.add(nxt)
        cursor = nxt

    if limit is not None:
        selected = selected[:limit]
    return selected, None


# @beacon[
#   id=oc-program-titles@apply_titles,
#   slice_labels=opc-program-core,opc-data-map,opc-room-api,
#   kind=ast,
#   comment=Declare missing program titles through the current unpurged primary holder and the existing Core CAS. Drain Room program pages before external reads, resolve each selected root once, and preserve post-commit wake-error reporting without legacy metadata or a stopped-caller refusal.,
# ]
def apply_titles(
    *,
    apply: bool = False,
    limit: int | None = None,
    program: str | None = None,
    db_path: str | Path | None = None,
    env: Mapping[str, Any] | None = None,
    wf_factory: Callable[[], Any] | None = None,
) -> dict[str, Any]:
    """Enumerate null-title programs from Room, resolve each once, and optionally declare titles."""
    mode = "apply" if apply else "dry_run"
    as_of = time.time()
    counts = _make_counts(mode)
    items: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []

    if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0):
        return _error_envelope(
            mode=mode,
            as_of=as_of,
            error="invalid_argument",
            detail=f"--limit must be a positive integer, got {limit!r}",
            scanned_null_titles=0,
            counts=counts,
            items=items,
            skipped=skipped,
        )

    target_pid: str | None = None
    if program is not None:
        target_pid = anchor_ids.canonical_ap(program)
        if target_pid is None:
            return _error_envelope(
                mode=mode,
                as_of=as_of,
                error="invalid_argument",
                detail=f"--program must be a valid AP handle, got {program!r}",
                scanned_null_titles=0,
                counts=counts,
                items=items,
                skipped=skipped,
            )

    room: Room | None = None
    try:
        try:
            if apply:
                store = Store.open(db_path, create=False) if db_path else Store.open(create=False)
                room = Room.over(store)
            else:
                room = Room.open(db_path) if db_path else Room.open()
        except StaleBuildError as err:
            return _error_envelope(
                mode=mode,
                as_of=as_of,
                error="stale_build",
                detail=str(err),
                scanned_null_titles=0,
                counts=counts,
                items=items,
                skipped=skipped,
            )
        except StoreError as err:
            code = getattr(err, "code", None)
            err_code = code if code in ("store_missing", "store_maintenance") else "store_error"
            return _error_envelope(
                mode=mode,
                as_of=as_of,
                error=err_code,
                detail=str(err),
                scanned_null_titles=0,
                counts=counts,
                items=items,
                skipped=skipped,
            )
        except (OSError, sqlite3.Error) as err:
            return _error_envelope(
                mode=mode,
                as_of=as_of,
                error="store_error",
                detail=str(err),
                scanned_null_titles=0,
                counts=counts,
                items=items,
                skipped=skipped,
            )

        # Manager fast preflight on --apply BEFORE any Workflowy I/O.
        # Full caller + generation + binding_sha256 + role:primary hold is still
        # re-attested inside every per-row Store.write("state") via programs.declare_title.
        if apply:
            try:
                caller_id = session_identity(env)
            except IdentityRefused as err:
                return _error_envelope(
                    mode=mode,
                    as_of=as_of,
                    error=err.code,
                    detail=err.message,
                    scanned_null_titles=0,
                    counts=counts,
                    items=items,
                    skipped=skipped,
                )
            seat_ans = room.seat("role:primary")
            if not seat_ans.get("ok"):
                err_dict = seat_ans.get("error") or {}
                return _error_envelope(
                    mode=mode,
                    as_of=as_of,
                    error=str(err_dict.get("code") or "unknown_coverage"),
                    detail=str(err_dict.get("message") or "Room.seat('role:primary') failed"),
                    scanned_null_titles=0,
                    counts=counts,
                    items=items,
                    skipped=skipped,
                )
            seat_data = seat_ans.get("data") or {}
            if (
                seat_data.get("status") != "held"
                or seat_data.get("holder") != caller_id
                or seat_data.get("purge_state") == "purged"
            ):
                return _error_envelope(
                    mode=mode,
                    as_of=as_of,
                    error="no_authority",
                    detail=(
                        "only the current role:primary Manager may apply program titles; "
                        f"caller={caller_id!r}, primary_holder={seat_data.get('holder')!r}"
                    ),
                    scanned_null_titles=0,
                    counts=counts,
                    items=items,
                    skipped=skipped,
                )

        selected, drain_err = _drain_null_title_programs(room, program=target_pid, limit=limit)
        if drain_err is not None or selected is None:
            err_code, err_msg = drain_err or ("unknown_coverage", "program enumeration failed")
            return _error_envelope(
                mode=mode,
                as_of=as_of,
                error=err_code,
                detail=err_msg,
                scanned_null_titles=0,
                counts=counts,
                items=items,
                skipped=skipped,
            )

        if not selected:
            return {
                "ok": True,
                "mode": mode,
                "as_of": as_of,
                "scanned_null_titles": 0,
                "counts": counts,
                "items": items,
                "skipped": skipped,
            }

        factory = wf_factory or oc_common.WorkflowyHTTP

        async def _process_selected() -> dict[str, Any]:
            assert room is not None
            try:
                wf_cm = factory()
                wf = await wf_cm.__aenter__()
            except Exception as exc:  # noqa: BLE001
                return _error_envelope(
                    mode=mode,
                    as_of=as_of,
                    error="source_unavailable",
                    detail=f"{type(exc).__name__}: {exc}",
                    scanned_null_titles=len(selected),
                    counts=counts,
                    items=items,
                    skipped=skipped,
                )

            try:
                for pid in selected:
                    res = await resolve_program_root(wf, pid)
                    status = res["status"]
                    if status == "not_found":
                        counts["skipped_not_found"] += 1
                        skipped.append({"id": pid, "reason": "not_found", "detail": res.get("detail")})
                        continue
                    if status == "ambiguous":
                        counts["skipped_ambiguous"] += 1
                        skipped.append({
                            "id": pid,
                            "reason": "ambiguous",
                            "match_count": res["match_count"],
                            "candidates": res["candidates"],
                            "truncated": res["truncated"],
                            "detail": res.get("detail"),
                        })
                        continue
                    if status == "source_unavailable":
                        counts["skipped_source_unavailable"] += 1
                        skipped.append({
                            "id": pid,
                            "reason": "source_unavailable",
                            "error_code": res.get("error_code"),
                            "detail": res.get("detail"),
                        })
                        continue
                    if status == "identity_mismatch":
                        counts["skipped_identity_mismatch"] += 1
                        skipped.append({"id": pid, "reason": "identity_mismatch", "detail": res.get("detail")})
                        continue

                    title, extract_reason = extract_program_title(
                        res["name"],
                        expected_ap=pid,
                        archived=res["archived"],
                    )
                    if extract_reason is not None or title is None:
                        if extract_reason == "identity_mismatch":
                            counts["skipped_identity_mismatch"] += 1
                            skipped.append({
                                "id": pid,
                                "reason": "identity_mismatch",
                                "uuid": res["uuid"],
                                "detail": "root name leading AP does not match expected_ap",
                            })
                        elif extract_reason in ("malformed_multiline", "archive_banner", "malformed_name"):
                            counts["skipped_malformed_name"] += 1
                            skipped.append({
                                "id": pid,
                                "reason": extract_reason,
                                "uuid": res["uuid"],
                            })
                        else:
                            counts["skipped_empty_title"] += 1
                            skipped.append({
                                "id": pid,
                                "reason": extract_reason or "empty_title",
                                "uuid": res["uuid"],
                            })
                        continue

                    if not apply:
                        counts["would_declare"] += 1
                        items.append({
                            "id": pid,
                            "uuid": res["uuid"],
                            "title": title,
                            "archived": res["archived"],
                            "status": "would_declare",
                        })
                        continue

                    try:
                        with room.store.write("state") as tx:
                            decl = state_programs.declare_title(tx, id=pid, title=title, env=env)
                    except StateRefused as err:
                        if err.code == "conflict":
                            counts["skipped_conflict"] += 1
                            skipped.append({
                                "id": pid,
                                "reason": "conflict",
                                "existing_title": (err.details or {}).get("title"),
                                "requested_title": title,
                                "detail": err.message,
                            })
                            continue
                        if err.code == "not_found":
                            counts["skipped_program_not_found"] += 1
                            skipped.append({
                                "id": pid,
                                "reason": "program_not_found",
                                "detail": err.message,
                            })
                            continue
                        return _error_envelope(
                            mode=mode,
                            as_of=as_of,
                            error=err.code,
                            detail=err.message,
                            scanned_null_titles=len(selected),
                            counts=counts,
                            items=items,
                            skipped=skipped,
                            aborted_at_program=pid,
                        )
                    except IdentityRefused as err:
                        return _error_envelope(
                            mode=mode,
                            as_of=as_of,
                            error=err.code,
                            detail=err.message,
                            scanned_null_titles=len(selected),
                            counts=counts,
                            items=items,
                            skipped=skipped,
                            aborted_at_program=pid,
                        )
                    except StaleBuildError as err:
                        return _error_envelope(
                            mode=mode,
                            as_of=as_of,
                            error="stale_build",
                            detail=str(err),
                            scanned_null_titles=len(selected),
                            counts=counts,
                            items=items,
                            skipped=skipped,
                            aborted_at_program=pid,
                        )
                    except StateWakeSignalError as err:
                        # C12: SQLite COMMIT already succeeded; only post-COMMIT state.wake failed.
                        # Never claim rollback and never increment acknowledged declared counts.
                        return _error_envelope(
                            mode=mode,
                            as_of=as_of,
                            error="state_wake_failed_after_commit",
                            detail=str(err),
                            scanned_null_titles=len(selected),
                            counts=counts,
                            items=items,
                            skipped=skipped,
                            aborted_at_program=pid,
                            committed_unacknowledged_program=pid,
                        )
                    except StoreError as err:
                        code = getattr(err, "code", None)
                        err_code = code if code in ("store_missing", "store_maintenance") else "store_error"
                        return _error_envelope(
                            mode=mode,
                            as_of=as_of,
                            error=err_code,
                            detail=str(err),
                            scanned_null_titles=len(selected),
                            counts=counts,
                            items=items,
                            skipped=skipped,
                            aborted_at_program=pid,
                        )
                    except (OSError, sqlite3.Error) as err:
                        return _error_envelope(
                            mode=mode,
                            as_of=as_of,
                            error="store_error",
                            detail=str(err),
                            scanned_null_titles=len(selected),
                            counts=counts,
                            items=items,
                            skipped=skipped,
                            aborted_at_program=pid,
                        )

                    if decl.get("declared"):
                        counts["declared"] += 1
                        items.append({
                            "id": pid,
                            "uuid": res["uuid"],
                            "title": decl["title"],
                            "archived": res["archived"],
                            "status": "declared",
                        })
                    else:
                        counts["already_same"] += 1
                        items.append({
                            "id": pid,
                            "uuid": res["uuid"],
                            "title": decl["title"],
                            "archived": res["archived"],
                            "status": "already_same",
                        })
            finally:
                try:
                    await wf_cm.__aexit__(None, None, None)
                except Exception:  # noqa: BLE001
                    pass

            return {
                "ok": True,
                "mode": mode,
                "as_of": as_of,
                "scanned_null_titles": len(selected),
                "counts": counts,
                "items": items,
                "skipped": skipped,
            }

        return asyncio.run(_process_selected())
    finally:
        if room is not None:
            room.store.close()


def exit_code(result: Mapping[str, Any]) -> int:
    """Map one `apply_titles` result envelope to a typed CLI exit code."""
    if result.get("ok"):
        return 0
    err = result.get("error")
    if err == "stale_build":
        return 75
    if err == "invalid_argument":
        return 2
    if err in _AUTH_ERROR_CODES:
        return 3
    if err in ("store_missing", "store_maintenance", "store_error"):
        return 4
    if err == "not_found":
        return 1
    return 5


def present(result: Mapping[str, Any]) -> str:
    """Compact human-readable summary of one `program_titles` run."""
    mode = result.get("mode") or "dry_run"
    counts = result.get("counts") or {}
    primary_key = "declared" if mode == "apply" else "would_declare"
    lines = [
        f"program_titles ({mode}) · scanned={result.get('scanned_null_titles', 0)}"
        f" · {primary_key}={counts.get(primary_key, 0)}"
        f" · already_same={counts.get('already_same', 0)}"
        f" · skipped={sum(v for k, v in counts.items() if k.startswith('skipped_'))}"
    ]
    if not result.get("ok"):
        extra = ""
        if result.get("committed_unacknowledged_program"):
            extra = f" · committed_unacknowledged={result['committed_unacknowledged_program']}"
        elif result.get("aborted_at_program"):
            extra = f" · aborted_at={result['aborted_at_program']}"
        lines.append(f"error: {result.get('error')}: {result.get('detail') or ''}{extra}")
    return "\n".join(lines)


def parser() -> argparse.ArgumentParser:
    p = _Parser(prog="oc.sh program_titles", description="Stateless one-time Manager program-title declarer.")
    p.add_argument("--apply", action="store_true", help="Declare resolved titles via programs.declare_title (default: dry-run).")
    p.add_argument("--limit", type=int, default=None, help="Maximum null-title programs to process.")
    p.add_argument("--program", default=None, help="Inspect or declare one specific [ap:CORE] program handle.")
    p.add_argument("--db", default=None, help="Optional engine SQLite path.")
    p.add_argument("--json", action="store_true", help="Emit complete JSON envelope.")
    return p


def main(
    argv: list[str] | None = None,
    *,
    env: Mapping[str, Any] | None = None,
    wf_factory: Callable[[], Any] | None = None,
) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    as_json = "--json" in argv
    try:
        args = parser().parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 1
    except ValueError as err:
        result = _error_envelope(
            mode="apply" if "--apply" in argv else "dry_run",
            as_of=time.time(),
            error="invalid_argument",
            detail=str(err),
            scanned_null_titles=0,
            counts=_make_counts("apply" if "--apply" in argv else "dry_run"),
            items=[],
            skipped=[],
        )
        print(json.dumps(result, ensure_ascii=False) if as_json else present(result))
        return exit_code(result)

    result = apply_titles(
        apply=bool(args.apply),
        limit=args.limit,
        program=args.program,
        db_path=args.db,
        env=env,
        wf_factory=wf_factory,
    )
    print(json.dumps(result, ensure_ascii=False) if args.json else present(result))
    return exit_code(result)


if __name__ == "__main__":
    sys.exit(main())
