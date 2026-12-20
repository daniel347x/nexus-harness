"""Bounded conductors-and-reports projection for the boom (Destination 2, U9-P1)."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import json
import re
from typing import Any

from oc_client import msg_created, msg_text, msg_tools, msg_type
from oc_running import brief, short_ids


def _meta(session: Any) -> dict[str, Any]:
    md = session.get("metadata") if isinstance(session, dict) else None
    return md if isinstance(md, dict) else {}
from workflowy_read import split_node_read

ACCOUNT_CALLS = 24
ACCOUNT_BYTES = 64 * 1024


def crop_ends(text, end=500, head=None):
    """Keep both ends, not just the last words; remove terminal controls, retain prose layout."""
    text = "".join(c for c in str(text or "") if c.isprintable() or c in "\n\t").strip()
    head = end if head is None else head
    if len(text) <= head + end:
        return text
    return text[:head].rstrip() + "\n… [middle cropped] …\n" + text[-end:].lstrip()


# @beacon[
#   id=oc-view@rounds,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=The boom's one round rule for every message reader (current material, the hour appendix, the verbose Conductor lines): a round runs from a prompt or steer to the final assistant message with no tool call; a returned tool result, or a background shell/task notification arriving mid-round, is a step inside it; a notification after the round closed (its final reply, or OpenCode's idle marker) opens the next.,
# ]
def rounds(messages):
    """The rounds of an oldest-first message list: [{"opener": position or None, "positions": [...], "closed": bool}].

    A prompt or steer (`user`) always opens a round. A background notification (`synthetic`: a shell or task
    completing) opens one only when the round before it had closed; arriving mid-round it is a step, like a returned
    tool result. An assistant message closes its round when its turn stopped (finish "stop") or, with no finish
    recorded, when it calls no tool; OpenCode's idle marker closes it too. An assistant message after a closed round
    opens the next one, its opener unseen, as do messages before the first opener (a window that starts mid-round):
    such a round's opener is None. Thinking and tool output are never a round's text."""
    groups, closed = [], True
    for position, m in enumerate(messages):
        kind = str(m.get("type") or m.get("role") or "")
        incoming = kind == "user" or kind == "synthetic" and closed
        if incoming or not groups or kind == "assistant" and closed:
            groups.append({"opener": position if incoming else None, "positions": [], "closed": False})
            if incoming:
                closed = False
        groups[-1]["positions"].append(position)
        if kind == "idle":
            closed = True
        elif kind == "assistant":
            finish = m.get("finish")
            closed = finish == "stop" or finish != "tool-calls" and not msg_tools(m)
        groups[-1]["closed"] = closed
    return groups


@dataclass(frozen=True)
class HandoffTurn:
    """Typed result of resolving a previous Conductor's closing turn: ``final`` text when known, else ``error``."""
    final: str | None
    wakes: int
    error: str | None = None


def handoff_turn(messages, successor_created) -> HandoffTurn:
    """Close the turn spanning successor creation, returning a typed :class:`HandoffTurn`."""
    if isinstance(successor_created, bool) or not isinstance(successor_created, (int, float)) or successor_created <= 0:
        return HandoffTurn(None, 0, "UNKNOWN: successor creation time unavailable; final message not guessed")
    try:
        ordered = sorted(((msg_created(m), m) for m in messages), key=lambda item: item[0])
    except (TypeError, ValueError, AttributeError):
        return HandoffTurn(None, 0, "UNKNOWN: message creation time unavailable; handoff turn not guessed")
    if any(created <= 0 for created, _ in ordered):
        return HandoffTurn(None, 0, "UNKNOWN: message creation time unavailable; handoff turn not guessed")
    before = [(created, m) for created, m in ordered if created <= successor_created]
    if not before:
        return HandoffTurn(None, 0, "UNKNOWN: no turn evidence at successor creation")
    incoming_index = next((i for i, (created, m) in enumerate(ordered)
                           if created > successor_created and msg_type(m) not in ("assistant", "idle")), len(ordered))
    last_at_creation = before[-1][1]
    idle = msg_type(last_at_creation) == "idle"
    if msg_type(last_at_creation) == "assistant" and last_at_creation.get("finish") == "stop":
        try:
            completed = int((last_at_creation.get("time") or {}).get("completed") or 0)
        except (TypeError, ValueError):
            return HandoffTurn(None, 0, "UNKNOWN: turn completion time unavailable; handoff turn not guessed")
        idle = idle or 0 < completed <= successor_created
    closing = [m for created, m in ordered[:incoming_index]
               if msg_type(m) == "assistant" and msg_text(m).strip()
               and (not idle or created < successor_created)]
    wakes = sum(msg_type(m) == "assistant" and bool(msg_text(m).strip()) for _, m in ordered[incoming_index:])
    if closing:
        return HandoffTurn(msg_text(closing[-1]), wakes, None)
    return HandoffTurn(None, wakes, "UNKNOWN: no assistant text in handoff turn")


def final_of_handoff_turn(messages, successor_created):
    """Close the turn spanning successor creation, not the later incoming return/steer turn."""
    turn = handoff_turn(messages, successor_created)
    return (turn.final if turn.error is None else turn.error), turn.wakes


def first_prompt(session, messages) -> str | None:
    """The first prompt this session took itself (a fork's copied history, older than the session, is not its own)."""
    created = (session.get("time") or {}).get("created") or 0
    users = [m for m in messages if msg_type(m) == "user" and (not msg_created(m) or msg_created(m) >= created)]
    return msg_text(users[0]) if users else None


def last_worker_text(session, messages):
    created = (session.get("time") or {}).get("created") or 0
    texts = [m for m in messages if msg_type(m) == "assistant" and msg_text(m).strip()
             and (not msg_created(m) or msg_created(m) >= created)]
    return msg_text(texts[-1]) if texts else "No assistant text yet."


def _recorded_time(session: dict[str, Any]) -> float:
    """Recorded session timestamp in milliseconds from Room's row or session dict (never inferred)."""
    t = session.get("time") or {}
    values = [t.get("updated"), t.get("created")]
    values.extend(session.get(field) for field in (
        "started_at", "stopped_at", "context_at", "close_requested_at", "idle_since", "passing_since",
    ))
    return max(
        (float(val * 1000 if val < 1e11 else val) for val in values
         if isinstance(val, (int, float)) and not isinstance(val, bool) and val > 0),
        default=0.0,
    )


def _recorded_parent(session: dict[str, Any]) -> list[str]:
    parent = session.get("parent") or session.get("parentID") or _meta(session).get("parent")
    return [parent] if isinstance(parent, str) and parent else []


def _recorded_socket(session: dict[str, Any]) -> str | None:
    raw = session.get("socket") or _meta(session).get("socket")
    return raw.strip() if isinstance(raw, str) and raw.strip() else None


def _row_session_id(row: dict[str, Any]) -> str | None:
    for key in ("session_id", "session", "holder", "opencode_session_id"):
        val = row.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def selected_workers(inventory, entry, status_ok, status, finished=5, workers=None):
    from oc_view_now import phase_live

    rows = sorted(inventory.workers(entry), key=lambda s: (-_recorded_time(s), s["id"]))
    live = [s for s in rows if status_ok and phase_live(status.get(s["id"]))]
    rest = [s for s in rows if s not in live]
    if workers == "all":
        chosen = rest
    else:
        count = 1 if workers == "current" else int(workers) if workers is not None else finished
        chosen = rest[:max(0, count)]
    return live + chosen


def dispatch_number(inventory, entry, worker):
    pending, seen = list(_recorded_parent(worker)), set()
    while pending and len(seen) < 64:
        sid = pending.pop(0)
        if sid in seen:
            continue
        seen.add(sid)
        if sid in entry.numbers:
            n = entry.numbers[sid]
            return f"-{n:03d}" if n is not None else "unknown number"
        if sid in inventory.by_id:
            pending.extend(_recorded_parent(inventory.by_id[sid]))
    return "not recorded"


# @beacon[
#   id=oc-view@read_accounts,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Read bounded direct-child human accounts for selected reports and sockets via Workflowy without wall-clock timeouts or silent error swallows.,
# ]
async def read_accounts(requests, progress=None, client=None, program=None):
    """Read bounded accounts through shared node framing with zero wall-clock deadlines or silent swallows."""
    from oc_view import Workflowy, _HEAD_RE

    result = {"accounts": {}, "calls": 0, "notes": []}
    if not requests:
        return result
    used = 0
    account_index = None

    async def call(wf, family, verb, params):
        nonlocal used
        if result["calls"] >= ACCOUNT_CALLS:
            raise RuntimeError("account call budget reached")
        result["calls"] += 1
        text = await wf.call(family, verb, params)
        used += len(text.encode("utf-8"))
        if used > ACCOUNT_BYTES:
            raise RuntimeError("account byte budget reached")
        try:
            data = json.loads(text)
            if isinstance(data, dict) and (data.get("error") or data.get("success") is False):
                err = data.get("error")
                raise RuntimeError(f"Workflowy read failed: {err}")
        except json.JSONDecodeError:
            pass
        return text

    async def read_with(wf):
        nonlocal account_index
        if program:
            headings = await call(wf, "lightning_rod", "render_tags", {
                "root_handle": program, "tags": ["prog-human"], "postfix_policy": "slice",
                "match_scope": "name", "headings_only": True, "descend_policy": "all",
                "push_to_modal": False,
            })
            account_index, stack = {}, {}
            for line in headings.splitlines():
                match = _HEAD_RE.match(line)
                if not match:
                    continue
                level, short, title = len(match[1]), match[2], match[3]
                stack[level] = (short, title)
                bare = re.sub(r"^\[ap:[^\]]+\]\s*", "", title.removeprefix("📦 ")).strip().removeprefix("📦 ")
                if bare.startswith("🗣️ For the human") and level - 1 in stack:
                    parent_short, parent_title = stack[level - 1]
                    ap = re.match(r"\[ap:[A-Z0-9]+\]", parent_title.removeprefix("📦 "), re.I)
                    for key in (parent_short, ap[0] if ap else parent_short):
                        account_index[key] = short
        semaphore = asyncio.Semaphore(4)

        async def one(req):
            async with semaphore:
                await read_one(wf, req)
            if progress:
                progress(result)

        await asyncio.gather(*(one(req) for req in requests))

    async def read_one(wf, req):
        handle = req["handle"]
        child = (account_index.get(handle) or account_index.get(handle[:8])) if account_index is not None else None
        if not child:
            headings = await call(wf, "glimpse", "run", {
                "root_handle": handle, "allow_anchor_dock": True,
                "recursive": False, "headings_only": True, "push_to_modal": False,
            })
            for line in headings.splitlines():
                match = _HEAD_RE.match(line)
                if match and len(match[1]) == 2:
                    title = re.sub(r"^\[ap:[^\]]+\]\s*", "", match[3].removeprefix("📦 ")).strip().removeprefix("📦 ")
                    if title.startswith("🗣️ For the human"):
                        child = match[2]
                        break
        target = child or (handle if req.get("report") else None)
        if target:
            text = await call(wf, "node", "read", {
                "node_handle": target, "max_lines": 24, "with_line_numbers": False,
            })
            archived, name, note = split_node_read(text)
            if not archived and name.startswith("⚠"):
                raise RuntimeError(f"unavailable account at {target}: {name}")
            note = re.sub(r"^\[note:[^\n]*\]\s*\n?", "", note.lstrip(), count=1)
            result["accounts"][handle] = {
                "text": crop_ends(note, 650),
                "source": target,
                "kind": ("human account" if child else "report note") + (" (archived)" if archived else ""),
            }

    if client is not None:
        await read_with(client)
    else:
        async with Workflowy() as wf:
            await read_with(wf)
    return result


async def fetch_accounts(requests, *, program=None):
    """Deduplicate and read accounts directly with zero subprocess wrapper or wall-clock timeout."""
    deduped = list({r["handle"]: r for r in requests}.values())
    if not deduped:
        return {"accounts": {}, "calls": 0, "notes": []}
    return await read_accounts(deduped, program=program)


_OPENCODE_INFO_COMPAT_FIELDS = (
    "tokens",
    "model",
    "cost",
    "agent",
    "error",
    "origin",
    "command",
    "output",
    "summary",
    "payload",
    "metadata",
)


def _opencode_messages_for_view(raw_messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Project opencode_records.read_conversation messages into the shared view-message shape without data loss."""
    out: list[dict[str, Any]] = []
    for item in raw_messages:
        if not isinstance(item, dict):
            continue
        projected = dict(item)
        info = item.get("info") if isinstance(item.get("info"), dict) else None
        if info is not None:
            msg_kind = projected.get("type") or projected.get("role") or info.get("type") or info.get("role") or ""
            info_role = projected.get("role") or info.get("role") or msg_kind
            time_obj = (
                projected.get("time")
                if isinstance(projected.get("time"), dict)
                else (info.get("time") if isinstance(info.get("time"), dict) else {})
            )
            if ("id" not in projected or projected["id"] is None) and info.get("id") is not None:
                projected["id"] = info["id"]
            if not projected.get("type"):
                projected["type"] = msg_kind
            if not projected.get("role"):
                projected["role"] = info_role
            if not isinstance(projected.get("time"), dict):
                projected["time"] = time_obj
            if "finish" not in projected:
                projected["finish"] = info.get("finish")
            if isinstance(projected.get("parts"), list):
                parts = projected["parts"]
            elif isinstance(projected.get("content"), list):
                parts = list(projected["content"])
                projected["parts"] = parts
            else:
                parts = []
                projected["parts"] = parts
            if msg_kind == "assistant" and "content" not in projected and isinstance(parts, list):
                projected["content"] = list(parts)
            if msg_kind != "assistant" and "text" not in projected and isinstance(parts, list):
                part_texts = [
                    p["text"]
                    for p in parts
                    if isinstance(p, dict) and p.get("type") == "text" and isinstance(p.get("text"), str) and p["text"]
                ]
                if part_texts:
                    projected["text"] = "\n".join(part_texts)
            for field in _OPENCODE_INFO_COMPAT_FIELDS:
                if field not in projected and field in info:
                    projected[field] = info[field]
            out.append(projected)
            continue

        msg_kind = item.get("type") or item.get("role") or ""
        info_role = item.get("role") or item.get("type") or ""
        time_obj = item.get("time") if isinstance(item.get("time"), dict) else {}
        if isinstance(item.get("parts"), list):
            parts = item["parts"]
        elif isinstance(item.get("content"), list):
            parts = list(item["content"])
        else:
            parts = []
        projected["info"] = {
            "id": item.get("id"),
            "role": info_role,
            "time": time_obj,
            "finish": item.get("finish"),
        }
        if not isinstance(projected.get("parts"), list):
            projected["parts"] = parts
        if not projected.get("type"):
            projected["type"] = msg_kind
        if not projected.get("role"):
            projected["role"] = info_role
        if not isinstance(projected.get("time"), dict):
            projected["time"] = time_obj
        projected.setdefault("finish", item.get("finish"))
        out.append(projected)
    return out


def report_messages(sid: str, *, room=None, session: dict[str, Any] | None = None):
    """Read a session's messages by Room.session(sid).engine via opencode_records, claude_records, or agy_records."""
    from oc_claude_view import messages as claude_or_agy_messages
    import opencode_records

    row = session
    owned = False
    if row is None:
        if room is None:
            from engine.room import Room
            room = Room.open()
            owned = True
        try:
            ans = room.session(sid, live=False)
        finally:
            if owned and (not isinstance(ans, dict) or (ans.get("data") or {}).get("engine") == "opencode"):
                room.store.close()
                owned = False
        if not isinstance(ans, dict) or ans.get("ok") is False or ans.get("error"):
            err = ans.get("error") if isinstance(ans, dict) else ans
            if isinstance(err, dict) and err.get("code") == "not_found":
                if owned:
                    room.store.close()
                raise RuntimeError(f"no_session_row: {sid}")
            if owned:
                room.store.close()
            raise RuntimeError(f"Room.session({sid}) unreadable: {err}")
        row = ans.get("data") or {}
    try:
        engine = str(row.get("engine") or "").strip().lower()
        if not engine:
            raise RuntimeError(f"no_session_engine: {sid}")
        if engine == "opencode":
            conv = opencode_records.read_conversation(sid)
            return _opencode_messages_for_view(conv.get("messages") or [])
        if engine in ("claude", "antigravity"):
            return claude_or_agy_messages(sid, room=room)
        raise RuntimeError(f"unsupported_engine: {engine} ({sid})")
    finally:
        if owned:
            room.store.close()


# @beacon[
#   id=oc-view@program_reports,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Render actual tenure identities and Room model/effort with the shared exact phase vocabulary; native conversation decoders and source-qualified report/account reads retain their named errors and no wall-clock deadline.,
# ]
async def program_reports(inventory, entry, info, args, status_ok, status, messages, ago, wf=None, *, room=None):
    from oc_claude_view import phase_note

    rows = sorted((r for r in (info or {}).get("registry", []) if isinstance(r, dict)),
                  key=lambda r: int(r.get("number") or 0))
    if not rows:
        rows = [{"number": entry.numbers.get(s["id"]), "session_id": s["id"]} for s in entry.conductors]
    displayed = rows[-getattr(args, "conductors", 3):]
    workers = selected_workers(inventory, entry, status_ok, status, getattr(args, "finished", 5), args.workers)
    histories, errors, requests = {}, {}, []
    semaphore = asyncio.Semaphore(4)

    async def history(sid):
        if sid and sid in inventory.by_id:
            try:
                async with semaphore:
                    histories[sid] = await asyncio.to_thread(messages, sid)
            except Exception as exc:
                errors[sid] = f"messages unreadable ({type(exc).__name__}: {brief(exc, 120)})"

    await asyncio.gather(*(history(sid) for sid in dict.fromkeys(
        [_row_session_id(r) for r in displayed] + [w["id"] for w in workers])))
    for row in displayed[:-1]:
        if isinstance(row.get("report"), str) and row["report"].strip():
            requests.append({"handle": row["report"], "report": True})
    sockets = {w["id"]: _recorded_socket(w) for w in workers}
    for worker in workers:
        if sockets[worker["id"]]:
            requests.append({"handle": sockets[worker["id"]], "report": False})
    if args.no_workflowy:
        accounts = {"accounts": {}, "calls": 0, "notes": []}
    elif wf is not None:
        accounts = await read_accounts(
            list({r["handle"]: r for r in requests}.values()),
            client=wf,
            program=entry.key[1],
        )
    else:
        accounts = await fetch_accounts(requests, program=entry.key[1])
    found = accounts["accounts"]
    ids = short_ids(inventory.by_id)
    lines = [f"  conductors: last {len(displayed)} of {len(rows)} · seat order"]
    emitted = set(histories)
    end = min(500, max(100, 2200 // max(1, 2 * max(0, len(displayed) - 1) + len(workers))))

    def excerpt(label, text, opening=False):
        lines.append("    " + label + ":")
        head = max(end, min(400, len(text.partition("\n")[0]))) if opening else None
        lines.extend("      " + line for line in crop_ends(text, end, head=head).splitlines())

    for row in displayed:
        sid = _row_session_id(row)
        number = row.get("number")
        label = f"-{int(number):03d}" if number is not None else "-???"
        current = row is rows[-1]
        s = inventory.by_id.get(sid)
        st = status.get(sid, "not known") if status_ok and s else "not known"
        note = phase_note(s) if s else ""
        lines.append(f"  {label} · {ids.get(sid, sid or 'unbound')} · {st} · {'current' if current else 'handed off'}"
                     + (f" · {brief(note, 120)}" if note else ""))
        msgs = histories.get(sid, [])
        created = (s.get("time") or {}).get("created") if s else None
        own_msgs = [m for m in msgs if not created or not msg_created(m) or msg_created(m) >= created]
        if sid in errors:
            lines.append("    " + errors[sid])
        elif current:
            first_user = next((m for m in own_msgs if msg_type(m) == "user"), None)
            recent = [m for m in own_msgs if m is not first_user and msg_type(m) in ("user", "assistant") and msg_text(m).strip()]
            for m in recent[-args.lines:]:
                first = next((l.strip() for l in msg_text(m).splitlines() if l.strip()), "")
                lines.append(f"    [{'user' if msg_type(m) == 'user' else 'asst'}] {brief(first, 180)}")
            if not recent:
                lines.append("    No recent text after ignition (session absent or not started).")
        else:
            successor = rows[rows.index(row) + 1]
            next_session = inventory.by_id.get(_row_session_id(successor), {})
            boundary = (next_session.get("time") or {}).get("created")
            final, wakes = final_of_handoff_turn(own_msgs, boundary)
            excerpt("handoff-turn final", final, opening=True)
            if wakes:
                next_number = successor.get("number")
                target = f"-{int(next_number):03d}" if next_number is not None else "successor"
                lines.append(f"    +{wakes} wake-ups after handoff (post-handoff text; deferred to {target})")
            report = row.get("report")
            account = found.get(report) if isinstance(report, str) else None
            if account:
                excerpt(f"{account['kind']} {account['source']}", account["text"])

    lines.append(f"  Workers across program: {len(workers)} shown · live first, then newest recorded timestamp (not acceptance)")
    for worker in workers:
        sid = worker["id"]
        from oc_view_now import phase_live
        st = ("LIVE" if phase_live(status.get(sid)) else status.get(sid, "not known")) if status_ok else "not known"
        agent = str(worker.get("model") or "model not recorded")
        if worker.get("effort"):
            agent += "#" + worker["effort"]
        note = phase_note(worker)
        lines.append(f"  {ids[sid]} · {st} · {brief(agent, 32)} · {brief(worker.get('title'), 85)} · dispatched {dispatch_number(inventory, entry, worker)} · {ago(_recorded_time(worker))}"
                     + (f" · {brief(note, 100)}" if note else ""))
        socket = sockets[sid]
        account = found.get(socket)
        if account:
            excerpt(f"socket human account {account['source']} ← {socket}", account["text"])
        else:
            excerpt("last assistant (account unavailable)" if sid not in errors else "not known", errors.get(sid) or last_worker_text(worker, histories.get(sid, [])))
    return lines, emitted
