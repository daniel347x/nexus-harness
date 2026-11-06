#!/usr/bin/env python3
"""oc_managers.py — who the current Manager is, every open or closed sub-session, and who may steer whom.

    oc.sh managers [--session NNN[-x]] [--json]

Prints the current primary Manager (the newest Manager-Session-NNN Dock at the Manager Sessions root: its number, Dock,
conversation, backend, busy or idle); every 🟢 open and 🔚 closed (not yet folded) sub-session page, with its parent
number, page handle and conversation; which of these the caller is (--session NNN[-x], else its own conversation,
CC_CONTEXT_EXECUTION_ID or OPENCODE_SESSION_ID); and whom the caller may steer. --json prints the same as one object.
Read-only.

A conversation is found by the Manager-Session number in its title or labels (oc_doorbells' readers, both backends).
When several carry one number, the most recently active one is shown and the output says so.

Steering between Managers (Dan's rules; `oc.sh steer --manager` enforces them with steer_rule, on this same state):
  · a sub-session, open or closed, may steer any OPEN sub-session of any number, and the CURRENT primary
  · the current primary may steer any open sub-session, and a CLOSED one, which the message tells to reopen
  · the only lockout: one primary steering another (an older primary is still a primary)
  · refused: a closed sub-session or an older primary steered by anyone else (a sub-session is shown the command to
    steer the current Manager instead); a folded page (it cannot be reopened); yourself; an unknown sender or target
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import shlex
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from oc_common import (  # noqa: E402
    CONFIG_SOURCE, MANAGER_SESSIONS_DOCK, SUB_SESSIONS_CONTAINER, WorkflowyHTTP, cached_children,
    newest_session_row, normalize_session_id, parse_session_id, sub_session_pages,
)

OC_SH = "bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh"
REPO = Path(__file__).resolve().parent.parent
READ_TIMEOUT_S = 30


def norm(raw) -> str | None:
    """'260' · '258-a' (zero-padded, as the stamps are), or None for anything that is not a Manager-Session number."""
    try:
        return normalize_session_id(raw)
    except ValueError:
        return None


# ----------------------------------------------------------------------------- reading

async def read_pages() -> tuple[tuple[int, dict] | None, list[dict]]:
    """Cache-only: the newest Manager-Session Dock (number, row) and the open and closed sub-session pages."""
    async with WorkflowyHTTP() as wf:
        _, docks = await cached_children(wf, MANAGER_SESSIONS_DOCK)
        _, rows = await cached_children(wf, SUB_SESSIONS_CONTAINER)
    return newest_session_row(docks), sub_session_pages(rows)


def _pane_readers(notes: list[str]):
    """The Manager App's session names and first-message label reader (read-only imports, as oc_doorbells does)."""
    try:
        sys.path.append(str(REPO / "transcription-pane"))
        from claude_launch import SessionNames
        from claude_reader import ClaudeReader
        names = SessionNames().all()
    except Exception as e:  # noqa: BLE001
        notes.append(f"Manager App session names unreadable ({str(e)[:100]}): Claude numbers come from host labels only")
        return {}, lambda path: None

    def read_label(path):
        return ClaudeReader([{"id": "host", "root": str(path.parent)}]).session_label("host", path)
    return names, read_label


def claude_status(record: dict) -> tuple[str, bool | None]:
    """A Claude Manager's turn in a word or two, and whether it is busy (None: not known)."""
    if record.get("owner") == "gone":
        return "process ended (a steer resumes it)", False
    if record.get("owner") == "unknown" or record.get("state") == "ownership_unknown":
        return "ownership unknown", None
    from claude_headless.host import own_turn_busy
    if record.get("pending_message_uuids") or own_turn_busy(record):
        return "busy", True
    tasks = record.get("background_tasks") or {}
    return (f"idle ({len(tasks)} background task(s))" if tasks else "idle"), False


def conversation(cid: str, backend: str, scope: dict, status: str, busy: bool | None, active_at) -> dict:
    return {"id": cid, "backend": backend, "numbers": sorted({n for n in map(norm, scope["numbers"]) if n}),
            "title": scope.get("title") or "", "status": status, "busy": busy, "active_at": active_at}


def read_conversations() -> tuple[dict[str, dict], dict[str, bool], list[str]]:
    """Every Manager conversation on both backends → ({id: conversation}, which backend was read, notes)."""
    import oc_backend
    import oc_doorbells
    from oc_client import oc_get, oc_list
    convs: dict[str, dict] = {}
    ok = {"claude": False, "opencode": False}
    notes: list[str] = []
    try:
        from claude_headless.client import list_all
        host = oc_backend.connect(os.environ.get("CC_CONTEXT_HOST_SOCKET") or None, require_seats=False, wait=False)
        records = list_all(lambda method, **params: host.call(method, wait=False, **params), all=True, summary=True)
        names, read_label = _pane_readers(notes)
        for eid, scope in oc_doorbells.manager_scopes(records, names, read_label).items():
            r = scope["record"]
            convs[eid] = conversation(eid, "claude", scope, *claude_status(r),
                                      r.get("last_activity_at") or r.get("first_launched_at"))
        ok["claude"] = True
    except (oc_backend.SeatError, OSError) as e:
        notes.append(f"Claude host UNKNOWN ({str(e).splitlines()[0][:120]}): Claude Manager conversations not listed")
    try:
        sessions = oc_list("/api/session", timeout=20, deadline=time.monotonic() + 30)
        if not isinstance(sessions, list):
            raise ValueError("unexpected session list response")
        try:
            active = set(oc_get("/api/session/active", timeout=20) or {})
        except Exception:  # noqa: BLE001
            active = None
            notes.append("OpenCode busy/idle UNKNOWN")
        for sid, scope in oc_doorbells.opencode_managers(sessions).items():
            t = scope["record"].get("time") or {}
            busy = None if active is None else sid in active
            convs[sid] = conversation(sid, "opencode", scope, {True: "busy", False: "idle"}.get(busy, "busy/idle UNKNOWN"),
                                      busy, (t.get("updated") or t.get("created") or 0) / 1000 or None)
        ok["opencode"] = True
    except Exception as e:  # noqa: BLE001 — an unreadable backend is not an empty one
        notes.append(f"OpenCode sessions UNKNOWN ({str(e)[:120]}): OpenCode Manager conversations not listed")
    return convs, ok, notes


def conversations_for(convs: dict[str, dict], sid: str) -> list[dict]:
    """The conversations carrying Manager-Session-‹sid›, the most recently active first."""
    return sorted((c for c in convs.values() if sid in c["numbers"]), key=lambda c: c["active_at"] or 0, reverse=True)


def caller_of(convs: dict[str, dict], ok: dict[str, bool], env, runtime: str | None) -> dict:
    """The calling conversation from its own environment: {conversation, backend, manager (None: not known), numbers}."""
    from oc_doorbells import calling_runtime
    rt = calling_runtime(env, runtime)
    cid = str(env.get("CC_CONTEXT_EXECUTION_ID" if rt == "claude" else "OPENCODE_SESSION_ID") or "") if rt else ""
    if not cid:
        return {"conversation": None, "backend": rt, "manager": None, "numbers": []}
    if cid in convs:
        return {"conversation": cid, "backend": rt, "manager": True, "numbers": convs[cid]["numbers"]}
    return {"conversation": cid, "backend": rt, "manager": False if ok.get(rt) else None, "numbers": []}


# ----------------------------------------------------------------------------- the one state, and the rules on it

def assemble(newest, pages: list[dict], convs: dict[str, dict], ok: dict[str, bool], caller: dict, *,
             session: str | None = None, notes=()) -> dict:
    """Pure. The state both `oc.sh managers` and `oc_steer --manager` read: the current primary, its sub-sessions with
    their conversations, the caller, and (caller known) steer_rule for each of the others."""
    notes = list(notes)
    current = f"{newest[0]:03d}" if newest else None

    def attach(entry: dict) -> dict:
        found = conversations_for(convs, entry["id"])
        entry["conversation"] = found[0] if found else None
        entry["others"] = [c["id"] for c in found[1:]]
        if entry["others"]:
            notes.append(f"{len(found)} conversations carry Manager-Session-{entry['id']}: shown, the most recently "
                         f"active ({found[0]['id']}); the others: {', '.join(entry['others'])}")
        return entry

    sessions = []
    if newest:
        sessions.append(attach({"id": current, "kind": "primary", "state": "current", "dock": newest[1].get("uuid")}))
    for p in pages:
        sessions.append(attach({"id": p["id"], "kind": "sub", "state": p["state"], "parent": p["parent"],
                                "page": p["page"], "page_uuid": p["uuid"], "topic": p["topic"]}))
    me, how = (norm(session), "--session") if session else (None, None)
    if not me and caller.get("manager") and len(caller.get("numbers") or []) == 1:
        me, how = caller["numbers"][0], f"its own conversation {caller['conversation']}"
    state = {"current": current, "sessions": sessions, "caller": {**caller, "id": me, "how": how}, "notes": notes,
             "conversations": convs, "reads": ok}
    if me:
        state["may_steer"] = {s["id"]: steer_rule(state, me, s["id"]) for s in sessions if s["id"] != me}
    return state


# @beacon[
#   id=oc-managers@manager_state,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The ONE Manager picture behind `oc.sh managers` and `oc_steer --manager`: the newest Manager-Session Dock (current primary), the 🟢/🔚 sub-session pages, every Manager conversation on both backends by its Manager-Session number (most recently active first), and the caller. Cache-only Workflowy reads and one fast host attempt; an unreadable side is a note, never an empty answer.,
# ]
async def manager_state(*, session: str | None = None, env=None, runtime: str | None = "auto") -> dict:
    """Read everything once and assemble it. `session` names the caller explicitly; else its own conversation."""
    import oc_doorbell
    env = os.environ if env is None else env
    notes: list[str] = []

    async def pages():
        try:
            newest, found = await asyncio.wait_for(read_pages(), READ_TIMEOUT_S)
            if newest is None:
                notes.append("no Manager-Session-NNN Dock at the Manager Sessions root")
            return newest, found
        except Exception as e:  # noqa: BLE001
            notes.append(f"Workflowy UNKNOWN ({str(e)[:140]}): the current Manager and the sub-session pages are not known")
            return None, []

    (newest, found), (convs, ok, more) = await asyncio.gather(pages(), asyncio.to_thread(read_conversations))
    rt = oc_doorbell.nearest_runtime(env) if runtime == "auto" else runtime
    return assemble(newest, found, convs, ok, caller_of(convs, ok, env, rt), session=session, notes=notes + more)


def classify(state: dict, sid: str) -> dict:
    """{id, kind: primary|sub, state}. A primary is current · older · newer (no such Dock); a sub-session is open or
    closed (its page), or unlisted (no open or closed page: folded, or never started)."""
    nnn, letter = parse_session_id(sid)
    if not letter:
        cur = state.get("current")
        st = "unknown" if cur is None else "current" if nnn == cur else "older" if int(nnn) < int(cur) else "newer"
        return {"id": nnn, "kind": "primary", "state": st}
    sid = f"{nnn}-{letter}"
    page = next((s for s in state.get("sessions") or [] if s["id"] == sid and s["kind"] == "sub"), None)
    return {"id": sid, "kind": "sub", "state": page["state"] if page else "unlisted", "page": page}


# @beacon[
#   id=oc-managers@steer_rule,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Dan's rules for one Manager session steering another, read off manager_state: a sub-session (open or closed) → any open sub-session and the current primary; the current primary → any open sub-session, and a closed one told to reopen; one primary → another primary is the only lockout. Refused: closed or older targets of anyone else (a sub-session is pointed at the current Manager), folded pages, yourself, an unknown sender or current Manager.,
# ]
def steer_rule(state: dict, sender: str | None, target: str) -> dict:
    """→ {allowed, short, why, reopen, instead}: `reopen` = a closed sub-session the current primary tells to reopen;
    `instead` = the current Manager's number when steering it instead is the advice."""
    cur = state.get("current")

    def out(allowed, short, why, reopen=False, instead=None):
        return {"allowed": allowed, "short": short, "why": why, "reopen": reopen, "instead": instead}

    if cur is None:
        return out(False, "UNKNOWN", "the current Manager is UNKNOWN (the Manager Sessions Dock could not be read), so "
                                     "the steering rules cannot be applied")
    if not norm(sender):
        return out(False, "sender unknown", "who is sending is unknown: pass --session NNN (a sub-session: NNN-x)")
    s, t = classify(state, sender), classify(state, target)
    me, them = s["id"], t["id"]
    if me == them:
        return out(False, "yourself", f"Manager-Session-{them} is you")
    if t["kind"] == "primary":
        if t["state"] == "newer":
            return out(False, "no such session", f"there is no Manager-Session-{them}: the newest Manager-Session Dock "
                                                  f"is {cur}")
        if s["kind"] == "primary":
            return out(False, "lockout", f"one primary Manager never steers another (Manager-Session-{me} → {them}); "
                                         "that is the only lockout")
        if t["state"] == "current":
            return out(True, "current Manager", f"Manager-Session-{them} is the current Manager")
        return out(False, "no longer current", f"could not steer Manager-Session-{them}: it is no longer the current "
                                               f"Manager ({cur} is)", instead=cur)
    if t["state"] == "open":
        return out(True, "open", f"sub-session {them} is open (🟢)")
    if t["state"] == "closed":
        if s["kind"] == "primary" and s["state"] == "current":
            return out(True, "closed: told to reopen", f"sub-session {them} is closed (🔚): the message tells it to "
                                                         "reopen, then proceed", reopen=True)
        if s["kind"] == "sub":
            return out(False, "closed", f"could not steer sub-session {them}: it is closed (🔚)", instead=cur)
        return out(False, "closed", f"sub-session {them} is closed (🔚), and only the current Manager ({cur}) tells a "
                                    "closed sub-session to reopen")
    return out(False, "folded", f"sub-session {them} has no open or closed page: it is folded, and a folded page cannot "
                                "be reopened (or it never existed); `oc.sh session sub` starts a fresh one",
               instead=cur if s["kind"] == "sub" else None)


def sender_identity(state: dict, nnn: str, source: str) -> tuple[str | None, str | None]:
    """The sending session for oc_steer: its verified stamp (--session, else .oc_config.json), checked against the
    caller's own conversation. A config stamp sent from a conversation that is another Manager session, or no Manager
    at all, is unknown; an explicit --session is taken as given (warned when it disagrees). → (sender or None, line)."""
    me = norm(nnn)
    caller = state.get("caller") or {}
    numbers, conv = caller.get("numbers") or [], caller.get("conversation")
    if source != CONFIG_SOURCE:
        if caller.get("manager") and numbers and me not in numbers:
            return me, (f"⚠️ acting as Manager-Session-{me} by explicit {source}; this conversation reads as "
                        f"Manager-Session-{'/'.join(numbers)}")
        return me, None
    if caller.get("manager") is False:
        return None, (f"who is sending is unknown: {conv} is not a Manager conversation, and {me} is only "
                      f"{CONFIG_SOURCE}'s number. Pass --session NNN[-x], the Manager session you act for")
    if caller.get("manager") and numbers and me not in numbers:
        return None, (f"who is sending is unknown: {CONFIG_SOURCE} says {me}, but this conversation is "
                      f"Manager-Session-{'/'.join(numbers)}. Pass --session "
                      f"{numbers[0] if len(numbers) == 1 else 'NNN[-x]'}")
    return me, None


def resolve_target(state: dict, handle: str) -> tuple[str | None, dict | None, str]:
    """`--manager`'s handle → (session number, its conversation or None, why). A number (260, 258-a) takes its most
    recently active conversation; an id (cc-…, ses_…, a unique prefix) must be a Manager conversation whose title or
    labels carry exactly one number."""
    h = (handle or "").strip().strip("`'\"")
    convs = state.get("conversations") or {}
    if not h.startswith(("cc-", "ses_")):
        sid = norm(h)
        if not sid:
            return None, None, f"'{handle}' is neither a Manager-Session number (260, 258-a) nor a cc-…/ses_… id"
        found = conversations_for(convs, sid)
        return sid, (found[0] if found else None), (f"{len(found)} conversations carry Manager-Session-{sid}: the "
                                                     "most recently active" if len(found) > 1 else "")
    hits = [c for k, c in convs.items() if k == h] or [c for k, c in convs.items() if k.startswith(h)]
    if len(hits) > 1:
        return None, None, f"{h} names several Manager conversations; give the full id"
    if not hits:
        backend = "claude" if h.startswith("cc-") else "opencode"
        if not (state.get("reads") or {}).get(backend):
            return None, None, (f"{h}: the {'Claude host' if backend == 'claude' else 'OpenCode server'} could not be "
                                "read, so whether it is a Manager conversation is UNKNOWN")
        return None, None, (f"{h} is not a Manager conversation (a Conductor or worker: "
                            f"oc.sh steer \"[ap:PROG]\" --sid {h})")
    conv = hits[0]
    if len(conv["numbers"]) != 1:
        carried = "no Manager-Session number" if not conv["numbers"] else f"several ({', '.join(conv['numbers'])})"
        return None, conv, (f"{conv['id']} is a Manager conversation whose title and labels carry {carried}: "
                            "address it by its number")
    return conv["numbers"][0], conv, ""


def steer_command(target: str, sender: str, file: str | None = None, rules: bool = False) -> str:
    """The exact `oc.sh steer --manager` line for a refusal's advice."""
    return (f"{OC_SH} steer --manager {target} --session {sender} --file {shlex.quote(file or 'steer.md')} "
            f"{'--rules' if rules else '--asks'}")


# ----------------------------------------------------------------------------- printing

def describe(conv: dict | None) -> str:
    if not conv:
        return "conversation not found"
    return f"{conv['id']} ({'Claude Code' if conv['backend'] == 'claude' else 'OpenCode'}) · {conv['status']}"


def role_of(who: dict) -> str:
    """classify's answer in words."""
    return {("primary", "current"): "the current primary", ("primary", "older"): "an older primary",
            ("primary", "newer"): "no such Dock yet", ("sub", "open"): "a sub-session, 🟢 open",
            ("sub", "closed"): "a sub-session, 🔚 closed",
            ("sub", "unlisted"): "a sub-session with no open or closed page"}.get((who["kind"], who["state"]),
                                                                                   who["state"])


def you_line(state: dict) -> str:
    c = state["caller"]
    if c.get("id"):
        return f"You: Manager-Session-{c['id']}, {role_of(classify(state, c['id']))} (by {c['how']})"
    if c.get("manager") and c.get("numbers"):
        why = f"{c['conversation']} carries several numbers ({', '.join(c['numbers'])})"
    elif c.get("manager"):
        why = f"{c['conversation']} carries no Manager-Session number"
    elif c.get("manager") is False:
        why = f"{c['conversation']} is not a Manager conversation"
    elif c.get("conversation"):
        why = f"{c['conversation']} could not be checked"
    else:
        why = "no CC_CONTEXT_EXECUTION_ID or OPENCODE_SESSION_ID"
    return f"You: unknown ({why}); pass --session NNN[-x] to see whom you may steer"


def render(state: dict) -> str:
    lines = []
    primary = next((s for s in state["sessions"] if s["kind"] == "primary"), None)
    if primary:
        lines.append(f"Current Manager: Manager-Session-{primary['id']} · Dock {(primary['dock'] or '?')[:8]} · "
                     f"{describe(primary['conversation'])}")
    else:
        lines.append("Current Manager: UNKNOWN")
    subs = [s for s in state["sessions"] if s["kind"] == "sub"]
    lines.append("Sub-sessions:" if subs else "Sub-sessions: none open or closed")
    for s in subs:
        mark = "🟢 open  " if s["state"] == "open" else "🔚 closed"
        topic = f" — {s['topic']}" if s["topic"] else ""
        lines.append(f"  {mark} {s['id']}  of {s['parent']} · page {s['page']} · {describe(s['conversation'])}{topic}")
    lines.append(you_line(state))
    if state.get("may_steer"):
        lines.append("You may steer: " + " · ".join(
            f"{sid} {'✅' if r['allowed'] else '⛔ ' + r['short']}" for sid, r in state["may_steer"].items()))
    lines.extend(f"(note: {n})" for n in state["notes"])
    return "\n".join(lines)


def public(state: dict) -> dict:
    """The JSON form: everything but the full conversation inventory."""
    return {k: state[k] for k in ("current", "sessions", "caller", "may_steer", "notes") if k in state}


# @beacon[
#   id=oc-managers@main,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=`oc.sh managers [--session NNN[-x]] [--json]`: the current primary Manager, every open or closed sub-session with its conversation, who the caller is and whom it may steer, from manager_state. Exit 1 when the current Manager is unknown.,
# ]
def main(argv=None) -> int:
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    ap = argparse.ArgumentParser(prog="oc.sh managers", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--session", help="who you are: NNN (a primary) or NNN-x (a sub-session); default: your own "
                                      "conversation")
    ap.add_argument("--json", action="store_true", help="print the same as one JSON object")
    a = ap.parse_args(argv)
    if a.session is not None and not norm(a.session):
        ap.error(f"--session {a.session!r} is not NNN or NNN-x (e.g. 260, 258-a)")
    state = asyncio.run(manager_state(session=a.session))
    print(json.dumps(public(state), ensure_ascii=False, indent=2) if a.json else render(state))
    return 0 if state["current"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
