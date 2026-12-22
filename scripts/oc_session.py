#!/usr/bin/env python3
"""oc_session.py — SUB-SESSIONS of the Manager Sessions stream and Ledger curation: the mechanics only.

Destination 2 (U9-P1):
- Watch holder and primary manager session are read from Room.seat('role:watch') / Room.seat('role:primary')
  and caller identity from I-3 engine.identity.session_identity().
- Zero free-string actor override, zero tag/title Ledger discovery, and zero legacy seat/doorbell helpers.
- A program's Ledger handle is read strictly from Room.program(P).get('ledger') (never by tag or title scan).
  Programs whose ledger is null/absent are listed as `not recorded` naming
  `oc.sh room program-meta set [ap:P] --ledger [ap:L]`, and curate/bundle refuse loudly naming that act.
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime
import json
import os
from pathlib import Path
import re
import sys
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from manager_session_ids import (  # noqa: E402
    extract_from_dock_name,
    format_short_stamp,
    parse_manager_session,
)
import oc_ledger  # noqa: E402  — the one Ledger reader and Curation-line writer, shared with the boom
from oc_ledger import _ledger_text  # noqa: E402


def _open_wf():
    from oc_view import Workflowy

    return Workflowy()


def _open_wf_http():
    from oc_view import WorkflowyHTTP

    return WorkflowyHTTP()

MANAGER_SESSIONS_DOCK = "adee3c89-5cf4-4c77-8887-a7c08b28f5cf"
SUB_SESSIONS_CONTAINER = "1a58a7e3-7783-412d-a275-3a794527ed72"
PRIMARY_FAMILY = "curated"
SUB_FAMILY = "subcurated"
GROUP_NAME = "OpenCode | Manager Sessions SUB-SESSION CURATION (re-root only) - DO NOT CHANGE"
CONTAINER_MARK = "🧩 SUB-SESSIONS"
CONTAINER_TOPIC = (
    "🧩 SUB-SESSIONS — one page per sub-session (its Residue + Board, written only by it): "
    "🟢 live · 🔚 closed · folded = completed"
)
LIVE, CLOSED = "🟢", "🔚"
WATCH_TAG = "mgr-watch"
KIND_TAGS = (WATCH_TAG,)
SUB_KINDS = {
    "watch": {
        "topic": "watch",
        "tags": (WATCH_TAG,),
        "page": "[ap:DRIVZS]",
        "job": "the watch",
        "line": "🔭 You are the watch: read [ap:DRIVZS] in full and follow it.",
    },
}
TAG_ROLES = {
    WATCH_TAG: {
        "line": "- **Watch:** this page carries the `#mgr-watch` badge; the badge does not establish a managed watch or coverage.\n",
        "print": "watch    : #mgr-watch is the page badge, not a managed watch or coverage receipt",
        "first": "runs the watch",
        "others": "stand down at their next wake",
    },
}

_AP_PREFIX = re.compile(r"^\s*\[ap:[A-Z0-9]+\]\s*")
_AP_HANDLE = re.compile(r"\[ap:([A-Za-z0-9]{6})\]")
_SESSION_DOCK = re.compile(r"^Manager-Session-(\d{1,4})(?![\d-])")
_PAGE_ID = re.compile(r"Sub-session\s+(\d{3,4})-([a-z])\b")
_SUB_DOCK_LINE = re.compile(r"\*\*Sub-Dock:\*\*\s*`([0-9a-f]{8}-[0-9a-f-]{27})`")


# ----------------------------------------------------------------------------- local helpers


def bare(name: str) -> str:
    return _AP_PREFIX.sub("", name or "")


def when(ts: Any) -> str:
    try:
        return datetime.fromtimestamp(int(ts)).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OSError):
        return "?"


def now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def today() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def note_json(txt: str) -> dict | None:
    try:
        j = json.loads(txt)
    except (json.JSONDecodeError, TypeError):
        return None
    return j if isinstance(j, dict) else None


def parse_session_id(raw: Any) -> tuple[str, str | None]:
    try:
        msid = parse_manager_session(raw, allow_bare=True)
    except ValueError as error:
        raise ValueError(f"not a Manager session number: {raw!r} (expected NNN or NNN-x, e.g. 084 or 084-b)") from error
    return f"{msid.ordinal:03d}", (msid.sub_ordinal or None)


def normalize_session_id(raw: Any) -> str:
    nnn, letter = parse_session_id(raw)
    return format_short_stamp(parse_manager_session(f"{nnn}{letter or ''}", allow_bare=True))


def _read_text_source(path: str, *, strip: bool = True, allow_empty: bool = False) -> str:
    text = sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
    if strip:
        text = text.strip()
    if not text and not allow_empty:
        raise ValueError("empty input")
    return text


def prose_flag(parser, flag, *, file_flags=(), group=None, required=False, strip=True, allow_empty=False, **kwargs):
    positional = not flag.startswith("-")
    files = file_flags or (("--" if positional else "") + flag.replace("_", "-") + "-file",)
    if positional:
        kwargs.update(nargs="?", default=argparse.SUPPRESS)

    def from_file(path):
        try:
            return _read_text_source(path, strip=strip, allow_empty=allow_empty)
        except (OSError, UnicodeError, ValueError, SystemExit) as error:
            parser.exit(2, f"{parser.prog}: error: {files[0]} {path!r}: {error}\n")

    target = group if group is not None else parser.add_mutually_exclusive_group(required=required)
    inline = target.add_argument(flag, **kwargs)
    file_options = dict(kwargs)
    file_options.pop("nargs", None)
    file_options.update(
        dest=inline.dest,
        default=argparse.SUPPRESS,
        metavar="PATH",
        type=from_file,
        help=f"{kwargs.get('help', 'the same text')}; UTF-8 file, or - for stdin.",
    )
    target.add_argument(*files, **file_options)
    return inline


async def cached_children(wf: Workflowy, handle: str) -> tuple[str, list[dict]]:
    txt = await wf.call(
        "glimpse",
        "run",
        {
            "root_handle": handle,
            "recursive": False,
            "descend_policy": "all",
            "allow_anchor_dock": True,
            "headings_only": True,
            "include_rows": True,
        },
    )
    j = note_json(txt)
    if not j or j.get("error") or j.get("success") is False or not isinstance(j.get("rows"), list):
        raise RuntimeError(f"cache child inventory of {handle} failed: {txt[:200]}")
    rows = j["rows"]
    roots = [r for r in rows if r.get("depth") == 0]
    if len(roots) != 1 or not roots[0].get("uuid"):
        raise RuntimeError(f"cache child inventory of {handle} has no unique root")
    return roots[0]["name"], [r for r in rows if r.get("depth") == 1]


async def cached_note(wf: Workflowy, handle: str) -> tuple[str, str]:
    txt = await wf.call("node", "scry", {"root_handle": handle, "depth": 0, "size_limit": 1, "allow_anchor_dock": True})
    j = note_json(txt)
    root = j.get("root") if j else None
    if not j or j.get("error") or j.get("success") is False or not isinstance(root, dict) or not root.get("id"):
        raise RuntimeError(f"cache note read of {handle} failed: {txt[:200]}")
    return root.get("name") or "", root.get("note") or ""


async def jcall(wf: Workflowy, family: str, verb: str, params: dict) -> dict:
    """A Workflowy call whose reply must be JSON with success: true. Raises otherwise (never guesses)."""
    txt = await wf.call(family, verb, params)
    j = note_json(txt)
    if not j or j.get("success") is False or j.get("error"):
        raise SystemExit(f"❌ {family}.{verb} failed: {txt[:400]}")
    return j


async def rows_of(wf: Workflowy, dock: str, include_completed: bool = False) -> list[dict]:
    """Direct children of a Dock (full rows). Falls back to name/uuid only for a plain node."""
    txt = await wf.call(
        "anchor",
        "dock.peek",
        {"dock_handle": dock, "detail": "full", "include_completed": include_completed},
    )
    j = note_json(txt)
    if j and j.get("success") and isinstance(j.get("rows"), list):
        return j["rows"]
    return await wf.children(dock)


def new_uuid(ack: dict) -> str:
    d = ack.get("detail") or {}
    ids = d.get("root_node_ids") or []
    if d.get("uuid"):
        return d["uuid"]
    if ids:
        return ids[0]
    raise SystemExit(f"❌ no node id in the acknowledgement: {json.dumps(ack)[:300]}")


def _check_room(answer: Any, verb: str) -> dict[str, Any]:
    if not isinstance(answer, dict) or answer.get("ok") is False or answer.get("error"):
        err = answer.get("error") if isinstance(answer, dict) else answer
        if isinstance(err, dict):
            raise RuntimeError(f"Room.{verb} failed ({err.get('code') or 'room_error'}): {err.get('message') or err}")
        raise RuntimeError(f"Room.{verb} failed: {err}")
    return answer


def _normalize_program_handle(handle: str) -> str:
    s = str(handle or "").strip()
    m = _AP_HANDLE.search(s)
    if m:
        return f"[ap:{m.group(1).upper()}]"
    if re.fullmatch(r"[A-Za-z0-9]{6}", s):
        return f"[ap:{s.upper()}]"
    return s


class Ctx:
    def __init__(self, a: argparse.Namespace) -> None:
        self.root = a.root
        self.primary = a.primary_family
        self.sub = a.sub_family
        self.group = a.group
        self.container = a.container

    async def find_container(self, wf: Workflowy, required: bool = True) -> str | None:
        if self.container:
            return self.container
        for r in await rows_of(wf, self.root):
            if CONTAINER_MARK in bare(r.get("name", "")):
                self.container = r["uuid"]
                return self.container
        if required:
            raise SystemExit(f"❌ no '{CONTAINER_MARK}' container at the root — run `oc.sh session setup` first")
        return None

    async def find_group(self, wf: Workflowy, required: bool = True) -> str | None:
        if self.group:
            return self.group
        j = await jcall(wf, "slice_group", "list", {"detail": "full"})
        for g in j.get("slice_groups", []):
            if g.get("short_name") == GROUP_NAME.split("|", 1)[-1].strip() or (
                g.get("tags") == [self.sub] and (g.get("root_uuid") or "").startswith(self.root[:8])
            ):
                self.group = g["id"]
                return self.group
        if required:
            raise SystemExit(f"❌ no '{self.sub}' slice group — run `oc.sh session setup` first")
        return None

    async def pages(self, wf: Workflowy, include_completed: bool = False) -> list[dict]:
        """Every sub-session page: {id, state, name, uuid, ap_id, modified_at, completed}."""
        out = []
        for r in await rows_of(wf, await self.find_container(wf), include_completed):
            name = bare(r.get("name", ""))
            m = _PAGE_ID.search(name)
            if not m:
                continue
            state = LIVE if name.startswith(LIVE) else CLOSED if name.startswith(CLOSED) else "?"
            if r.get("completed"):
                state = "folded"
            out.append(
                {
                    "id": f"{m.group(1)}-{m.group(2)}",
                    "state": state,
                    "name": name,
                    "uuid": r.get("uuid"),
                    "ap_id": r.get("ap_id"),
                    "modified_at": r.get("modified_at"),
                    "completed": bool(r.get("completed")),
                }
            )
        return out

    async def page(self, wf: Workflowy, sid: str) -> dict:
        nnn, letter = parse_session_id(sid)
        if not letter:
            raise SystemExit(f"❌ '{sid}' is a primary session number; a sub-session looks like {nnn}-b")
        want = f"{nnn}-{letter}"
        hits = [p for p in await self.pages(wf, include_completed=True) if p["id"] == want]
        if not hits:
            raise SystemExit(f"❌ no page for sub-session {want} in the {CONTAINER_MARK} container")
        live = [p for p in hits if not p["completed"]]
        p = (live or hits)[0]
        _, note = await wf.read_note(p["uuid"])
        m = _SUB_DOCK_LINE.search(note)
        if not m:
            raise SystemExit(f"❌ the page for {want} has no '**Sub-Dock:** `uuid`' line — fix the page by hand")
        p["sub_dock"] = m.group(1)
        return p


# ----------------------------------------------------------------------------- sub-session commands


async def cmd_setup(ctx: Ctx, a: argparse.Namespace) -> int:
    async with _open_wf() as wf:
        c = await ctx.find_container(wf, required=False)
        if c:
            print(f"✅ container exists: {c}")
        else:
            desc = (
                "# 🧩 SUB-SESSIONS\n\n"
                "One page per **sub-session** of this stream: a second chat working inside the Manager Sessions "
                "system while a primary session is open. Each page has a `## Residue` and a `## Board` section and "
                "is written **only by its own sub-session**.\n\n"
                "- 🟢 **live**: the sub-session is running. The primary leaves it alone and mentions it in one line.\n"
                "- 🔚 **closed**: set at the sub-session's final curation. The primary folds it: merges its pointers "
                "into Residue and its rows into the Board, then completes the page (`oc.sh session fold`).\n"
                "- Completed pages are folded history: hidden from peeks, kept.\n\n"
                "Every session start peeks this Dock right after Residue. This Dock carries `#curated--suppress`, "
                "so nothing here reaches the primary curation tail. Spec [ap:5GCCXZ]."
            )
            ack = await jcall(
                wf,
                "anchor",
                "dock.create",
                {
                    "topic": CONTAINER_TOPIC,
                    "description": desc,
                    "parent_handle": ctx.root,
                    "local": True,
                    "extra_tags": [f"{ctx.primary}--suppress"],
                },
            )
            c = new_uuid(ack)
            print(f"✅ created the container {c} (#{ctx.primary}--suppress)")
        g = await ctx.find_group(wf, required=False)
        if g:
            print(f"✅ group exists: {g}")
        else:
            ack = await jcall(
                wf,
                "slice_group",
                "create",
                {
                    "name": GROUP_NAME,
                    "root_handle": ctx.root,
                    "tags": [ctx.sub],
                    "description": (
                        f"Shared by every sub-session. ONLY EVER RUN RE-ROOTED at ONE sub-Dock "
                        f"(root_handle = the sub-Dock, recent: 'curated', match_scope: 'name', "
                        f"descend_policy: 'all', headings_only: true). Run globally, one sub-session's "
                        f"checkpoint hides another's items (083 test R4). `oc.sh session tail NNN-x` "
                        f"does it right. Sub-Docks carry #{ctx.sub}--expand; checkpoints carry #{ctx.sub}."
                    ),
                },
            )
            g = (ack.get("slice_group") or {}).get("id") or (ack.get("detail") or {}).get("id")
            ctx.group = None
            g = g or await ctx.find_group(wf)
            print(f"✅ created the group {g} (family {ctx.sub})")
    return 0


def kind_topic(kind: dict, topic: str | None) -> str:
    if not topic:
        return kind["topic"]
    said = topic.lower()
    for other in SUB_KINDS.values():
        if other is not kind and kind["topic"] in other["topic"]:
            said = said.replace(other["topic"], " ")
    if re.search(rf"(?<![\w-]){re.escape(kind['topic'])}(?![\w-])", said):
        return topic
    return f"{kind['topic']} · {topic}"


async def current_watch_holder(*, room: Any = None) -> dict[str, Any] | None:
    """Read the current watch seat holder strictly from Room.seat('role:watch')."""

    def work():
        from engine.room import Room

        owned = room is None
        active = Room.open() if owned else room
        try:
            ans = _check_room(active.seat("role:watch"), "seat('role:watch')")
            data = ans.get("data") or {}
            if data.get("status") != "held" or not data.get("holder"):
                return None
            return data
        finally:
            if owned:
                active.store.close()

    return await asyncio.to_thread(work)


def also_open(holder: dict[str, Any] | None, sid: str, tag: str = WATCH_TAG) -> str:
    """Name the recorded watch holder without teaching an unsupported hand-over command."""
    if holder is None or tag != WATCH_TAG:
        return ""
    who = str(holder.get("holder") or "").strip()
    num = holder.get("seat_number")
    label = f"{who} (seat #{num})" if who and num is not None else who
    if not label:
        return ""
    return (
        f"⚠️  role:watch currently held by {label} (Room); opening sub-session {sid} does not transfer coverage. "
        "The managed watch lifecycle remains unresolved; the standing client has no watch hand-over act."
    )


async def watch_tenure(action: str, sid: str, page: str, *, room: Any = None, environ: dict | None = None) -> str:
    """Report Room watch facts and attested identity without inventing a supported watch lifecycle command."""
    from engine.identity import IdentityRefused, session_identity

    holder = await current_watch_holder(room=room)
    if action == "close":
        if holder is None:
            return "role:watch has no holder in Room; nothing to stand down"
        return (
            f"role:watch is held by {holder.get('holder')} in Room; "
            "the managed watch lifecycle remains unresolved; the standing client has no watch stop act"
        )
    try:
        conversation = session_identity(environ)
    except IdentityRefused as err:
        return (
            f"⚠️ caller identity unavailable ({err.code}); "
            "the managed watch lifecycle remains unresolved; no supported watch hand-over act is available"
        )
    if holder is not None and holder.get("holder") == conversation:
        return f"{conversation} already holds role:watch in Room"
    return (
        f"caller {conversation}: the managed watch lifecycle remains unresolved; "
        "the standing client cannot bind this session to role:watch"
    )


# @beacon[
#   id=oc-session@cmd_sub,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Create the sub-Dock and Residue/Board page with attested-identity guidance; an attested manager_sub declares its label and socket in one state transaction. Claim recorded only when both CAS calls return True; otherwise read Room's stored values, report each outcome and exit non-zero without extra locks or Workflowy rollback. Unattested and non-manager_sub calls still leave their pages and report not recorded; generated guidance never teaches a caller-supplied session stamp, and a watch badge does not establish managed coverage.,
# ]
async def cmd_sub(
    ctx: Ctx,
    a: argparse.Namespace,
    *,
    store: Any = None,
    environ: dict[str, str] | None = None,
) -> int:
    kind = SUB_KINDS.get(getattr(a, "kind", None) or "")
    async with _open_wf() as wf:
        container = await ctx.find_container(wf)
        if a.parent_dock:
            parent_uuid, parent_name = a.parent_dock, None
            for r in await rows_of(wf, ctx.root):
                if (r.get("uuid") or "").startswith(a.parent_dock[:8]):
                    parent_uuid, parent_name = r["uuid"], bare(r.get("name", ""))
            m = _SESSION_DOCK.match(parent_name or "")
            if not m:
                raise SystemExit("❌ --parent-dock must be a Manager-Session-NNN Dock directly under the root")
            nnn = f"{int(m.group(1)):03d}"
        else:
            sessions = {}
            for r in await rows_of(wf, ctx.root):
                m = _SESSION_DOCK.match(bare(r.get("name", "")))
                if m:
                    sessions[int(m.group(1))] = r
            if not sessions:
                raise SystemExit("❌ no Manager-Session-NNN Dock at the root to hang a sub-session from")
            want = int(parse_session_id(a.parent)[0]) if a.parent else max(sessions)
            if want not in sessions:
                raise SystemExit(f"❌ no Manager-Session-{want:03d} Dock at the root (archived? pass --parent-dock)")
            parent_uuid, nnn = sessions[want]["uuid"], f"{want:03d}"
        used = set()
        for r in await rows_of(wf, parent_uuid, include_completed=True):
            m = re.match(rf"^Manager-Session-{nnn}-([a-z])\b", bare(r.get("name", "")))
            if m:
                used.add(m.group(1))
        pages = await ctx.pages(wf, include_completed=True)
        used |= {p["id"].split("-")[1] for p in pages if p["id"].startswith(nnn + "-")}
        if a.letter:
            letter = a.letter.lower()
            if letter in used:
                raise SystemExit(f"❌ {nnn}-{letter} already exists")
        else:
            free = [c for c in "abcdefghijklmnopqrstuvwxyz" if c not in used]
            if not free:
                raise SystemExit("❌ no letters left")
            letter = free[0]
        sid = f"{nnn}-{letter}"
        words = kind_topic(kind, a.topic) if kind else a.topic
        topic = f" — {words}" if words else ""
        tags = list(kind["tags"]) if kind else []
        holder = await current_watch_holder() if WATCH_TAG in tags else None
        also = [n for n in (also_open(holder, sid, t) for t in tags if t in TAG_ROLES) if n]
        if a.dry_run:
            print(
                f"(dry run) would create sub-Dock Manager-Session-{sid}{topic} under {parent_uuid} and its page "
                f"in {container}"
                + (f", the page tagged {' '.join('#' + t for t in tags)}" if tags else "")
                + (f", and print: {kind['line']}" if kind else "")
            )
            for n in also:
                print(n)
            return 0
        ack = await jcall(
            wf,
            "anchor",
            "dock.create",
            {
                "topic": f"Manager-Session-{sid}{topic}",
                "description": (
                    f"Sub-session {sid} of Manager-Session-{nnn}: its captures go here. Its Residue + "
                    f"Board page is in the {CONTAINER_MARK} container at the Manager Sessions root. "
                    f"Suppressed from the primary curation tail; curated only by `oc.sh session tail {sid}`."
                ),
                "parent_handle": parent_uuid,
                "local": True,
                "extra_tags": [f"{ctx.primary}--suppress", f"{ctx.sub}--expand"],
            },
        )
        sub_dock = new_uuid(ack)
        content = (
            f"# 🧩 Sub-session {sid}\n\n"
            f"*Started {now()} inside Manager-Session-{nnn}{topic}. Written only by this sub-session. The "
            f"primary session never edits it; it folds it once the page shows {CLOSED}.*\n\n"
            f"- **Sub-Dock:** `{sub_dock}` (Manager-Session-{sid}; every capture goes there)\n"
            "- **Identity:** tooling uses the attested caller; Room label/socket recording depends on the actual declaration result.\n"
            f"- **Tail:** `oc.sh session tail {sid}` · **checkpoint** · **close** (final)\n"
            + (f"- **Job:** {kind['job']}, {kind['page']}\n" if kind else "")
            + "".join(TAG_ROLES[t]["line"] for t in tags if t in TAG_ROLES)
            + "\n## Residue\n\n"
            "*Current focus, active items, cautions: what the primary merges into Residue when it folds this "
            "page.*\n\n(nothing yet)\n\n"
            "## Board\n\n"
            "*Programs or sessions this sub-session seeds or follows, in the Board's own row shape. "
            "The primary merges them into the Board when it folds this page.*\n\n(none)\n"
        )
        ack = await jcall(
            wf,
            "anchor",
            "point.capture",
            {
                "parent_handle": container,
                "ap_id": "auto",
                "content": content,
                "name": f"{LIVE} Sub-session {sid} · Residue + Board (written only by {sid}){topic}",
                **({"tags": tags} if tags else {}),
            },
        )
        page_ap = (ack.get("detail") or {}).get("ap_id")
        page_uuid = new_uuid(ack)
        print(f"✅ sub-session {sid} started")
        print(f"   sub-Dock : {sub_dock}  (Manager-Session-{sid}, inside Manager-Session-{nnn})")
        print(f"   page     : {page_ap}  {page_uuid}  ({CONTAINER_MARK})")
        print("   identity : tooling uses the attested caller; Room label/socket recording is reported below")
    from engine.identity import IdentityRefused, session_identity
    from engine.room import Room
    from engine.state import StateRefused, sessions as state_sessions
    from engine.store import Store

    env = os.environ if environ is None else environ
    self_sid: str | None = None
    try:
        self_sid = session_identity(env)
    except IdentityRefused as err:
        print(f"   not recorded: no attested session identity ({err.code})")

    if self_sid is not None:
        owned = store is None
        active_store = Store.open() if owned else store
        try:
            active_room = Room.over(active_store)
            row_ans = active_room.session(self_sid, live=False)
            if not isinstance(row_ans, dict) or row_ans.get("ok") is not True:
                err = (row_ans or {}).get("error") if isinstance(row_ans, dict) else {}
                code = (err or {}).get("code") or "not_found"
                print(f"   not recorded: session {self_sid} row unavailable ({code})")
            else:
                role = (row_ans.get("data") or {}).get("role")
                if role != "manager_sub":
                    print(f"   not recorded: this conversation's row is role {role!r}")
                else:
                    try:
                        with active_store.write("state") as tx:
                            label_written = state_sessions.declare_label(
                                tx, session=self_sid, label=sid, env=env
                            )
                            socket_written = state_sessions.declare_socket(
                                tx, session=self_sid, socket=page_ap, env=env
                            )
                    except StateRefused as err:
                        print(f"❌ {err.code}: {err.message}")
                        return 1
                    if label_written is True and socket_written is True:
                        print(f"   recorded : label {sid} · socket {page_ap} on {self_sid}")
                    else:
                        stored_ans = active_room.session(self_sid, live=False)
                        stored = (
                            stored_ans.get("data")
                            if isinstance(stored_ans, dict) and stored_ans.get("ok") is True
                            else None
                        )
                        if isinstance(stored, dict):
                            stored_label = stored.get("label")
                            stored_socket = stored.get("socket")
                            stored_note = (
                                "existing stored: label "
                                f"{stored_label if stored_label is not None else '(none)'} · socket "
                                f"{stored_socket if stored_socket is not None else '(none)'}"
                            )
                        else:
                            err = (stored_ans or {}).get("error") if isinstance(stored_ans, dict) else {}
                            code = (err or {}).get("code") or "unavailable"
                            stored_note = f"existing stored values unavailable ({code})"
                        print(
                            f"   not recorded on {self_sid}: "
                            f"label {sid} {'recorded' if label_written else 'not recorded'}; "
                            f"socket {page_ap} {'recorded' if socket_written else 'not recorded'} "
                            f"({stored_note})"
                        )
                        return 1
        finally:
            if owned:
                active_store.close()
    if WATCH_TAG in tags:
        print(f"   Watch    : {await watch_tenure('open', sid, page_uuid)}")
    for t in tags:
        if t in TAG_ROLES:
            print(f"   {TAG_ROLES[t]['print']}")
    for n in also:
        print(n)
    if kind:
        print(kind["line"])
    return 0


async def cmd_list(ctx: Ctx, a: argparse.Namespace) -> int:
    async with _open_wf() as wf:
        pages = await ctx.pages(wf, include_completed=a.all)
    if not pages:
        print("(no sub-session pages" + ("" if a.all else " live or closed; --all shows folded ones") + ")")
        return 0
    order = {LIVE: 0, CLOSED: 1, "?": 2, "folded": 3}
    for p in sorted(pages, key=lambda p: (order.get(p["state"], 9), p["id"])):
        label = {LIVE: "🟢 live  ", CLOSED: "🔚 closed", "folded": "✓ folded"}.get(p["state"], "? unknown")
        print(f"{label}  {p['id']:<7} {p.get('ap_id') or '':<12} last touched {when(p['modified_at'])}  · {p['name'][:90]}")
    return 0


# @beacon[
#   id=oc_session_resume@0,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=`resume NNN-x`: a NEW chat taking over an existing sub-session confirms it exists and is valid (page found and live, sub-Dock present and named for it), then prints its handles, authored page identifier and uncurated-tail count. Read-only: never creates, never flips an emoji.,
# ]
async def cmd_resume(ctx: Ctx, a: argparse.Namespace) -> int:
    async with _open_wf() as wf:
        p = await ctx.page(wf, a.id)
        sid = p["id"]
        try:
            dock_name, _ = await wf.read_note(p["sub_dock"])
        except Exception as e:
            raise SystemExit(f"❌ {sid}: its page names sub-Dock {p['sub_dock']}, which cannot be read ({e})")
        if f"Manager-Session-{sid}" not in dock_name:
            raise SystemExit(
                f"❌ {sid}: sub-Dock {p['sub_dock'][:8]} is not named Manager-Session-{sid} (it reads: {dock_name[:100]})"
            )
        n = _tail_items(await _tail_text(wf, ctx, p["sub_dock"]))
    page = p.get("ap_id") or p["uuid"]
    if p["state"] == "folded":
        raise SystemExit(
            f"❌ {sid} was folded by the primary (its page is completed): it cannot be resumed. "
            "Start a fresh sub-session with `oc.sh session sub` instead."
        )
    if p["state"] == CLOSED:
        print(
            f"⚠️  {sid} is 🔚 closed, not folded. If the work continues, reopen it first: change the page's "
            f"leading {CLOSED} back to {LIVE} (node.update_emoji on {page})."
        )
    elif p["state"] != LIVE:
        print(f"⚠️  {sid}: the page's state is unclear (name: {p['name'][:80]})")
    else:
        print(f"✅ {sid} is 🟢 live and valid: you may take it over")
    print(f"   page     : {page}  ({p['uuid']}; last touched {when(p['modified_at'])})")
    print(f"   sub-Dock : {p['sub_dock']}  ({dock_name[:80]})")
    print(f"   page id  : {sid}")
    print(f"   tail     : {n} uncurated item(s)  (`oc.sh session tail {sid}`)")
    print(
        "   next     : read the primary's Residue and Board, then this page in full (its Residue and Board "
        "sections are now yours), then the tail headings; read the Anchor Points they point at as needed"
    )
    return 0


async def _tail_text(wf: Workflowy, ctx: Ctx, sub_dock: str) -> str:
    return await wf.call(
        "glimpse",
        "run",
        {
            "group_handle": await ctx.find_group(wf),
            "root_handle": sub_dock,
            "recent": "curated",
            "match_scope": "name",
            "descend_policy": "all",
            "headings_only": True,
        },
    )


def _tail_items(txt: str) -> int:
    return sum(1 for ln in txt.splitlines() if ln.startswith("##"))


async def cmd_tail(ctx: Ctx, a: argparse.Namespace) -> int:
    async with _open_wf() as wf:
        p = await ctx.page(wf, a.id)
        txt = await _tail_text(wf, ctx, p["sub_dock"])
    n = _tail_items(txt)
    print(f"# uncurated tail of sub-session {p['id']} (sub-Dock {p['sub_dock'][:8]}; page {p.get('ap_id')}): {n} item(s)\n")
    print(txt if n else "(empty: nothing captured since the last checkpoint)")
    return 0


async def cmd_checkpoint(ctx: Ctx, a: argparse.Namespace) -> int:
    async with _open_wf() as wf:
        p = await ctx.page(wf, a.id)
        ack = await jcall(
            wf,
            "anchor",
            "point.capture",
            {
                "parent_handle": p["sub_dock"],
                "content": "",
                "name": f"🔖 {ctx.sub} · {now()} · sub-session {p['id']} · page → {p.get('ap_id') or p['uuid']}",
                "tags": [ctx.sub],
            },
        )
    print(f"✅ checkpoint {new_uuid(ack)} in sub-session {p['id']}'s sub-Dock (#{ctx.sub})")
    return 0


# @beacon[
#   id=oc-session@cmd_close,
#   slice_labels=opc-basic,opc-manager,opc-session-lifecycle,
#   kind=ast,
#   comment=Close the curated page and report badge/watch projection before native self-stop. Resolve its exact recorded NNN-x label through Room.session_by_label and declare explicit close plus its oc_session.close provenance through oc_seat.stop_session. Missing managed rows and Core/native failures remain separate partial engine results; no page emoji proves engine closure or transfers watch tenure.,
# ]
async def cmd_close(ctx: Ctx, a: argparse.Namespace) -> int:
    """Project page closure first, then separately commit administrative close with its oc_session.close origin through the shared door."""
    inbox = ""
    carried: list[str] = []
    async with _open_wf() as wf:
        p = await ctx.page(wf, a.id)
        if p["state"] != LIVE and not a.force:
            raise SystemExit(f"❌ {p['id']} is '{p['state']}', not 🟢 live (--force to close anyway)")
        n = _tail_items(await _tail_text(wf, ctx, p["sub_dock"]))
        if n and not a.force:
            raise SystemExit(
                f"❌ {p['id']} still has {n} uncurated item(s): curate, `checkpoint`, then close (--force to close anyway)"
            )
        await jcall(wf, "node", "update_emoji", {"node_handle": p["uuid"], "emoji": CLOSED})
        carried = [t for t in KIND_TAGS if re.search(rf"(?:^|\s)#{t}(?=\s|$)", p["name"])]
        if carried:
            marks = " ".join(f"#{t}" for t in carried)
            try:
                await jcall(wf, "tag", "remove", {"node_handle": p["uuid"], "tags": carried})
                inbox = f" {marks} removed: " + "; ".join({WATCH_TAG: "the watch badge is cleared from this page"}[t] for t in carried) + ". Badge removal does not stop the native session or transfer watch coverage."
            except SystemExit as e:
                inbox = (
                    f" ⚠️ {marks} NOT removed ({str(e.code)[:200]}); the page is closed but its watch badge remains. Take "
                    "the tag off by hand (tag.remove on the page). Badge projection does not stop the native session or transfer watch coverage."
                )
    print(
        f"✅ {p['id']} closed (🟢 → 🔚).{inbox} The primary folds it at its next curation: merge the page's Residue "
        f"and Board sections, then `oc.sh session fold {p['id']} --merged`.",
        flush=True,
    )
    if WATCH_TAG in carried:
        print(f"   Watch    : {await watch_tenure('close', p['id'], p['uuid'])}", flush=True)

    from engine.room import Room
    import oc_backend
    import oc_seat

    active = Room.open()
    try:
        answer = active.session_by_label(p["id"])
    finally:
        active.store.close()
    if not answer.get("ok"):
        error = answer.get("error") or answer
        code = error.get("code") or answer.get("code")
        detail = error.get("message") or answer.get("message")
        print(f"⚠️ Engine close not recorded for {p['id']}: {code}: {detail}", file=sys.stderr)
        return 1
    try:
        receipt = oc_seat.stop_session(
            answer["data"]["id"], explicit_close=True, entry_point="oc_session.close",
        )
    except (oc_backend.SeatError, RuntimeError) as error:
        print(f"⚠️ Engine close failed after page projection for {p['id']}: {error}", file=sys.stderr)
        return 1
    print("Engine close: " + json.dumps(receipt, ensure_ascii=False), flush=True)
    native = receipt.get("stop_result") or {}
    return 1 if receipt.get("desk_item") or native.get("status") in ("not_known", "close_stuck", "scope_stop_failed") else 0


async def cmd_fold(ctx: Ctx, a: argparse.Namespace) -> int:
    if not a.merged:
        raise SystemExit(
            "❌ fold completes the page, so merge first: carry its live Residue pointers into Residue and "
            "its Board rows into the Board, then re-run with --merged"
        )
    async with _open_wf() as wf:
        p = await ctx.page(wf, a.id)
        if p["completed"]:
            print(f"(already folded: {p['id']})")
            return 0
        if p["state"] != CLOSED and not a.force:
            raise SystemExit(
                f"❌ {p['id']} is '{p['state']}', not 🔚 closed. A live sub-session is left alone; an "
                "orphan is rescued with tail → checkpoint → close → fold (--force skips this check)"
            )
        await jcall(wf, "node", "complete", {"node_handle": p["uuid"]})
    print(f"✅ {p['id']} folded: its page is completed (hidden from peeks, kept as history)")
    return 0


# ----------------------------------------------------------------------------- ledgers (Room programs.ledger ONLY)


# @beacon[
#   id=oc-session@ledger_curation_items,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The curation items in their old shape, over the shared parser (oc_ledger.parse): every latest hold (its fate without group=, whatever the status) and every open item with no fate (needs fate · status), in table order; conditions stay whole.,
# ]
def ledger_curation_items(note: str) -> list[dict]:
    out = []
    for item in oc_ledger.parse(note):
        row = {k: item[k] for k in ("id", "kind", "summary", "status")}
        if item["state"] == oc_ledger.HELD:
            out.append({**row, "curation": _ledger_text(item["fate"])})
        elif item["state"] == oc_ledger.NEEDS_FATE:
            out.append({**row, "curation": "needs fate · " + _ledger_text(item["status"])})
    return out


def declare_ledger_act(program_handle: str) -> str:
    return f"oc.sh room program-meta set {program_handle} --ledger [ap:L]"


def declared_ledgers(handles: list[str] | None = None, *, room: Any = None) -> list[dict[str, Any]]:
    """Read programs and their declared `ledger` handle strictly from Room (zero Workflowy tag/title scan).

    Each returned row has `{"program": "[ap:P]", "title": str, "ledger": str | None}`.
    """
    from engine.room import Room

    owned = room is None
    active = Room.open() if owned else room
    try:
        rows: list[dict[str, Any]] = []
        if handles:
            for raw in handles:
                pid = _normalize_program_handle(raw)
                ans = _check_room(active.program(pid, live=False), f"program({pid})")
                data = ans.get("data") or {}
                ledger = data.get("ledger")
                rows.append(
                    {
                        "program": str(data.get("id") or pid),
                        "title": str(data.get("title") or data.get("id") or pid),
                        "ledger": str(ledger).strip() if isinstance(ledger, str) and ledger.strip() else None,
                    }
                )
            return rows

        cursor: str | None = None
        seen: set[str] = set()
        while True:
            ans = _check_room(active.programs(include_sealed=False, live=False, limit=100, cursor=cursor), "programs")
            for data in ans.get("items") or []:
                if not isinstance(data, dict):
                    continue
                pid = str(data.get("id") or "").strip()
                if not pid:
                    continue
                ledger = data.get("ledger")
                rows.append(
                    {
                        "program": pid,
                        "title": str(data.get("title") or pid),
                        "ledger": str(ledger).strip() if isinstance(ledger, str) and ledger.strip() else None,
                    }
                )
            nxt = ans.get("next_cursor") if ans.get("has_more") else None
            if not nxt or nxt in seen:
                break
            seen.add(nxt)
            cursor = nxt
        return rows
    finally:
        if owned:
            active.store.close()


# @beacon[
#   id=oc-session@cmd_ledgers,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Ledger views over Room.programs()/Room.program(P).get('ledger') with zero #prog-ledger tag or title discovery: programs without a recorded ledger print `not recorded` naming `oc.sh room program-meta set [ap:P] --ledger [ap:L]`; recorded Ledgers read via cache-only note fetch.,
# ]
async def cmd_ledgers(ctx: Ctx, a: argparse.Namespace, *, room: Any = None) -> int:
    action = getattr(a, "action", None)
    if action == "batch":
        return await ledgers_batch(a, room=room)
    if action in ("curate", "bundle"):
        return await ledgers_write(a, room=room)
    found = declared_ledgers(a.program or None, room=room)
    with_ledger = [f for f in found if f["ledger"]]
    unrecorded = [f for f in found if not f["ledger"]]
    scope = "program(s) " + ", ".join(a.program) if a.program else "Room open programs"
    print(f"# Ledgers: {scope} · {len(with_ledger)} recorded · {len(unrecorded)} not recorded\n")
    if a.full:
        print(
            "Curate an open item by appending ONE line to the Ledger's `## Curation` list with node.edit "
            "(read the note first) or `ledgers curate`: `- CF-nn · curated · Manager-Session-NNN · <date> · "
            "<fate>[ · group=‹name›]`.\n"
        )
    elif action == "items":
        print(
            "Per group (subgroups after their parent), then ungrouped: every fate once and whole, then its "
            "items. curate gives chosen items or a whole group a fate or a group; bundle promotes chosen items "
            "into one new AP (--help).\n"
        )
    else:
        print(
            "Held groups (name · count) and items needing a fate. items --program P --group G lists a group's "
            "items and conditions; --full prints whole notes; --help for curate and bundle.\n"
        )

    notes_by_prog: dict[str, tuple[str, str]] = {}
    if with_ledger:
        async with _open_wf_http() as wf:
            fetched = await asyncio.gather(*(cached_note(wf, f["ledger"]) for f in with_ledger))
            for f, result in zip(with_ledger, fetched):
                notes_by_prog[f["program"]] = result
            for f in found:
                if not f["ledger"]:
                    print(
                        f"## {f['program']} ({_ledger_text(f['title'], 100)}) — ledger: not recorded\n"
                        f"  Declare with: `{declare_ledger_act(f['program'])}`\n"
                    )
                    continue
                name, note = notes_by_prog[f["program"]]
                clean_name = re.sub(r"^\[name:[^\]]*\]\s*", "", name)
                if not a.full:
                    label = f"Ledger {f['ledger']} · program {f['program']} ({_ledger_text(f['title'], 100)})"
                    items = oc_ledger.parse(note)
                    if action == "items":
                        chosen, missing = oc_ledger.items_selection(
                            items, a.groups or (), a.ids or (), a.closed, a.unfated
                        )
                        print("\n".join(oc_ledger.items_lines(label, items, chosen, missing)))
                    else:
                        print("\n".join(oc_ledger.peek_lines(label, items)))
                    continue
                print(f"## {clean_name}\n\n- node: `{f['ledger']}`\n- program: {f['program']} ({f['title']})\n")
                print(note.strip() or "(empty note)")
                _, sub = await cached_children(wf, f["ledger"])
                if sub:
                    print("\n**Children of this Ledger** (unusual; node.read each if relevant):")
                    for r in sub:
                        print(f"- `{r['uuid']}` {r['name']}")
                print("\n---\n")
    else:
        for f in unrecorded:
            print(
                f"## {f['program']} ({_ledger_text(f['title'], 100)}) — ledger: not recorded\n"
                f"  Declare with: `{declare_ledger_act(f['program'])}`\n"
            )
    return 0


def _primary_manager_stamp(*, room: Any = None) -> str | None:
    """Read the primary Manager's seat number strictly from Room.seat('role:primary')."""
    from engine.room import Room

    owned = room is None
    active = Room.open() if owned else room
    try:
        ans = _check_room(active.seat("role:primary"), "seat('role:primary')")
        data = ans.get("data") or {}
        if data.get("status") != "held":
            return None
        num = data.get("seat_number")
        if num is None:
            return None
        return f"{int(num):03d}"
    finally:
        if owned:
            active.store.close()


async def _ledger_actor(a: argparse.Namespace, *, room: Any = None) -> str | None:
    """Stamp from explicit --session NNN[-x], else Room.seat('role:primary') (zero free-string actor override)."""
    if getattr(a, "session", None) is not None:
        return f"Manager-Session-{normalize_session_id(a.session)}"
    raw = _primary_manager_stamp(room=room)
    if raw is None:
        return None
    return f"Manager-Session-{normalize_session_id(raw)}"


async def _append_curation(
    wf: Workflowy,
    ledger: str,
    handle: str,
    note: str,
    lines: list[str],
    created: str | None = None,
) -> int:
    text, separator = oc_ledger.append_text(note, lines)
    print(f"Appending to Ledger {handle}:\n{text}\n")
    try:
        reply = await wf.call("node", "append_note", {"node_handle": ledger, "text": text, "separator": separator})
        ack = note_json(reply)
        ok = bool(ack) and ack.get("success") is not False and not ack.get("error")
    except Exception as e:
        reply, ok = f"{type(e).__name__}: {e}", False
    if ok:
        print(f"✅ appended {len(lines)} line(s): {json.dumps(ack.get('detail') or ack, ensure_ascii=False)[:300]}")
        return 0
    print(f"❌ the append failed: {reply[:600]}")
    print(
        (
            f"The new AP {created} exists; these lines still need appending to Ledger {handle}:"
            if created
            else f"Nothing landed in Ledger {handle}; read its tail, then re-run or append these lines by hand:"
        )
        + f"\n{text}"
    )
    return 1


# @beacon[
#   id=oc-session@ledgers_write,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=curate and bundle strictly over Room.program(P).get('ledger'): refuses loudly naming `oc.sh room program-meta set [ap:P] --ledger [ap:L]` when unrecorded; uses --session or Room.seat('role:primary') with zero free-string actor override.,
# ]
async def ledgers_write(a: argparse.Namespace, *, room: Any = None) -> int:
    act = a.action
    if not a.program or len(a.program) != 1:
        raise SystemExit(f"❌ ledgers {act} writes one Ledger: pass exactly one --program (its program root)")
    if not (a.groups or a.ids):
        raise SystemExit(f"❌ ledgers {act} needs --group NAME or --ids LIST (each repeatable)")
    if act == "curate" and a.fate is None and a.set_group is None:
        print("Nothing to write: give --fate TEXT, --set-group NAME, or both.")
        return 1
    shared = getattr(a, "_ledger_reads", None)
    prog_row = shared.program(a.program[0]) if shared is not None else declared_ledgers([a.program[0]], room=room)[0]
    ledger_handle = prog_row["ledger"]
    if not ledger_handle:
        print(
            f"❌ ledger_not_recorded: {prog_row['program']} ({prog_row['title']}) has no recorded Ledger handle; "
            f"declare it with `{declare_ledger_act(prog_row['program'])}`. Nothing written.",
            file=sys.stderr,
        )
        return 1

    async with (shared if shared is not None else _open_wf_http()) as wf:
        reads = shared if shared is not None else _LedgerReads(wf, room=room)
        name, note = await reads.note(ledger_handle)
        program = prog_row["program"]
        print(f"Ledger {ledger_handle} · program {program} ({_ledger_text(prog_row['title'], 100)})")
        items = oc_ledger.parse(note)
        chosen, missing = oc_ledger.select(items, a.groups or (), a.ids or (), a.closed)
        if missing:
            print("not found: " + " · ".join(missing))
        if not chosen:
            print("Nothing selected; nothing written.")
            return 1
        fate, group, created = (a.fate, a.set_group, None) if act == "curate" else (None, None, None)
        if act == "bundle":
            markdown = oc_ledger.bundle_markdown(program, chosen)
            if not a.parent:
                print(markdown)
                return 0
        actor = await reads.actor(a)
        if actor is None:
            print("Nothing written: no Manager session number (no role:primary holder in Room). Pass --session NNN[-x].")
            return 1
        if act == "bundle":
            prog_name = _ledger_text(prog_row["title"], 60)
            title = a.name or f"Ledger items · {prog_name} · {_ledger_text(', '.join(i['id'] for i in chosen), 60)}"
            ack = await jcall(
                wf,
                "anchor",
                "point.capture",
                {"parent_handle": a.parent, "name": title, "content": markdown, "ap_id": "auto"},
            )
            ap = (ack.get("detail") or {}).get("ap_id")
            created = (ap if ap.startswith("[ap:") else f"[ap:{ap}]") if ap else new_uuid(ack)
            print(f"✅ created {created} under {a.parent}: {title}")
            fate = f"promoted → {created}"
        lines = oc_ledger.curation_lines(chosen, actor, today(), fate, group)
        code = await _append_curation(wf, ledger_handle, ledger_handle, note, lines, created)
        if code == 0:
            text, separator = oc_ledger.append_text(note, lines)
            reads.notes[ledger_handle] = (name, note + separator + text)
        return code


class _LedgerReads:
    """One invocation's read set, never persisted or reused by another command; own successful appends advance it."""

    def __init__(self, wf, *, room: Any = None):
        self.wf, self.room, self.programs, self.notes, self.actors = wf, room, {}, {}, {}

    async def __aenter__(self):
        return self.wf

    async def __aexit__(self, *exc):
        pass

    def program(self, handle: str) -> dict[str, Any]:
        if handle not in self.programs:
            self.programs[handle] = declared_ledgers([handle], room=self.room)[0]
        return self.programs[handle]

    async def note(self, handle: str) -> tuple[str, str]:
        if handle not in self.notes:
            self.notes[handle] = await cached_note(self.wf, handle)
        return self.notes[handle]

    async def actor(self, a: argparse.Namespace) -> str | None:
        key = getattr(a, "session", None)
        if key not in self.actors:
            self.actors[key] = await _ledger_actor(a, room=self.room)
        return self.actors[key]


# @beacon[
#   id=oc-session@ledgers_batch,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Several curate/bundle argv forms in file order over Room.program(P).get('ledger') on one MCP connection and one invocation-local read set; stops at the first unsuccessful command without retrying.,
# ]
async def ledgers_batch(a: argparse.Namespace, *, room: Any = None) -> int:
    if not a.commands:
        return 0
    async with _open_wf_http() as wf:
        reads = _LedgerReads(wf, room=room)
        for command in a.commands:
            command._ledger_reads = reads
            code = await ledgers_write(command, room=room)
            if code:
                return code
    return 0


# ----------------------------------------------------------------------------- CLI

_LEDGERS_FORMS = """Ledger curation (strictly over Room programs.ledger; zero tag/title discovery):
  ledgers [--program H]... [--full]
  ledgers items [--program H]... [--group NAME]... [--ids LIST]... [--closed] [--unfated]
  ledgers curate --program H (--group NAME | --ids LIST)... [--closed] [--fate TEXT | --fate-file PATH] [--set-group NAME] [--session NNN[-x]]
  ledgers bundle --program H (--group NAME | --ids LIST)... [--closed] [--parent H [--name TEXT | --name-file PATH]] [--session NNN[-x]]
  ledgers batch --file PATH [--session NNN[-x]]
"""

_LEDGERS_RULES = """A program's Ledger is read strictly from Room.program(P).get('ledger'). When unrecorded,
views list the program as `not recorded` naming `oc.sh room program-meta set [ap:P] --ledger [ap:L]`,
and curate/bundle refuse loudly naming that declaring act. Actor comes from --session NNN[-x] or
Room.seat('role:primary') (no free-string actor override).
"""


# @beacon[
#   id=oc-session@main,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Manager sub-session mechanics and Room-backed Ledger commands: views/items, curate/bundle, and file-ordered batch strictly from Room.program(P).get('ledger') with zero tag/title discovery and zero free-string actor override.,
# ]
def main(argv: list[str] | None = None) -> int:
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=MANAGER_SESSIONS_DOCK, help="the Manager Sessions Dock (tests: a miniature)")
    ap.add_argument("--primary-family", default=PRIMARY_FAMILY)
    ap.add_argument("--sub-family", default=SUB_FAMILY)
    ap.add_argument("--group", help="the shared sub-session group (default: found by name)")
    ap.add_argument("--container", help=f"the {CONTAINER_MARK} container (default: found at the root)")
    sp = ap.add_subparsers(dest="cmd", required=True)
    sp.add_parser("setup", help="create the container and the shared group if missing").set_defaults(fn=cmd_setup)
    s = sp.add_parser("sub", help="start a sub-session: its sub-Dock + its 🟢 page")
    s.add_argument("--parent", help="parent session number (default: the newest Manager-Session Dock)")
    s.add_argument("--parent-dock", help="parent session Dock handle (overrides --parent)")
    s.add_argument("--letter", help="force the letter (default: the next free one)")
    prose_flag(s, "--topic", allow_empty=True, help="a few words for the sub-Dock and page names")
    kinds = s.add_mutually_exclusive_group()
    kinds.add_argument("--kind", choices=tuple(SUB_KINDS), help="a special kind of sub-session")
    kinds.add_argument(
        "--watch",
        dest="kind",
        action="store_const",
        const="watch",
        help=f"= --kind watch: topic 'watch', page tagged #{WATCH_TAG}, pointing at {SUB_KINDS['watch']['page']}",
    )
    s.add_argument("--dry-run", action="store_true")
    s.set_defaults(fn=cmd_sub)
    ls = sp.add_parser("list", help="every sub-session page and its state")
    ls.add_argument("--all", action="store_true", help="include folded (completed) pages")
    ls.set_defaults(fn=cmd_list)
    rs = sp.add_parser("resume", help="confirm an existing sub-session is valid (read-only)")
    rs.add_argument("id", help="the sub-session, e.g. 084-b")
    rs.set_defaults(fn=cmd_resume)
    for name, fn, hlp in (
        ("tail", cmd_tail, "the uncurated tail, re-rooted at its sub-Dock (headings only)"),
        ("checkpoint", cmd_checkpoint, "a 🔖 checkpoint inside its sub-Dock"),
    ):
        c = sp.add_parser(name, help=hlp)
        c.add_argument("id", help="the sub-session, e.g. 084-b")
        c.set_defaults(fn=fn)
    c = sp.add_parser("close", help="🟢 → 🔚 at the sub-session's FINAL curation (its tail must be empty)")
    c.add_argument("id")
    c.add_argument("--force", action="store_true")
    c.set_defaults(fn=cmd_close)
    f = sp.add_parser("fold", help="the primary, after merging a 🔚 page: complete it")
    f.add_argument("id")
    f.add_argument("--merged", action="store_true", help="confirms Residue and the Board already carry what it held")
    f.add_argument("--force", action="store_true", help="fold a page that is not 🔚")
    f.set_defaults(fn=cmd_fold)
    lg = sp.add_parser(
        "ledgers",
        help="Ledger curation strictly from Room programs.ledger: views · items · curate · bundle · batch",
        description=_LEDGERS_FORMS,
        epilog=_LEDGERS_RULES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    lg.add_argument("action", nargs="?", choices=("items", "curate", "bundle", "batch"))
    lg.add_argument("--full", action="store_true", help="print the full Ledger notes and child pointers")
    lg.add_argument("--program", action="append", metavar="HANDLE", help="a program root ([ap:X]); repeatable")
    lg.add_argument("--group", action="append", dest="groups", metavar="NAME")
    lg.add_argument("--ids", action="append", metavar="LIST")
    lg.add_argument("--closed", action="store_true")
    lg.add_argument("--unfated", action="store_true")
    prose_flag(lg, "--fate", metavar="TEXT", allow_empty=True)
    lg.add_argument("--set-group", metavar="NAME")
    lg.add_argument("--parent", metavar="HANDLE")
    prose_flag(lg, "--name", metavar="TEXT", allow_empty=True)
    lg.add_argument("--session", metavar="NNN", help="Manager-Session-NNN or NNN-x")
    lg.add_argument("--file", metavar="PATH", help="batch: JSON array of curate/bundle argument arrays")
    lg.set_defaults(fn=cmd_ledgers)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "ledgers" and a.action == "batch":
            if not a.file:
                raise ValueError("ledgers batch needs --file PATH (JSON array of curate/bundle argument arrays)")
            payload = json.loads(Path(a.file).read_text(encoding="utf-8"))
            if not isinstance(payload, list) or any(
                not isinstance(row, list) or any(not isinstance(s, str) for s in row) for row in payload
            ):
                raise ValueError("batch file must be a JSON array of argument arrays")
            a.commands = []
            for row in payload:
                command = lg.parse_args(row)
                if command.action not in ("curate", "bundle"):
                    raise ValueError("each batch entry must be an existing curate or bundle form")
                if command.session is None:
                    command.session = a.session
                a.commands.append(command)
        return asyncio.run(a.fn(Ctx(a), a))
    except (ValueError, RuntimeError) as e:
        raise SystemExit(f"❌ {e}")


if __name__ == "__main__":
    raise SystemExit(main())
