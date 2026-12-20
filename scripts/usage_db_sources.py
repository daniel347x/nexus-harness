"""Room-bounded session discovery, settlement, metadata classification, OpenCode delta ingest, and dated tap ingest.

Reads strictly from Room, opencode_records, and dated tap logs with zero folder scans or side-channel stores.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import asdict
from datetime import date, datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import time
from typing import Any, Callable

import anchor_ids
import oc_standing
import opencode_records
from usage_db_login import record_unscoped_authorizations
from usage_db_store import (
    attribution_kind_of,
    program_unit_fields,
    state_get,
    state_put,
    unmatched_tap_count,
    upsert_call,
    upsert_session,
    upsert_tool_call,
    upsert_turn,
)
from usage_db_turns import capped, class_of, edited_paths, tool_classes, waits_of

TAP = Path.home() / ".local/state/opencode-companion/openai-usage"
NOT_PERSISTED = "Historical account is not recorded"
DISCOVERY_MARK_KEY = "ingest:discovery_mark"
STANDING_ROLES_PATH = oc_standing.STANDING_ROLES_PATH

_TAP_DATED_RE = re.compile(r"openai-usage-(\d{4}-\d{2}-\d{2})\.jsonl\Z")
_GENERIC_OWNERS = frozenset({"program", "manager", "standing"})
_COMPAT_LANE_TITLES = {
    "managers": "Manager conversations",
    "forks": "Forks and forklifts",
    "boom": "Boom seats",
    "unattributed": "Unattributed",
}


# ------------------------------------------------------------------------------------------------ dated tap helpers


def _tap_day(path: Path) -> date | None:
    match = _TAP_DATED_RE.fullmatch(path.name)
    if not match:
        return None
    try:
        return date.fromisoformat(match.group(1))
    except ValueError:
        return None


# @beacon[
#   id=usage-db-sources@tap_files,
#   slice_labels=opc-basic,opc-usage-store,
#   kind=ast,
#   comment=List strictly dated openai-usage-YYYY-MM-DD.jsonl tap files sorted by (day, name) with zero file-time sorting or legacy undated file support.,
# ]
def tap_files(path: Path | str = TAP) -> list[Path]:
    """Return dated openai-usage-YYYY-MM-DD.jsonl files sorted deterministically by (day, name)."""
    target = Path(path)
    if target.is_file():
        return [target] if _tap_day(target) is not None else []
    if not target.is_dir():
        return []
    dated: list[tuple[date, str, Path]] = []
    for entry in target.iterdir():
        if not entry.is_file():
            continue
        day = _tap_day(entry)
        if day is not None:
            dated.append((day, entry.name, entry))
    dated.sort(key=lambda item: (item[0], item[1]))
    return [item[2] for item in dated]


def undated_tap_files(path: Path | str = TAP) -> list[Path]:
    """Return any undated .jsonl files present in the tap directory so callers warn loudly without ingesting them."""
    target = Path(path)
    if target.is_file():
        return [] if _tap_day(target) is not None else [target]
    if not target.is_dir():
        return []
    found = [
        entry
        for entry in sorted(target.iterdir(), key=lambda p: p.name)
        if entry.is_file() and entry.suffix == ".jsonl" and _tap_day(entry) is None
    ]
    return found


def _tap_cursor_get(db, path: Path) -> dict:
    row = db.execute(
        "SELECT offset, inode, since, schema_v FROM tap_state WHERE path=?",
        (str(path),),
    ).fetchone()
    if row is None:
        return {}
    return {
        "offset": row["offset"],
        "inode": row["inode"],
        "since": row["since"],
        "schema": row["schema_v"],
    }


def _tap_cursor_put(db, path: Path, *, offset: int, inode: int, since: float, schema: int = 3) -> None:
    db.execute(
        """INSERT INTO tap_state(path, offset, inode, since, schema_v, updated_at)
           VALUES (?,?,?,?,?,?)
           ON CONFLICT(path) DO UPDATE SET
             offset=excluded.offset, inode=excluded.inode, since=excluded.since,
             schema_v=excluded.schema_v, updated_at=excluded.updated_at""",
        (str(path), offset, inode, since, schema, time.time()),
    )


def _tap_cursor_delete(db, path: Path) -> None:
    db.execute("DELETE FROM tap_state WHERE path=?", (str(path),))


# @beacon[
#   id=usage-db-sources@retire_tap_files,
#   slice_labels=opc-basic,opc-usage-store,
#   kind=ast,
#   comment=Deletes a dated tap file only after the ledger's own committed tap_state cursor has read it to EOF and its named UTC day has closed (zero file-time age rule).,
# ]
def retire_tap_files(db, path: Path | str = TAP, *, today_utc: date | None = None) -> list[str]:
    """Retire dated tap files whose committed cursor reached EOF and whose named UTC day has closed."""
    today = datetime.now(timezone.utc).date() if today_utc is None else today_utc
    removed: list[str] = []
    for file_path in tap_files(path):
        file_day = _tap_day(file_path)
        if file_day is None or file_day >= today:
            continue
        cursor = _tap_cursor_get(db, file_path)
        if not cursor:
            continue
        st = file_path.stat()
        if cursor.get("inode") != st.st_ino or cursor.get("offset", 0) < st.st_size:
            continue
        file_path.unlink()
        _tap_cursor_delete(db, file_path)
        removed.append(file_path.name)
    if removed:
        db.commit()
    return removed


# ------------------------------------------------------------------------------------------------ pure parsing & lane helpers


def decoded(value, default=None):
    if value is None:
        return default
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except ValueError:
        return default


def model_parts(model):
    model = decoded(model, model)
    if isinstance(model, dict):
        return model.get("providerID"), model.get("id"), model.get("variant")
    ref, _, level = str(model or "").partition("#")
    provider, _, name = ref.partition("/")
    return provider or None, name or None, level or None


def _program_owner_handle(value) -> str | None:
    if not isinstance(value, str):
        return None
    handle = anchor_ids.try_parse_handle(value.strip())
    return handle.canonical if handle is not None and handle.kind == "ap" else None


def birth_lane_owner(value) -> str | None:
    """Return a normalized birth-stamped non-program accounting_owner, or None if absent, program, or generic."""
    if not isinstance(value, str):
        return None
    owner = value.strip()
    if not owner or owner in _GENERIC_OWNERS or _program_owner_handle(owner):
        return None
    if owner.startswith("standing:"):
        role_name = owner.split(":", 1)[1].strip()
        return f"standing:{role_name}" if role_name else None
    return owner


def normalize_lane_key(owner: str) -> str:
    """Map a birth-stamped accounting_owner (or 'lane:<owner>' root) to its short lane key."""
    text = str(owner or "").strip()
    if text.startswith("lane:"):
        text = text.removeprefix("lane:").strip()
    if text.startswith("standing:"):
        return text.split(":", 1)[1].strip()
    return text


def standing_roles(*, path: Path | None = None) -> dict[str, dict[str, Any]]:
    """Read recoverable standing role declarations through oc_standing.load_standing_roles."""
    target = STANDING_ROLES_PATH if path is None else Path(path)
    roles = oc_standing.load_standing_roles(target)
    return {
        name: asdict(role)
        for name, role in roles.items()
        if role.recoverable
    }


def standing_seat_role(role_name: str) -> str:
    """Ledger seat_role label for a held standing role."""
    name = role_name.strip()
    return "inbox agent" if name == "inbox" else name


def lane_display_name(owner: str, *, roles: dict[str, dict[str, Any]] | None = None) -> str:
    """Display title for a lane key or birth-stamped accounting_owner."""
    raw = str(owner or "").strip()
    key = normalize_lane_key(raw)
    if not key:
        return _COMPAT_LANE_TITLES["unattributed"]
    if key in _COMPAT_LANE_TITLES:
        return _COMPAT_LANE_TITLES[key]
    declared = standing_roles() if roles is None else roles
    if key in declared:
        entry = declared[key]
        title = entry.get("title") if isinstance(entry, dict) else getattr(entry, "title", None)
        if title:
            return f"{title} agent"
    if raw.removeprefix("lane:").startswith("standing:"):
        words = [part.capitalize() for part in re.split(r"[_-]+", key) if part]
        return f"{' '.join(words)} agent" if words else "Standing agent"
    words = [part.capitalize() for part in re.split(r"[_-]+", key) if part]
    return " ".join(words) if words else key


# ------------------------------------------------------------------------------------------------ Room discovery & settlement


def _room_error(resp: Any, op: str) -> RuntimeError:
    if isinstance(resp, dict):
        err = resp.get("error")
        if isinstance(err, dict):
            return RuntimeError(f"{op}: {err.get('code')}: {err.get('message')}")
        return RuntimeError(f"{op}: {err or resp}")
    return RuntimeError(f"{op}: unexpected reply {resp!r}")


def _is_purged(room, sid: str) -> bool:
    if room is None or not hasattr(room, "purge"):
        return False
    resp = room.purge(sid)
    if not isinstance(resp, dict):
        return False
    if resp.get("ok"):
        data = resp.get("data") or {}
        return data.get("state") == "purged"
    err = resp.get("error") or {}
    if isinstance(err, dict) and err.get("code") in ("not_found", "unknown_coverage"):
        return False
    raise _room_error(resp, f"Room.purge({sid})")


# @beacon[
#   id=usage-db-sources@discover_sessions,
#   slice_labels=opc-basic,opc-stores,opc-usage-store,
#   kind=ast,
#   comment=Gap-complete bounded session discovery via Room.sessions_born: pages all cursors from discovery_mark to until, inserts into ingest_sessions, and advances discovery_mark in the same transaction.,
# ]
def discover_sessions(db, room, until: float, *, limit: int = 200) -> dict:
    """Discover sessions born in [discovery_mark, until] via Room.sessions_born and advance the mark atomically."""
    since = float(state_get(db, DISCOVERY_MARK_KEY, 0.0))
    if until < since:
        return {"since": since, "until": until, "discovered": 0, "seen": 0, "pages": 0}

    found: list[dict[str, Any]] = []
    cursor: str | None = None
    pages = 0
    while True:
        resp = room.sessions_born(since, until, limit=limit, cursor=cursor)
        if not isinstance(resp, dict) or not resp.get("ok"):
            raise _room_error(resp, "Room.sessions_born")
        pages += 1
        items = resp["items"]
        if not isinstance(items, list):
            raise RuntimeError(f"Room.sessions_born: malformed items {type(items).__name__}")
        found.extend(items)
        has_more = resp["has_more"]
        next_cursor = resp["next_cursor"]
        if not has_more:
            break
        if not next_cursor:
            raise RuntimeError("Room.sessions_born: has_more=True without next_cursor")
        cursor = next_cursor

    discovered = 0
    now = float(until)
    with db:
        for row in found:
            sid = row.get("id")
            engine = row.get("engine")
            if not sid or engine not in ("claude", "opencode", "antigravity"):
                continue
            started_at = row.get("started_at")
            disc_at = float(started_at) if isinstance(started_at, (int, float)) else now
            cur = db.execute(
                """INSERT OR IGNORE INTO ingest_sessions
                   (session_id, engine, discovered_at, transcript_path, engine_session_id)
                   VALUES (?,?,?,?,?)""",
                (sid, engine, disc_at, row.get("transcript_path"), row.get("engine_session_id")),
            )
            if cur.rowcount:
                discovered += 1
            else:
                db.execute(
                    """UPDATE ingest_sessions
                       SET transcript_path=coalesce(transcript_path, ?),
                           engine_session_id=coalesce(engine_session_id, ?)
                       WHERE session_id=?""",
                    (row.get("transcript_path"), row.get("engine_session_id"), sid),
                )
        state_put(db, DISCOVERY_MARK_KEY, float(until))
    return {"since": since, "until": float(until), "discovered": discovered, "seen": len(found), "pages": pages}


def _finalize_open_rows(db, sid: str, *, call_reason: str, tool_reason: str) -> None:
    db.execute(
        """UPDATE calls
           SET is_final=1, order_closed=1, final_reason=coalesce(final_reason, ?)
           WHERE session_id=? AND (is_final=0 OR order_closed=0)""",
        (call_reason, sid),
    )
    db.execute(
        """UPDATE turns
           SET is_final=1, order_closed=1, final_reason=coalesce(final_reason, ?)
           WHERE session_id=? AND (is_final=0 OR order_closed=0)""",
        (call_reason, sid),
    )
    db.execute(
        """UPDATE tool_calls
           SET is_final=1, order_closed=1, final_reason=coalesce(final_reason, ?)
           WHERE session_id=? AND (is_final=0 OR order_closed=0)""",
        (tool_reason, sid),
    )


# @beacon[
#   id=usage-db-sources@parked_generation_settled,
#   slice_labels=opc-usage-store,opc-stores,
#   kind=ast,
#   comment=The one skip predicate over ingest_sessions.parked_settled_generation (spec [ap:8A9S5O] rev 14): true iff Room's current generation for the session is the generation this ledger already marked parked-settled. ingest_claude, ingest_neon and settle_sessions skip that generation; generation g+1 is not the mark, so the next build reads it.,
# ]
def parked_generation_settled(ingest_row, data: dict[str, Any]) -> bool:
    """True iff Room's current generation equals this ledger's parked_settled_generation mark for the session."""
    mark = ingest_row["parked_settled_generation"]
    return mark is not None and data["generation"] == mark


# @beacon[
#   id=usage-db-sources@settle_sessions,
#   slice_labels=opc-basic,opc-stores,opc-usage-store,
#   kind=ast,
#   comment=Settles ingest_sessions strictly on owner facts: the permanent settled_at for Claude/Neon only on close_requested_at + I-9 process=='gone' after one final read (never close alone), and for any engine (including OpenCode) on Room.purge=='purged'; nothing clears it. As the sole writer of parked_settled_generation (never sessions.park), it marks a parked Claude/Neon generation whose process is gone after one final read, without _finalize_open_rows (that runs only for the permanent mark), and skips a generation equal to that mark.,
# ]
def settle_sessions(
    db,
    room,
    now: float | None = None,
    *,
    final_read: Callable[[str, str, dict[str, Any]], None] | None = None,
) -> dict:
    """Settle unsettled sessions strictly on close_requested_at + gone (Claude/Neon) or purge (all engines), and mark
    a parked Claude/Neon generation whose process is gone as read through (`parked_settled_generation`)."""
    settled_at = time.time() if now is None else float(now)
    rows = db.execute(
        "SELECT session_id, engine, parked_settled_generation FROM ingest_sessions WHERE settled_at IS NULL "
        "ORDER BY discovered_at, session_id"
    ).fetchall()
    settled = Counter()
    parked_marked = 0
    errors: list[dict[str, str]] = []
    for row in rows:
        sid, engine = row["session_id"], row["engine"]
        try:
            if _is_purged(room, sid):
                with db:
                    _finalize_open_rows(db, sid, call_reason="purged", tool_reason="purged")
                    db.execute(
                        "UPDATE ingest_sessions SET settled_at=?, settlement_reason='purged' WHERE session_id=?",
                        (settled_at, sid),
                    )
                settled["purged"] += 1
                continue
            if engine not in ("claude", "antigravity"):
                continue
            resp = room.session(sid, live=True)
            if not isinstance(resp, dict) or not resp.get("ok"):
                err = resp.get("error") if isinstance(resp, dict) else None
                if isinstance(err, dict) and err.get("code") == "not_found":
                    continue
                raise _room_error(resp, f"Room.session({sid})")
            data = resp["data"]
            if data["close_requested_at"] is not None and data["process"] == "gone":
                if final_read is not None:
                    final_read(sid, engine, data)
                with db:
                    _finalize_open_rows(db, sid, call_reason="ended_incomplete", tool_reason="gone")
                    db.execute(
                        "UPDATE ingest_sessions SET settled_at=?, settlement_reason='close_and_gone' WHERE session_id=?",
                        (settled_at, sid),
                    )
                settled["close_and_gone"] += 1
                continue
            if parked_generation_settled(row, data):
                continue
            if (data["parked_reason"] is not None and data["parked_generation"] == data["generation"]
                    and data["process"] == "gone"):
                if final_read is not None:
                    final_read(sid, engine, data)
                with db:
                    db.execute(
                        "UPDATE ingest_sessions SET parked_settled_generation=? WHERE session_id=?",
                        (data["generation"], sid),
                    )
                parked_marked += 1
        except Exception as exc:  # noqa: BLE001 — per-session failure reported loudly without blocking others
            errors.append({"session_id": sid, "error": f"{type(exc).__name__}: {exc}"})
    return {
        "checked": len(rows),
        "settled": sum(settled.values()),
        "by_reason": dict(settled),
        "parked_marked": parked_marked,
        "errors": errors,
    }


# @beacon[
#   id=usage-db-sources@classify_sessions,
#   slice_labels=opc-basic,opc-usage-store,
#   kind=ast,
#   comment=Populates ledger sessions and programs directly from Room; a program-less session gets a standing lane only from its exact first-class seat in the recoverable standing-role registry, never its title or ID.,
# ]
def classify_sessions(db, room) -> dict:
    """Copy Room metadata and declared standing seats into the ledger; unknown ownership stays unattributed."""
    roles = standing_roles()
    standing_lanes = {f"role:{name}": f"lane:{name}" for name in roles}
    sids = [
        r[0]
        for r in db.execute(
            "SELECT session_id FROM ingest_sessions UNION SELECT id FROM sessions ORDER BY 1"
        )
    ]
    updated = 0
    programs_seen: set[str] = set()
    errors: list[dict[str, str]] = []
    for sid in sids:
        resp = room.session(sid, live=False)
        if not isinstance(resp, dict):
            errors.append({"session_id": sid, "error": f"invalid Room.session reply: {resp!r}"})
            continue
        if not resp.get("ok"):
            err = resp.get("error") or {}
            if isinstance(err, dict) and err.get("code") == "not_found":
                continue
            errors.append({"session_id": sid, "error": str(err)})
            continue
        data = resp["data"]
        engine = data.get("engine")
        role_val = data.get("role")
        program = data.get("program")
        seat_lane = standing_lanes.get(data.get("seat")) if program is None else None
        if seat_lane is not None:
            program = seat_lane
        provider, model_name, level = model_parts(data.get("model") or data.get("requested_model"))
        if provider is None and engine == "claude":
            provider = "anthropic"
        elif provider is None and engine == "antigravity":
            provider = "antigravity"
        row = {
            "id": sid,
            "backend": engine,
            "program_root": program,
            "seat_role": role_val if role_val else "not recorded",
            "seat_role_id": role_val,
            "seat_role_source": "room" if role_val else None,
            "agent": data.get("agent"),
            "provider": provider,
            "model": model_name or data.get("model"),
            "requested_model": data.get("requested_model"),
            "thinking_level": level,
            "parent_session": data.get("parent"),
            "socket": data.get("socket"),
            "native_id": data.get("engine_session_id"),
            "login": data.get("login"),
            "started_at": data.get("started_at"),
            "close_requested_at": data.get("close_requested_at"),
            "attribution_kind": attribution_kind_of(program),
            "attribution_source": "room" if program else "unattributed",
            "attribution": "Room session.seat" if seat_lane is not None else (
                "Room session record" if program else "not recorded"),
            "role_evidence": "Room session.role" if role_val else "not recorded",
            "title": data.get("label") or sid,
        }
        updated += upsert_session(db, row)
        if program:
            programs_seen.add(program)

    programs_updated = 0
    for pid in sorted(programs_seen):
        unit_kind, owner_ref = program_unit_fields(pid)
        prog_name = pid
        if unit_kind == "lane":
            prog_name = lane_display_name(pid, roles=roles)
        if hasattr(room, "program") and pid.startswith("[ap:"):
            presp = room.program(pid, live=False)
            if isinstance(presp, dict) and presp.get("ok"):
                pdata = presp.get("data") or {}
                prog_name = pdata.get("name") or pid
        db.execute(
            """INSERT INTO programs(id, name, attribution, unit_kind, owner_ref)
               VALUES (?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET
                 name=excluded.name, unit_kind=excluded.unit_kind, owner_ref=excluded.owner_ref""",
            (pid, prog_name, "Room program record", unit_kind, owner_ref),
        )
        programs_updated += 1

    return {"sessions": len(sids), "updated": updated, "programs": programs_updated, "errors": errors}


# ------------------------------------------------------------------------------------------------ OpenCode delta ingest


def _r11_chatgpt_accounts(room, sid: str) -> list[dict[str, Any]]:
    """Read R11 proxy_exchanges for sid when Room exposes the locked F3 reader."""
    if room is None or not hasattr(room, "proxy_exchanges"):
        return []
    resp = room.proxy_exchanges(sid)
    if not isinstance(resp, dict):
        raise RuntimeError(f"Room.proxy_exchanges({sid}): unexpected reply {resp!r}")
    if resp.get("ok"):
        items = resp["items"]
        if not isinstance(items, list):
            raise RuntimeError(f"Room.proxy_exchanges({sid}): malformed items {type(items).__name__}")
        return list(items)
    err = resp.get("error") or {}
    if isinstance(err, dict) and err.get("code") in ("not_found", "unknown_coverage"):
        return []
    raise _room_error(resp, f"Room.proxy_exchanges({sid})")


def _emit_deep_revert_notice(notice: dict[str, Any], mail_send=None) -> dict[str, Any]:
    key = notice["key"]
    body = (
        f"OpenCode session {notice['session_id']} reverted past folded anchor "
        f"{notice['previous_fold_anchor_id']}; ledger re-anchored at live tail "
        f"{notice['new_fold_anchor_id']!r} without halting. Messages written between the "
        "revert and this build were skipped visibly rather than re-admitting folded history."
    )
    if mail_send is not None:
        mail_send(kind="notice", to="role:primary", key=key, body=body, act="operational_notice")
        return {"key": key, "sent": True}
    return {"key": key, "sent": False, "body": body}


def _apply_opencode_delta(db, sid: str, delta: dict[str, Any], *, is_purged: bool, r11_rows: list[dict[str, Any]]) -> Counter:
    counts = Counter()
    upsert_session(db, {"id": sid, "backend": "opencode"})

    # 1. Settle absent open rows from revert: keep token-bearing calls as ended_by_revert, drop empty rows.
    for absent_mid in delta.get("absent_open_ids") or ():
        call_id = f"opencode:{absent_mid}"
        existing = db.execute(
            "SELECT id, input_uncached, cache_read, cache_write, output, reasoning FROM calls WHERE id=?",
            (call_id,),
        ).fetchone()
        if existing is not None:
            has_tokens = any(
                existing[k] is not None and existing[k] > 0
                for k in ("input_uncached", "cache_read", "cache_write", "output", "reasoning")
            )
            if has_tokens:
                db.execute(
                    "UPDATE calls SET is_final=1, order_closed=1, final_reason='ended_by_revert' WHERE id=?",
                    (call_id,),
                )
                counts["reverted_settled"] += 1
            else:
                db.execute("DELETE FROM calls WHERE id=?", (call_id,))
                counts["reverted_dropped"] += 1
        db.execute(
            "DELETE FROM turns WHERE session_id=? AND message_id=? AND (is_final=0 OR order_closed=0)",
            (sid, absent_mid),
        )
        db.execute(
            "DELETE FROM tool_calls WHERE session_id=? AND message_id=? AND (is_final=0 OR order_closed=0)",
            (sid, absent_mid),
        )

    # Extract ChatGPT wire_account_id strictly from R11 rows when unambiguous for a session/model.
    r11_chatgpt_ids = {
        r["wire_account_id"]
        for r in r11_rows
        if r.get("wire_account_kind") == "chatgpt_account_id" and r.get("wire_account_id")
    }
    session_chatgpt_acct = next(iter(r11_chatgpt_ids)) if len(r11_chatgpt_ids) == 1 else None

    # 2. Upsert calls (assistant & compaction).
    for call in delta.get("calls") or ():
        tokens = call.get("tokens") or {}
        inp = tokens.get("input")
        cread = tokens.get("cache_read")
        cwrite = tokens.get("cache_write")
        out = tokens.get("output")
        reas = tokens.get("reasoning")
        usage_known = int(any(v is not None for v in (inp, cread, cwrite, out, reas)))
        context = None
        if any(v is not None for v in (inp, cread, cwrite)):
            context = int((inp or 0) + (cread or 0) + (cwrite or 0))
        created_ms = call.get("created_at")
        ts = (created_ms / 1000.0) if isinstance(created_ms, (int, float)) else 0.0
        completed_ms = call.get("completed_at")
        streamed_ms = call.get("streamed_at")
        first_tok_ms = call.get("first_token_at")
        duration_ms = (
            float(completed_ms - created_ms)
            if isinstance(completed_ms, (int, float)) and isinstance(created_ms, (int, float)) and completed_ms >= created_ms
            else None
        )
        streamed_duration_ms = (
            float(streamed_ms - created_ms)
            if isinstance(streamed_ms, (int, float)) and isinstance(created_ms, (int, float)) and streamed_ms >= created_ms
            else None
        )
        first_output_ms = (
            float(first_tok_ms - created_ms)
            if isinstance(first_tok_ms, (int, float)) and isinstance(created_ms, (int, float)) and first_tok_ms >= created_ms
            else None
        )
        is_final = 1 if call.get("is_final") else 0
        order_closed = 1 if call.get("is_order_closed") else 0
        final_reason = None
        if is_final:
            if is_purged:
                final_reason = "purged"
            elif call.get("kind") == "compaction":
                final_reason = "compaction_done"
            else:
                final_reason = "later_closer"
        err_obj = call.get("error") if isinstance(call.get("error"), dict) else None
        provider = call.get("provider")
        billing_account = session_chatgpt_acct if (provider == "openai" and session_chatgpt_acct) else None
        billing_evidence = (
            "R11 proxy_exchanges chatgpt_account_id"
            if billing_account is not None
            else NOT_PERSISTED
        )
        row = {
            "id": call["id"],
            "session_id": sid,
            "timestamp": ts,
            "provider": provider,
            "model": call.get("model"),
            "thinking_level": call.get("variant"),
            "input_uncached": inp,
            "cache_read": cread,
            "cache_write": cwrite,
            "output": out,
            "reasoning": reas,
            "context_tokens": context,
            "duration_ms": duration_ms,
            "streamed_duration_ms": streamed_duration_ms,
            "first_output_ms": first_output_ms,
            "source": "opencode",
            "billing_account": billing_account,
            "billing_evidence": billing_evidence,
            "finish": call.get("finish") if call.get("kind") == "assistant" else call.get("status"),
            "error_code": err_obj.get("type") if err_obj else None,
            "source_cost_usd": call.get("cost"),
            "usage_known": usage_known,
            "model_start": ts if created_ms is not None else None,
            "model_end": (completed_ms / 1000.0) if isinstance(completed_ms, (int, float)) else None,
            "message_id": call["message_id"],
            "call_kind": call["kind"],
            "is_final": is_final,
            "order_closed": order_closed,
            "final_reason": final_reason,
        }
        counts["calls_changed"] += upsert_call(db, row)
        counts["calls"] += 1

    # 3. Upsert turns (user, synthetic, shell).
    for turn in delta.get("turns") or ():
        mid = turn["message_id"]
        created_ms = turn.get("created_at")
        at = (created_ms / 1000.0) if isinstance(created_ms, (int, float)) else 0.0
        ended_ms = turn.get("ended_at")
        ended_at = (ended_ms / 1000.0) if isinstance(ended_ms, (int, float)) else None
        t_final = 1 if turn.get("is_final") else 0
        row = {
            "id": f"opencode:{sid}:{mid}",
            "session_id": sid,
            "at": at,
            "input_id": mid,
            "kind": turn["type"],
            "kind_source": "opencode_api",
            "sender": None,
            "sender_kind": None,
            "absorbed": "after-turn",
            "source": "opencode",
            "message_id": mid,
            "text": turn.get("text") if turn["type"] != "shell" else turn.get("command"),
            "ended_at": ended_at,
            "exit_status": turn.get("exit_status"),
            "exit_code": turn.get("exit_code"),
            "is_final": t_final,
            "order_closed": t_final,
            "final_reason": ("purged" if is_purged else "opencode_message") if t_final else None,
        }
        counts["turns_changed"] += upsert_turn(db, row)

    # 4. Upsert tool_calls.
    classes = tool_classes()
    for tc in delta.get("tool_calls") or ():
        mid = tc["message_id"]
        call_id = tc["call_id"]
        raw_input = tc.get("input")
        stored_input = capped(raw_input)
        started_ms = tc.get("started_at")
        ended_ms = tc.get("ended_at")
        notice_ms = tc.get("notice_at")
        tc_final = 1 if tc.get("is_final") else 0
        wk, wo = waits_of(tc["tool"], stored_input)
        row = {
            "id": f"opencode:{sid}:{call_id}",
            "session_id": sid,
            "call_id": call_id,
            "call_row": f"opencode:{mid}",
            "tool": tc["tool"],
            "input": stored_input,
            "started_at": (started_ms / 1000.0) if isinstance(started_ms, (int, float)) else None,
            "ended_at": (ended_ms / 1000.0) if isinstance(ended_ms, (int, float)) else None,
            "background": tc.get("background", 0),
            "run_id": tc.get("run_id"),
            "notice_at": (notice_ms / 1000.0) if isinstance(notice_ms, (int, float)) else None,
            "class": class_of(tc["tool"], stored_input, classes.version),
            "class_rules": classes.version,
            "edited_paths": edited_paths(tc["tool"], raw_input),
            "exit_status": tc.get("exit_status"),
            "exit_code": tc.get("exit_code"),
            "source": "opencode",
            "waits_on_kind": wk,
            "waits_on": wo,
            "message_id": mid,
            "is_final": tc_final,
            "order_closed": tc_final,
            "final_reason": ("purged" if is_purged else "tool_settled") if tc_final else None,
        }
        counts["tool_calls_changed"] += upsert_tool_call(db, row)

    # 5. Record pre-HTTP provider.auth failures (credential not known) from OpenCode message API records.
    auth_messages: list[dict[str, Any]] = []
    for call in delta.get("calls") or ():
        if call.get("error"):
            auth_messages.append(
                {
                    "id": call["message_id"],
                    "type": call["kind"],
                    "time": {"created": call.get("created_at")},
                    "error": call["error"],
                    "model": {"id": call.get("model")} if call.get("model") else None,
                }
            )
    for idle in delta.get("idle_events") or ():
        if idle.get("error"):
            auth_messages.append(
                {
                    "id": idle["id"],
                    "type": "idle",
                    "outcome": idle.get("outcome"),
                    "time": {"created": idle.get("created_at")},
                    "error": idle["error"],
                }
            )
    if auth_messages:
        counts["unscoped_auth"] += record_unscoped_authorizations(db, auth_messages)

    # 6. Advance read mark and O(1) fold_anchor_id in the SAME transaction.
    db.execute(
        """UPDATE ingest_sessions
           SET fork_checked=?, fork_created_at=?, mark_message_id=?, mark_cursor_next=?, fold_anchor_id=?
           WHERE session_id=?""",
        (
            1 if delta.get("fork_checked") else 0,
            delta.get("fork_created_at"),
            delta.get("mark_message_id"),
            delta.get("mark_cursor_next"),
            delta.get("fold_anchor_id"),
            sid,
        ),
    )
    return counts


# @beacon[
#   id=usage-db-sources@ingest_opencode,
#   slice_labels=opc-basic,opc-stores,opc-usage-store,
#   kind=ast,
#   comment=Ingests unsettled OpenCode sessions exclusively via opencode_records.read_usage_delta (both calls accounting and turns/tool_calls), committing rows and marks atomically per session and emitting an act-2 notice on deep revert past fold_anchor_id.,
# ]
def ingest_opencode(db, room, *, request=None, mail_send=None, limit: int = opencode_records.DEFAULT_PAGE_LIMIT) -> dict:
    """Ingest all unsettled OpenCode sessions in ingest_sessions via opencode_records.read_usage_delta."""
    sessions = db.execute(
        """SELECT session_id, fork_checked, fork_created_at, mark_message_id, mark_cursor_next, fold_anchor_id
           FROM ingest_sessions
           WHERE engine='opencode' AND settled_at IS NULL
           ORDER BY discovered_at, session_id"""
    ).fetchall()
    totals = Counter()
    errors: list[dict[str, str]] = []
    notices: list[dict[str, Any]] = []

    for row in sessions:
        sid = row["session_id"]
        open_assistant = [
            r[0]
            for r in db.execute(
                "SELECT DISTINCT message_id FROM calls WHERE session_id=? AND call_kind='assistant' "
                "AND (is_final=0 OR order_closed=0) AND message_id IS NOT NULL",
                (sid,),
            )
        ]
        open_compaction = [
            r[0]
            for r in db.execute(
                "SELECT DISTINCT message_id FROM calls WHERE session_id=? AND call_kind='compaction' "
                "AND (is_final=0 OR order_closed=0) AND message_id IS NOT NULL",
                (sid,),
            )
        ]
        open_detail = [
            r[0]
            for r in db.execute(
                "SELECT DISTINCT message_id FROM turns WHERE session_id=? AND (is_final=0 OR order_closed=0) AND message_id IS NOT NULL "
                "UNION "
                "SELECT DISTINCT message_id FROM tool_calls WHERE session_id=? AND (is_final=0 OR order_closed=0) AND message_id IS NOT NULL",
                (sid, sid),
            )
        ]
        try:
            purged = _is_purged(room, sid)
            delta = opencode_records.read_usage_delta(
                sid,
                mark_message_id=row["mark_message_id"],
                mark_cursor_next=row["mark_cursor_next"],
                fold_anchor_id=row["fold_anchor_id"],
                fork_created_at=row["fork_created_at"],
                fork_checked=bool(row["fork_checked"]),
                open_assistant_ids=open_assistant,
                open_compaction_ids=open_compaction,
                open_detail_ids=open_detail,
                is_purged=purged,
                request=request,
                limit=limit,
            )
            r11_rows = _r11_chatgpt_accounts(room, sid)
            with db:
                applied = _apply_opencode_delta(db, sid, delta, is_purged=purged, r11_rows=r11_rows)
            totals.update(applied)
            totals["sessions"] += 1
            totals["http_calls"] += delta.get("http_calls", 0)
            if delta.get("deep_revert_notice") is not None:
                notices.append(_emit_deep_revert_notice(delta["deep_revert_notice"], mail_send=mail_send))
        except Exception as exc:  # noqa: BLE001 — failed read names error and leaves mark untouched
            errors.append({"session_id": sid, "error": f"{type(exc).__name__}: {exc}"})

    return {
        "sessions": totals["sessions"],
        "calls": totals["calls"],
        "calls_changed": totals["calls_changed"],
        "turns_changed": totals["turns_changed"],
        "tool_calls_changed": totals["tool_calls_changed"],
        "http_calls": totals["http_calls"],
        "unscoped_auth": totals["unscoped_auth"],
        "notices": notices,
        "errors": errors,
    }


# ------------------------------------------------------------------------------------------------ exact response_id tap ingest


def _tap_observed_at(row: dict) -> float | None:
    value = row.get("time")
    if isinstance(value, str) and value:
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    at = row.get("observed_at_ms")
    if isinstance(at, (int, float)) and at > 0:
        return at / 1000.0
    return None


def _ingest_tap_file(db, path: Path, since: float, diagnostics: Counter) -> None:
    st = path.stat()
    old = _tap_cursor_get(db, path)
    cursor = old.get("offset", 0)
    if (
        old.get("inode") != st.st_ino
        or cursor > st.st_size
        or since < old.get("since", since)
        or old.get("schema") != 3
    ):
        cursor = 0
    with path.open("rb") as stream:
        stream.seek(cursor)
        while stream.tell() < st.st_size:
            begin = stream.tell()
            line = stream.readline(st.st_size - begin)
            if not line.endswith(b"\n"):
                stream.seek(begin)
                break
            try:
                row = json.loads(line)
                if not isinstance(row, dict):
                    raise ValueError("tap line is not an object")
                at = _tap_observed_at(row)
                if at is None:
                    raise ValueError("missing tap timestamp")
            except (ValueError, KeyError, TypeError):
                diagnostics["malformed_lines"] += 1
                continue
            sid = row.get("session") or row.get("session_id")
            payload = {
                k: row.get(k)
                for k in (
                    "session", "model", "response_id", "response_service_tier", "usage", "ms",
                    "status", "call_id", "agent", "kind", "reasoning", "response_model", "event_counts",
                )
            }
            payload["session"] = sid
            rid = row.get("response_id")
            identity = "response:" + rid if rid else hashlib.sha256(line).hexdigest()
            db.execute(
                """INSERT INTO tap_observations
                   (id, session_id, timestamp, response_id, service_tier, model, payload, matched_call, match_kind)
                   VALUES (?,?,?,?,?,?,?,NULL,'unmatched')
                   ON CONFLICT(id) DO UPDATE SET
                     payload=excluded.payload, service_tier=excluded.service_tier""",
                (identity, sid, at, rid, row.get("response_service_tier"), row.get("model"), json.dumps(payload)),
            )
            diagnostics["observations"] += 1
        cursor = stream.tell()
    _tap_cursor_put(db, path, offset=cursor, inode=st.st_ino, since=min(since, old.get("since", since)), schema=3)


# @beacon[
#   id=usage-db-sources@ingest_tap,
#   slice_labels=opc-basic,opc-usage-store,
#   kind=ast,
#   comment=Ingests strictly dated tap files from tap_state byte cursors and joins solely by exact calls.response_id = tap.response_id (zero timestamp-window join; unmatched taps stay unjoined; undated files warned not ingested).,
# ]
def ingest_tap(db, path: Path | str, since: float, until: float) -> dict:
    """Drain dated tap files via tap_state cursors and join strictly by exact response_id."""
    warnings = [f"undated tap file ignored: {p}" for p in undated_tap_files(path)]
    paths = tap_files(path)
    if not paths:
        out: dict[str, Any] = {"status": "Usage tap is unavailable"}
        if warnings:
            out["warnings"] = warnings
        return out
    diagnostics = Counter()
    for file_path in paths:
        _ingest_tap_file(db, file_path, since, diagnostics)
    diagnostics["files"] = len(paths)

    observations = db.execute(
        "SELECT * FROM tap_observations WHERE timestamp<? AND (match_kind IS NULL OR match_kind='unmatched')",
        (until,),
    ).fetchall()
    for row in observations:
        rid = row["response_id"]
        if not rid:
            continue
        candidates = db.execute(
            "SELECT id FROM calls WHERE response_id=? AND source='opencode'",
            (rid,),
        ).fetchall()
        if len(candidates) == 1:
            cid = candidates[0][0]
            db.execute(
                "UPDATE calls SET response_id=coalesce(response_id,?), service_tier=coalesce(?,service_tier) WHERE id=?",
                (rid, row["service_tier"], cid),
            )
            db.execute(
                "UPDATE tap_observations SET matched_call=?, match_kind='native' WHERE id=?",
                (cid, row["id"]),
            )
            diagnostics["matched"] += 1
    result = dict(diagnostics)
    result["unmatched"] = unmatched_tap_count(db)
    if warnings:
        result["warnings"] = warnings
    return result
