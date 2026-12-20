#!/usr/bin/env python3
"""oc.sh posture: Room records, provider readings, and recorded spend display.

    oc.sh posture                              # direct provider meters, Room programs/queue/holds/spikes, 6h spend, drift
    oc.sh posture --json                       # the same as JSON
    oc.sh posture --at 2026-11-18T05:00:19Z    # replay recorded calls before a past UTC moment (no live meter reads)
    oc.sh posture --queue-file PATH            # a saved normalized queue JSON (tests, replays; - for stdin)

Posture assembly writes no allocator state or usage spend:
- Queue, active holds, spikes, program lifecycle/pause/shows, and session roles come from Room (`engine.sqlite3`).
- Usage spend comes from `usage.sqlite` opened strictly read-only (`?mode=ro`), as recorded with zero projections.
- Claude meters use F1 `oc_usage.claude_accounts_usage`, including native auth and the bound reader's
  shared 60 s memo per exact token on the real network path, including failed bound reads.
  Registered built-in provider readers supply the other meters (or `not_known` naming the failure).
  Provider-owned credential and memo effects are separate from posture's record assembly.
  Selected logins come directly from `Room.login_selection()`
  (Claude) and live `chatgpt_accounts.opencode_active()` matched to `chatgpt-accounts.json` (ChatGPT), or
  `not known` on replay or failure.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sqlite3
import sys
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from allocator_providers import call_families, meter_families  # noqa: E402

QUEUE_PAGE = "[ap:153CP4]"
DEFAULT_PROGRAM_LIMIT = 15
SPEND_WINDOW = 6 * 3600
DEFAULT_USAGE_DB = Path.home() / ".local/state/opencode-companion/usage.sqlite"
_AP_HANDLE_RE = re.compile(r"^\[ap:[A-Za-z0-9]+\]$", re.I)
_BUILTIN_METER_MODULES = (
    "oc_usage_kimi",
    "oc_usage_zai",
    "oc_usage_go",
    "oc_usage_grok",
    "oc_usage_openrouter",
    "oc_usage_ollama",
    "oc_usage_opendesign",
    "oc_usage_cmdcode",
    "oc_usage_neon",
)


# ----------------------------------------------------------------------------- small helpers

def iso(ts: float | None) -> str | None:
    return None if ts is None else datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def hm(ts: float | None) -> str:
    return "—" if ts is None else datetime.fromtimestamp(ts, timezone.utc).strftime("%m-%d %H:%M")


def parse_moment(value) -> float | None:
    """An ISO moment or `YYYY-MM-DD HH:MM UTC`, as UTC epoch seconds."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValueError(f"invalid timestamp: {value!r}")
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, datetime):
        moment = value
    else:
        text = str(value).strip()
        text = re.sub(r"\s*UTC$", "", text).replace(" ", "T")
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        moment = datetime.fromisoformat(text)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.timestamp()


def _rows(conn: sqlite3.Connection, sql: str, args=()) -> list[dict]:
    cursor = conn.execute(sql, args)
    names = [d[0] for d in cursor.description]
    return [dict(zip(names, row)) for row in cursor.fetchall()]


def r1(value):
    return None if value is None else round(float(value), 1)


def r2(value):
    return None if value is None else round(float(value), 2)


# ----------------------------------------------------------------------------- Room reads (loud, zero defaults)

def _answer_error(answer) -> str:
    """The one line a failed Room answer carries."""
    if not isinstance(answer, dict):
        return "no answer"
    error = answer.get("error")
    if isinstance(error, dict):
        return str(error.get("message") or error.get("code") or "unknown coverage")
    return str(error) if error else "unknown coverage"


def _error_code(answer) -> str | None:
    if not isinstance(answer, dict):
        return None
    error = answer.get("error")
    if isinstance(error, dict) and error.get("code"):
        return str(error["code"])
    code = answer.get("code")
    return str(code) if code else None


def _require_room_ok(answer, *, context: str) -> dict:
    if not isinstance(answer, dict) or answer.get("error") or answer.get("ok") is False:
        raise RuntimeError(f"{context}: {_answer_error(answer)}")
    return answer


def _alloc_items(answer, *, context: str = "allocator queue unreadable") -> list[dict]:
    """One Room answer's rows; refuses loudly on any Room error envelope."""
    checked = _require_room_ok(answer, context=context)
    data = checked.get("data") if isinstance(checked.get("data"), dict) else {}
    items = data.get("items") if isinstance(data.get("items"), list) else checked.get("items")
    if items is None:
        return []
    return [row for row in items if isinstance(row, dict)]


def _release_text(hold: dict | None) -> str | None:
    """A typed hold's one-line release reading from its stored release_kind (no default)."""
    if not hold:
        return None
    kind = hold.get("release_kind")
    if not kind:
        return None
    if kind == "manual":
        return "dan"
    if kind == "sealed":
        return " ".join(["sealed", *(str(b) for b in hold.get("blockers") or ())])
    if kind == "at":
        return f"at {iso(hold.get('release_at'))}"
    return str(kind)


def _open_room():
    from engine.room import Room
    return Room.open()


# @beacon[
#   id=oc-posture@read_queue_from_room,
#   slice_labels=opc-allocator-agent,opc-allocator,
#   kind=ast,
#   comment=Reads the committed allocator queue, active holds and spikes from Room (engine.sqlite3) with zero swallows and zero class/care/release defaults; projects hold owner_seat and created_by and raises RuntimeError on any Room open failure or error envelope.,
# ]
def read_queue_from_room(*, room=None) -> tuple[dict, str, None]:
    """Read the committed queue, active holds, and spikes from Room; refuses loudly on any error."""
    source = "engine.sqlite3"
    owned = room is None
    if owned:
        try:
            room = _open_room()
        except Exception as exc:
            raise RuntimeError(f"allocator queue unreadable: {' '.join(str(exc).split())[:200]}") from exc
    try:
        try:
            queue = room.allocator_queue()
            holds = room.allocator_holds(active_only=True)
            spikes = room.allocator_spikes(active_only=False)
        except Exception as exc:
            raise RuntimeError(f"allocator queue unreadable: {' '.join(str(exc).split())[:200]}") from exc
    finally:
        if owned:
            room.store.close()
    queue_rows = _alloc_items(queue, context="allocator queue unreadable")
    hold_rows = _alloc_items(holds, context="allocator queue unreadable")
    spike_src = _alloc_items(spikes, context="allocator queue unreadable")

    active: dict[str, dict] = {}
    for row in hold_rows:
        for key in (row.get("program"), row.get("queue_key")):
            if key:
                active.setdefault(str(key), row)

    entries = []
    for rank, row in enumerate(queue_rows, start=1):
        program = row.get("program") or row.get("queue_key")
        hold = active.get(str(program)) if program else None
        if hold is None and row.get("queue_key"):
            hold = active.get(str(row["queue_key"]))
        blockers = [str(b) for b in (hold or {}).get("blockers") or ()]
        entries.append({
            **row,
            "rank": rank,
            "program": program,
            "queue_key": row.get("queue_key"),
            "words": str(row.get("words") or ""),
            "class": row.get("class"),
            "care": row.get("care"),
            "note": row.get("note"),
            "unlined": None if row.get("unlined") is None else bool(row["unlined"]),
            "held": hold is not None,
            "hold_state": (hold or {}).get("state"),
            "hold": (hold or {}).get("reason_text"),
            "held_at": (hold or {}).get("held_at"),
            "release_kind": (hold or {}).get("release_kind"),
            "release_at": (hold or {}).get("release_at"),
            "owner_seat": (hold or {}).get("owner_seat"),
            "created_by": (hold or {}).get("created_by"),
            "blockers": blockers,
            "blocker_programs": blockers,
            "release": _release_text(hold),
        })

    spike_rows = [
        {
            "spike_id": row.get("spike_id"),
            "state": row.get("state"),
            "starts_at": row.get("starts_at"),
            "from": iso(row.get("starts_at")),
            "release_by": row.get("release_by"),
            "pace": row.get("pace"),
            "programs": list(row.get("programs") or ()),
            "for": list(row.get("programs") or ()),
            "families": list(row.get("families") or ()),
            "on": list(row.get("families") or ()),
            "note": row.get("note"),
            "why": row.get("note"),
        }
        for row in spike_src
    ]
    return {"entries": entries, "spikes": spike_rows, "warnings": []}, source, None


def _queue_from_json(path: str) -> tuple[dict, str, None]:
    """Read a saved normalized queue JSON for replay or tests; fails loudly on read or format errors."""
    from oc_common import read_text_source
    try:
        text = read_text_source(path, strip=False, allow_empty=True)
    except (OSError, UnicodeError, SystemExit) as exc:
        raise RuntimeError(f"queue file unreadable ({path}): {' '.join(str(exc).split())[:200]}") from exc
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise RuntimeError(f"queue file is not JSON ({path}): {' '.join(str(exc).split())[:200]}") from exc
    if not isinstance(data, dict):
        raise RuntimeError(f"queue file is not a JSON object ({path})")
    entries = data.get("entries") if isinstance(data.get("entries"), list) else []
    spikes = data.get("spikes") if isinstance(data.get("spikes"), list) else []
    return (
        {
            "entries": [row for row in entries if isinstance(row, dict)],
            "spikes": [row for row in spikes if isinstance(row, dict)],
            "warnings": [str(w) for w in data.get("warnings") or ()],
        },
        path,
        None,
    )


def read_programs_from_room(*, room=None) -> dict[str, dict]:
    """Page Room.programs(include_sealed=True) with zero swallows; returns {id: projected_row}."""
    owned = room is None
    if owned:
        try:
            room = _open_room()
        except Exception as exc:
            raise RuntimeError(f"Room.programs unreadable: {' '.join(str(exc).split())[:200]}") from exc
    programs: dict[str, dict] = {}
    cursor = None
    try:
        while True:
            try:
                page = room.programs(include_sealed=True, limit=200, cursor=cursor)
            except Exception as exc:
                raise RuntimeError(f"Room.programs unreadable: {' '.join(str(exc).split())[:200]}") from exc
            checked = _require_room_ok(page, context="Room.programs unreadable")
            items = checked.get("items")
            if items is None and isinstance(checked.get("data"), dict):
                items = checked["data"].get("items")
            for row in items or ():
                if not isinstance(row, dict) or not row.get("id"):
                    continue
                pid = str(row["id"])
                programs[pid] = {
                    "id": pid,
                    "kind": row.get("kind"),
                    "title": row.get("title"),
                    "lifecycle": row.get("lifecycle"),
                    "paused_until": row.get("paused_until"),
                    "shows": row.get("shows"),
                    "lead": row.get("lead"),
                    "lead_state": row.get("lead_state"),
                    "lifecycle_not_recorded": row.get("lifecycle_not_recorded"),
                }
            if not checked.get("has_more"):
                break
            cursor = checked.get("next_cursor")
            if cursor is None:
                raise RuntimeError("Room.programs unreadable: has_more set without next_cursor")
    finally:
        if owned:
            room.store.close()
    return programs


def _pause_state(program_row: dict | None, now: float) -> bool | str:
    """First-class pause state from Room.program's paused_until; unreadable is 'unknown', never False."""
    if not isinstance(program_row, dict) or "paused_until" not in program_row:
        return "unknown"
    value = program_row["paused_until"]
    if value is None:
        return False
    if isinstance(value, bool):
        return "unknown"
    if isinstance(value, (int, float)):
        numeric = float(value)
        return (numeric > now) if math.isfinite(numeric) else "unknown"
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return "unknown"
        if text.lower() == "forever":
            return True
        try:
            numeric = float(text)
        except ValueError:
            numeric = None
        if numeric is not None:
            return (numeric > now) if math.isfinite(numeric) else "unknown"
        iso_text = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
        try:
            moment = datetime.fromisoformat(iso_text)
        except ValueError:
            return "unknown"
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return moment.timestamp() > now
    return "unknown"


def _blocker_lifecycle(blocker: str, room_programs: dict[str, dict], *, room=None) -> str | None:
    """Read one hold blocker's Room lifecycle without judging release."""
    if blocker in room_programs:
        return room_programs[blocker].get("lifecycle")
    if room is None:
        return "not_found"
    try:
        ans = room.program(blocker, live=False)
    except Exception as exc:
        raise RuntimeError(f"Room.program({blocker}) unreadable: {' '.join(str(exc).split())[:200]}") from exc
    if not isinstance(ans, dict):
        raise RuntimeError(f"Room.program({blocker}) unreadable: no answer")
    if ans.get("error") or ans.get("ok") is False:
        if _error_code(ans) == "not_found":
            return "not_found"
        raise RuntimeError(f"Room.program({blocker}) unreadable: {_answer_error(ans)}")
    data = ans.get("data") if isinstance(ans.get("data"), dict) else {}
    return data.get("lifecycle")


# ----------------------------------------------------------------------------- spend (recorded only, read-only SQLite)

# @beacon[
#   id=oc-posture@outside_lane,
#   slice_labels=opc-allocator-agent,opc-data-map,
#   kind=ast,
#   comment=Label non-program spend strictly from its recorded program_root prefix (manager:, job:manager:, lane:, job:manager-label:, else other) without metadata inspection.,
# ]
def outside_lane(root) -> str:
    text = str(root or "").strip()
    if text.startswith("manager:"):
        return "Managers"
    if text.startswith("job:manager:"):
        return "forks"
    if text.startswith("lane:"):
        lane = text.removeprefix("lane:").strip()
        if lane:
            return lane
    if text.startswith("job:manager-label:"):
        return "Manager jobs"
    return "other"


def spend_family(provider, *, split_other=False) -> str:
    return call_families().get(provider) or (f"provider:{provider}" if split_other and provider else "other")


def open_usage_db_ro(db_path: str | Path) -> sqlite3.Connection:
    """Open usage.sqlite strictly read-only (?mode=ro, uri=True); never reopens writable."""
    path = Path(db_path).expanduser().resolve()
    return sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=60)


# @beacon[
#   id=oc-posture@read_spend,
#   slice_labels=opc-allocator-agent,opc-boom,
#   kind=ast,
#   comment=Read recorded calls or per-session rollups in [start, end) from a read-only usage.sqlite connection with recorded columns only (zero p.kind, zero session metadata, zero session_rows join, zero OperationalError fallback).,
# ]
def read_spend(conn: sqlite3.Connection, start: float, end: float, *, by_session: bool = False) -> list[dict]:
    """Read recorded calls or session rollups in [start, end); SQLite errors propagate loudly."""
    calls = "calls c"
    extra = ""
    bounds = "WHERE c.timestamp>=? AND c.timestamp<?"
    if by_session:
        calls = (
            "(SELECT session_id, provider, billing_account, max(timestamp) AS timestamp, "
            "sum(api_proxy_usd) AS api_proxy_usd, sum(glm_credits) AS glm_credits, count(*) AS calls, "
            "count(CASE WHEN api_proxy_usd IS NULL AND glm_credits IS NULL THEN 1 END) AS unpriced_calls "
            "FROM calls WHERE timestamp>=? AND timestamp<? GROUP BY session_id, provider, billing_account) c"
        )
        extra = ", c.glm_credits, c.calls, c.unpriced_calls, s.stamp_launcher"
        bounds = "ORDER BY c.session_id, c.provider, c.billing_account"
    sql = (
        "SELECT c.session_id, c.timestamp, c.provider, c.billing_account, c.api_proxy_usd, "
        f"s.program_root, s.stamp_program, s.seat_role, p.name AS program_name{extra} "
        f"FROM {calls} "
        "LEFT JOIN sessions s ON s.id=c.session_id "
        "LEFT JOIN programs p ON p.id=s.program_root "
        + bounds
    )
    return _rows(conn, sql, (start, end))


def _recorded_program(call: dict) -> str | None:
    for candidate in (call.get("program_root"), call.get("stamp_program")):
        if isinstance(candidate, str):
            text = candidate.strip()
            if _AP_HANDLE_RE.match(text):
                return text
    return None


def _resolve_session_roles(
    session_ids: set[str],
    *,
    room=None,
    session_roles: dict[str, str | None] | None = None,
) -> dict[str, str]:
    """Resolve each session_id's role strictly from Room.session(sid, live=False) or injected map."""
    resolved: dict[str, str] = {}
    if not session_ids:
        return resolved
    if session_roles is not None:
        for sid in session_ids:
            raw = session_roles.get(sid)
            resolved[sid] = raw.strip() if isinstance(raw, str) and raw.strip() else "not recorded"
        return resolved
    owned = room is None
    if owned:
        try:
            room = _open_room()
        except Exception as exc:
            raise RuntimeError(f"Room.session unreadable: {' '.join(str(exc).split())[:200]}") from exc
    try:
        for sid in sorted(session_ids):
            try:
                ans = room.session(sid, live=False)
            except Exception as exc:
                raise RuntimeError(f"Room.session({sid}) unreadable: {' '.join(str(exc).split())[:200]}") from exc
            if not isinstance(ans, dict):
                raise RuntimeError(f"Room.session({sid}) unreadable: no answer")
            if ans.get("error") or ans.get("ok") is False:
                if _error_code(ans) == "not_found":
                    resolved[sid] = "not recorded"
                    continue
                raise RuntimeError(f"Room.session({sid}) unreadable: {_answer_error(ans)}")
            data = ans.get("data") if isinstance(ans.get("data"), dict) else {}
            raw = data.get("role")
            resolved[sid] = raw.strip() if isinstance(raw, str) and raw.strip() else "not recorded"
    finally:
        if owned:
            room.store.close()
    return resolved


def aggregate_spend(
    calls: list[dict],
    *,
    room=None,
    session_roles: dict[str, str | None] | None = None,
) -> dict:
    """Sum recorded api_proxy_usd and call counts by (program, family, Room role) and outside lanes."""
    totals: dict[str, float] = {}
    programs: dict[str, dict] = {}
    outside: dict[str, dict[str, dict]] = {}

    program_calls: list[tuple[dict, str, str, float]] = []
    session_ids: set[str] = set()
    for call in calls:
        family = spend_family(call.get("provider"))
        usd = float(call.get("api_proxy_usd") or 0.0)
        totals[family] = totals.get(family, 0.0) + usd
        program = _recorded_program(call)
        if not program:
            lane = outside_lane(call.get("program_root"))
            bucket = outside.setdefault(family, {}).setdefault(lane, {"usd": 0.0, "calls": 0})
            bucket["usd"] += usd
            bucket["calls"] += 1
            continue
        program_calls.append((call, family, program, usd))
        sid = call.get("session_id")
        if isinstance(sid, str) and sid:
            session_ids.add(sid)

    roles_map = _resolve_session_roles(session_ids, room=room, session_roles=session_roles)

    for call, family, program, usd in program_calls:
        entry = programs.setdefault(
            program,
            {"program": program, "name": call.get("program_name"), "last_call": None, "families": {}},
        )
        ts = call.get("timestamp")
        if isinstance(ts, (int, float)) and not isinstance(ts, bool):
            entry["last_call"] = ts if entry["last_call"] is None else max(entry["last_call"], ts)
        fam = entry["families"].setdefault(family, {"usd": 0.0, "calls": 0, "roles": {}})
        fam["usd"] += usd
        fam["calls"] += 1
        sid = call.get("session_id")
        role = roles_map.get(sid, "not recorded") if isinstance(sid, str) and sid else "not recorded"
        role_row = fam["roles"].setdefault(role, {"usd": 0.0, "calls": 0, "sessions": set()})
        role_row["usd"] += usd
        role_row["calls"] += 1
        if isinstance(sid, str) and sid:
            role_row["sessions"].add(sid)

    for entry in programs.values():
        for fam in entry["families"].values():
            for role_row in fam["roles"].values():
                role_row["sessions"] = len(role_row["sessions"])

    lanes = {
        family: {lane: dict(info) for lane, info in sorted(by_lane.items())}
        for family, by_lane in sorted(outside.items())
    }
    return {"programs": programs, "outside": lanes, "usd": totals}


# ----------------------------------------------------------------------------- direct provider meters & selected logins

def _normalize_claude_windows(windows) -> list[dict]:
    out: list[dict] = []
    for win in windows or ():
        if not isinstance(win, dict):
            continue
        row = dict(win)
        if row.get("percent_used") is None and row.get("percent") is not None:
            row["percent_used"] = row["percent"]
        if not row.get("id"):
            row["id"] = row.get("label") or row.get("kind")
        out.append(row)
    return out


def _read_claude_meters(
    *,
    room=None,
    now: float | None = None,
    registry_path: str | Path | None = None,
    fetch=None,
    auth_runner=None,
) -> list[dict]:
    """Read enrolled Claude accounts via F1, with separate native auth and its bound reader's shared 60 s memo."""
    import oc_usage

    try:
        rows = oc_usage.claude_accounts_usage(
            fetch=fetch,
            now=now,
            registry_path=Path(registry_path) if registry_path is not None else None,
            room=room,
            auth_runner=auth_runner,
        )
    except Exception as exc:
        return [{
            "provider": "claude",
            "family": "claude",
            "status": "not_known",
            "ok": False,
            "error": f"{type(exc).__name__}: {exc}",
            "windows": [],
            "balances": [],
        }]
    if not rows:
        return [{
            "provider": "claude",
            "family": "claude",
            "status": "not_known",
            "ok": False,
            "error": "no enrolled Claude accounts",
            "windows": [],
            "balances": [],
        }]
    readings: list[dict] = []
    for item in rows:
        if not isinstance(item, dict):
            continue
        label = item.get("label")
        raw = item.get("reading") if isinstance(item.get("reading"), dict) else {}
        account = dict(raw["account"]) if isinstance(raw.get("account"), dict) else {
            "label": label,
            "active": item.get("selected"),
        }
        if account.get("label") is None and label is not None:
            account["label"] = label
        windows = _normalize_claude_windows(raw.get("windows"))
        if raw.get("ok") is True:
            readings.append({
                "provider": "claude",
                "family": "claude",
                "status": "ok",
                "ok": True,
                "account": account,
                "source": raw.get("source"),
                "observed_at": raw.get("observed_at"),
                "error": None,
                "windows": windows,
                "balances": [],
                "provider_data": {
                    k: raw[k]
                    for k in ("plan", "extra_usage", "extra_usage_enabled", "opus_separate", "metrics")
                    if k in raw
                },
                "notes": list(raw.get("notes") or ()),
            })
        else:
            status = str(raw.get("status") or item.get("status") or "not_known")
            err = raw.get("error") or status or "Claude usage read failed"
            readings.append({
                "provider": "claude",
                "family": "claude",
                "status": status,
                "ok": False,
                "account": account,
                "source": raw.get("source"),
                "observed_at": raw.get("observed_at"),
                "error": str(err),
                "windows": windows,
                "balances": [],
                "provider_data": {
                    k: raw[k]
                    for k in ("needs_login", "not_enrolled")
                    if k in raw
                },
                "notes": list(raw.get("notes") or ()),
            })
    return readings


def _read_selected_claude(*, room=None) -> str:
    """Read selected Claude login strictly from Room.login_selection()."""
    owned = room is None
    if owned:
        try:
            room = _open_room()
        except Exception as exc:
            return f"not known ({type(exc).__name__}: {' '.join(str(exc).split())[:200]})"
    try:
        try:
            ans = room.login_selection()
        except Exception as exc:
            return f"not known ({type(exc).__name__}: {' '.join(str(exc).split())[:200]})"
    finally:
        if owned:
            room.store.close()
    if not isinstance(ans, dict) or ans.get("error") or ans.get("ok") is False:
        return f"not known ({_answer_error(ans)})"
    data = ans.get("data")
    if data is None:
        return "not known (unrecorded)"
    if not isinstance(data, dict):
        return "not known (invalid login_selection payload)"
    label = data.get("label") if isinstance(data.get("label"), str) and data.get("label").strip() else None
    identity = data.get("identity") if isinstance(data.get("identity"), str) and data.get("identity").strip() else None
    if label and identity and identity != label:
        return f"{label} ({identity})"
    if label:
        return label
    if identity:
        return identity
    return "not known (empty login_selection row)"


def _read_selected_chatgpt(*, registry_path: str | Path | None = None, get=None) -> str:
    """Read live active OpenAI credential via chatgpt_accounts.opencode_active() matched to chatgpt-accounts.json."""
    import chatgpt_accounts

    try:
        active = chatgpt_accounts.opencode_active(get=get)
    except Exception as exc:
        return f"not known ({type(exc).__name__}: {' '.join(str(exc).split())[:200]})"
    if not isinstance(active, dict) or not active.get("known"):
        raw_detail = (
            active.get("detail")
            if isinstance(active, dict) and active.get("detail")
            else "active OpenAI credential unavailable"
        )
        detail = str(raw_detail).removeprefix("not_known: ").strip()
        return f"not known ({detail})"
    cred_id = active.get("credential_id")
    try:
        registry = chatgpt_accounts.load_registry(registry_path)
    except chatgpt_accounts.RegistryError as exc:
        return f"{cred_id} (registry: {exc.public_detail})"
    except Exception as exc:
        return f"{cred_id} (registry: {type(exc).__name__})"
    bound = chatgpt_accounts.active_binding(registry, active)
    if bound.get("label"):
        return f"{bound['label']} ({cred_id})"
    return f"{cred_id} (unmapped)"


def read_selected_logins(
    *,
    room=None,
    chatgpt_registry_path: str | Path | None = None,
    chatgpt_get=None,
) -> dict[str, str]:
    """Read live selected logins strictly from their owners (Room.login_selection + chatgpt_accounts.opencode_active)."""
    return {
        "claude": _read_selected_claude(room=room),
        "chatgpt": _read_selected_chatgpt(registry_path=chatgpt_registry_path, get=chatgpt_get),
    }


def read_provider_meters(
    *,
    providers: list[str] | None = None,
    now: float | None = None,
    room=None,
    claude_registry_path: str | Path | None = None,
    claude_fetch=None,
    claude_auth_runner=None,
) -> list[dict]:
    """Read F1 Claude usage through its shared 60 s memo and the registered built-in provider meters at the act."""
    import oc_usage_api

    if providers is None and not oc_usage_api.PROVIDERS:
        for mod_name in _BUILTIN_METER_MODULES:
            __import__(mod_name)

    names = list(providers) if providers is not None else oc_usage_api.active_providers()
    meters = meter_families()
    readings: list[dict] = []
    if providers is None or "claude" in names:
        readings.extend(
            _read_claude_meters(
                room=room,
                now=now,
                registry_path=claude_registry_path,
                fetch=claude_fetch,
                auth_runner=claude_auth_runner,
            )
        )
    for name in names:
        if name == "claude":
            continue
        family = meters.get(name)
        try:
            raw = oc_usage_api.read_provider(name, now=now)
        except Exception as exc:
            readings.append({
                "provider": name,
                "family": family,
                "status": "not_known",
                "ok": False,
                "error": f"{type(exc).__name__}: {exc}",
                "windows": [],
                "balances": [],
            })
            continue
        if not isinstance(raw, dict) or raw.get("ok") is not True:
            err = (raw.get("error") if isinstance(raw, dict) else None) or (
                raw.get("status") if isinstance(raw, dict) else None
            ) or "provider read failed"
            readings.append({
                "provider": name,
                "family": family,
                "status": "not_known",
                "ok": False,
                "account": raw.get("account") if isinstance(raw, dict) else None,
                "source": raw.get("source") if isinstance(raw, dict) else None,
                "observed_at": raw.get("observed_at") if isinstance(raw, dict) else None,
                "error": str(err),
                "windows": list(raw.get("windows") or ()) if isinstance(raw, dict) else [],
                "balances": list(raw.get("balances") or ()) if isinstance(raw, dict) else [],
                "provider_data": dict(raw.get("provider_data") or {}) if isinstance(raw, dict) else {},
                "notes": list(raw.get("notes") or ()) if isinstance(raw, dict) else [],
            })
            continue
        readings.append({
            "provider": name,
            "family": family,
            "status": "ok",
            "ok": True,
            "account": raw.get("account"),
            "source": raw.get("source"),
            "observed_at": raw.get("observed_at"),
            "error": None,
            "windows": list(raw.get("windows") or ()),
            "balances": list(raw.get("balances") or ()),
            "provider_data": dict(raw.get("provider_data") or {}),
            "notes": list(raw.get("notes") or ()),
        })
    return readings


# ----------------------------------------------------------------------------- posture assembly

# @beacon[
#   id=oc-posture@build_posture,
#   slice_labels=opc-allocator-agent,opc-neon-usage,opc-allocator,
#   kind=ast,
#   comment=Assemble posture from Room records, read-only usage.sqlite spend, F1 Claude readings through the shared 60 s memo, registered provider meters and live ChatGPT selection; no allocator or usage-ledger writes in assembly, with provider-owned memo effects separate; computes no bands/proposals/runaways/hold releases, keeps absent queue rows and unreadable pauses explicit, omits live meters/selected-login reads on replay while retaining current Room facts, and emits drift only for stored contradictions.,
# ]
def build_posture(
    conn: sqlite3.Connection,
    *,
    now: float,
    replay: bool = False,
    queue: dict | None = None,
    queue_source: str = "engine.sqlite3",
    room=None,
    room_programs: dict[str, dict] | None = None,
    session_roles: dict[str, str | None] | None = None,
    provider_readings: list[dict] | None = None,
    claude_registry_path: str | Path | None = None,
    claude_fetch=None,
    claude_auth_runner=None,
    chatgpt_registry_path: str | Path | None = None,
    chatgpt_get=None,
) -> dict:
    """Assemble Room, spend, provider and selected-login values, retaining F1 Claude's shared 60 s memo boundary."""
    if queue is None:
        if queue_source == "none":
            queue = {"entries": [], "spikes": [], "warnings": []}
        else:
            queue, queue_source, _ = read_queue_from_room(room=room)
    entries = list(queue.get("entries") or ())
    warnings = list(queue.get("warnings") or ())

    if room_programs is None:
        room_programs = read_programs_from_room(room=room)

    if provider_readings is not None:
        meters = list(provider_readings)
    elif replay:
        meters = []
    else:
        meters = read_provider_meters(
            now=now,
            room=room,
            claude_registry_path=claude_registry_path,
            claude_fetch=claude_fetch,
            claude_auth_runner=claude_auth_runner,
        )

    if replay:
        selected = {"claude": "not known", "chatgpt": "not known"}
    else:
        selected = read_selected_logins(
            room=room,
            chatgpt_registry_path=chatgpt_registry_path,
            chatgpt_get=chatgpt_get,
        )

    calls = read_spend(conn, now - SPEND_WINDOW, now)
    spend = aggregate_spend(calls, room=room, session_roles=session_roles)

    spikes = [
        {
            "spike_id": raw.get("spike_id"),
            "state": raw.get("state"),
            "starts_at": raw.get("starts_at"),
            "from": raw.get("from") if raw.get("from") is not None else iso(raw.get("starts_at")),
            "release_by": raw.get("release_by"),
            "pace": raw.get("pace"),
            "programs": list(raw.get("programs") or raw.get("for") or ()),
            "families": list(raw.get("families") or raw.get("on") or ()),
            "note": raw.get("note") if raw.get("note") is not None else raw.get("why"),
        }
        for raw in queue.get("spikes") or ()
    ]

    listed_handles: set[str] = set()
    programs: list[dict] = []
    holds: list[dict] = []
    drift: list[str] = []

    for entry in entries:
        handle = entry.get("program") or entry.get("queue_key")
        if not handle:
            continue
        listed_handles.add(handle)
        prow = room_programs.get(handle)
        lifecycle = prow.get("lifecycle") if isinstance(prow, dict) else None
        paused = _pause_state(prow, now)
        hold_obj = None
        if entry.get("held"):
            raw_blockers = entry.get("blockers") or entry.get("blocker_programs") or ()
            blocker_rows = [
                {
                    "program": str(b),
                    "lifecycle": _blocker_lifecycle(str(b), room_programs, room=room),
                }
                for b in raw_blockers
            ]
            hold_obj = {
                "state": entry.get("hold_state"),
                "release_kind": entry.get("release_kind"),
                "release_at": entry.get("release_at"),
                "owner_seat": entry.get("owner_seat"),
                "created_by": entry.get("created_by"),
                "reason": entry.get("hold"),
                "held_at": entry.get("held_at"),
                "blockers": blocker_rows,
            }
            holds.append({"program": handle, **hold_obj})
        words = str(entry.get("words") or (prow.get("title") if isinstance(prow, dict) else "") or "")
        record = {
            "program": handle,
            "queue_key": entry.get("queue_key"),
            "rank": entry.get("rank"),
            "words": words,
            "listed": True,
            "queue_status": "recorded",
            "class": entry.get("class"),
            "care": entry.get("care"),
            "unlined": entry.get("unlined"),
            "note": entry.get("note"),
            "held": bool(entry.get("held")),
            "hold": hold_obj,
            "lifecycle": lifecycle,
            "paused_until": prow.get("paused_until") if isinstance(prow, dict) else None,
            "paused": paused,
            "shows": prow.get("shows") if isinstance(prow, dict) else None,
            "kind": prow.get("kind") if isinstance(prow, dict) else None,
            "title": prow.get("title") if isinstance(prow, dict) else None,
            "lead": prow.get("lead") if isinstance(prow, dict) else None,
            "spend": spend["programs"].get(handle),
        }
        programs.append(record)
        label = f"{words} {handle}".strip()
        if lifecycle == "sealed":
            drift.append(f"{label} is sealed in Room while still listed in allocator_queue")
        if hold_obj is not None and not str(hold_obj.get("reason") or "").strip():
            drift.append(f"{label}: active hold has no reason")

    unlisted_keys = sorted(
        (set(room_programs) | set(spend["programs"])) - listed_handles,
        key=lambda k: (
            -sum(f.get("usd") or 0.0 for f in (spend["programs"].get(k) or {}).get("families", {}).values()),
            k,
        ),
    )
    for handle in unlisted_keys:
        prow = room_programs.get(handle)
        item = spend["programs"].get(handle)
        words = str((prow.get("title") if isinstance(prow, dict) else None) or (item or {}).get("name") or "")
        programs.append({
            "program": handle,
            "queue_key": None,
            "rank": None,
            "words": words,
            "listed": False,
            "queue_status": "not recorded",
            "class": None,
            "care": None,
            "unlined": None,
            "note": None,
            "held": False,
            "hold": None,
            "lifecycle": prow.get("lifecycle") if isinstance(prow, dict) else None,
            "paused_until": prow.get("paused_until") if isinstance(prow, dict) else None,
            "paused": _pause_state(prow, now),
            "shows": prow.get("shows") if isinstance(prow, dict) else None,
            "kind": prow.get("kind") if isinstance(prow, dict) else None,
            "title": prow.get("title") if isinstance(prow, dict) else None,
            "lead": prow.get("lead") if isinstance(prow, dict) else None,
            "spend": item,
        })

    for spike in spikes:
        if spike.get("state") == "expired":
            target = spike.get("spike_id") or ", ".join(map(str, spike.get("programs") or ())) or "unknown"
            drift.append(f"spike {target}: stored state is expired")

    return {
        "schema": "oc-posture/1",
        "at": iso(now),
        "replay": replay,
        "providers": meters,
        "selected": selected,
        "spikes": spikes,
        "programs": programs,
        "holds": holds,
        "outside_programs": spend["outside"],
        "usd_by_family_h6": spend["usd"],
        "drift": drift,
        "queue": {"source": queue_source, "entries": len(entries)},
        "warnings": warnings,
    }


# ----------------------------------------------------------------------------- output

def _clean(value):
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if isinstance(item, float):
                out[key] = r2(item)
            elif key in ("resets_at", "last_call") and isinstance(item, (int, float)):
                out[key] = iso(item)
            else:
                out[key] = _clean(item)
        return out
    if isinstance(value, list):
        return [_clean(item) for item in value]
    if isinstance(value, float):
        return r2(value)
    return value


def _f(value, digits=1) -> str:
    return "—" if value is None else f"{value:.{digits}f}"


def _clip(text: str | None, limit: int) -> str:
    clean = " ".join(str(text or "").split())
    return clean if len(clean) <= limit else clean[: max(limit - 1, 1)].rstrip() + "…"


def _program_burn(program: dict) -> tuple[float, int]:
    fams = ((program.get("spend") or {}).get("families") or {}).values()
    return (sum(float(f.get("usd") or 0.0) for f in fams), sum(int(f.get("calls") or 0) for f in fams))


def _select_programs(
    programs: list[dict],
    *,
    show_all: bool,
    limit: int = DEFAULT_PROGRAM_LIMIT,
) -> tuple[list[dict], int]:
    """Keep listed, held, and Room-running programs plus the top `limit` 6h USD burners; cap the rest."""
    if show_all:
        return list(programs), 0
    scored = [(i, _program_burn(p)) for i, p in enumerate(programs)]
    top_burners = {
        i
        for i, score in sorted((x for x in scored if x[1] > (0.0, 0)), key=lambda x: x[1], reverse=True)[:limit]
    }
    shown = [
        p
        for i, p in enumerate(programs)
        if p.get("listed") or p.get("held") or p.get("shows") == "running" or i in top_burners
    ]
    return shown, len(programs) - len(shown)


def render(report: dict, *, show_all: bool = False) -> str:
    """Render first-class provider readings, selected logins, spikes, Room programs, spend, and drift."""
    from oc_common import cap_line

    out = [
        f"Posture · {report['at']} ({'replay: spend before this moment; current Room facts; no live meters' if report['replay'] else 'live'})"
    ]
    out.append("Providers:")
    if not report.get("providers"):
        out.append("  none (replay)" if report.get("replay") else "  none")
    for item in report.get("providers") or ():
        prov = item.get("provider") or "unknown"
        acct = (item.get("account") or {}).get("label") if isinstance(item.get("account"), dict) else None
        head = f"{prov}:{acct}" if acct else prov
        if item.get("status") != "ok":
            out.append(f"  {head} · {item.get('status') or 'not_known'} · {item.get('error') or 'not known'}")
            continue
        parts = []
        for win in item.get("windows") or ():
            used = win.get("percent_used") if win.get("percent_used") is not None else win.get("percent")
            reset = hm(win.get("resets_at")) if isinstance(win.get("resets_at"), (int, float)) else (win.get("resets_at") or "—")
            parts.append(f"{win.get('id') or win.get('label') or '?'}: {_f(used)}% used (resets {reset})")
        for bal in item.get("balances") or ():
            parts.append(f"{bal.get('id') or 'balance'}: ${_f(bal.get('remaining'), 2)} remaining")
        out.append(f"  {head} · ok" + (f" · {' · '.join(parts)}" if parts else ""))

    selected = report.get("selected") or {}
    out.append("Selected logins:")
    for family in ("claude", "chatgpt"):
        out.append(f"  {family}: {selected.get(family, 'not known')}")

    out.append("Spikes:" + ("" if report.get("spikes") else " none"))
    for spike in report.get("spikes") or ():
        targets = ", ".join(map(str, spike.get("programs") or ())) or "—"
        fams = ", ".join(map(str, spike.get("families") or ())) or "all"
        out.append(
            f"  {spike.get('spike_id') or '—'} · for {targets} · on {fams} · from {spike.get('from') or '—'}"
            f" · pace {spike.get('pace')} · release_by {iso(spike.get('release_by')) if isinstance(spike.get('release_by'), (int, float)) else (spike.get('release_by') or '—')}"
            f" · state {spike.get('state') or 'not recorded'}"
            + (f" · {spike['note']}" if spike.get("note") else "")
        )

    out.append("Programs (six hours: recorded USD and calls by family and Room session role):")
    shown_programs, omitted_programs = _select_programs(report.get("programs") or [], show_all=show_all)
    for program in shown_programs:
        tags = []
        if program.get("listed"):
            cls_text = program.get("class") or "not recorded"
            care_text = program.get("care") or "not recorded"
            tags.append(f"#{program.get('rank')} {cls_text}/{care_text}")
        else:
            tags.append("queue: not recorded")
        if program.get("unlined") is True:
            tags.append("unlined")
        lifecycle = program.get("lifecycle") or "not recorded"
        shows = program.get("shows") or "not recorded"
        paused = program.get("paused")
        pause_tag = "paused" if paused is True else "unpaused" if paused is False else "pause unknown"
        tags.append(f"lifecycle {lifecycle} · shows {shows} · {pause_tag}")
        hold = program.get("hold")
        if isinstance(hold, dict):
            reason = hold.get("reason")
            reason_text = (reason or "no reason") if show_all else (_clip(reason, 72) if reason else "no reason")
            rel = hold.get("release_kind") or "not recorded"
            owner_seat = hold.get("owner_seat") or "not recorded"
            created_by = hold.get("created_by") or "not recorded"
            hold_bits = [f"held ({hold.get('state') or 'not recorded'}): {reason_text}", f"release {rel}",
                         f"owner_seat {owner_seat}", f"created_by {created_by}"]
            if hold.get("release_at") is not None:
                hold_bits.append(f"release_at {iso(hold['release_at']) if isinstance(hold['release_at'], (int, float)) else hold['release_at']}")
            if hold.get("blockers"):
                blocker_text = ", ".join(
                    f"{b['program']} ({b.get('lifecycle') or 'not recorded'})" for b in hold["blockers"]
                )
                hold_bits.append(f"blockers: {blocker_text}")
            tags.append(" · ".join(hold_bits))

        spends = []
        for family, fam in sorted(((program.get("spend") or {}).get("families") or {}).items()):
            roles_text = " · ".join(
                f"{role} ${_f(v['usd'], 2)} ({v['calls']} calls)"
                for role, v in sorted((fam.get("roles") or {}).items(), key=lambda rv: (-rv[1]["usd"], rv[0]))
            )
            spends.append(f"{family} ${_f(fam['usd'], 2)} ({fam['calls']} calls: {roles_text})")

        raw_words = str(program.get("words") or "").strip()
        handle = program["program"]
        label = handle if (not raw_words or raw_words == handle) else (
            f"{raw_words if show_all else _clip(raw_words, 60)} {handle}"
        )
        out.append(
            f"  {label} · {' · '.join(tags)}"
            + (f" · {'; '.join(spends)}" if spends else " · no spend")
        )
    if tail := cap_line(omitted_programs, flag="--all", noun="programs"):
        out.append(f"  {tail}")

    for family, lanes in (report.get("outside_programs") or {}).items():
        parts = " · ".join(
            f"{lane} ${_f(v['usd'], 2)} ({v['calls']} calls)" for lane, v in lanes.items()
        )
        out.append(f"  outside programs, {family}: {parts}")

    out.append("Drift:" + ("" if report.get("drift") else " none"))
    out.extend(f"  - {line}" for line in report.get("drift") or ())
    for warning in report.get("warnings") or ():
        out.append(f"warning: {warning}")
    return "\n".join(out) + "\n"


def _fail(message: str, *, as_json: bool, code: str = "unknown_coverage") -> int:
    if as_json:
        print(json.dumps({"ok": False, "error": {"code": code, "message": message}}, ensure_ascii=False, separators=(",", ":")))
    else:
        print(f"oc.sh posture: {message}", file=sys.stderr)
    return 2


# @beacon[
#   id=oc-posture@main,
#   slice_labels=opc-allocator-agent,
#   kind=ast,
#   comment=CLI entry point for oc.sh posture: reads usage.sqlite via mode=ro and Room records, keeping provider-owned memo effects (F1 Claude's shared 60 s memo) separate from allocator/usage writes; prints text or JSON and exits 2 (or an unknown_coverage JSON error) on Room or DB failure.,
# ]
def main(argv=None) -> int:
    """Display Room, read-only usage.sqlite and provider readings, including F1 Claude's shared 60 s memo."""
    parser = argparse.ArgumentParser(prog="oc.sh posture", description=__doc__.split("\n\n")[0])
    parser.add_argument("--json", action="store_true", help="print JSON")
    parser.add_argument("--all", action="store_true", help="show every program in the six-hour list")
    parser.add_argument("--at", help="replay recorded calls before this past UTC moment (ISO)")
    parser.add_argument("--db", default=str(DEFAULT_USAGE_DB), help="the usage database (opened read-only)")
    parser.add_argument("--queue-file", help="read a saved JSON queue from this file instead of Room")
    parser.add_argument("--no-queue", action="store_true", help="skip reading allocator queue")
    args = parser.parse_args(argv)

    try:
        replay = args.at is not None
        now = parse_moment(args.at) if replay else time.time()
        if replay and (now is None or now > time.time()):
            raise ValueError("--at must be a past moment")
    except ValueError as exc:
        return _fail(str(exc), as_json=args.json, code="invalid_argument")

    path = Path(args.db).expanduser().resolve()
    if not path.exists():
        return _fail(f"no usage database at {path}", as_json=args.json)

    room = None
    try:
        room = _open_room()
        if args.queue_file:
            queue, source, _ = _queue_from_json(args.queue_file)
        elif args.no_queue:
            queue, source = None, "none"
        else:
            queue, source, _ = read_queue_from_room(room=room)

        with closing(open_usage_db_ro(path)) as conn:
            conn.execute("BEGIN")
            report = build_posture(
                conn,
                now=now,
                replay=replay,
                queue=queue,
                queue_source=source,
                room=room,
            )
    except Exception as exc:
        return _fail(str(exc), as_json=args.json, code="unknown_coverage")
    finally:
        if room is not None:
            room.store.close()

    if args.json:
        print(json.dumps(_clean(report), ensure_ascii=False, separators=(",", ":"), default=str))
    else:
        sys.stdout.write(render(report, show_all=args.all))
    return 0


if __name__ == "__main__":
    sys.exit(main())
