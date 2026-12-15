"""Room-only program status, fail-closed ancestry, and cache-only root reads (U7-P7 + CH-P-16).

Every program inventory, lifecycle, kind, pause, and stance question is answered strictly by
Room (engine.sqlite3). Workflowy ``node.scry(depth=0)`` is used solely as a cache-only
display/handle read (preserving NEXUS's direct ``j["archived"]`` provenance disclosure per
CH-P-16 for both standalone and nested archived roots, and failing closed when ``archived``
is flagged without a valid matching provenance entry carrying a non-empty ``archive_file``).

Zero History/SQLite copy reads, zero local root cache, zero Workflowy YAML control-plane
parsing, zero silent ancestry truncation, and zero fail-open ``--under`` / ``seals_dock``
coercion.
"""
from __future__ import annotations

import asyncio
import html
import json
import re
import time
from typing import Any, Sequence

from oc_records_check import check_note, summary  # syntax-only YAML helpers retained for callers
from workflowy_invocation import tool_error, tool_error_code

__all__ = [
    "AncestorCycleError",
    "AncestorDepthLimitError",
    "AncestorReadError",
    "DEFAULT_ANCESTOR_LIMIT",
    "ancestors_of",
    "ancestors_via_verb",
    "check_note",
    "classify_error",
    "program_core",
    "program_cores",
    "read_root",
    "room_programs",
    "scan",
    "sealed_now",
    "summary",
    "unescape",
    "unsealed",
]

DEFAULT_ANCESTOR_LIMIT = 256

_AP_RE = re.compile(r"^(?:\[ap:([A-Za-z0-9]{3,})\]|ap:([A-Za-z0-9]{3,})|([A-Za-z0-9]{6}))$", re.ASCII)


class AncestorReadError(RuntimeError):
    """An ancestor node could not be read; partial ancestry is never returned."""


class AncestorCycleError(RuntimeError):
    """A parent-pointer cycle was encountered while walking ancestors."""


class AncestorDepthLimitError(RuntimeError):
    """Ancestry exceeded the configured depth limit; never silently truncated."""


def _canonical_program(value: Any) -> tuple[str, str]:
    """Return ('[ap:CORE]', 'CORE') for a valid program handle or 6-char core, else raise ValueError."""
    if not isinstance(value, str):
        raise ValueError(f"malformed program handle: {value!r}")
    match = _AP_RE.fullmatch(value.strip())
    if match is None:
        raise ValueError(f"malformed program handle: {value!r}")
    core = next(part for part in match.groups() if part).upper()
    return f"[ap:{core}]", core


def unescape(note: str | None) -> str:
    return html.unescape(note or "")


def classify_error(error: Any) -> str:
    """Return 'unreadable' on typed not_found (absent in every store), else 'transient'."""
    return "unreadable" if tool_error_code(error) == "not_found" else "transient"


def _extract_archive_provenance(
    reply: dict[str, Any],
    root_id: str | None,
    requested_handle: str,
) -> tuple[dict[str, Any] | None, str | None]:
    """Match NEXUS's direct j['archived'] disclosure entry for root_id (CH-P-16).

    Supports both standalone (uuid == archive_root) and nested (uuid != archive_root)
    archived roots. Fails closed with an error reason if archived is signalled without a
    valid matching provenance entry carrying a non-empty archive_file.
    """
    raw = reply.get("archived")
    entries: list[dict[str, Any]] = []
    if isinstance(raw, dict):
        entries = [raw]
    elif isinstance(raw, list):
        entries = [item for item in raw if isinstance(item, dict)]

    if not entries:
        return None, "archived disclosure missing valid provenance entries"
    if not isinstance(root_id, str) or not root_id.strip():
        return None, "archived root missing resolved id"

    matched: dict[str, Any] | None = None
    for entry in entries:
        entry_uuid = entry.get("uuid") if isinstance(entry.get("uuid"), str) else entry.get("id")
        if isinstance(entry_uuid, str) and entry_uuid == root_id:
            matched = entry
            break
    if matched is None:
        return None, f"no archived disclosure entry matches root id {root_id}"

    archive_file = matched.get("archive_file")
    if not isinstance(archive_file, str) or not archive_file.strip():
        return None, f"archived disclosure entry for {root_id} missing non-empty archive_file"

    archive_root = matched.get("archive_root")
    if archive_root is not None and (not isinstance(archive_root, str) or not archive_root.strip()):
        return None, f"archived disclosure entry for {root_id} has invalid archive_root"

    entry_handle = matched.get("handle")
    archive_handle = (
        entry_handle.strip()
        if isinstance(entry_handle, str) and entry_handle.strip()
        else requested_handle
    )
    entry_uuid = matched.get("uuid") if isinstance(matched.get("uuid"), str) else matched.get("id")
    archive_uuid = entry_uuid.strip() if isinstance(entry_uuid, str) and entry_uuid.strip() else root_id

    return (
        {
            "archive_file": archive_file.strip(),
            "archive_root": archive_root.strip() if isinstance(archive_root, str) else None,
            "archive_handle": archive_handle,
            "archive_uuid": archive_uuid,
        },
        None,
    )


# @beacon[
#   id=opc-history@oc_seal_status.read_root,
#   slice_labels=opc-history,opc-archive,
#   kind=ast,
#   comment=Cache-only node.scry(depth=0, size_limit=1, allow_anchor_dock=True) display/handle read with typed unreadable/transient/archive_verification_error classification and positive archived True/False/None; preserves NEXUS direct j['archived'] disclosure (archive_file, archive_root, archive_handle, archive_uuid) for standalone and nested archived roots per CH-P-16 and fails closed if archived lacks valid non-empty archive_file provenance.,
# ]
async def read_root(wf: Any, handle: str) -> dict[str, Any]:
    """Read one node from cache/archive without control-plane state parsing.

    Returns dict with keys: name, note, parent_id, id, archived (True|False|None),
    archive_file, archive_root, archive_handle, archive_uuid, error, detail.
    """
    try:
        txt = await wf.call(
            "node",
            "scry",
            {"root_handle": handle, "depth": 0, "size_limit": 1, "allow_anchor_dock": True},
        )
    except Exception as error:  # noqa: BLE001
        return {
            "name": "",
            "note": "",
            "parent_id": None,
            "id": None,
            "archived": None,
            "archive_file": None,
            "archive_root": None,
            "archive_handle": handle,
            "archive_uuid": None,
            "error": classify_error(error),
            "detail": str(error)[:300],
        }
    try:
        j = json.loads(txt)
    except (TypeError, ValueError):
        j = None
    root = j.get("root") if isinstance(j, dict) else None
    err = tool_error(j) if isinstance(j, dict) else {}
    if not isinstance(j, dict) or err or j.get("success") is False or not isinstance(root, dict):
        detail = json.dumps(err or j.get("error")) if isinstance(j, dict) else str(txt)
        return {
            "name": "",
            "note": "",
            "parent_id": None,
            "id": None,
            "archived": None,
            "archive_file": None,
            "archive_root": None,
            "archive_handle": handle,
            "archive_uuid": None,
            "error": classify_error(j if isinstance(j, dict) else txt),
            "detail": detail[:300],
        }

    root_id = root.get("id")
    is_archived = bool(j.get("archived") or j.get("archive_warning"))
    if is_archived:
        prov, prov_error = _extract_archive_provenance(j, root_id, handle)
        if prov is None:
            return {
                "name": "",
                "note": "",
                "parent_id": None,
                "id": root_id,
                "archived": None,
                "archive_file": None,
                "archive_root": None,
                "archive_handle": handle,
                "archive_uuid": None,
                "error": "archive_verification_error",
                "detail": prov_error or "invalid archived provenance disclosure",
            }
        return {
            "name": root.get("name") or "",
            "note": root.get("note") or "",
            "parent_id": root.get("parent_id"),
            "id": root_id,
            "archived": True,
            "archive_file": prov["archive_file"],
            "archive_root": prov["archive_root"],
            "archive_handle": prov["archive_handle"],
            "archive_uuid": prov["archive_uuid"],
            "error": None,
            "detail": None,
        }

    return {
        "name": root.get("name") or "",
        "note": root.get("note") or "",
        "parent_id": root.get("parent_id"),
        "id": root_id,
        "archived": False,
        "archive_file": None,
        "archive_root": None,
        "archive_handle": None,
        "archive_uuid": None,
        "error": None,
        "detail": None,
    }


# @beacon[
#   id=opc-history@oc_seal_status.ancestors_of,
#   slice_labels=opc-history,opc-archive,
#   kind=ast,
#   comment=Fail-closed parent chain walk via memoized cache-only read_root calls: raises AncestorReadError on any unreadable/transient/verification error, AncestorCycleError on parent cycles, and AncestorDepthLimitError on depth overflow instead of silently truncating.,
# ]
async def ancestors_of(
    wf: Any,
    parent_id: str | None,
    memo: dict[str, str | None] | None = None,
    *,
    limit: int = DEFAULT_ANCESTOR_LIMIT,
) -> list[str]:
    """Return ancestor ids, nearest first; fail closed on read error, cycle, or depth overflow."""
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
        raise ValueError(f"limit must be a positive integer, got {limit!r}")
    if not parent_id:
        return []
    cache = {} if memo is None else memo
    chain: list[str] = []
    visited: set[str] = set()
    current: str | None = str(parent_id)
    while current:
        if current in visited:
            raise AncestorCycleError(f"ancestor cycle detected at {current}")
        if len(chain) >= limit:
            raise AncestorDepthLimitError(f"ancestor chain exceeded limit {limit} at {current}")
        visited.add(current)
        chain.append(current)
        if current not in cache:
            node = await read_root(wf, current)
            if node["error"]:
                raise AncestorReadError(
                    f"ancestor {current} unreadable ({node['error']}): {node.get('detail')}"
                )
            next_parent = node.get("parent_id")
            cache[current] = str(next_parent) if next_parent else None
        current = cache[current]
    return chain


async def ancestors_via_verb(wf: Any, handle: str) -> list[dict[str, Any]]:
    """Direct fail-closed NEXUS node.ancestors(detail='full') call returning root-to-target rows."""
    try:
        txt = await wf.call(
            "node",
            "ancestors",
            {"node_handle": handle, "detail": "full", "metrics": False, "markers": False},
        )
    except Exception as error:  # noqa: BLE001
        raise AncestorReadError(f"node.ancestors({handle}) failed: {error}") from error
    try:
        data = json.loads(txt)
    except (TypeError, ValueError) as error:
        raise AncestorReadError(f"node.ancestors({handle}): unreadable reply: {str(txt)[:200]}") from error
    err = tool_error(data) if isinstance(data, dict) else {}
    rows = data.get("rows") if isinstance(data, dict) else None
    if not isinstance(data, dict) or err or data.get("success") is False or not isinstance(rows, list) or not rows:
        raise AncestorReadError(f"node.ancestors({handle}) failed: {str(txt)[:300]}")
    seen: set[str] = set()
    cleaned: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row["id"]:
            raise AncestorReadError(f"node.ancestors({handle}): malformed row {row!r}")
        if row["id"] in seen:
            raise AncestorCycleError(f"node.ancestors({handle}): cycle at {row['id']}")
        seen.add(row["id"])
        cleaned.append(row)
    return cleaned


def _room_error_text(answer: Any, default: str) -> str:
    if not isinstance(answer, dict):
        return f"{default}: unexpected non-dict answer"
    err = answer.get("error")
    if isinstance(err, dict):
        code = err.get("code") or answer.get("code")
        msg = err.get("message") or answer.get("message")
        if code and msg:
            return f"{code}: {msg}"
        return str(code or msg or default)
    code = answer.get("code")
    msg = answer.get("message")
    if code and msg:
        return f"{code}: {msg}"
    return str(code or msg or default)


def _read_room_programs_sync(*, include_sealed: bool = False, room: Any = None) -> dict[str, dict[str, Any]]:
    from engine.room import Room

    opened = Room.open() if room is None else None
    active = opened if opened is not None else room
    try:
        rows: dict[str, dict[str, Any]] = {}
        cursor: str | None = None
        while True:
            page = active.programs(limit=100, cursor=cursor, include_sealed=include_sealed, live=False)
            if not isinstance(page, dict) or page.get("ok") is not True or page.get("error"):
                raise RuntimeError(_room_error_text(page, "Room program inventory unavailable"))
            for row in page.get("items") or ():
                if not isinstance(row, dict):
                    raise RuntimeError(f"Room.programs returned malformed row: {row!r}")
                raw_id = row.get("id") or row.get("program")
                if not isinstance(raw_id, str) or not raw_id:
                    raise RuntimeError(f"Room.programs row missing id: {row!r}")
                core = raw_id.removeprefix("[ap:").removesuffix("]").upper()
                rows[core] = row
            if not page.get("has_more"):
                return rows
            cursor = page.get("next_cursor")
            if not cursor:
                raise RuntimeError("Room.programs signalled has_more without next_cursor")
    finally:
        if opened is not None:
            opened.store.close()


# @beacon[
#   id=opc-history@oc_seal_status.room_programs,
#   slice_labels=opc-history,opc-archive,opc-room-api,
#   kind=ast,
#   comment=Paginated fail-closed Room.programs(live=False) inventory keyed by uppercase AP core; raises RuntimeError on any Room error or malformed page with zero fallback.,
# ]
async def room_programs(*, include_sealed: bool = False, room: Any = None) -> dict[str, dict[str, Any]]:
    """Return {core: Room program row} from paginated Room.programs(live=False); unreadable Room refuses."""
    if room is not None:
        return _read_room_programs_sync(include_sealed=include_sealed, room=room)
    return await asyncio.to_thread(_read_room_programs_sync, include_sealed=include_sealed)


async def program_cores(*, include_sealed: bool = False, room: Any = None) -> set[str]:
    """Every known program core from the one paginated Room.programs read."""
    return set(await room_programs(include_sealed=include_sealed, room=room))


def _read_program_core_sync(handle: str, *, room: Any = None) -> dict[str, Any]:
    from engine.room import Room

    opened = Room.open() if room is None else None
    active = opened if opened is not None else room
    try:
        answer = active.program(handle, live=False)
    finally:
        if opened is not None:
            opened.store.close()
    if not isinstance(answer, dict) or answer.get("ok") is not True or answer.get("error"):
        raise RuntimeError(_room_error_text(answer, f"Room.program({handle}) unavailable"))
    data = answer.get("data")
    if not isinstance(data, dict):
        raise RuntimeError(f"Room.program({handle}) returned non-dict data")
    return data


async def program_core(core_or_handle: str, *, room: Any = None) -> dict[str, Any]:
    """Read one program row from Room.program(live=False); fails closed on not_found or error."""
    handle, _ = _canonical_program(core_or_handle)
    if room is not None:
        return _read_program_core_sync(handle, room=room)
    return await asyncio.to_thread(_read_program_core_sync, handle, room=None)


# @beacon[
#   id=opc-history@oc_seal_status.sealed_now,
#   slice_labels=opc-history,opc-archive,opc-room-api,
#   kind=ast,
#   comment=Read canonical program lifecycle strictly from Room.program(live=False): sealed maps to 'sealed', open to 'open', and None, not_found, or unreadable Room maps to 'unknown' (never 'open' on absence and never reading YAML or legacy seal ledgers).,
# ]
async def sealed_now(
    core: str,
    *_ignored: Any,
    room: Any = None,
) -> tuple[str, str]:
    """Return ('sealed' | 'open' | 'unknown', detail) strictly from Room.program(live=False)."""
    try:
        handle, _ = _canonical_program(core)
        data = await program_core(handle, room=room)
    except Exception as error:  # noqa: BLE001 — unreadable or not_found never proves open
        return "unknown", f"Room could not answer lifecycle ({str(error)[:160]})"
    lifecycle = data.get("lifecycle")
    if lifecycle == "sealed":
        when = data.get("sealed_at")
        return "sealed", f"sealed at {when}" if when is not None else "sealed (time not recorded)"
    if lifecycle == "open":
        return "open", "Room reads lifecycle open"
    return "unknown", "Room program lifecycle is not recorded"


def _display_title(room_row: dict[str, Any], root: dict[str, Any] | None, core: str) -> str:
    if isinstance(room_row.get("title"), str) and room_row["title"].strip():
        return room_row["title"].strip()
    if root and not root.get("error") and root.get("name"):
        from oc_common import program_short_name

        return program_short_name(root["name"], f"[ap:{core}]")
    return core


# @beacon[
#   id=opc-history@oc_seal_status.scan,
#   slice_labels=opc-history,opc-archive,
#   kind=ast,
#   comment=Build Room-only status rows over requested cores using Room.programs lifecycle, kind, paused_until, stance, and shows plus optional cache-only read_root display title and parent_id; zero local root cache, zero ProgramCards, and zero archive.sqlite3 session_stars reads.,
# ]
async def scan(
    cores: Sequence[str],
    wf: Any = None,
    *,
    programs: dict[str, dict[str, Any]] | None = None,
    clock=time.time,
    room: Any = None,
) -> list[dict[str, Any]]:
    """Build one status row per core strictly from Room.programs + optional cache-only display root."""
    prog_map = (
        programs
        if programs is not None
        else await room_programs(include_sealed=True, room=room)
    )
    rows: list[dict[str, Any]] = []
    for raw_core in cores:
        handle, core = _canonical_program(raw_core)
        room_row = prog_map.get(core) or {}
        root = await read_root(wf, handle) if wf is not None else None
        rows.append({
            "core": core,
            "root": handle,
            "id": root.get("id") if root else None,
            "title": _display_title(room_row, root, core),
            "lifecycle": room_row.get("lifecycle"),
            "kind": room_row.get("kind"),
            "paused_until": room_row.get("paused_until"),
            "stance": room_row.get("stance"),
            "shows": room_row.get("shows"),
            "lead": room_row.get("lead"),
            "sealed_at": room_row.get("sealed_at"),
            "archived": root.get("archived") if root else None,
            "archive_file": root.get("archive_file") if root else None,
            "archive_root": root.get("archive_root") if root else None,
            "parent_id": root.get("parent_id") if root else None,
            "error": root.get("error") if root else None,
            "detail": root.get("detail") if root else None,
            "as_of": clock(),
        })
    return rows


# @beacon[
#   id=opc-history@oc_seal_status.unsealed,
#   slice_labels=opc-history,opc-archive,
#   kind=ast,
#   comment=List unsealed programs strictly from Room.programs(include_sealed=False) with fail-closed --under filtering and fail-closed seals_dock ancestry hazard check: refuses under_handle_unreadable or seals_dock_unreadable (ok=False) rather than coercing to empty lists; zero local root caching and zero archive copy reads.,
# ]
async def unsealed(
    wf: Any,
    under: Sequence[str] = (),
    *,
    seals_dock: str | None = None,
    room: Any = None,
) -> dict[str, Any]:
    """List unsealed programs from Room only; fail closed on unreadable --under or seals_dock."""
    programs = await room_programs(include_sealed=False, room=room)
    rows = await scan(sorted(programs), wf, programs=programs)
    warnings: list[str] = []

    if under:
        memo: dict[str, str | None] = {}
        targets: set[str] = set()
        for handle in under:
            node = await read_root(wf, handle)
            if node["error"] or not node.get("id"):
                return {
                    "schema": 1,
                    "action": "list",
                    "ok": False,
                    "error": "under_handle_unreadable",
                    "detail": f"--under {handle}: unreadable ({node.get('error') or 'missing_id'}): {node.get('detail')}",
                    "as_of": time.time(),
                    "programs": [],
                    "warnings": [],
                }
            targets.add(str(node["id"]))

        kept: list[dict[str, Any]] = []
        for row in rows:
            if row.get("error"):
                return {
                    "schema": 1,
                    "action": "list",
                    "ok": False,
                    "error": "program_root_unreadable",
                    "detail": f"{row['root']}: {row['error']}: {row.get('detail')}",
                    "as_of": time.time(),
                    "programs": [],
                    "warnings": [],
                }
            try:
                chain = await ancestors_of(wf, row.get("parent_id"), memo)
            except (AncestorReadError, AncestorCycleError, AncestorDepthLimitError) as error:
                return {
                    "schema": 1,
                    "action": "list",
                    "ok": False,
                    "error": "ancestry_unreadable",
                    "detail": f"{row['root']}: {error}",
                    "as_of": time.time(),
                    "programs": [],
                    "warnings": [],
                }
            if targets & set(chain):
                kept.append(row)
        rows = kept

        if seals_dock:
            dock = await read_root(wf, seals_dock)
            if dock["error"] or not dock.get("id"):
                return {
                    "schema": 1,
                    "action": "list",
                    "ok": False,
                    "error": "seals_dock_unreadable",
                    "detail": f"seals_dock {seals_dock}: unreadable ({dock.get('error') or 'missing_id'}): {dock.get('detail')}",
                    "as_of": time.time(),
                    "programs": [],
                    "warnings": [],
                }
            try:
                dock_chain = await ancestors_of(wf, dock.get("parent_id"), memo)
            except (AncestorReadError, AncestorCycleError, AncestorDepthLimitError) as error:
                return {
                    "schema": 1,
                    "action": "list",
                    "ok": False,
                    "error": "seals_dock_unreadable",
                    "detail": f"seals_dock {seals_dock}: ancestry failed: {error}",
                    "as_of": time.time(),
                    "programs": [],
                    "warnings": [],
                }
            if targets & ({str(dock["id"])} | set(dock_chain)):
                warnings.append(
                    "⚠️ the 🔒 Seals of archived programs Dock is inside this export: exporting it would "
                    "archive every seal of an archived program with it. Move it out first, or export "
                    "around it."
                )

    return {
        "schema": 1,
        "action": "list",
        "ok": True,
        "as_of": time.time(),
        "programs": rows,
        "warnings": warnings,
    }
