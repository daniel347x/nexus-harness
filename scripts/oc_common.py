#!/usr/bin/env python3
"""oc_common.py — shared plumbing for the Manager CLI (oc_steer · oc_launch · oc_preflight · oc_peek).

Reuses oc_view.py (the boom) for everything it already does — the Workflowy MCP daemon client
(bearer token from %LOCALAPPDATA%\\workflowy-mcp\\broker_token), OpenCode GETs, the YAML-block
extractor and the `ago()` formatter — and adds only what the boom deliberately lacks: HTTP
methods that SEND (POST / PATCH), the program registry helpers, session resolution, the small
Manager config file, and text-argument loading. The boom itself stays observation-only.

Nothing in here decides anything. Contract: [ap:VQSHUJ]; brief: [ap:SBDNUT].
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path
from typing import Any, TypeVar

_T = TypeVar("_T")

for _stream in (sys.stdout, sys.stderr):  # Windows consoles default to cp1252 (Manager-Session-021 lesson)
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

sys.path.insert(0, str(Path(__file__).resolve().parent))
from oc_client import (  # noqa: E402  — the one OpenCode client
    OPENCODE_BASE,
    OpenCodeError,
    confirm_prompt,
    model_ref_str,
    msg_cost,
    msg_created,
    msg_text,
    msg_tokens,
    msg_tools,
    msg_type,
    oc_call,
    oc_children,
    oc_create_session,
    oc_delete,
    oc_fork,
    oc_get,
    oc_inbox,
    oc_interrupt,
    oc_messages,
    oc_prompt,
    oc_recent_messages,
    oc_request,
    oc_session,
    oc_sessions,
    oc_status,
    oc_switch_model,
    oc_update_session,
    oc_wait,
    parse_model_ref,
    who,
)
from oc_view import (  # noqa: E402  — the boom is the reference Workflowy plumbing
    AP_RE,
    Workflowy,
    ago,
    extract_yaml_block as _extract_yaml_block,
    _mcp_url,
)
from workflowy_invocation import CANCEL_GRACE, RPCFailure, TransportFailure  # noqa: E402
import anchor_ids  # noqa: E402  — the one AP codec
from manager_session_ids import (  # noqa: E402  — the one Manager-Session codec
    ManagerSessionId,
    extract_from_dock_name,
    find_manager_sessions,
    format_short_stamp,
    parse_manager_session,
)

__all__ = [
    "AP_RE", "OPENCODE_BASE", "Workflowy", "WorkflowyHTTP", "cached_children", "cached_note", "ago", "extract_yaml_block", "oc_get", "oc_sessions", "oc_status",
    "oc_request", "oc_call", "oc_messages", "oc_recent_messages", "oc_inbox", "oc_session", "oc_children",
    "oc_create_session", "oc_update_session", "oc_switch_model",
    "oc_prompt", "oc_wait", "oc_interrupt", "oc_fork", "oc_delete", "OpenCodeError", "confirm_prompt",
    "msg_type", "msg_text", "msg_tools", "msg_cost", "msg_tokens", "msg_created", "who",
    "parse_model_ref", "model_ref_str",
    "split_session_turns", "sessions_by_id", "children_of", "resolve_sid_prefix",
    "resolve_session_id", "resolve_sid", "match_session_id",
    "ap_core", "all_tenures", "primary_manager_session", "quick_policy", "policy_maps", "map_arguments", "QUICK_PAGE",
    "pick_workers",
    "row_binding", "row_session_id", "row_backend", "is_reservation", "claude_live_checker",
    "program_short_name", "today", "hms", "read_text_source", "prose_flag", "parse_model",
    "cap_line", "cap_list",
    "CONFIG_PATH", "IGNITION_ROOT", "load_config", "save_config", "note_json", "find_yaml_key",
    "MANAGER_SESSIONS_DOCK", "CONFIG_SOURCE", "newest_session_index", "newest_session_row", "judge_manager_session",
    "SUB_SESSIONS_CONTAINER", "sub_session_pages",
    "newest_manager_session", "verify_manager_session", "current_conductor",
    "parse_session_id", "format_session_id", "normalize_session_id",
]

CONFIG_PATH = Path(__file__).resolve().parent / ".oc_config.json"   # decision 3: home of `manager_session`
IGNITION_ROOT = "[ap:QE4RXD]"
# ⚡ QUICK PROGRAM: the one page a quick program's Manager and Conductor read instead of INIT and the seeding reads.
# A root whose `policy:` block says `profile: quick` is run from it; oc_launch composes the quick ignition for such a root.
QUICK_PAGE = "[ap:XUWU84]"
# The ONE worker clause code may name (Dan, Manager-Session-069): every worker's one-line prompt names it, and so does
# every fork message. Every other clause reaches a worker through its dispatch, chosen by the conductor.
PRIMARY_WORKER_CLAUSE = "[ap:6EKDRI]"


# ----------------------------------------------------------------------------- OpenCode (session history)


# @beacon[
#   id=oc_common@split_session_turns,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Partition assistant turns into new spend and copied history using the session creation boundary; shared by seat/ask reporting and snapshot rollups.,
# ]
def split_session_turns(session: dict, messages: list[dict]) -> tuple[list[dict], list[dict]]:
    """Return (own assistant turns, inherited assistant turns), without mutating either input.

    A fork copies the source's messages, with their time and cost, into a NEW session whose own `cost` starts at 0.
    A turn created BEFORE that session is copied history, not a new charge, so summing message costs must skip it.
    This covers multi-turn bases and fork-of-fork history and needs no surviving source session.
    Unknown timestamps are NOT permission to guess: callers must withhold corrected accounting.
    """
    created = (session.get("time") or {}).get("created")
    if type(created) is not int or created <= 0:
        raise ValueError("session creation timestamp unavailable; cannot separate inherited cost")
    own, inherited = [], []
    for message in messages:
        if msg_type(message) != "assistant":
            continue
        at = msg_created(message)
        if at <= 0:
            raise ValueError("assistant creation timestamp unavailable; cannot separate inherited cost")
        (inherited if at < created else own).append(message)
    return own, inherited


def sessions_by_id(sessions: list[dict] | None = None) -> dict[str, dict]:
    return {s.get("id"): s for s in (sessions if sessions is not None else oc_sessions())}


def children_of(parent_sid: str, sessions: list[dict]) -> list[dict]:
    """Direct children (workers) of a session, most recently updated first. A Claude Code session (`cc-…`) has no
    native children: its workers are the sessions that name it as parent seat or dispatching conductor."""
    if str(parent_sid).startswith("cc-"):
        def linked(s: dict) -> bool:
            md = s.get("metadata") if isinstance(s.get("metadata"), dict) else {}
            return parent_sid in (s.get("parentID"), md.get("parent_seat"), md.get("conductor_sid"), md.get("conductor"))
        kids = [s for s in sessions if s.get("id") != parent_sid and linked(s)]
    else:
        kids = [s for s in sessions if s.get("parentID") == parent_sid]
    return sorted(kids, key=lambda s: (s.get("time") or {}).get("updated", 0), reverse=True)


def resolve_sid_prefix(prefix: str, sessions: list[dict]) -> dict:
    """Back-compat name: every caller goes through exact-id resolve_session_id."""
    return resolve_session_id(prefix, sessions)


# ----------------------------------------------------------------------------- session-id resolution (ONE function)
# Exact OpenCode session IDs only: never auto-correct a typo or resolve a short prefix onto a sibling session.
# Closest IDs are returned solely for human-readable error diagnostics.


def _shared_prefix(a: str, b: str) -> int:
    n = 0
    for x, y in zip(a, b):
        if x != y:
            break
        n += 1
    return n


def match_session_id(handle: str, ids: list[str], fuzzy: bool = False) -> tuple[str | None, str, list[str]]:
    """Pure exact-ID matcher over id strings → (id or None, 'exact' | 'none', closest ids for error display).
    Never resolves prefixes or edit-distance typos onto another session."""
    h = (handle or "").strip().strip("`'\"")
    if h in ids:
        return h, "exact", []
    scored = sorted(((_shared_prefix(h, i), i) for i in ids), reverse=True)
    closest = [i for _, i in scored[:5]]
    return None, "none", closest


def resolve_session_id(handle: str, sessions: list[dict] | None = None, fuzzy: bool = False) -> dict:
    """The ONE exact-ID resolver for an OpenCode session id → the session dict. Raises SystemExit (listing the
    closest sessions for inspection, or the server's address when unreachable) if the exact id is not present."""
    if str(handle or "").strip().strip("`'\"").startswith("agy-"):
        raise SystemExit(f"❌ {handle} is an Antigravity host id, not an OpenCode session. Use seat info or seat wait "
                         "on that exact id; this command does not fall through to another backend.")
    if sessions is None:
        try:
            sessions = oc_sessions()
        except OSError as e:  # refused, unreachable or timed out (URLError is an OSError): one line, never a traceback
            raise SystemExit(f"❌ OpenCode is not reachable at {OPENCODE_BASE} "
                             f"({getattr(e, 'reason', None) or e}), so '{handle}' cannot be resolved") from None
    by_id = {s.get("id"): s for s in sessions if s.get("id")}
    sid, _how, near = match_session_id(handle, list(by_id), fuzzy=False)
    if sid:
        return by_id[sid]

    def row(i: str) -> str:
        s = by_id[i]
        return f"  {i}  {(s.get('title') or '')[:70]}"

    raise SystemExit(f"❌ no session on the server matches '{handle}'. Pass the exact id from the tool output or "
                     f"ConductorState rather than a prefix or retyped id. Closest:\n"
                     + "\n".join(row(i) for i in near))


def resolve_sid(handle: str, sessions: list[dict] | None = None, fuzzy: bool = True) -> str:
    """resolve_session_id, returning just the full id."""
    return resolve_session_id(handle, sessions, fuzzy)["id"]


# ----------------------------------------------------------------------------- program registry

# @beacon[
#   id=oc-common@extract_yaml_block,
#   slice_labels=opc-basic,opc-allocator,
#   kind=ast,
#   comment=Plain raw YAML-block parsing by key: exactly the block the note carries, never a registry-history projection and never an archive read.,
# ]
def extract_yaml_block(note: str, key: str) -> dict | None:
    """The raw YAML block named by ``key`` in ``note``: no history projection and no archive read."""
    return _extract_yaml_block(note, key)


def ap_core(handle: str) -> str | None:
    """The uppercase AP core of a handle, through the one AP codec (an explicit `[ap:CORE]` or `ap:CORE`)."""
    return anchor_ids.ap_core(handle)


# @beacon[
#   id=oc-common@all_tenures,
#   slice_labels=opc-basic,opc-program-core,
#   kind=ast,
#   comment=Drain every seats_tenures page Room.tenures answers for one scope, following the opaque cursor to has_more=False; a failed page (unknown_coverage even with ok=True), a repeated cursor or a non-progressing page raises instead of returning a short history.,
# ]
def all_tenures(room, scope: str, *, index_only: bool = True) -> list[dict]:
    """Every tenure row of one scope, newest number first; never a silent short page or unknown coverage."""
    rows: list[dict] = []
    cursor = None
    seen: set[str] = set()
    while True:
        answer = room.tenures(scope, limit=100, cursor=cursor, index_only=index_only)
        if not isinstance(answer, dict) or not answer.get("ok") or answer.get("error"):
            reason = answer.get("error") if isinstance(answer, dict) else answer
            raise RuntimeError(f"tenures read failed for {scope}: {reason}")
        rows.extend(answer.get("items") or [])
        if not answer.get("has_more"):
            return rows
        cursor = answer.get("next_cursor")
        if not cursor or cursor in seen:
            raise RuntimeError(f"tenures paging for {scope} made no progress")
        seen.add(cursor)


# @beacon[
#   id=oc-common@primary_manager_session,
#   slice_labels=opc-basic,opc-manager-seat,
#   kind=ast,
#   comment=The primary Manager's session stamp from the seats_tenures authority alone (Room.holder('primary')): Manager-Session-NNN[-x] extracted from the tenure's title first, falling back to (number, sub_ordinal) only when the title lacks one; None when unheld or unreadable, and never a read or write of the retired .oc_config.json manager_session pointer.,
# ]
def primary_manager_session(*, room=None) -> str | None:
    """The primary Manager's Manager-Session stamp from Room (title first), or None; never touches .oc_config.json."""
    from engine.room import Room
    from engine.store import StoreError
    own = room is None
    reader = room
    try:
        if own:
            reader = Room.open()
        answer = reader.holder("primary", index_only=True)
    except (StoreError, OSError, KeyError, TypeError, ValueError):
        return None
    finally:
        if own and reader is not None:
            try:
                reader.store.close()
            except (StoreError, OSError):
                pass
    data = answer.get("data") if isinstance(answer, dict) else None
    if not (isinstance(answer, dict) and answer.get("ok") and isinstance(data, dict) and data.get("session")):
        return None
    stamps = find_manager_sessions(data.get("title"))
    sub_col = str(data.get("sub_ordinal") or "").strip().lower()
    if stamps:
        msid = parse_manager_session(stamps[0])
        sub = (msid.sub_ordinal or "").lower() or sub_col
        return f"{msid.ordinal}-{sub}" if sub else str(msid.ordinal)
    number = data.get("number")
    if number is not None:
        try:
            return f"{int(number)}-{sub_col}" if sub_col else str(int(number))
        except (TypeError, ValueError):
            pass
    return None


# ----------------------------------------------------------------------------- registry binding (decision D4)
# The binding readers live in oc_binding (stdlib only, so the viewers can import them without a cycle); every script
# reads a row's binding through them, never through the raw keys.
from oc_binding import is_reservation, row_backend, row_binding, row_session_id  # noqa: E402,F401


# @beacon[
#   id=oc-common@claude_live_checker,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=current_conductor's Claude liveness (the one rule, engine.meta.rules.conductor_now): one indexed question per id asked (inventory by ids, contract rev 1 §4), cached; the host reads only that record, at any age (an old host answers today's execution_ids list). A host that does not answer reads None (UNKNOWN): never live, never gone (R9).,
# ]
def claude_live_checker():
    """→ live(cc_id) -> bool | None for ``engine.meta.rules.conductor_now``: the Claude host knows that session (a
    record exists, in any state, as an OpenCode session exists until deleted). One `inventory by ids` question per id
    asked (oc_claude_view.asked_rows; an old host answers it with today's exact `execution_ids` list read), cached: the
    host reads only that record, at any age, and an unknown id is an empty answer, never an error. Never a
    whole-inventory walk: many concurrent peeks once starved the host's loop, and the Manager App with it, on `all`
    walks (11-28).
    A host that does not answer — or a missing socket — reads None for every Claude id: UNKNOWN, never live and never
    'gone', so the rule answers UNKNOWN rather than take an older row (R9 of [ap:IPTGJH])."""
    known: dict = {}
    host_seen: dict = {}

    def live(sid: str) -> bool | None:
        if host_seen.get("unknown"):
            return None
        if sid not in known:
            import oc_backend
            import oc_claude
            from claude_headless.client import HostError
            from oc_claude_view import asked_rows, observer_call
            try:
                if "host" not in host_seen:   # a listing: one fast attempt, never a wait
                    host_seen["host"] = oc_claude.connect(require_seats=False, wait=False)
                known[sid] = any(r.get("execution_id") == sid
                                 for r in asked_rows(observer_call(host_seen["host"]), "ids", [sid]))
            except (oc_backend.SeatError, HostError):
                host_seen["unknown"] = True   # UNKNOWN: every Claude id reads None, never live and never 'gone'
                return None
        return known[sid]

    return live


# @beacon[
#   id=oc_common@quick_policy,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=A quick program's root: (policy, quick_state) when the root note's `policy:` block says `profile: quick` (QUICK PROGRAM [ap:XUWU84]), else None, so a root promoted in place to the full procedure is not one. Read by oc_launch (the quick ignition); the boom applies the same test.,
# ]
def quick_policy(root_note: str) -> tuple[dict, dict] | None:
    """(policy, quick_state) of a QUICK PROGRAM root, or None when the root is not one. Only `profile: quick` counts:
    other programs may keep a root-note `policy:` block too."""
    block = extract_yaml_block(root_note or "", "policy")
    pol = (block or {}).get("policy")
    if not isinstance(pol, dict) or str(pol.get("profile") or "").strip() != "quick":
        return None
    state = (block or {}).get("quick_state")
    return pol, (state if isinstance(state, dict) else {})


def map_arguments(values: str | list[str] | None) -> list[str]:
    """Expand repeatable/multi-value --map arguments, including comma lists, in first-seen order."""
    if isinstance(values, str):
        values = [values]
    return list(dict.fromkeys(part.strip() for value in (values or []) for part in value.split(",") if part.strip()))


# @beacon[
#   id=oc_common@policy_maps,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Every Project Map in policy.maps in order; fall back to legacy scalar policy.map when maps is absent or null, restoring unquoted YAML AP brackets. Shared by fork cross-checks and the boom; profile-independent so promotion keeps every map.,
# ]
def policy_maps(policy: dict) -> list[str]:
    """Ordered unique Project Maps: maps is authoritative (including []); old scalar map still reads correctly.
    Restore AP brackets that YAML interprets as flow lists when a hand-written handle is unquoted."""
    values = policy.get("maps")
    if values is None:
        values = policy.get("map")
    if not isinstance(values, list):
        values = [values]
    maps = []
    for value in values:
        if isinstance(value, list) and len(value) == 1 and isinstance(value[0], str):
            value = value[0]
        handle = str(value).strip() if value is not None else ""
        if re.fullmatch(r"ap:[A-Za-z0-9]+", handle):
            handle = f"[{handle}]"
        if handle not in ("", "null") and handle not in maps:
            maps.append(handle)
    return maps


# The current-Conductor rule lives in Meta's rules (spec [ap:VXED27] §5 C1, R9: engine.meta.rules.conductor_now):
# current_conductor stays exported here, because oc_ask, oc_seat and the Claude host (observer_recovery) import it.
from engine.meta.rules import current_conductor as _meta_current_conductor  # noqa: E402


# @beacon[
#   id=oc-common@current_conductor,
#   slice_labels=opc-basic,opc-claude-seats,opc-addressing,opc-data-questions,
#   kind=ast,
#   comment=Resolve a program's current Conductor across OpenCode, Claude, and Antigravity (R9) by delegating directly to engine.meta.rules.current_conductor (Meta acting_conductor); inline agy- shim deleted.,
# ]
async def current_conductor(program: str, *, workflowy=None, meta=None) -> tuple[str, int] | None:
    """Resolve the program's current Conductor across OpenCode, Claude, and Antigravity (R9) via Meta."""
    return await _meta_current_conductor(program, workflowy=workflowy, meta=meta)


def pick_workers(parent_sid: str, sessions: list[dict], which: str, status: dict[str, str]) -> list[dict]:
    """`current` = the busiest-then-newest child · `all` = every child · N = the N most recently updated."""
    kids = children_of(parent_sid, sessions)
    if not kids:
        return []
    if which == "all":
        return kids
    if which == "current":
        live = [k for k in kids if status.get(k["id"], "idle") != "idle"]
        return [live[0] if live else kids[0]]
    try:
        n = int(which)
    except ValueError:
        raise SystemExit(f"--worker/--workers expects current | all | N, got '{which}'")
    return kids[: max(0, n)]


# @beacon[
#   id=opc@program_short_name,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Derive the program label from its root title without a character crop: remove AP-ID/tags/leading decoration and PROGRAM colon prefix, then stop only at a spaced dash boundary. Shared by Conductor launch, steer, seal and snapshot.,
# ]
def program_short_name(root_name_line: str, handle: str) -> str:
    """The complete human label before a spaced dash, with no character limit, e.g.
    '[ap:Y3DWY2] 🧰 PROGRAM: Manager CLI (boom …) — oc_steer …' → 'Manager CLI (boom …)'."""
    s = root_name_line or ""
    s = re.sub(r"^\[name: not editable\]\s*", "", s)
    s = AP_RE.sub("", s).strip()
    s = re.sub(r"\s#[\w\-]+", "", s).strip()                       # trailing tags
    s = re.sub(r"^[^\w\[]+", "", s)                                 # leading emoji run
    m = re.search(r"PROGRAM\s*:\s*(.+)", s)
    if m:
        s = m.group(1)
    s = re.split(r"\s+[—–-]{1,2}\s+", s, maxsplit=1)[0].strip()
    return s or (ap_core(handle) or handle)


def today() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def hms(ms: int | None, seconds: bool = False) -> str:
    if not ms:
        return "--:--" + (":--" if seconds else "")
    return datetime.fromtimestamp(ms / 1000).strftime("%H:%M:%S" if seconds else "%H:%M")


# ----------------------------------------------------------------------------- arguments


def read_text_source(path: str | None, *, strip: bool = True, allow_empty: bool = False) -> str:
    """Read literal UTF-8 from a path or stdin (-); refuse empty input.

    Existing message callers trim their outer whitespace. A caller with its own
    normalization, such as the boom's question keys, can retain it with strip=False.
    allow_empty preserves fields whose existing grammar uses a blank value.
    """
    if not path:
        raise SystemExit("give the text with --file PATH (or --file - for stdin)")
    if path == "-":
        source = getattr(sys.stdin, "buffer", sys.stdin).read()
        data = source.decode("utf-8-sig", "replace") if isinstance(source, bytes) else source
    else:
        p = Path(path)
        if not p.exists():
            raise SystemExit(f"--file {path}: not found")
        data = p.read_text(encoding="utf-8-sig")
    if not allow_empty and not data.strip():
        raise SystemExit(f"--file {path}: empty")
    return data.strip() if strip else data


# @beacon[
#   id=oc-common@prose_flag,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Register one prose flag and its file/stdin twin over read_text_source, preserving the destination, defaults, repeat action, exclusivity and meaningful empty values. Existing file spellings remain aliases; short argv text stays available without a second reader.,
# ]
def prose_flag(parser, flag, *, file_flags=(), group=None, required=False, strip=True, allow_empty=False, **kwargs):
    """Add --X TEXT / --X-file PATH (- is stdin), preserving argparse semantics.

    Pass group= for an existing cross-field exclusive group, otherwise this pair
    gets its own. Repeatable flags use action='append' on either form. A call
    chooses one form per flag; several file flags can each name a different file.
    file_flags replaces the generated spelling, for compatibility aliases.
    An existing positional prose input may use its name instead of --X; it stays
    positional and gains --X-file without a second parser or reader.
    """
    positional = not flag.startswith("-")
    files = file_flags or (("--" if positional else "") + flag.replace("_", "-") + "-file",)
    if positional:
        kwargs.update(nargs="?", default=argparse.SUPPRESS)

    def from_file(path):
        try:
            return read_text_source(path, strip=strip, allow_empty=allow_empty)
        except (OSError, UnicodeError, SystemExit) as error:
            parser.exit(2, f"{parser.prog}: error: {files[0]} {path!r}: {error}\n")

    target = group if group is not None else parser.add_mutually_exclusive_group(required=required)
    inline = target.add_argument(flag, **kwargs)
    file_options = dict(kwargs)
    file_options.pop("nargs", None)
    file_options.update(dest=inline.dest, default=argparse.SUPPRESS, metavar="PATH",
                        type=from_file,
                        help=f"{kwargs.get('help', 'the same text')}; UTF-8 file, or - for stdin. "
                             "Use a file or a quoted heredoc for long prose or $, backticks and quotes.")
    target.add_argument(*files, **file_options)
    return inline


def parse_model(spec: str) -> tuple[str, str]:
    """'openrouter/deepseek/deepseek-v4.1-flash' → ('openrouter', 'deepseek/deepseek-v4.1-flash');
    'anthropic/claude-fable-5-1' → ('anthropic', 'claude-fable-5-1'). Split at the FIRST slash."""
    if "/" not in spec:
        raise SystemExit(f"--model must be providerID/modelID (got '{spec}')")
    provider, model = spec.split("/", 1)
    if not provider or not model:
        raise SystemExit(f"--model must be providerID/modelID (got '{spec}')")
    return provider, model


# ----------------------------------------------------------------------------- output


# @beacon[
#   id=oc-common@cap_line,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Format the one trailing cap line for omitted list rows (e.g. '+70 more finished · --all'), returning None when nothing was omitted.,
# ]
def cap_line(omitted: int, *, flag: str = "--all", noun: str = "") -> str | None:
    """One trailing line naming how many rows were left out and the flag that shows them.

    Returns None when omitted <= 0.
    Exact wording:
      - without noun: '+70 more · --all'
      - with noun:    '+70 more finished · --all'
    """
    if isinstance(omitted, bool):
        raise ValueError(f"omitted must be an int, not bool (got {omitted!r})")
    if omitted <= 0:
        return None
    noun_text = (noun or "").strip()
    flag_text = (flag or "").strip()
    head = f"+{omitted} more {noun_text}" if noun_text else f"+{omitted} more"
    return f"{head} · {flag_text}" if flag_text else head


# @beacon[
#   id=oc-common@cap_list,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Cap a list to at most limit items (head by default, or last limit when tail=True; limit=None disables capping and limit=0 hides all) and return (shown, cap_line).,
# ]
def cap_list(
    items: Iterable[_T],
    limit: int | None,
    *,
    flag: str = "--all",
    noun: str = "",
    tail: bool = False,
) -> tuple[list[_T], str | None]:
    """Slice `items` to at most `limit` rows and build the trailing cap line via `cap_line`.

    - `limit=None` disables capping and returns `(list(items), None)`.
    - `limit=0` hides every row and returns `([], cap_line(len(items), ...))` (or `([], None)` when empty).
    - `tail=True` keeps the last `limit` items (chronological turns/logs); default keeps the first `limit`.
    - Raises ValueError when `limit < 0` or a bool is passed by mistake.
    """
    rows = list(items)
    if limit is None:
        return rows, None
    if isinstance(limit, bool) or limit < 0:
        raise ValueError(f"limit must be >= 0 or None (got {limit!r})")
    if len(rows) <= limit:
        return rows, None
    shown = [] if limit == 0 else (rows[-limit:] if tail else rows[:limit])
    return shown, cap_line(len(rows) - len(shown), flag=flag, noun=noun)


# ----------------------------------------------------------------------------- config


def load_config() -> dict:
    if CONFIG_PATH.exists():
        try:
            d = json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig"))   # -sig: tolerate a BOM (PowerShell 5's Set-Content -Encoding utf8 writes one)
            return d if isinstance(d, dict) else {}
        except Exception as e:  # noqa: BLE001
            print(f"(note: {CONFIG_PATH} unreadable: {e})", file=sys.stderr)
    return {}


def save_config(d: dict) -> None:
    CONFIG_PATH.write_text(json.dumps(d, indent=2) + "\n", encoding="utf-8")


# ----------------------------------------------------------------------------- the Manager-session stamp check
#
# `manager_session` in .oc_config.json is the ACTOR every oc_* script stamps into the permanent record
# (oc_steer's "(relayed by Manager-Session-NNN)" → the conductor's DECISION `authority:` line · oc_seal's
# actor · oc_seat's seat metadata). A stale number fails nothing and silently misattributes rulings,
# so the scripts check it against the ground truth: the newest `Manager-Session-NNN` Dock among the direct
# children of the Manager Sessions Dock, read from the daemon's in-memory cache without a browser round trip.
# To-do [ap:HTOWLO] (Manager-Session-054); built Manager-Session-055. Since Manager-Session-057 (Dan's ruling) a
# stale CONFIG number is no longer refused: the script rewrites .oc_config.json to the newest Dock's number and acts
# as that session. A number given deliberately (--session, a prompt) is still only warned about, never changed.

MANAGER_SESSIONS_DOCK = "adee3c89-5cf4-4c77-8887-a7c08b28f5cf"   # 🛰️ MANAGER SESSIONS (global Dock)
CONFIG_SOURCE = "scripts/.oc_config.json"
STAMP_CHECK_TIMEOUT_S = 20
# A SUB-SESSION (Dan, Manager-Session-083/084; spec [ap:5GCCXZ]; script oc_session.py) is a second chat working inside a
# primary session: its stamp is the parent's number, a hyphen and a letter, e.g. `084-b`. A sub-session never writes
# .oc_config.json (the primary owns it); it passes `--session 084-b` explicitly, so the check below treats it as a
# deliberate number and never rewrites it. Accepted spellings: 84b · 084-b · 084.b · Manager-Session-084-b.


def parse_session_id(raw: Any) -> tuple[str, str | None]:
    """'84' → ('084', None) · '084-b' / '84b' / '084.B' → ('084', 'b'). Raises ValueError on anything else."""
    try:
        msid = parse_manager_session(raw, allow_bare=True)
    except ValueError as error:
        raise ValueError(f"not a Manager session number: {raw!r} (expected NNN or NNN-x, e.g. 084 or 084-b)") from error
    return f"{msid.ordinal:03d}", (msid.sub_ordinal or None)


def format_session_id(nnn: str, letter: str | None) -> str:
    """The canonical stamp for a Manager-Session number and its sub-session letter ('084', '084-b')."""
    return format_short_stamp(parse_manager_session(f"{nnn}{letter or ''}", allow_bare=True))


def normalize_session_id(raw: Any) -> str:
    """The canonical stamp: '084' for a primary session, '084-b' for a sub-session."""
    return format_session_id(*parse_session_id(raw))


def newest_session_index(names: Any) -> int | None:
    """Highest NNN among names that START with `Manager-Session-NNN` (an AP-ID prefix is tolerated;
    ARCHIVES, Residue, the Board and the canonicals never match). None when there is none."""
    parsed = [msid.ordinal for msid in (extract_from_dock_name(n or "") for n in names) if msid is not None]
    return max(parsed) if parsed else None


def newest_session_row(rows: Any) -> tuple[int, dict] | None:
    """Pure. (NNN, row) of the newest `Manager-Session-NNN` Dock among child rows (newest_session_index's rule)."""
    found = [(msid.ordinal, r) for r in rows or [] if isinstance(r, dict)
             for msid in [extract_from_dock_name(r.get("name") or "")] if msid is not None]
    return max(found, key=lambda pair: pair[0]) if found else None


def judge_manager_session(nnn: str, source: str, newest: int | None) -> tuple[str, str]:
    """Pure. → (verdict, message); verdict ∈ ok · override · stale · unchecked.

    A number from the config file that disagrees with the newest Dock is `stale`: verify_manager_session SYNCS the
    config to the newest Dock's number and the caller acts as that session (Manager-Session-057; it used to refuse).
    A number given deliberately (--session, or typed at a prompt) that disagrees is an `override`: allowed —
    a Manager may act from an older session on purpose — but printed as a warning."""
    if newest is None:
        return "unchecked", ("(note: Manager-session stamp not checked — no Manager-Session-NNN Dock at the "
                             "Manager Sessions root; everything archived?)")
    base, letter = parse_session_id(nnn)   # a sub-session (084-b) is judged by its parent's number
    have = int(base)
    if have == newest:
        return "ok", ""
    h, w = f"{have:03d}", f"{newest:03d}"
    if source != CONFIG_SOURCE:
        return "override", (f"⚠️ acting as Manager-Session-{format_session_id(h, letter)} by explicit {source}; "
                            f"the newest Manager session Dock is {w}")
    return "stale", (f"↻ {CONFIG_SOURCE} said Manager-Session-{h}, but the newest Manager session Dock is {w} — "
                      f"updating {CONFIG_SOURCE} to {w} and acting as Manager-Session-{w} "
                      f"(pass --session {h} if you really are acting from {h}).")


# @beacon[
#   id=auto-beacon@newest_manager_session-d6dp,
#   role=newest_manager_session,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Highest Manager-Session number from cache-only direct-child names; no live Workflowy read, Dock vocabulary or subtree sizing.,
# ]
async def newest_manager_session(wf: Workflowy | None = None) -> int | None:
    """One cache-only child inventory → the highest Manager-Session-NNN index.
    Raises on an unreadable Dock (so a failed read is never mistaken for 'no session Docks')."""
    async def _peek(client: Workflowy) -> int | None:
        _, rows = await cached_children(client, MANAGER_SESSIONS_DOCK)
        return newest_session_index(r.get("name", "") for r in rows)

    if wf is not None:
        return await _peek(wf)
    async with Workflowy() as own:
        return await _peek(own)


# @beacon[
#   id=auto-beacon@verify_manager_session-rzos,
#   role=verify_manager_session,
#   slice_labels=opc-basic,
#   kind=ast,
# ]
async def verify_manager_session(nnn: str, source: str, *, wf: Workflowy | None = None) -> tuple[str, str]:
    """Check the stamp before anything is sent. → (verdict, the NNN to act as).

    A stale CONFIG number is not refused and never rewrites the retired pointer: the newest Dock's number is
    returned, so the caller stamps the right session, with a warning that the file still names the old one. A
    deliberate number that differs is returned unchanged, with a warning. An unreachable daemon prints a one-line
    note and returns ('unchecked', nnn) — the check never becomes the reason a script cannot run."""
    try:
        newest = await asyncio.wait_for(newest_manager_session(wf), STAMP_CHECK_TIMEOUT_S)
    except Exception as e:  # noqa: BLE001
        print(f"(note: Manager-session stamp not checked — Manager Sessions Dock unreadable: {str(e)[:160]})")
        return "unchecked", nnn
    verdict, msg = judge_manager_session(nnn, source, newest)
    eff = nnn
    if verdict == "stale":
        eff = f"{newest:03d}"
        base, letter = parse_session_id(nnn)
        h = format_session_id(base, letter)
        msg = (f"↻ {CONFIG_SOURCE} said Manager-Session-{h}, but the newest Manager session Dock is {eff} — "
               f"acting as Manager-Session-{eff} without rewriting the retired pointer "
               f"(pass --session {h} if you really are acting from {h}).")
    if msg:
        print(msg)
    if source == CONFIG_SOURCE:   # no --session given: refuse while a sub-session is live (Manager-Session-086-a)
        await guard_sub_sessions(eff, wf=wf)
    return verdict, eff


# ----------------------------------------------------------------------------- the sub-session guard
#
# Dan, Manager-Session-086-a (the first live sub-session): a sub-session that forgets `--session NNN-x` would be
# stamped as the PRIMARY, silently, because the script cannot tell which chat sent the command. It CAN see the
# 🧩 SUB-SESSIONS container, so while any 🟢 live page exists a call with no --session is refused, and the message
# tells the caller exactly what to type (the primary passes --session NNN, the sub-session --session NNN-x).
# No sub-session live → nothing changes. The primary needs no standing rule: the error teaches it when it matters.
# Only a MANAGER conversation can be confused that way: a Conductor, worker, lead seat, helper or fork (known from its
# own session id, caller_is_manager) passes through, so a Conductor stopping its own worker is never refused here.
# Used by oc_steer, oc_seal and oc_session. NOT by oc_seat, which conductors and lead seats run too.

SUB_SESSIONS_CONTAINER = "1a58a7e3-7783-412d-a275-3a794527ed72"   # 🧩 SUB-SESSIONS (local Dock at the root)
# Only the page-name label is this reader's own grammar; the leading AP and the ordinal are codec identities.
_SUB_PAGE_LABEL = re.compile(r"^(🟢|🔚)\s+Sub-session\s+([0-9]+(?:[.\-][A-Za-z])?)")


def sub_session_pages(rows: Any) -> list[dict]:
    """Pure. Container rows → one {id, state: open|closed, parent, page, uuid, topic} per 🟢 or 🔚 page not completed
    (a completed page is folded), sorted by id. The one page reader of the guard below and of oc_managers.

    The leading AP is read by the one handle codec and the ``<num>-<letter>`` ordinal is validated and formatted by the
    one Manager-Session codec; this reader keeps neither a second AP grammar nor a fourth-digit ordinal cap."""
    out = []
    for r in rows or []:
        if not isinstance(r, dict) or r.get("completed"):
            continue
        name = r.get("name") or ""
        leading = anchor_ids.leading_ap(name)
        rest = name[leading.end():] if leading is not None else name
        match = _SUB_PAGE_LABEL.match(rest.lstrip())
        if match is None:
            continue
        try:
            msid = parse_manager_session(match.group(2), allow_bare=True)
        except ValueError:
            continue
        if not msid.sub_ordinal:
            continue
        parent = format_short_stamp(ManagerSessionId(msid.ordinal))
        topic = name.split(" — ", 1)[1] if " — " in name else ""
        out.append({"id": f"{parent}-{msid.sub_ordinal}", "state": "open" if match.group(1) == "🟢" else "closed",
                    "parent": parent, "page": f"[ap:{leading[1]}]" if leading is not None else r.get("uuid"),
                    "uuid": r.get("uuid"), "topic": re.sub(r"\s+#\S+", "", topic).strip()})
    return sorted(out, key=lambda p: p["id"])


def live_page_ids(rows: Any) -> list[str]:
    """Pure. Container rows → ['086-a', …] for every 🟢 page not completed (folded)."""
    return [p["id"] for p in sub_session_pages(rows) if p["state"] == "open"]


async def live_sub_sessions(wf: Workflowy | None = None) -> list[str]:
    """Cache-only direct children of 🧩 SUB-SESSIONS → live ids. Raises on an unreadable container."""
    async def _peek(client: Workflowy) -> list[str]:
        _, rows = await cached_children(client, SUB_SESSIONS_CONTAINER)
        return live_page_ids(rows)

    if wf is not None:
        return await _peek(wf)
    async with Workflowy() as own:
        return await _peek(own)


def sub_session_refusal(nnn: str, live: list[str]) -> str:
    """Pure. The refusal text: who is live, and the exact flag each caller should pass."""
    base = parse_session_id(nnn)[0]
    which = ", ".join(live)
    lines = [f"⛔ No --session given, and a sub-session is live ({which}), so I can't tell which chat is calling. "
             f"Nothing was sent.",
             f"   • If you are the PRIMARY session, re-run with --session {base}"]
    for sid in live:
        lines.append(f"   • If you are sub-session {sid}, re-run with --session {sid}")
    lines.append("   (A sub-session always passes --session. While one is live, the primary passes it too; "
                 "otherwise nothing changes.)")
    return "\n".join(lines)


async def caller_is_manager(env: Any = None) -> bool | None:
    """Is the calling conversation a Manager (a primary or a sub-session)? From its own session id and runtime, on the
    same reading `oc.sh managers` uses (oc_managers.caller_of): True a Manager · False a known non-Manager session (a
    Conductor, worker, lead seat, helper or fork) · None not known (no session id, an unreadable backend, a timeout)."""
    try:
        import oc_doorbell
        import oc_managers
        env = os.environ if env is None else env
        convs, ok, _ = await asyncio.wait_for(asyncio.to_thread(oc_managers.read_conversations), STAMP_CHECK_TIMEOUT_S)
        return oc_managers.caller_of(convs, ok, env, oc_doorbell.nearest_runtime(env)).get("manager")
    except Exception:  # noqa: BLE001 — unknown, never a reason to let a Manager through unstamped
        return None


async def guard_sub_sessions(nnn: str, *, wf: Workflowy | None = None) -> None:
    """Raise SystemExit (the refusal) when any sub-session is live and the caller may be a Manager. A known non-Manager
    caller passes silently. An unreadable container prints a one-line note and lets the call through: the guard never
    becomes the reason a script cannot run."""
    try:
        live = await asyncio.wait_for(live_sub_sessions(wf), STAMP_CHECK_TIMEOUT_S)
    except Exception as e:  # noqa: BLE001
        print(f"(note: sub-session guard not checked — SUB-SESSIONS container unreadable: {str(e)[:160]})")
        return
    if live and await caller_is_manager() is not False:
        raise SystemExit(sub_session_refusal(nnn, live))


# ----------------------------------------------------------------------------- Workflowy helpers


def _shut(*socks) -> None:
    """Shut sockets down: a thread blocked reading one returns at once (closing alone may not wake it). None (still
    connecting) or one already gone: nothing to do."""
    import socket
    for sock in socks:
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


# @beacon[
#   id=oc-common@WorkflowyHTTP,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Stdlib Streamable-HTTP client with capability-negotiated invocation recovery and fresh sessions after restart; JSON/SSE framing stays serialized and cancelled waiters leave the in-flight transaction owned until it drains. One made inside a keeper pass (its PassDeadline) is the exception: its connect and socket reads are bounded by the deadline, and a waiter that gives up shuts the socket down so its reading thread returns at once and no DELETE waits on the daemon.,
# ]
class WorkflowyHTTP(Workflowy):
    """The Workflowy call interface without importing FastMCP's server stack on every short command.

    Requests share one HTTP connection and MCP session. The lock serializes HTTP framing, not Workflowy writes;
    the daemon remains the sole write/governance authority. Lost keyed replies recover receipts, never fresh writes.
    A client made inside a keeper pass (``self._deadline``) never outlives the pass's deadline: its socket reads
    cannot be cancelled, so a waiter that gives up shuts the socket down instead (``_abandon``).
    """
    def __init__(self):
        super().__init__(lightweight=True)
        self._request_id = 0
        self._headers = {**self._auth_headers, "Content-Type": "application/json",
                         "Accept": "application/json, text/event-stream"}
        self._lock = asyncio.Lock()
        self._pending = set()

    async def _open_once(self):
        import http.client
        from urllib.parse import urlsplit
        url = urlsplit(_mcp_url())
        connection = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
        # A keeper pass's client connects within its deadline (a socket a shutdown cannot reach yet); else an hour.
        timeout = 3600 if self._deadline is None else max(1.0, self._deadline.seconds)
        self._http = connection(url.hostname, url.port, timeout=timeout)
        self._path = url.path or "/"
        if url.query:
            self._path += "?" + url.query
        self._headers.pop("Mcp-Session-Id", None)
        self._headers.pop("MCP-Protocol-Version", None)
        try:
            result = await self._rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                                                    "clientInfo": {"name": "oc-ledgers", "version": "1"}})
            self._headers["MCP-Protocol-Version"] = result["protocolVersion"]
            from workflowy_invocation import capable
            self._invocation_capable = capable(result)
            await self._rpc("notifications/initialized", {}, notification=True)
            self._session_generation += 1
        except BaseException:
            if self._deadline is not None:   # a handshake given up on: its reading thread returns now
                self._shut()
            self._http.close()
            raise

    async def _close_session(self):
        if self._pending:
            if self._deadline is not None:   # a keeper pass's reconnect: a read nobody waits for ends now
                self._shut()
            await asyncio.gather(*self._pending, return_exceptions=True)
        self._http.close()
        self._invocation_capable = False

    def _shut(self):
        """The socket this client reads, shut down (the connection's, and the one a closing reply took over)."""
        _shut(getattr(getattr(self, "_http", None), "sock", None), getattr(self, "_reading", None))

    async def _abandon(self):
        """A keeper pass's deadline gave up on this client's in-flight request: its socket is shut down, so the thread
        reading it returns at once and nothing waits behind it; the daemon's session is left to expire (no DELETE)."""
        self._abandoned = True
        self._headers.pop("Mcp-Session-Id", None)
        self._shut()
        if self._pending:
            await asyncio.wait(set(self._pending), timeout=CANCEL_GRACE)

    def _post(self, body):
        had_session = "Mcp-Session-Id" in self._headers
        self._http.request("POST", self._path, json.dumps(body).encode("utf-8"), self._headers)
        self._reading = getattr(self._http, "sock", None)   # a reply that closes its connection takes the socket away
        response = self._http.getresponse()
        session = response.getheader("Mcp-Session-Id")
        if session:
            self._headers["Mcp-Session-Id"] = session
        raw = response.read().decode("utf-8")
        if response.status not in (200, 202, 204):
            message = f"Workflowy MCP HTTP {response.status}: {raw[:300]}"
            if response.status == 404 and had_session:
                raise TransportFailure(message, not_sent=True)
            if response.status >= 500:
                raise TransportFailure(message)
            raise RuntimeError(message)
        if "id" not in body:
            return None
        try:
            if response.getheader("Content-Type", "").split(";", 1)[0] == "text/event-stream":
                # MCP SSE events can carry progress before the reply and multi-line data fields.
                messages = []
                for event in raw.replace("\r\n", "\n").split("\n\n"):
                    data = "\n".join(line[5:].lstrip(" ") for line in event.splitlines() if line.startswith("data:"))
                    if data:
                        messages.append(json.loads(data))
            else:
                messages = [json.loads(raw)] if raw else []
        except ValueError as error:
            raise TransportFailure(f"Workflowy MCP malformed reply: {error}") from error
        for message in messages:
            if message.get("id") == body["id"]:
                if "error" in message:
                    raise RPCFailure(message["error"])
                if isinstance(message.get("result"), dict):
                    return message["result"]
        raise TransportFailure("Workflowy MCP response ended without the request's reply")

    async def _rpc(self, method, params, notification=False):
        async def send():
            async with self._lock:
                body = {"jsonrpc": "2.0", "method": method, "params": params}
                if not notification:
                    self._request_id += 1
                    body["id"] = self._request_id
                return await asyncio.to_thread(self._post, body)
        # wait_for (the 20s stamp check) may cancel its waiter, but cannot stop a socket-reading thread.
        # Keep that transaction and lock alive so a later append cannot corrupt its response framing.
        task = asyncio.create_task(send())
        self._pending.add(task)
        def done(future):
            self._pending.discard(future)
            if not future.cancelled():
                future.exception()  # retrieve failures even when the original waiter timed out
        task.add_done_callback(done)
        return await asyncio.shield(task)

    async def _send_tool(self, family, arguments):
        return await self._rpc("tools/call", {"name": family, "arguments": arguments})

    async def call(self, family, verb, params=None, *, invocation_id=None):
        # This adapter has one HTTP framing stream. Its recovery must finish
        # before a queued call can borrow a replacement connection/session.
        async with self._call_lock:
            return await super().call(family, verb, params, invocation_id=invocation_id)

    async def __aexit__(self, *exc):
        if self._pending:
            if self._deadline is not None:   # a keeper pass's waiter gave up (its deadline, or its caller's own bound):
                self._headers.pop("Mcp-Session-Id", None)   # the read ends now and no DELETE waits on the daemon
                self._shut()
            await asyncio.gather(*self._pending, return_exceptions=True)
        def close():
            try:
                if "Mcp-Session-Id" in self._headers:
                    self._http.request("DELETE", self._path, headers=self._headers)
                    self._http.getresponse().read()
            except Exception:
                pass  # best-effort MCP session cleanup must not mask a tool's result or error
            finally:
                self._http.close()
        await asyncio.to_thread(close)


def run_bounded(work: Any, seconds: float) -> Any:
    """asyncio.run(work()) for at most `seconds` → its result, or TimeoutError. A WorkflowyHTTP socket read cannot be
    cancelled (wait_for abandons only its waiter, and the client's exit waits for the read), so the work runs on a
    daemon thread and a late reply finishes behind the caller."""
    import threading
    box: dict = {}

    def run():
        try:
            box["value"] = asyncio.run(work())
        except BaseException as e:  # noqa: BLE001 — re-raised in the caller's thread
            box["error"] = e
    thread = threading.Thread(target=run, daemon=True, name="workflowy-bounded")
    thread.start()
    thread.join(seconds)
    if thread.is_alive():
        raise TimeoutError(f"no reply within {seconds:.0f}s")
    if "error" in box:
        raise box["error"]
    return box.get("value")


# @beacon[
#   id=oc-common@call_bounded,
#   slice_labels=opc-basic,opc-optimizer-clock,
#   kind=ast,
#   comment=Runs synchronous fn() on a daemon thread for at most seconds and raises TimeoutError without letting a late call hold the process open at atexit.,
# ]
def call_bounded(fn, seconds: float):
    """Execute synchronous fn() on a daemon thread for at most `seconds`, raising TimeoutError without blocking atexit."""
    import threading
    box: dict = {}
    done = threading.Event()

    def run():
        try:
            box["value"] = fn()
        except BaseException as e:  # noqa: BLE001 — re-raised on caller thread
            box["error"] = e
        finally:
            done.set()
    thread = threading.Thread(target=run, daemon=True, name="call-bounded")
    thread.start()
    if not done.wait(seconds):
        raise TimeoutError(f"no reply within {seconds:.0f}s")
    if "error" in box:
        raise box["error"]
    return box.get("value")


# @beacon[
#   id=oc-common@cached_children,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Root name and uncompleted direct-child identities from a depth-capped, headings-only raw cache render. No API, tab or Dock vocabulary; no notes, so the reply stays small (a notes render of the Manager Sessions Dock is over 1 MB).,
# ]
async def cached_children(wf: Workflowy, handle: str) -> tuple[str, list[dict]]:
    """Cache-only (root name, direct children), in document order; completed children are excluded.

    include_rows preserves exact names/UUIDs without parsing a rendered outline. headings_only=True leaves the notes
    out, which keeps a large Dock's reply small and fast (the notes are never used). allow_anchor_dock=True and
    descend_policy=all bypass both live Dock-vocabulary reads.
    """
    txt = await wf.call("glimpse", "run", {"root_handle": handle, "recursive": False, "descend_policy": "all",
                                          "allow_anchor_dock": True, "headings_only": True, "include_rows": True})
    j = note_json(txt)
    if not j or j.get("error") or j.get("success") is False or not isinstance(j.get("rows"), list):
        raise RuntimeError(f"cache child inventory of {handle} failed: {txt[:200]}")
    rows = j["rows"]
    roots = [r for r in rows if r.get("depth") == 0]
    if len(roots) != 1 or not roots[0].get("uuid"):
        raise RuntimeError(f"cache child inventory of {handle} has no unique root")
    return roots[0]["name"], [r for r in rows if r.get("depth") == 1]


# @beacon[
#   id=oc-common@cached_note,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Exact semantic name/note from cache-only SCRY with only the requested root retained; bypasses the browser Dock guard. Never calls node.read or refreshes.,
# ]
async def cached_note(wf: Workflowy, handle: str) -> tuple[str, str]:
    """An exact cached note, not rendered Markdown. SCRY's legacy `_source: api` label is not its read provenance."""
    txt = await wf.call("node", "scry", {"root_handle": handle, "depth": 0, "size_limit": 1,
                                        "allow_anchor_dock": True})
    j = note_json(txt)
    root = j.get("root") if j else None
    if not j or j.get("error") or j.get("success") is False or not isinstance(root, dict) or not root.get("id"):
        raise RuntimeError(f"cache note read of {handle} failed: {txt[:200]}")
    return root.get("name") or "", root.get("note") or ""


def note_json(txt: str) -> dict | None:
    """Parse a Workflowy tool's text reply as JSON if it is JSON, else None."""
    try:
        j = json.loads(txt)
    except (json.JSONDecodeError, TypeError):
        return None
    return j if isinstance(j, dict) else None


def find_yaml_key(obj: Any, key: str) -> Any:
    """Depth-first search for `key` anywhere inside parsed YAML (StageConfiguration nests its fields)."""
    if isinstance(obj, dict):
        if key in obj:
            return obj[key]
        for v in obj.values():
            hit = find_yaml_key(v, key)
            if hit is not None:
                return hit
    elif isinstance(obj, list):
        for v in obj:
            hit = find_yaml_key(v, key)
            if hit is not None:
                return hit
    return None


def _unused() -> None:  # keep static checkers quiet about the re-exported names
    _ = (ago, oc_status, time)


# ----------------------------------------------------------------------------- context profiles

CONTEXT_PROFILE_FILE = Path(__file__).resolve().parent.parent / "config" / "context_profiles.json"


# @beacon[
#   id=oc-common@context_profiles,
#   slice_labels=opc-basic,opc-proxy-plugins,
#   kind=ast,
#   comment=Reads the per-model context profiles from config/context_profiles.json on every call, validating schema context-profiles/1 fail-closed so a corrupt or missing table never reads as an empty one.,
# ]
def context_profiles() -> list[dict]:
    """The per-model context profiles from config/context_profiles.json (the context_status tool's own table).

    Read on every call, never cached, so an edited file is followed immediately; a missing, corrupt or
    wrong-schema file raises instead of yielding an empty table.
    """
    try:
        data = json.loads(CONTEXT_PROFILE_FILE.read_text(encoding="utf-8"))
    except OSError as exc:
        raise RuntimeError(f"cannot read {CONTEXT_PROFILE_FILE}: {exc}") from exc
    except ValueError as exc:
        raise RuntimeError(f"{CONTEXT_PROFILE_FILE} is not JSON: {exc}") from exc
    if not isinstance(data, dict) or data.get("schema") != "context-profiles/1":
        raise RuntimeError(f"{CONTEXT_PROFILE_FILE}: schema must be 'context-profiles/1'")
    profiles = data.get("profiles")
    if not isinstance(profiles, list) or not profiles:
        raise RuntimeError(f"{CONTEXT_PROFILE_FILE}: profiles must be a non-empty list")
    return profiles


def match_context_profile(rows: list[dict], model_id: str, provider: str | None = None) -> dict | None:
    """Match a model against the profiles table: exact `ids` first, then case-insensitive `match` fallback."""
    model = (model_id or "").strip()
    full = f"{provider}/{model}" if provider and model else model
    candidates = {c.lower() for c in (full, model) if c}
    if candidates:
        for p in rows:
            if p.get("fallback"):
                continue
            exact = {str(item).lower() for item in (p.get("ids") or ())}
            if exact and candidates & exact:
                return p
    target = full or model
    for p in rows:
        pattern = p.get("match")
        if pattern and re.search(pattern, target, re.I):
            return p
    return None


def context_profile(model_id: str) -> dict:
    """The matching profile (exact `ids` first, then `match` regex); the last row is the fallback."""
    rows = context_profiles()
    return match_context_profile(rows, model_id or "") or rows[-1]


def catalog_window(provider_id: str | None, model_id: str | None) -> int:
    """The model's window as the context_status tool reads it: the catalog's `limit.input` when smaller than
    `limit.context`, else `limit.context` (the ChatGPT plan's 872K comes from config/opencode.json this way);
    0 when the server or the model is unavailable."""
    if not model_id:
        return 0
    try:
        from oc_client import oc_models
        for m in oc_models():
            if (m.get("id") == model_id or m.get("modelID") == model_id) and (not provider_id or m.get("providerID") == provider_id):
                lim = m.get("limit") or {}
                ctx, inp = int(lim.get("context") or 0), int(lim.get("input") or 0)
                return inp if inp and (not ctx or inp < ctx) else ctx
    except Exception:  # noqa: BLE001
        return 0
    return 0


# @beacon[
#   id=opc@context_role,
#   slice_labels=opc-basic,opc-proxy-plugins,
#   kind=ast,
#   comment=Classify context roles from native identity and registered work or seat traits; workers and legacy non-Conductor forks win over an inherited Conductor agent while the context-profile mapping stays unchanged.,
# ]
def context_role(session: dict) -> str:
    """The context profile role, from native host role or OpenCode metadata/parentage/agent."""
    role = str(session.get("role") or "").lower()
    md = session.get("metadata") or {}
    from session_kinds import has_trait
    kind = md.get("kind")
    if (role in ("worker", "helper", "base") or session.get("parentID")
            or has_trait(kind, "is_work") or has_trait(kind, "is_seat")
            or (kind == "fork" and md.get("fork_source") != "conductor")):
        return "worker"
    if role == "conductor" or md.get("kind") == "conductor" or session.get("agent") == "conductor":
        return "conductor"
    return "primary"


# @beacon[
#   id=opc@profile_target,
#   slice_labels=opc-basic,opc-proxy-plugins,
#   kind=ast,
#   comment=Reads the selected role target from the shared profile; Conductors default to max of seventy percent and handoff while primary and worker targets retain their own fields.,
# ]
def profile_target(prof: dict, window: int, worker: bool = True, *, role: str | None = None) -> float:
    """A role's target as a fraction of THIS window, matching plugins/context-status.ts.

    `worker` retains the existing caller API; an explicit role selects conductor, primary or worker.
    Conductor fractions are optional and otherwise default to max(0.70, the primary handoff).
    """
    if role == "conductor":
        conductor = prof.get("conductor")
        return float(conductor) if conductor is not None else max(0.70, profile_target(prof, window, worker=False))
    if role is not None:
        worker = role == "worker"
    key = "land_by" if worker else "handoff"
    tokens = prof.get(f"{key}_tokens")
    if tokens:
        return float(tokens) / max(1, window)
    return float(prof.get(key) or (0.65 if worker else 0.60))
