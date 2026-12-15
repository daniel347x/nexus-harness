"""Lightweight, read-only running-session inventory strictly from Room (Destination 2, U9-P1).

Reads open sessions via `Room.open_sessions()` and bounded parent ownership rows via
explicit primary-key `Room.session(sid)` lookups. No legacy meta rules,
no prefix-to-engine routing, no per-call deadlines, and no swallows.

Matches Design §2.3:
- Running sessions carry `shows == "running"` (first-class engine read).
- Sessions showing `"prompt open"`, `"waiting (requires action)"`, or `"waiting on …"` are
  listed beside running sessions under their exact Room `shows` wording, never as `"running"`.
"""
from __future__ import annotations

import json
import re
from typing import Any, Mapping

from oc_client import model_ref_str

ROOT_LIMIT = 4
_AP_HANDLE_RE = re.compile(r"\[ap:([A-Za-z0-9]{6})\]")


def brief(value: Any, limit: int = 80) -> str:
    """Collapse whitespace and crop to `limit` chars."""
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    return text[: max(1, limit - 1)] + "…"


def program_handle(value: Any) -> str | None:
    """Normalize `[ap:CORE]` or 6-char core to canonical `[ap:CORE]`, else None."""
    text = str(value or "").strip()
    match = _AP_HANDLE_RE.search(text)
    if match:
        return f"[ap:{match.group(1).upper()}]"
    if re.fullmatch(r"[A-Za-z0-9]{6}", text):
        return f"[ap:{text.upper()}]"
    return None


def _is_active_shows(shows: Any) -> bool:
    if not isinstance(shows, str):
        return False
    return shows in ("running", "waiting (requires action)", "prompt open", "not known") or shows.startswith(
        "waiting on "
    )


# @beacon[
#   id=oc-running@is_manager_session,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Manager session check strictly from the Room session row's recorded role == 'manager'; zero title, agent, or folder heuristics.,
# ]
def is_manager_session(session: Any) -> bool:
    """True strictly when the Room session row records `role == 'manager'`."""
    return isinstance(session, Mapping) and session.get("role") == "manager"


async def verify_running_roots(handles: list[str], *, room: Any = None) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Read Room's running programs (`Room.programs(running=True)`) and program rows (`Room.program`).

    Fails visibly on any Room error (zero swallows).
    """
    if not handles:
        return {}, []
    from engine.room import Room

    owned = room is None
    active_room = Room.open() if owned else room
    try:
        running: set[str] = set()
        cursor: str | None = None
        seen: set[str] = set()
        while True:
            answer = active_room.programs(running=True, limit=100, cursor=cursor)
            if not isinstance(answer, dict) or answer.get("ok") is False or answer.get("error"):
                raise RuntimeError(f"Room.programs(running=True) failed: {(answer or {}).get('error')}")
            for row in answer.get("items") or ():
                pid = row.get("id") if isinstance(row, Mapping) else None
                if isinstance(pid, str) and pid:
                    running.add(pid)
            if not answer.get("has_more"):
                break
            nxt = answer.get("next_cursor")
            if not isinstance(nxt, str) or not nxt or nxt in seen:
                raise RuntimeError("Room.programs(running=True) cursor did not advance")
            seen.add(nxt)
            cursor = nxt

        facts: dict[str, dict[str, Any]] = {}
        for handle in handles[:ROOT_LIMIT]:
            canon = program_handle(handle) or handle
            if canon not in running:
                continue
            ans = active_room.program(canon, live=False)
            if not isinstance(ans, dict) or ans.get("error"):
                raise RuntimeError(f"Room.program({canon}) failed: {(ans or {}).get('error')}")
            data = ans.get("data") if isinstance(ans.get("data"), Mapping) else {}
            facts[canon] = {
                "validated": True,
                "name": data.get("title") or "",
                "canonical": data.get("id") or canon,
                "kind": data.get("kind") or "not recorded",
                "quick": data.get("kind") == "quick",
                "shows": data.get("shows"),
                "lead": data.get("lead"),
            }
        notes = [f"program verification capped at {ROOT_LIMIT} roots"] if len(handles) > ROOT_LIMIT else []
        return facts, notes
    finally:
        if owned:
            active_room.store.close()


def proxy_states() -> dict[str, Any]:
    """Read proxy stream status with zero caller-imposed timeout."""
    from oc_stream_status import read_status

    return read_status()


def short_ids(sids: Any) -> dict[str, str]:
    """Unique short display prefixes for session ids (syntax only, zero engine inference)."""
    ordered = sorted(str(s) for s in sids if s)
    result: dict[str, str] = {}
    for i, sid in enumerate(ordered):
        width = min(12, len(sid))
        neighbors = ordered[max(0, i - 1) : i] + ordered[i + 1 : i + 2]
        while width < len(sid) and any(other.startswith(sid[:width]) for other in neighbors):
            width += 1
        result[sid] = sid[:width]
    return result


def live_children(by_id: Mapping[str, Mapping[str, Any]], active_ids: set[str]) -> dict[str, set[str]]:
    """Direct parent links among active Room sessions."""
    children: dict[str, set[str]] = {}
    for sid in active_ids:
        s = by_id.get(sid)
        if not isinstance(s, Mapping):
            continue
        parent = s.get("parent")
        if isinstance(parent, str) and parent in active_ids and parent != sid:
            children.setdefault(parent, set()).add(sid)
    return children


# @beacon[
#   id=oc-running@session_role,
#   slice_labels=opc-basic,opc-addressing,
#   kind=ast,
#   comment=Project session display role strictly from Room.session.role (never inferred from agent or title).,
# ]
def session_role(session: Any) -> str:
    """Display role strictly from the Room session row."""
    if not isinstance(session, Mapping):
        return "not recorded"
    role = session.get("role")
    return str(role) if isinstance(role, str) and role.strip() else "not recorded"


def _lean_title(session: Mapping[str, Any]) -> str:
    label = session.get("label")
    if isinstance(label, str) and label.strip():
        return brief(label, 80)
    seat_n = session.get("seat_number")
    if type(seat_n) is int:
        return f"-{seat_n:03d}"
    return "(unlabelled)"


def lean_row(
    session: Mapping[str, Any],
    ids: Mapping[str, str],
    children: Mapping[str, set[str]],
    proxy: Mapping[str, Any] | None = None,
    pool: str | None = None,
) -> str:
    """Format one Room session line: sid · shows · role · model · pool · label · socket."""
    sid = str(session["id"])
    shows = str(session.get("shows") or "not known")
    role = session_role(session)
    model = session.get("model")
    parts = [
        ids.get(sid, sid[:12]),
        brief(shows, 28),
        brief(role, 32),
        brief(model_ref_str(model) if model else "model not recorded", 70),
    ]
    if pool is not None:
        parts.append(brief(pool, 28))
    title = _lean_title(session)
    if title:
        parts.append(title)
    sock = session.get("socket")
    if isinstance(sock, str) and sock and sock not in title:
        parts.append("socket " + brief(sock, 48))
    if children.get(sid):
        parts.append(f"+{len(children[sid])} active child/helper")
    if session.get("engine") == "opencode" and proxy is not None:
        from oc_relay_marker import backoff_note, relay_marker

        note = backoff_note(proxy, sid)
        marker = relay_marker(proxy, sid) if shows not in ("idle", "gone") else None
        parts.extend(text for text in (note, marker) if text)
    if session.get("oldest_refused"):
        parts.append("! refused message pending")
    return "  " + " · ".join(parts)


# @beacon[
#   id=oc-running@render_lean_entry,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Render one group header and its Room session rows from Room.open_sessions facts (exact Room shows, no histories or meta heuristics).,
# ]
def render_lean_entry(
    label: str,
    members: list[Mapping[str, Any]],
    ids: Mapping[str, str],
    children: Mapping[str, set[str]],
    proxy: Mapping[str, Any] | None = None,
    pools: Mapping[str, str] | None = None,
) -> list[str]:
    return [label] + [
        lean_row(
            s,
            ids,
            children,
            proxy=proxy,
            pool=(pools.get(str(s["id"])) if pools is not None else None),
        )
        for s in sorted(members, key=lambda r: str(r["id"]))
    ]


def render_running(
    sessions: list[Mapping[str, Any]],
    *,
    roots: Mapping[str, Mapping[str, Any]] | None = None,
    proxy: Mapping[str, Any] | None = None,
    notes: Any = (),
    pools: Mapping[str, str] | None = None,
) -> str:
    """Render running and prompt-open/waiting Room sessions per Design §2.3."""
    by_id = {str(s["id"]): s for s in sessions if isinstance(s, Mapping) and s.get("id")}
    managers = [s for s in by_id.values() if is_manager_session(s)]
    jobs = [s for s in by_id.values() if not is_manager_session(s)]
    strictly_running = [s for s in jobs if s.get("shows") == "running"]
    other_active = [s for s in jobs if s.get("shows") != "running"]

    groups: dict[tuple[str, str], list[Mapping[str, Any]]] = {}
    for s in jobs:
        prog = s.get("program")
        if isinstance(prog, str) and prog:
            groups.setdefault(("program", prog), []).append(s)
        else:
            groups.setdefault(("standalone", str(s["id"])), []).append(s)

    lines = [
        f"RUNNING · {len(strictly_running)} running · {len(other_active)} prompt-open/waiting · {len(groups)} groups"
    ]
    if managers:
        lines.append(f"{len(managers)} open Manager session(s) omitted; their jobs remain eligible.")
    lines.extend(f"note: {brief(note, 200)}" for note in notes)

    ids = short_ids(by_id)
    children = live_children(by_id, {str(s["id"]) for s in jobs})
    roots_map = roots or {}
    for key, members in sorted(groups.items()):
        kind, ident = key
        if kind == "program":
            meta = roots_map.get(ident) or {}
            title = meta.get("name") or ""
            header = f"Program {ident}" + (f" · {brief(title, 60)}" if title else "")
        else:
            header = f"Session {ids.get(ident, ident[:12])}"
        lines.extend(render_lean_entry(header, members, ids, children, proxy=proxy, pools=pools))

    if not jobs:
        lines.append(
            "No running sessions observed; unavailable sources may hide background work."
            if notes
            else "No jobs running (Manager sessions omitted)."
            if managers
            else "No sessions running."
        )
    else:
        from oc_relay_marker import relay_footer

        lines.extend(relay_footer(lines, proxy))
    return "\n".join(lines)


# @beacon[
#   id=oc-running@collect_running,
#   slice_labels=opc-basic,opc-addressing,opc-room-api,opc-data-questions,
#   kind=ast,
#   comment=Read open sessions strictly from Room.open_sessions() plus explicit PK Room.session(sid) lookups for bounded parent ids.,
# ]
async def collect_running(
    no_workflowy: bool = False,
    verify_programs: bool = False,
    *,
    room: Any = None,
) -> dict[str, Any]:
    """One Room-only observation shared by text and JSON presenters; fails visibly on Room error."""
    from engine.room import Room

    del no_workflowy
    owned = room is None
    active_room = Room.open() if owned else room
    try:
        ans = active_room.open_sessions()
        if not isinstance(ans, dict) or ans.get("ok") is False or ans.get("error"):
            err = (ans or {}).get("error") if isinstance(ans, dict) else "malformed Room.open_sessions answer"
            return {"error": f"running sessions not known: {brief(err, 180)}"}
        open_rows = [row for row in (ans.get("items") or ()) if isinstance(row, Mapping) and row.get("id")]
        active_rows = [row for row in open_rows if _is_active_shows(row.get("shows"))]

        by_id: dict[str, dict[str, Any]] = {str(r["id"]): dict(r) for r in active_rows}
        # Explicit PK Room.session(sid) lookups for bounded parent ancestry only.
        asked: set[str] = set(by_id)
        parents: set[str] = {
            str(r["parent"]) for r in by_id.values() if isinstance(r.get("parent"), str) and r["parent"]
        } - asked
        parent_rows: dict[str, dict[str, Any]] = {}
        while parents:
            batch = sorted(parents)
            asked.update(batch)
            next_parents: set[str] = set()
            for pid in batch:
                p_ans = active_room.session(pid, live=False)
                if not isinstance(p_ans, dict):
                    raise RuntimeError(f"Room.session({pid}) returned non-dict")
                p_err = p_ans.get("error")
                if p_err:
                    code = p_err.get("code") if isinstance(p_err, dict) else str(p_err)
                    if code == "not_found":
                        continue
                    raise RuntimeError(f"Room.session({pid}) failed: {p_err}")
                pdata = p_ans.get("data")
                if isinstance(pdata, Mapping) and pdata.get("id"):
                    parent_rows[str(pdata["id"])] = dict(pdata)
                    gp = pdata.get("parent")
                    if isinstance(gp, str) and gp and gp not in asked:
                        next_parents.add(gp)
            parents = next_parents

        notes: list[str] = []
        roots: dict[str, dict[str, Any]] = {}
        if verify_programs and active_rows:
            candidates = sorted(
                {str(r["program"]) for r in active_rows if isinstance(r.get("program"), str) and r["program"]}
            )
            roots, extra = await verify_running_roots(candidates, room=active_room)
            notes.extend(extra)

        has_opencode = any(r.get("engine") == "opencode" for r in active_rows)
        return {
            "sessions": [by_id[sid] for sid in sorted(by_id)],
            "parents": parent_rows,
            "roots": roots,
            "proxy": proxy_states() if has_opencode else None,
            "notes": list(dict.fromkeys(notes)),
            "empty": not active_rows,
            "exit": 2 if notes else 0,
        }
    except Exception as error:
        return {"error": f"running sessions not known ({type(error).__name__}): {brief(error, 180)}"}
    finally:
        if owned:
            active_room.store.close()


def running_pool_labels(
    sessions: list[Mapping[str, Any]],
    *,
    context: Mapping[str, Any] | None = None,
) -> dict[str, str]:
    """{sid: pool column} for running text rows; propagates errors visibly (zero swallows)."""
    from oc_running_accounts import pool_map, resolve_pool_context

    ctx = dict(context) if context is not None else resolve_pool_context()
    mapped = pool_map(
        sessions,
        chatgpt_active=ctx.get("chatgpt_active"),
        plan_labels=ctx.get("plan_labels"),
    )
    out: dict[str, str] = {}
    for sid, (pool, _) in mapped.items():
        out[sid] = pool or "not recorded"
    return out


# @beacon[
#   id=oc-running@run_running,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Print running and prompt-open/waiting sessions from Room.open_sessions() per Design §2.3, with pool labels from Room.session.login and static subscriptions; fails visibly on Room or pool errors.,
# ]
async def run_running(no_workflowy: bool = False, verify_programs: bool = False, *, room: Any = None) -> int:
    data = await collect_running(no_workflowy=no_workflowy, verify_programs=verify_programs, room=room)
    if data.get("error"):
        print(f"RUNNING · {data['error']}")
        print("Cannot enumerate running sessions; this is not a zero-running result.")
        return 2
    if data["empty"]:
        print(render_running([], notes=data["notes"]))
        return data["exit"]
    pools = running_pool_labels(data["sessions"])
    print(
        render_running(
            data["sessions"],
            roots=data["roots"],
            proxy=data["proxy"],
            notes=data["notes"],
            pools=pools,
        )
    )
    return data["exit"]


async def running_envelope(no_workflowy: bool = False, verify_programs: bool = False, *, room: Any = None) -> dict[str, Any]:
    """Structured `view --running --json` envelope from `collect_running`."""
    from oc_running_accounts import build_running_json, error_envelope, resolve_pool_context

    data = await collect_running(no_workflowy=no_workflowy, verify_programs=verify_programs, room=room)
    if data.get("error"):
        return error_envelope(data["error"])
    return build_running_json(data["sessions"], notes=data["notes"], context=resolve_pool_context())


# @beacon[
#   id=oc-running@run_running_json,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Emit view --running --json from Room.open_sessions() with Room shows, engine, role, login, model, and pool grouping.,
# ]
async def run_running_json(no_workflowy: bool = False, verify_programs: bool = False, *, room: Any = None) -> int:
    envelope = await running_envelope(no_workflowy=no_workflowy, verify_programs=verify_programs, room=room)
    print(json.dumps(envelope, ensure_ascii=False, allow_nan=False))
    return 0 if envelope["status"] == "ok" else 2
