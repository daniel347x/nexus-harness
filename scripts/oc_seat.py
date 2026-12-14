#!/usr/bin/env python3
r"""oc_seat.py — start, fork, watch, inspect, and control seats (cc-, ses_, agy-).

Exits: 0 done · 1 err · 2 running · 3 full · 4 attn · 5 UNKNOWN · 6 quota · 7 cap · 8 no host · 9 handed over.
Managers exit 0 for stopped, still running or handed over (read first line).
Prose: --X-file PATH ('-' stdin); inline-only: quick --fork-self --title, fork --self --note.
Docs: docs/REFERENCE.md · docs/claude-headless-host.md · docs/conductor-forks.md.
"""
from __future__ import annotations

import argparse, asyncio, hashlib, json, math, os, re, shlex, sys, threading, time, unicodedata, uuid
from collections.abc import Mapping
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
from oc_common import (PRIMARY_WORKER_CLAUSE, Workflowy, ap_core, cap_line, cap_list, catalog_window, context_profile,  # noqa: E402
                        extract_yaml_block, hms, model_ref_str, msg_cost, msg_text, msg_type, oc_create_session, oc_messages,
                       oc_request, oc_sessions, oc_status, parse_model_ref, profile_target, resolve_sid, resolve_session_id,
                       split_session_turns, MANAGER_SESSIONS_DOCK, cached_children, newest_session_index, note_json,
                       parse_session_id, run_bounded, WorkflowyHTTP, read_text_source, prose_flag)
from oc_pack import (PKG_DIR, REPO, block_under, compose, fmt_turn, fork_session, parse_manifest,  # noqa: E402
                     render_items, run_ended, send, set_model, tok, warm)
from oc_client import (OpenCodeError, confirm_prompt, new_message_id, oc_get, oc_inbox, oc_models,  # noqa: E402
                       oc_recent_messages, prompt_evidence)
import agent_catalog  # noqa: E402 — the one config/agents.toml reader for agent identity
import oc_backend  # noqa: E402  — routing (anthropic/* → Claude Code on Max), the cc- router, exit codes
import oc_kimi_seats  # noqa: E402 — the Kimi Code count and shared launch admission
import gpt62_launch_guard  # noqa: E402 — Dan's model ruling, applied only to new sessions
from claude_headless.client import list_all
import oc_claude  # noqa: E402  — the Claude half: start · wait · info · follow-up · socket · cancel · resolve
import oc_agy  # noqa: E402 — fresh native workers through the same host, with distinct host ids
import oc_landing  # noqa: E402 — the one result boundary for every runtime (P3 E1.3)
import oc_doorbell  # noqa: E402  — one Manager holds a doorbell at a time (wait's Manager-side registry)
import oc_fork_packet  # noqa: E402  — fixed reads for Manager self-forks
import oc_socket_wait  # noqa: E402  — the socket doorbell (wait --socket): a job with no id, a manager-quick child
import oc_stamp  # noqa: E402  — the launch stamp (row · leg · socket · launcher · program) and the send stamp
import oc_receipt  # noqa: E402  — Contract C (§3) command receipts under --json
import session_kinds  # noqa: E402 — the sole kind, birth class and accounting-owner catalog
import seat_roles  # noqa: E402 — Python-only role, launch-mode and fork-receipt registries
from oc_manager_fork import fork_report as _load_fork_report  # noqa: E402 — one read-only Room adapter
from engine.meta import vocab  # noqa: E402  — every relationship key a start writes, in each backend's spelling
from conductor_fence import ConductorHoldUnknown, require_conductor_hold  # noqa: E402 — the one retired-Conductor CLI fence


# No worker clause is rendered into a snapshot or passed on the command line (Manager-Session-069): the snapshot is
# material; every seat's worker clauses are in its socket's dispatch. The fork message names only the Primary Worker Clause.
MAP = PKG_DIR / "seatbases.json"          # handle → parked session id. The ONLY file this script keeps.
MAP_LOCK = PKG_DIR / "seatbases.lock"


# @beacon[
#   id=oc-seat@seat_base_opening,
#   role=seat_base_opening,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The one short line that opens every snapshot: shared material for LEAD or HELPER seats · map → SkyView → material · reply ACK when nothing follows.,
# ]
def seat_base_opening(kind: str) -> str:
    """The script's one line before the snapshot map: what this is, and ACK if nothing follows. Everything else that
    frames the snapshot is the map, written for this program."""
    who = "LEAD SEATS" if kind == "lead" else "HELPER SEATS"
    return (
        f"SEAT BASE — a snapshot of shared material for several {who}, identical for every one of them: first the "
        "SNAPSHOT MAP (read it first: it explains this program and why your own role comes only at the end), then the "
        "SkyView, then the material in reading order. Your instructions arrive in the NEXT message. If NOTHING follows "
        "this package, reply with exactly one word: ACK, and call no tools.\n"
    )


# @beacon[
#   id=oc-seat@seat_prompt,
#   role=seat_prompt,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The ONE message a fork receives (lead or helper alike): the snapshot is above · the same one line every worker gets: read the Primary Worker Clause, then your socket.,
# ]
def seat_prompt(*, sid: str, base: str, role: str, program: str | None, socket: str) -> str:
    """The one message a fork receives. Lead seats and helpers alike: the snapshot is above; then the same one line every
    worker gets."""
    who = "LEAD SEAT" if role == "lead" else "HELPER"
    return (f"You are a {who} (session {sid}), forked from seat base {base} for program {program}. "
            "Everything above this message is the seat base: shared material, a snapshot, opened by its map. Treat it as "
            "already read. Your role and your instructions are in your socket.\n\n"
            f"Read {PRIMARY_WORKER_CLAUSE}, then read {socket} and follow it exactly.")

# ------------------------------------------------------------------------------------ identity (pure)

_UUID_RE = re.compile(r"^(?:[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}|[0-9a-fA-F]{8})$")
KINDS = ("ap", "file", "symbol", "render", "text", "estate", "dock")


def canon_handle(h: str) -> str:
    h = (h or "").strip().strip('"').strip("'")
    core = ap_core(h)
    if core:
        return f"[ap:{core.upper()}]"
    if _UUID_RE.match(h):
        return h.lower()
    return h


def canon_path(p: str) -> str:
    p = (p or "").strip().strip('"').strip("'")
    m = re.match(r"^/mnt/([a-zA-Z])/(.*)$", p)
    if m:
        return f"{m.group(1).lower()}:/{m.group(2)}"
    m = re.match(r"^([a-zA-Z]):[\\/](.*)$", p)
    if m:
        return f"{m.group(1).lower()}:/{m.group(2).replace(chr(92), '/')}"
    return p


def _canon_view(v):
    """A JSON simple form: handles canonical, tag/symbol lists sorted, keys sorted (by the dump)."""
    if isinstance(v, dict):
        out = {}
        for k, x in v.items():
            if k in ("dock", "root", "handle", "group") and isinstance(x, str):
                out[k] = canon_handle(x)
            elif k in ("tags", "symbols") and isinstance(x, list):
                out[k] = sorted(str(t).strip() for t in x)
            else:
                out[k] = _canon_view(x)
        return out
    if isinstance(v, list):
        return [_canon_view(x) for x in v]
    return v


def _canon_flags(kind: str, parts: list[str], allowed: tuple[str, ...]) -> str:
    """Trailing flags of an `ap` / `dock` line → ' flag …' in the fixed order of `allowed` (so spelling order and
    case never change the canonical line, and therefore never change the base handle). Unknown flags raise."""
    flags = {p.lower() for p in parts}
    bad = flags - set(allowed)
    if bad:
        raise ValueError(f"{kind}: unknown flag(s) {', '.join(sorted(bad))} (allowed: {', '.join(allowed)})")
    return "".join(f" {f}" for f in allowed if f in flags)


def canon_item(kind: str, arg: str) -> str:
    """One resource reference → its one canonical spelling, `kind arg`. Raises ValueError on an unknown kind.
    The canonical line is what gets RENDERED (render_snapshot → oc_pack.render_items), so every flag the manifest
    grammar accepts must survive here: `ap ‹h› [subtree] [headings]`, `dock ‹h› [descend] [headings]`,
    `estate ‹view› [headings]` (Manager-Session-076 forms; preserved since Manager-Session-107)."""
    kind, arg = kind.strip().lower(), (arg or "").strip()
    if kind == "ap":
        parts = arg.split()
        if not parts:
            raise ValueError("ap needs a handle")
        return f"ap {canon_handle(parts[0])}" + _canon_flags("ap", parts[1:], ("subtree", "headings"))
    if kind == "file":
        return f"file {canon_path(arg)}"
    if kind == "dock":
        parts = arg.split()
        if not parts:
            raise ValueError("dock needs a handle")
        return f"dock {canon_handle(parts[0])}" + _canon_flags("dock", parts[1:], ("descend", "headings"))
    if kind == "estate":
        view, headings = arg, ""
        if re.search(r"\s+headings$", view, re.IGNORECASE):
            view, headings = re.sub(r"\s+headings$", "", view, flags=re.IGNORECASE).strip(), " headings"
        if view.startswith("{"):
            return ("estate " + json.dumps(_canon_view(json.loads(view)), sort_keys=True, separators=(",", ":"),
                                           ensure_ascii=False) + headings)
        return f"estate {canon_handle(view)}{headings}"
    if kind == "render":
        m = re.match(r"^(\S+)\s+(\S+)\s+(\{.*\})\s*$", arg)
        if not m:
            raise ValueError(f"render needs: FAMILY VERB {{json}} — got {arg!r}")
        params = json.dumps(json.loads(m.group(3)), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return f"render {m.group(1)} {m.group(2)} {params}"
    if kind in ("symbol", "text"):
        return f"{kind} {arg}"
    raise ValueError(f"unknown resource kind {kind!r} (one of {', '.join(KINDS)})")


def canon_lines(items: list[tuple]) -> list[tuple[str, str]]:
    """ORDERED canonical lines with their notes: [(canonical spelling, note)]. Order is meaning (060)."""
    return [(canon_item(k, a), (n[0] if n else "") or "") for k, a, *n in items]


def canon_manifest(mf: dict, where: str) -> tuple[list[str], str | None, str, list[tuple[str, str]]]:
    """A parsed manifest → (map handles, SkyView handle or None, SkyView note, canonical material lines).
    A seat base REQUIRES at least one snapshot map: a loud stop without one."""
    maps = [canon_handle(h) for h in mf.get("maps") or []]
    if not maps:
        raise SystemExit(f"❌ {where} has no `map [ap:…]` line. Every seat base opens with the SNAPSHOT MAP: the program's "
                         "shape and roles, and why a seat learns its role only at the end (prompt caching). Write it at "
                         "the program root (Schema · SNAPSHOT MAP [ap:QBMHEQ]) and name it on the manifest's first line.")
    dup = sorted({h for h in maps if maps.count(h) > 1})
    if dup:
        raise SystemExit(f"❌ {where} names the map {', '.join(dup)} more than once")
    sky = canon_handle(mf["skyview"]) if mf.get("skyview") else None
    return maps, sky, mf.get("skyview_note") or "", canon_lines(mf["items"])


def base_id(text: str, agent: str, model: str, variant: str | None = None) -> str:
    """A seat base's handle: a hash of EXACTLY what the model receives (the rendered snapshot) plus agent|model and the
    thinking level. It is never computed from a list of inputs, so nothing that reaches the model can be missing from it."""
    tail = f"\n#agent|model {agent}|{model}" + (f"\n#variant {variant}" if variant else "")
    return "sb-" + hashlib.sha256(f"{text}{tail}".encode("utf-8")).hexdigest()[:12]


def split_item(line: str) -> tuple[str, str]:
    kind, _, rest = line.strip().partition(" ")
    return kind.lower(), rest.strip()


def unknown_base(bid: str | None) -> SystemExit:
    return SystemExit(
        f"❌ seat base {bid} is not in {MAP.name}, or its parked session is gone. Create a new one: run the same "
        "`oc_seat create …` with the material you want, then pass the NEW handle it prints.")


# ------------------------------------------------------------------------------------ small helpers

# @beacon[
#   id=oc-seat@agent_model,
#   slice_labels=opc-agents-prompts,
#   kind=ast,
#   comment=Returns the registered agent's provider/model from agent_catalog (config/agents.toml), never a Markdown scan; beside agent_variant and cast_agent, QUICK_DIR points OpenCode quick workers at composer-staged managed runtime doctrine.,
# ]
def agent_model(agent: str) -> str:
    """The model registered for this agent in config/agents.toml (`provider/model`), without its level:
    seats must use exactly it."""
    spec = agent_catalog.get_agent(agent)
    if spec is None:
        raise SystemExit(f"❌ unregistered agent {agent!r} — give --model, or use a registered agent name (CAST [ap:DDXU5A])")
    if not spec.model:
        raise SystemExit(f"❌ agent {agent!r} has no model in config/agents.toml — give --model")
    return spec.model


def agent_variant(agent: str) -> str | None:
    """The thinking level registered for this agent in config/agents.toml, or None (then a config pin, e.g. GLM's
    max, or the provider default applies)."""
    spec = agent_catalog.get_agent(agent)
    return spec.effort if spec else None


def level_label(explicit: str | None, agent: str | None) -> str:
    """How a line should name the thinking level: the explicit one, else the agent file's, else 'unset'."""
    if explicit:
        return f"thinking {explicit} (explicit)"
    fv = agent_variant(agent) if agent else None
    return f"thinking {fv} (agent file)" if fv else "thinking: none in the agent file (a config pin, e.g. GLM's max, or the provider default)"


VARIANTS = ("low", "medium", "high", "xhigh", "max")   # OpenCode thinking levels; not every model offers all
_SESSION_OVERRIDE: str | None = None   # `oc_seat.py --session 084-b …` (a sub-session; never stored anywhere)


def _primary_manager_stamp() -> str | None:
    """The primary Manager's Room stamp ('NNN' or 'NNN-x'), or None; delegates to oc_common."""
    from oc_common import primary_manager_session
    return primary_manager_session()


def manager_session() -> str:
    if _SESSION_OVERRIDE:
        return _SESSION_OVERRIDE
    return _primary_manager_stamp() or "?"


# @beacon[
#   id=oc-seat@conductor_of,
#   slice_labels=opc-room-api,opc-addressing,opc-data-questions,
#   kind=ast,
#   comment=Read the fresh canonical Room Conductor holder across all three backends, preserving the optional tuple and the existing lookup-failure note.,
# ]
def conductor_of(program: str | None) -> tuple[str, int] | None:
    """Read the current Room holder with the seat lookup's existing optional-result behavior."""
    import oc_meta
    if not program:
        return None
    try:
        return oc_meta.room_holder(program)
    except Exception as e:  # noqa: BLE001
        print(f"   (note: conductor lookup for {program} failed: {str(e)[:120]})")
        return None


def seal_warning(program: str | None) -> None:
    """One ⚠️ line when the program is sealed now (oc_seal_status.sealed_now); a warning only, never a refusal: any
    read failure, or a read slower than 15 s, just skips it. The index answers without Workflowy; only a core it lacks reads the root (and the
    note its seal pointer names)."""
    core = (ap_core(program or "") or "").upper()
    if not core:
        return
    try:
        import oc_seal_ledger
        from oc_seal_status import sealed_now

        async def _check() -> tuple[str, str]:
            if core in oc_seal_ledger.read():
                return await sealed_now(core, None, None)
            async with Workflowy() as wf:
                _, note = await wf.read_note(f"[ap:{core}]")
                return await sealed_now(core, note, wf.read_note)
        state, why = asyncio.run(asyncio.wait_for(_check(), 15))   # a slow daemon never holds up a start
    except (Exception, SystemExit):  # noqa: BLE001
        return
    if state == "sealed":
        print(f"⚠️  {program} is sealed ({why}); proceeding. Unseal it first if this work should change it (the "
              f"Manager App's 🔓 Unseal, or `oc.sh seal [ap:{core}] --reopen`)", flush=True)


def seat_number(program: str | None, cond: tuple[str, int] | None, conductor_n: int | None) -> tuple | None:
    """The (Conductor id, number) a seat is stamped with: the looked-up Conductor, else an explicit number with no id
    (oc_quick's worker starts before its Conductor, whose registry row is 001), else none. A number needs a program."""
    if cond:
        return cond
    return (None, int(conductor_n)) if program and conductor_n else None


def title_prefix(program: str | None, cond: tuple | None) -> str:
    core = ap_core(program or "")
    if core and cond:
        return f"[ap:{core}]-{cond[1]:03d}"
    return f"[ap:{core}]" if core else ""


def socket_name(socket: str) -> str:
    """Read only the socket's name, not its potentially large prompt note; one resolve, no retry."""
    async def _read() -> str:
        async with Workflowy() as wf:
            return await wf.call("node", "resolve", {"node_handle": socket})
    raw = asyncio.run(_read())
    row, _ = json.JSONDecoder().raw_decode((raw or "").lstrip())
    if not isinstance(row, dict) or row.get("match_count") != 1 or not isinstance(row.get("name"), str):
        raise ValueError("socket resolve returned no unique name")
    return row["name"]


def socket_title_hint(name: str, agent: str | None) -> str:
    """Plain role (only when named in the first meaningful segment) and a short task phrase, or empty."""
    text = re.sub(r"\bcontract\s+\[ap:[^\]]+\]", "", name, flags=re.I)
    text = re.sub(r"\[ap:[^\]]+\]|#[^\s·]+", "", text, flags=re.I)
    session = r"(?:ses_[A-Za-z0-9]+|cc-[0-9a-fA-F]+(?:-[0-9a-fA-F]+)*)"
    text = re.sub(r"\bfor\s+" + session + r"\b", "", text)
    text = re.sub(r"\b" + session + r"\b|\b[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\b", "", text)
    if agent:
        text = re.sub(r"(?<![\w-])" + re.escape(agent) + r"(?![\w-])", "", text, flags=re.I)
    # Drop decoration/control characters everywhere, including an emoji before a task segment.
    text = "".join(c if c.isspace() or (unicodedata.category(c)[0] not in "CS" or c == "+") else " "
                   for c in text if c not in "@\ufe0e\ufe0f")
    parts = [re.sub(r"\s+", " ", p).strip(" -,:;+/()") for p in text.split("·")]
    parts = [p for p in parts if p]
    while parts and re.fullmatch(r"quick|dispatched|result|prompt", parts[0], re.I):
        parts.pop(0)
    if not parts:
        return ""
    role_re = re.compile(r"\b(?:findings[ _-]+auditor|spec[ _-]+author|strictness[ _-]+pass|prompt[ _-]+author|"
                         r"lead[ _-]+seat|implementer|adjudicator|auditor|helper|worker|recon)\b", re.I)
    roles = list(dict.fromkeys(re.sub(r"[_-]+", " ", m.group()).lower() for m in role_re.finditer(parts[0])))
    parts[0] = role_re.sub("", parts[0])
    parts[0] = re.sub(r"^\s*for\s+(?:the\s+)?", "", parts[0], flags=re.I)
    phrase_parts, remaining = [], 12
    for part in parts:
        words = re.sub(r"[()_]", " ", part).strip(" -,:;+/ ").split()
        if words and remaining:
            phrase_parts.append(" ".join(words[:remaining]))
            remaining -= min(remaining, len(words))
    phrase = " · ".join(phrase_parts)
    if not phrase or not any(c.isalnum() for c in phrase):
        return ""
    # A twelve-word name can still contain one enormous token: never overflow host launch labels.
    if len(phrase) > 120:
        phrase = (phrase[:119].rsplit(" ", 1)[0] if " " in phrase[:119] else phrase[:119]).rstrip(" ·,;:-") + "…"
    return " · ".join(filter(None, (" + ".join(roles), phrase)))


# @beacon[
#   id=oc-seat@next_socket_run_number,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=The next fresh run of one socket across both all-time backend histories: creation-ordered legacy runs advance the highest stored trailing · #N; unrelated sockets, helpers and warm bases do not count. Pure; never renumbers history.,
# ]
def next_socket_run_number(socket: str, sessions: list[dict], claude: list[dict]) -> int:
    """Max stored ordinal + 1, counting unnumbered runs at their creation position (first run = 1).

    OpenCode timestamps are milliseconds; oc_claude.session_row timestamps are seconds. The exact session id
    breaks creation ties and deduplicates inventory rows. A stored suffix wins even after older history is pruned.
    """
    if not isinstance(sessions, list) or not isinstance(claude, list):
        raise ValueError("session history is not a list")
    core = ap_core(socket) or socket
    runs = {}
    for backend, rows in (("opencode", sessions), ("claude", claude)):
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError("session history contains a non-record")
            md = (row.get("metadata") or {}) if backend == "opencode" else row
            on = md.get("socket") or ""
            if (ap_core(on) or on) != core or md.get("kind") in ("warm", "helper"):
                continue
            sid = row.get("id")
            if not isinstance(sid, str) or not sid:
                raise ValueError("socket history has no session id")
            created = (row.get("time") or {}).get("created") if backend == "opencode" else row.get("created")
            created = created / 1000 if backend == "opencode" and isinstance(created, (int, float)) else created
            runs[backend, sid] = (created or 0, sid, row.get("title") or "")
    high = 0
    for _, _, title in sorted(runs.values()):
        suffix = re.search(r" · #([1-9][0-9]*)\Z", title)
        high = max(high, int(suffix[1])) if suffix else high + 1
    return high + 1


# @beacon[
#   id=oc-seat@SocketRunNumber,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Best-effort launch-title numbering across OpenCode and host workers. Stamp the stored run number only after complete histories; unavailable history never delays or refuses launch.,
# ]
class SocketRunNumber:
    """One fresh launch's optional title suffix; no join or wait on the launch path, and no persistent state."""

    def __init__(self, socket: str, *, spawn=None):
        self.socket = socket
        self.ready = threading.Event()
        self.number, self.error = None, None
        spawn = spawn or (lambda work: threading.Thread(target=work, daemon=True, name="socket-run-number").start())
        try:
            spawn(self._read)
        except Exception as e:  # noqa: BLE001 — even failure to start cosmetic work cannot refuse a launch
            self.error = f"history read could not start ({type(e).__name__})"
            self.ready.set()

    def _read(self):
        backend = "OpenCode"
        try:
            sessions = oc_sessions()  # every page, no pane age window or row cap
            backend = "Claude"
            # all=True; do not use the lossy warning/[] wrapper. The reader is one fast attempt: a launch never waits
            # on a history, and no host at all must not park this daemon thread on a restart's wait.
            claude = oc_claude.sessions_on_socket(self.socket)
            backend = "Antigravity"
            claude += agy_session_rows(self.socket)
            backend = "socket"
            self.number = next_socket_run_number(self.socket, sessions, claude)
        except Exception as e:  # noqa: BLE001 — an unavailable neighbour must never block this backend's launch
            self.error = f"{backend} history unavailable ({type(e).__name__})"
        finally:
            self.ready.set()

    def stamp(self, title: str) -> str:
        if not self.ready.is_set():
            why = "histories still being read"
        else:
            why = self.error or ("history read did not produce a number" if self.number is None else None)
        if why:
            print(f"⚠️  socket run number for {self.socket}: {why}; launching unnumbered", flush=True)
            return title
        return f"{title} · #{self.number}" if self.number > 1 else title


# @beacon[
#   id=oc-seat@socket_title,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=The shared start-time title tail: socket then own role (declared, else the role manual the socket cites)/remediation and old detail for program workers, old name policy elsewhere; fresh workers optionally append their per-socket · #N from prefetched history, helpers unchanged. A program-less quick worker (role_read) or helper carrying facts takes its name, note and typed dispatch.line (vocab.socket_line) from one silent read (quiet_socket_read), falling back to name-only socket_name. Cosmetic reads never wait for numbering, refuse a launch or rename an existing session.,
# ]
def socket_title(socket: str, title: str | None, *, agent: str | None, program_worker: bool = False,
                 quick: bool = False, run_number: SocketRunNumber | None = None, facts: dict | None = None,
                 role_read: bool = False, socket_source=None) -> str:
    """Preserve the old socket/role/detail bytes, then optionally stamp this fresh run's stored sequence number.
    `facts` (a dict, optional) receives the declared role, remediation marker and containers for the launch row: a
    program worker's from its title read; with `role_read`, a program-less quick worker's from one read of its own;
    and `line`, the typed `dispatch.line` in the socket's note, from whichever read was made (none with --title and no role read)."""
    if program_worker:
        tail = program_socket_title(socket, title, agent=agent, quick=quick, facts=facts, source=socket_source)
    elif role_read and facts is not None and (read := quiet_socket_read(socket)) is not None:
        name, note, ancestors = read
        role = title_role(name, note)
        facts.update(role=role, remediation=bool(title_in_chain(ancestors) or role == "FOCUSED AUDITOR"),
                     containers=ancestor_names(ancestors), line=vocab.socket_line(name, note=note))
        hint = "" if title is not None else socket_title_hint(name, agent)
        if title is None and not hint:   # today's line for an empty task phrase, unchanged
            print(f"⚠️  socket title lookup for {socket} failed (ValueError); keeping the socket-only title", flush=True)
        tail = (title or socket) if title is not None else (f"{socket} · {hint}" if hint else socket)
    elif title is not None:
        tail = title or socket
    else:
        try:
            if facts is not None and not role_read:
                import contextlib
                import io
                with contextlib.redirect_stdout(io.StringIO()):
                    name, note, _ancestors = program_title_source(socket)
                facts["line"] = vocab.socket_line(name, note=note)
            else:
                name = socket_name(socket)
            hint = socket_title_hint(name, agent)
            if not hint:
                raise ValueError("empty socket task phrase")
            tail = f"{socket} · {hint}"
        except Exception as e:  # noqa: BLE001 — titles are optional, like the Conductor lookup
            print(f"⚠️  socket title lookup for {socket} failed ({type(e).__name__}); keeping the socket-only title", flush=True)
            tail = socket
    return run_number.stamp(tail) if run_number is not None else tail


def title_role(name: str, note: str) -> str | None:
    """Own top-level dispatch only, never a nested prompt_for's role, arbitrary prompt prose or title words.

    Quick prompts need no dispatch: their session_role line gives the title's role and, through oc_stamp.ROLE_ROWS,
    the launch stamp's row (launch_stamp_for). Markers are the role identifier with underscores replaced by spaces, so
    there is no second roster; a socket whose note declares neither returns None.
    """
    # A guarded read may include historical tail lines. Never infer identity from those.
    head = re.split(r"\n(?:\.\.\.|…)", note, maxsplit=1)[0]
    dispatch = re.search(r"(?m)^dispatch:[ \t]*(?:#[^\n]*)?\n((?:[ \t]+[^\n]*\n|\n)+)", head + "\n")
    role = None
    if dispatch:
        fields = re.findall(r"(?m)^([ \t]+)([A-Za-z_]\w*):[ \t]*(.*)$", dispatch[1])
        level = min((len(indent.expandtabs()) for indent, _, _ in fields), default=0)
        own = next((value for indent, key, value in fields if key == "role" and len(indent.expandtabs()) == level), "")
        role = re.match(r"['\"]?([A-Za-z][A-Za-z_-]*)\b", own)
    if not role:
        role = re.search(r"(?m)^session_role:[ \t]*['\"]?([A-Za-z][A-Za-z_-]*)\b", head)
    value = role[1].upper().replace("-", "_") if role else None
    if value and len(value) > 64:
        value = None  # malformed display data must not overflow the host's immutable launch labels
    if value == "WHOLE_SESSION_AUDITOR":
        value = "WHOLE_UNIT_AUDITOR"  # the roster's documented legacy spelling
    return value.replace("_", " ") if value and len(value) <= 64 else None


def cited_manual(note: str) -> str | None:
    """The role manual a socket cites as its own (`manual: [ap:X]` in its dispatch, or `Manual [ap:X]` in its prose).

    Never in an author's socket: a prompt author cites its TARGET's manual, which is not its own role.
    """
    head = re.split(r"\n(?:\.\.\.|…)", note, maxsplit=1)[0]
    if re.search(r"(?im)^[ \t]*prompt_for:|\bprompt[ _-]author\b", head):
        return None
    m = (re.search(r"(?m)^[ \t]+(?:role_)?manual:[ \t]*['\"]?(\[ap:[A-Za-z0-9]{6}\])", head)
         or re.search(r"(?i)\b(?:role[ _-])?manual\b:?[ \t]*['\"]?(\[ap:[A-Za-z0-9]{6}\])", head))
    return m[1] if m else None


def manual_role_name(name: str) -> str | None:
    """`🛠️ Role manual · IMPLEMENTER — …` → IMPLEMENTER; the manual's own title is the roster, so no second one here."""
    m = re.search(r"Role manual\s*·\s*([A-Z][A-Z0-9 _-]*[A-Z0-9])", name or "")
    if not m:
        return None
    value = re.sub(r"[\s_-]+", " ", m[1]).strip()
    value = "WHOLE UNIT AUDITOR" if value == "WHOLE SESSION AUDITOR" else value
    return value if len(value) <= 64 else None


def manual_role(note: str) -> str | None:
    """The role named by the manual a socket cites, from one bounded read of the manual's title; None on any failure."""
    handle = cited_manual(note)
    if not handle:
        return None

    async def _read():
        async with Workflowy() as wf:
            return await wf.call("node", "read", {"node_handle": handle, "max_lines": 1})
    try:
        raw = asyncio.run(_read())
        name = next((line.partition("] ")[2] for line in str(raw).splitlines() if line.startswith("[name:")), "")
    except Exception:  # noqa: BLE001 — display enrichment cannot refuse execution
        return None
    return manual_role_name(name)


def title_in_chain(ancestors: str) -> bool:
    """Toolkit chains have their own ancestor heading; audit/task prose is never a parent link."""
    for line in ancestors.splitlines():
        # F3 puts the socket on a bullet, not a heading. Strip decoration only at the heading's start.
        if re.match(r"^#+\s", line):
            name = re.sub(r"^#+\s+[⦿\s]*", "", line)
            name = re.sub(r"^\[ap:[^\]]+\]\s*", "", name)
            name = name.lstrip("📁 ")
            if re.match(r"Chain\s+(?:\d+|[A-Z]\w*)\b", name):
                return True
    return False


def quiet_socket_read(socket: str) -> tuple[str, str, str] | None:
    """A program-less quick worker's one socket read (contract Amendment 2, item 1): program_title_source's name, note
    head and ancestry, with its notes silenced; None on any failure (the caller falls back to today's name-only read,
    no row, nothing new printed)."""
    import contextlib
    import io
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            return program_title_source(socket)
    except Exception:  # noqa: BLE001 — a launch row is telemetry; it never delays or refuses a launch
        return None


def ancestor_names(ancestors: str) -> list[str]:
    """The ancestor headings' names of an F3 ancestor document, nearest last, with heading marks, a leading AP-ID and
    decoration stripped as title_in_chain does (`📁 Chain 3 · …` → `Chain 3 · …`)."""
    names = []
    for line in (ancestors or "").splitlines():
        if re.match(r"^#+\s", line):
            name = re.sub(r"^#+\s+[⦿\s]*", "", line)
            name = re.sub(r"^\[ap:[^\]]+\]\s*", "", name)
            names.append(re.sub(r"^\W+", "", name).strip())
    return names


def program_title_source(socket: str) -> tuple[str, str, str]:
    """One bounded live header read and cached ancestry, in one connection; no full prompts or tree renders."""
    async def _read():
        async with Workflowy() as wf:
            return await asyncio.gather(
                wf.call("node", "read", {"node_handle": socket, "max_lines": 80}),
                wf.call("node", "ancestors", {"node_handle": socket}), return_exceptions=True)
    raw, ancestors = asyncio.run(_read())
    if isinstance(raw, Exception):
        raise raw
    lines = raw.splitlines()
    index = next(i for i, line in enumerate(lines) if line.startswith("[name:"))
    name = lines[index].partition("] ")[2]
    if isinstance(ancestors, Exception) or not re.search(r"(?m)^#+\s", ancestors):
        print(f"⚠️  socket title ancestry for {socket} unavailable; remediation context unknown", flush=True)
        ancestors = ""
    return name, "\n".join(lines[index + 1:]), ancestors


def program_socket_title(socket: str, title: str | None, *, agent: str | None, quick: bool = False,
                         facts: dict | None = None, source=None) -> str:
    """Never suppress socket/role with --title; lookup failure is visible and never blocks existing calls. `facts`
    receives `role` (the declared or manual-named role, None for the QUICK/WORKER fallback) and `remediation`."""
    name, note, ancestors = "", "", ""
    failed = False
    if source is not None:
        if isinstance(source, Exception):
            failed = True
            print(f"⚠️  socket title lookup for {socket} failed ({type(source).__name__}); role unknown", flush=True)
        else:
            name, note, ancestors = source
    else:
        try:
            name, note, ancestors = program_title_source(socket)
        except Exception as e:  # noqa: BLE001 — display enrichment cannot refuse execution
            failed = True
            print(f"⚠️  socket title lookup for {socket} failed ({type(e).__name__}); role unknown", flush=True)
    role = title_role(name, note)
    if not role and not failed and not quick:
        # No declared role: the role manual the socket cites names it (a pre-pass fork's socket often has only that).
        role = manual_role(note)
    if facts is not None:
        facts["role"] = role
        facts["remediation"] = bool(title_in_chain(ancestors) or role == "FOCUSED AUDITOR")
        facts["containers"] = ancestor_names(ancestors)   # the same read: an auditor's family (oc_stamp.audit_family)
        facts["line"] = vocab.socket_line(name, note=note)            # typed dispatch.line: the start's default --line
    if not role:
        # A quick job with no declared role is simply a quick worker; a dispatched worker without one is unusual.
        role = "QUICK" if quick else "WORKER"
        if not failed and not quick:
            print(f"⚠️  socket title role for {socket} unknown; its dispatch names no role", flush=True)
    if role == "ADJUDICATOR":
        role = "ADJUDICATOR (AUDIT VERDICT)"  # the verdict half of a split audit: say it is an audit at a glance
    if title_in_chain(ancestors) or role == "FOCUSED AUDITOR":
        role = f"REMEDIATION · {role}"
    detail = (title or "") if title is not None else socket_title_hint(name, agent)
    # Existing --title callers sometimes include the socket themselves. Keep it exactly once, first.
    if detail.startswith(socket):
        detail = detail[len(socket):].lstrip(" ·")
    return " · ".join(p for p in (socket, role, detail) if p)


# ------------------------------------------------------------------------------------ Claude seats: routing and ids

SEAT_HINT = "bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc_seat.sh"
"""How oc_claude's messages name follow-on commands (wait · info · cancel · resolve) when oc_seat runs them."""


@contextmanager
def claude_hints():
    """oc_claude prints follow-on commands with its HINT prefix: while oc_seat runs, they name oc_seat.sh."""
    old, oc_claude.HINT = oc_claude.HINT, SEAT_HINT
    try:
        yield
    finally:
        oc_claude.HINT = old


def seat_backend(agent: str | None, model: str | None) -> str:
    """Native quick aliases first, else the existing model or agent route (oc_backend.backend_for,
    decision D1). An unregistered agent, or a --model without a provider, stays on the OpenCode path, whose own refusal
    names the problem exactly as before."""
    if oc_backend.native_quick_worker(agent):
        return "antigravity"
    if model:
        return oc_backend.backend_for(model) if "/" in model else "opencode"
    if not agent or agent_catalog.get_agent(agent) is None:
        return "opencode"
    return oc_backend.backend_for(agent)


def claude_parent(handle: str) -> tuple[str, dict]:
    """A `cc-…` parent seat → (its exact id, its status from the host). Never OpenCode's resolver. A host restart is
    waited out at the connect and at every read (`status(..., wait=True)`, §10.2): every caller is a launch, fork,
    dispatch or resume, so a gap after the first health check must not fail it with "nothing started"."""
    status = oc_claude.status(handle, wait=True)
    return status["execution_id"], status


# @beacon[
#   id=oc-seat@trimmed_refusal,
#   slice_labels=opc-basic,opc-history,
#   kind=ast,
#   comment=The one refusal for resuming or forking a session History has trimmed (its live copy deleted, its text kept in 📦 History): a host tombstone's archived mark, else History's own trimmed mark for an id no live store still has. resume (--check-only too) and fork print it and exit 3, the documented "start a fresh seat" signal; None for any other session.,
# ]
def trimmed_refusal(sid: str, record: dict | None = None) -> str | None:
    """The refusal line for a trimmed session, or None. `record` is its host record when there is one."""
    archived = (record or {}).get("archived")
    if isinstance(archived, dict):
        at, key = archived.get("at"), archived.get("key") or f"claude:{sid}"
    else:
        try:
            import oc_history
            con = oc_history.open_archive(oc_history.oc_history_settings.load().archive_path, readonly=True)
        except Exception:
            return None
        if con is None:
            return None
        try:
            row = con.execute("SELECT key, pruned_at FROM sessions WHERE key IN (?, ?) AND pruned_at IS NOT NULL",
                              ("claude:" + sid, "opencode:" + sid)).fetchone()
        except Exception:
            row = None
        finally:
            con.close()
        if not row:
            return None
        key, at = row[0], row[1]
    day = datetime.fromtimestamp(at / 1000).strftime("%Y-%m-%d") if isinstance(at, (int, float)) else None
    return (f"⛔ {sid} was trimmed into 📦 History{' on ' + day if day else ''} ({key}): its live conversation is gone, "
            "so it cannot be resumed or forked. Start a fresh seat with the continuation as its task (a new pre-pass "
            f"for a pre-pass); its text stays readable: oc.sh peek --sid {key}")


# ------------------------------------------------------------------------------------ the launch stamp

LINE_HELP = "line of work (default: from socket title)"
ROW_HELP = "codebook row (list: oc.sh stamp --rows)"


def checked_row(row, *, required: bool = False, where: str = "", nothing: str = "Nothing started.") -> str | None:
    """A launcher's --row through oc_stamp.row_refusal, before anything is created: the canonical code (None for no
    row), or SystemExit with the refusal and every option. `required` on the Manager's launch forms only."""
    code, refusal = oc_stamp.row_refusal(row, required=required, where=where, nothing=nothing)
    if refusal:
        raise SystemExit(refusal)
    return code

_HELPER_ROWS: dict[str, str] = {}
"""quick_parent's reading of each parent seat → its helpers' row (helper_row: HELPER.<the parent's t3 row name>, else
its launch form), kept here so quick_parent's (id, program) shape is unchanged; a parent not read here stamps the
HELPER family."""
_BACKGROUND_PARENTS: dict[str, str] = {}
"""Background roles derived from the same parent read, so a helper cannot override away its parent's policy."""
_PARENT_OWNERS: dict[str, str | None] = {}
"""Birth accounting owners from quick_parent's existing read; never re-attribute the parent."""


# @beacon[
#   id=oc-seat@helper_row,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Read a helper's taxonomy row from the parent's existing stamp or launch form; registered seat and fork traits retain historical fork fallback behavior. Parent t3 rows still name HELPER.Implementer or HELPER.Conductor and no display text decides ownership.,
# ]
def helper_row(fields: dict, role: str | None = None, launch_form: str | None = None) -> str:
    """The row of a helper from its parent's own labels (Claude) or metadata (OpenCode). Amendment 3: the parent's
    stamped row named as the taxonomy names it, HELPER.<t3 row name>. Without one, the launch form: `launch_form` when
    the caller fixes it (a seat fork's HELPER.seat), else t3's *Helpers, by parent kind*: a quick worker → HELPER.quick ·
    a Manager's fork (either runtime) → HELPER.fork · a Conductor → HELPER.conductor · a program seat, dispatched
    worker, lead or seat fork → HELPER.seat · anything else → the HELPER family."""
    try:
        if by_row := oc_stamp.t3_helper_row((oc_stamp.read_launch_stamp(fields) or {}).get("row")):
            return by_row
    except Exception:  # noqa: BLE001 — an unreadable stamp keeps the launch form, silently
        pass
    if launch_form:
        return launch_form
    kind = fields.get("kind")
    if "conductor" in (kind, role):
        return "HELPER.conductor"
    if fields.get("fork_source") == "manager" or fields.get("manager_fork") or (fields.get("fork") and fields.get("quick")):
        return "HELPER.fork"
    if fields.get("quick") and kind == "seat":
        return "HELPER.quick"
    if (session_kinds.has_trait(kind, "is_seat") or session_kinds.has_trait(kind, "is_fork")
            or kind in ("seat", "fork", "worker") or fields.get("fresh") or fields.get("seat_base")):
        return "HELPER.seat"
    return "HELPER"


# @beacon[
#   id=oc-seat@launch_stamp_for,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=The launch stamp every oc_seat launcher writes (Claude labels, OpenCode metadata; contract [ap:CLOD2S] §1b and Amendment 1): --row wins (row_by override), then the launcher's own default (pre-pass, helper, forklift, warm, boom, finder, Conductor: row_by default), then the declared role through oc_stamp.role_row (row_by role; an auditor's family from its socket's ancestor containers, read with the title's own read; SUPPORT, RECON), else no row and no warning. A stamp problem prints one ⚠️ line and never refuses the launch.,
# ]
def launch_stamp_for(*, launcher: str, program: str | None = None, socket: str | None = None, row: str | None = None,
                     default: str | None = None, facts: dict | None = None) -> dict:
    """Every oc_stamp.LAUNCH_KEY (None where unknown, so an OpenCode fork overwrites its base's); at most one ⚠️ line."""
    row_by = None
    if row:
        row_by = "override"
    elif default:
        row, row_by = default, "default"
    elif facts and (role := oc_stamp.role_row(facts.get("role"), remediation=bool(facts.get("remediation")),
                                               family=oc_stamp.audit_family(facts.get("containers")))):
        row, row_by = role, "role"
    else:
        row = None
    stamp, warnings = oc_stamp.launch_stamp(launcher=launcher, row=row, row_by=row_by, program=program, socket=socket)
    if line := oc_stamp.warning_line(warnings, "launch stamp"):
        print(line, flush=True)
    return stamp


_SENDER: tuple[str, str] | None = None


def stamp_sender() -> tuple[str, str]:
    """(sender, sender_kind) of this process's caller for its send stamps (contract §1c): one oc_managers.caller_identity
    read per process, from its own environment (a terminal: `terminal` · `unknown`); never raises."""
    global _SENDER
    if _SENDER is None:
        try:
            from oc_managers import caller_identity
            _SENDER = oc_stamp.sender_of(caller_identity())
        except Exception:  # noqa: BLE001 — who sent it is telemetry; it never stops a send
            _SENDER = ("terminal", "unknown")
    return _SENDER


# @beacon[
#   id=oc-seat@send_stamp_for,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=The send stamp on one message oc_seat sends: kind and the caller identity by default or an optional in-process sender pair for a scripted follow-up; leg, socket, row and the line it serves (vocab.clean_line) stay computed by the owner with at most one warning.,
# ]
def send_stamp_for(kind: str, *, leg: int | None = None, socket: str | None = None, row: str | None = None,
                   sender: tuple[str, str] | None = None, line: str | None = None) -> dict:
    sender_value, sender_kind = stamp_sender() if sender is None else sender
    stamp, warnings = oc_stamp.send_stamp(kind=kind, sender=sender_value, sender_kind=sender_kind, leg=leg, socket=socket,
                                          row=row, line=vocab.clean_line(line))
    if line := oc_stamp.warning_line(warnings, "send stamp"):
        print(line, flush=True)
    return stamp


def follow_up_leg(sid: str) -> int | None:
    """A follow-up's leg (contract §2.3): the legs oc_telemetry draws for the session's current history (its loaders,
    segment_bounds and FOLLOWUP_RX) + 1, so the stamp agrees with the regex by construction. None when unreadable."""
    try:
        import oc_telemetry
        inv = oc_telemetry.Inventory()
        try:
            session = inv.get(sid)
            if session is None:
                return None
            steps, _ = oc_telemetry.load_steps(inv, session, use_cache=False)
        finally:
            if inv.con is not None:
                inv.con.close()
        return len(oc_telemetry.segment_bounds(steps)) + 1
    except Exception:  # noqa: BLE001 — an unreadable history leaves the leg to the readers' wording fallback
        return None


def follow_up_stamp(sid: str, socket: str, row: str | None = None, *,
                    sender: tuple[str, str] | None = None, line: str | None = None) -> dict:
    """`oc_seat resume`'s send stamp: kind follow-up, its leg (one ⚠️ line when it cannot be read; sent anyway), this
    run's socket, the line it serves (--line, else the typed `dispatch.line` in the socket's note via one silent read,
    none when unreadable) and an optional --row. An in-process sender pair leaves those fields unchanged."""
    leg = follow_up_leg(sid)
    if leg is None:
        print(f"⚠️  send stamp: the leg of {sid}'s follow-up could not be read from its history; sending without it",
              flush=True)
    if not vocab.clean_line(line):
        try:
            read = quiet_socket_read(socket)
            line = vocab.socket_line(read[0], note=read[1]) if read is not None else None
        except Exception:  # noqa: BLE001 — the line is telemetry; it never holds up or refuses a follow-up
            line = None
    return send_stamp_for("follow-up", leg=leg, socket=socket, row=row, line=line,
                          **({"sender": sender} if sender is not None else {}))


def manager_fork_stamp(*, forklift: bool, row: str | None = None) -> dict:
    """A Manager fork's launch stamp on either runtime: no socket or program (its result AP stays in `result`); a
    forklift seeds and launches a program (FORKLIFT.seed_launch)."""
    return launch_stamp_for(launcher="oc_seat.forklift" if forklift else "oc_seat.fork_self", row=row,
                            default="FORKLIFT.seed_launch" if forklift else None)


# ------------------------------------------------------------------------------------ the map: handle → session id

@contextmanager
def map_lock(timeout: float = 120):
    """A cross-process lock on packages/seatbases.json (O_EXCL lockfile; a lock older than 15 min is broken)."""
    PKG_DIR.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    while True:
        try:
            fd = os.open(str(MAP_LOCK), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, f"{os.getpid()} {time.time():.0f}".encode())
            os.close(fd)
            break
        except FileExistsError:
            try:
                if time.time() - MAP_LOCK.stat().st_mtime > 900:
                    MAP_LOCK.unlink()
                    continue
            except FileNotFoundError:
                continue
            if time.time() - t0 > timeout:
                raise SystemExit(f"❌ {MAP_LOCK.name} busy for {timeout:.0f}s — is another oc_seat stuck?")
            time.sleep(0.5)
    try:
        yield
    finally:
        try:
            MAP_LOCK.unlink()
        except FileNotFoundError:
            pass


# @beacon[
#   id=oc-seat@read_map,
#   role=read_map,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Read only the flat packages/seatbases.json handle-to-parked-session map; launch and first-input receipts have separate owners. A missing map is empty and a malformed map is a loud stop.,
# ]
def read_map() -> dict[str, str]:
    """{handle: parked session id}. Absent file = no handles. Anything else in the file is a loud stop."""
    try:
        d = json.loads(MAP.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except json.JSONDecodeError as e:
        raise SystemExit(f"❌ {MAP} is not valid JSON ({e}); fix or delete it (deleting only forgets the handles)")
    if not isinstance(d, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in d.items()):
        raise SystemExit(f"❌ {MAP} must be a flat {{handle: session id}} map; fix or delete it")
    return d


def write_map(d: dict[str, str]) -> None:
    PKG_DIR.mkdir(parents=True, exist_ok=True)
    tmp = MAP.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(d, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, MAP)


def session_of(sid: str | None) -> dict | None:
    """The OpenCode session, or None when it does not exist."""
    if not sid:
        return None
    code, s = oc_request("GET", f"/api/session/{sid}")
    return s if code == 200 and isinstance(s, dict) and s.get("id") else None


# @beacon[
#   id=oc-seat@base_session,
#   role=base_session,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Resolve an sb snapshot through its flat map or a marked ses lead pre-pass through the public id resolver and live session; ses ids never enter the sb map.,
# ]
def base_session(bid: str | None) -> dict:
    """A live sb snapshot or a resolved, marked OpenCode lead pre-pass (no sb registration)."""
    if (bid or "").startswith("ses_"):
        sid = resolve_sid(bid)
        code, s = oc_request("GET", f"/api/session/{sid}")
        if code != 200 or not isinstance(s, dict) or not s.get("id"):
            raise SystemExit(f"❌ pre-pass {sid} cannot be read (GET → {code}); inspect that id before forking")
        md = s.get("metadata") or {}
        if not md.get("pre_pass") or (md.get("seat_role") or md.get("role")) != "lead":
            raise SystemExit(f"❌ {sid} is not a marked lead pre-pass; use dispatch --lead --pre-pass for shared reading")
        return s
    with map_lock():
        sid = read_map().get(bid or "")
    s = session_of(sid)
    md = (s or {}).get("metadata") or {}
    if not s or md.get("kind") != "warm" or not md.get("agent") or not md.get("model"):
        raise unknown_base(bid)
    return s


def parked_day(s: dict) -> datetime | None:
    ms = (s.get("time") or {}).get("created")
    return datetime.fromtimestamp(ms / 1000) if ms else None


def _cache_call_facts(message: dict) -> tuple[dict, list[str]]:
    """Keep raw evidence available, validating it BEFORE tok's convenience defaults can fill omissions."""
    tokens = message.get("tokens")
    tokens = tokens if isinstance(tokens, dict) else {}
    cache = tokens.get("cache")
    cache = cache if isinstance(cache, dict) else {}
    facts = {"id": message.get("id"), "time": message.get("time") or {},
             "input": tokens.get("input"), "read": cache.get("read"), "write": cache.get("write")}
    errors = [f"{key} counter missing/invalid ({facts[key]!r})" for key in ("input", "read", "write")
              if type(facts[key]) not in (int, float) or not math.isfinite(facts[key]) or facts[key] < 0]
    if not errors:
        normalized = tok(message)
        facts["total"] = normalized["input"] + normalized["cache_read"] + normalized["cache_write"]
        if not math.isfinite(facts["total"]):
            errors.append("full-input total is nonfinite")
    return facts, errors


# @beacon[
#   id=oc-seat@fork_cache_account,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Compare copied and first-own calls for registered seat forks in wait and info; retain raw counter validity ratios and honest pending or unavailable states without reading the live source. Quick and Manager reports remain excluded.,
# ]
def fork_cache_account(session: dict, messages: list[dict]) -> dict | None:
    """Compare calls B/N in this fork's own complete copied history; cache evidence never gates work.

    Eligible seat/helper forks use native lineage or existing provenance, even with a legacy copied fresh flag.
    Quick/Manager reporting and genuinely fresh seats remain outside this comparison's scope.
    """
    md = session.get("metadata") or {}
    lineage = session.get("fork") or {}
    source = lineage.get("sessionID") or md.get("warm_sid") or md.get("seat_base")
    if not session_kinds.has_trait(md.get("kind"), "is_seat") or md.get("quick") or not source:
        return None
    account = {"source": source, "state": "UNAVAILABLE", "reason": "", "base": None, "new": None}
    try:
        own, copied = split_session_turns(session, messages)
    except (ValueError, TypeError, AttributeError, OverflowError) as e:
        account["reason"] = f"partition unavailable: {e}"
        return account
    baseline = next((m for m in reversed(copied) if (m.get("time") or {}).get("completed")), None)
    base_errors = []
    if baseline:
        account["base"], base_errors = _cache_call_facts(baseline)
    if not own:
        account.update(state="PENDING", reason="no first NEW assistant call yet")
        return account
    first = own[0]                      # one model call, possibly tools; never a later/final/follow-up answer
    account["new"], new_errors = _cache_call_facts(first)
    if not (first.get("time") or {}).get("completed"):
        account.update(state="PENDING", reason="first NEW call is still incomplete")
        return account
    reasons = (["no completed copied assistant call"] if not baseline else
               [f"copied call: {why}" for why in base_errors]) + [f"first NEW call: {why}" for why in new_errors]
    base_input = (account["base"] or {}).get("total")
    total = account["new"].get("total")
    if baseline and not base_errors and not base_input:
        reasons.append("copied base_input is zero")
    if not new_errors and not total:
        reasons.append("first NEW full-input is zero")
    if reasons:
        account["reason"] = "; ".join(reasons)
        return account
    read = account["new"]["read"]
    account.update(state={"hit": "CACHE HIT", "miss": "CACHE MISS", "partial": "PARTIAL HIT"}[
                       cache_verdict(first, base_input)],
                   new_input_cached=100 * read / total, base_input_coverage=100 * read / base_input)
    return account


def format_fork_cache(account: dict | None, *, original: bool = False) -> str | None:
    """The same labelled facts in wait/info; a follow-up never presents the original account as its own warmth."""
    if account is None:
        return None
    base, new = account.get("base") or {}, account.get("new") or {}
    def call(facts):
        clock = facts.get("time") or {}
        return f"{facts.get('id') or '?'}@{clock.get('created', '?')}→{clock.get('completed', '?')}"
    def count(key):
        value = new.get(key)
        return f"{value:,}" if type(value) in (int, float) else repr(value)
    line = (f"🍴 fork of {account['source']} · " + ("original fork account (not this follow-up) · " if original else "")
            + f"first NEW call {call(new)} · read={count('read')} write={count('write')} input={count('input')} "
              f"total={count('total')} · base_input={base.get('total', '?')} (copied call {call(base)})")
    if "new_input_cached" in account:
        line += (f" · new-input cached {account['new_input_cached']:.1f}%"
                 f" · base-input coverage {account['base_input_coverage']:.1f}%")
    return line + f" · {account['state']}" + (f": {account['reason']}" if account.get("reason") else "")


def cache_verdict(first_turn: dict, prefix: int) -> str:
    """Validated first-NEW counters vs copied last-call input occupancy: ≥90% hit, <10% miss, else partial."""
    read = tok(first_turn)["cache_read"]
    if read >= 0.9 * prefix:
        return "hit"
    if read < 0.1 * prefix:
        return "miss"
    return "partial"


# ------------------------------------------------------------------------------------ create

def render_snapshot(lines: list[tuple[str, str]], *, role: str, maps: list[str], skyview: str | None,
                    skyview_note: str, label: str | None) -> str:
    """The snapshot text, rendered ONCE in its fixed order: the map note(s), then the SkyView, then every manifest line
    with its note. Holds no handle of this base, no program and no time: identical bytes are shared. Nothing is written
    to disk."""
    head = [("ap", h, "") for h in maps] + ([("ap", skyview, skyview_note)] if skyview else [])
    render_list = head + [(*split_item(c), n) for c, n in lines]
    sections = asyncio.run(render_items(render_list))          # any failure aborts: a snapshot is all or nothing
    kinds = ["map"] * len(maps) + (["skyview"] if skyview else [])
    sections = [((kinds[i] if i < len(kinds) else s[0]),) + tuple(s[1:]) for i, s in enumerate(sections)]
    name = re.sub(r"[^A-Za-z0-9_-]+", "-", label or "seat-base").strip("-")[:40] or "seat-base"
    text = compose(name, sections, opening=seat_base_opening(role))
    print(f"   snapshot: {len(text):,} chars (~{len(text)//4:,} tokens), {len(sections)} sections")
    return text


# @beacon[
#   id=oc-seat@create_base,
#   role=create_base,
#   slice_labels=opc-basic,opc-opencode-sessions,
#   kind=ast,
#   comment=Render and reuse an existing byte-identical manifest base or park one fresh OpenCode conversation through oc_pack.warm under existing model admission. A Conductor caller must still hold its program before the warm-up. Store its sb handle-to-session mapping separately from native role model program and launch metadata; no keep-warm loop is started.,
# ]
def create_base(*, program: str, agent: str, model: str, role: str, maps: list[str], skyview: str | None,
                skyview_note: str, lines: list[tuple[str, str]], label: str | None,
                conductor: tuple[str, int] | None, variant: str | None = None,
                allow_gpt62: bool = False) -> tuple[str, str, bool]:
    """Render; reuse the parked session of a byte-identical snapshot if it is alive, else park a new one and write ONE
    map line. → (handle, parked session id, newly parked?). The thinking level (`variant`, else the agent file's) is part
    of the parked session's model, stamped in its metadata and part of its handle, so every fork and resume of it runs
    at that same level. Reuse starts nothing; new bases apply Dan's model ruling and Kimi admission. A Conductor that no
    longer holds `program` is refused before the warm-up; Managers, workers and operators pass unchanged."""
    require_conductor_hold(program)
    level = variant or agent_variant(agent)
    text = render_snapshot(lines, role=role, maps=maps, skyview=skyview, skyview_note=skyview_note, label=label)
    bid = base_id(text, agent, model, level)
    with map_lock():
        sid = read_map().get(bid)
    if session_of(sid):
        print(f"   byte-identical to seat base {bid}, whose parked session is alive: reusing it, no second warm-up")
        return bid, sid, False
    model_ref = parse_model_ref(model)
    if level:
        model_ref["variant"] = level
    gpt62_launch_guard.check_launch(model_ref, agent=agent, allow_gpt62=allow_gpt62)
    meta = vocab.opencode(vocab.Start("warm", launch_stamp_for(launcher="oc_seat.warm", program=program,
                                                               default="NO_NODE.warm"),
                                      program=program, conductor=conductor, seat_base=bid,
                                      manager_session=manager_session()),
                          role=role, agent=agent, model=model, variant=level or "", maps=" ".join(maps),
                          skyview=skyview or "")
    title =f"{title_prefix(program, conductor)} ▸ warm · {label or bid}".strip()
    with oc_kimi_seats.launch_gate(model, agent=agent, variant=level):
        sid, _ = warm(text, agent, parse_model_ref(model + (f"#{level}" if level else "")), title=title, metadata=meta,
                      stamp=send_stamp_for("launch", leg=1))
    with map_lock():
        m = read_map()
        m[bid] = sid
        write_map(m)
    return bid, sid, True


def read_manifest(handle: str) -> dict:
    """The conductor's seat-base node → the parsed manifest (the ONE fenced block under `## Manifest`)."""
    async def _read():
        async with Workflowy() as wf:
            _, note = await wf.read_note(handle)
            return note
    note = asyncio.run(_read())
    return parse_manifest(block_under(note, "Manifest", f"manifest node {handle}"), full=True)


# @beacon[
#   id=oc-seat@cmd_create,
#   role=cmd_create,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=`oc_seat create`: choose a helper base's DeepSeek pool by room through helper_seat before the manifest snapshot and base hash; explicit model choices and lead bases stay fixed. Forks retain the chosen base model. Forward the GPT-6.2 replay override and retain the existing flat-map transport.,
# ]
def cmd_create(a) -> int:
    """Create a manifest base; helper pools are chosen once here, never changed beneath its forks."""
    if a.role == "helper":
        a.agent, a.model, a.variant = helper_seat(a.agent, model=a.model, variant=getattr(a, "variant", None),
                                                  program=a.program)
    refuse_claude_base(a.agent, a.model, f"a {a.role} seat base")
    mf = read_manifest(a.manifest_ap)
    maps, sky, sky_note, lines = canon_manifest(mf, f"manifest {a.manifest_ap}")
    model = a.model or agent_model(a.agent)
    cond = conductor_of(a.program)
    lvl = level_label(getattr(a, "variant", None), a.agent)
    print(f"🪑 creating a {a.role} seat base · {a.agent}|{model} · {lvl} · map {' '.join(maps)} · SkyView {sky or '—'} · "
          f"{len(lines)} resource(s) from {a.manifest_ap}")
    if not getattr(a, "variant", None):
        print("   ⚠️  no --variant: the thinking level is the agent file's default. Pass --variant (low|medium|high|xhigh|max) "
              "whenever the program's cast or Brief names one.")
    bid, sid, new = create_base(program=a.program, agent=a.agent, model=model, role=a.role, maps=maps, skyview=sky,
                                skyview_note=sky_note, lines=lines, label=a.label, conductor=cond,
                                variant=getattr(a, "variant", None),
                                **({"allow_gpt62": True} if getattr(a, "allow_gpt62", False) else {}))
    rec = getattr(a, "_receipt", None)
    if rec is not None:
        rec.update(session=sid, agent=a.agent, root=a.program,
                   allocation="created" if new else "adopted", ignited=True)
    print(f"SEAT BASE READY · {bid} · {a.role} · {a.agent}|{model} · {lvl} · parked session {sid}" + ("" if new else " (reused)"))
    print(f"   hold this handle: `oc_seat fork --base {bid} --socket …` for each seat. Nothing is kept warm; provider "
          "retention is not promised. Wait/info report measured cache reuse, and a MISS never blocks a fork.")
    return 0


# ------------------------------------------------------------------------------------ fork

def refuse_claude_base(agent: str | None, model: str | None, what: str) -> None:
    """The guard on OpenCode seat bases (sb-…), in `create` and on `fork`'s OpenCode path: an agent or model that routes
    to Claude Code (anthropic/*) refuses, since parked and forked in OpenCode it would bill the Anthropic API. Its lead
    seat is started fresh instead (`dispatch --lead`); a Claude seat (cc-…) is forked natively by `fork --base cc-…`
    (fork_claude), never through here. The emergency switch (OC_CLAUDE_BACKEND=opencode) keeps the deliberate
    OpenCode route open."""
    if seat_backend(agent, model) != "claude":
        return
    raise SystemExit(
        f"❌ refusing {what}: {agent or model} runs on Claude Code on Max (anthropic/*). Seat bases are parked OpenCode "
        "sessions: forked there it would bill the Anthropic API. "
        f"Start a Claude lead seat fresh instead: `oc_seat dispatch --agent {agent or '‹cast agent›'} --lead --socket "
        "\"[ap:S]\" --program \"[ap:PROG]\" --no-wait` (its dispatch lists its material; helpers fork from an OpenCode "
        "helper base or start quick, --parent-seat cc-…).")


def busy_seats_on_socket(socket: str) -> tuple[bool, list[dict]]:
    """(OpenCode status known?, busy seats/helpers across OpenCode and the native host). The fork guard
    (Manager-Session-110, [ap:V0616D]): a second seat on a socket whose first seat is still working races it in the same
    worktree. Claude rows (oc_claude.busy_on_socket) carry `id` and `title` like OpenCode's."""
    core = ap_core(socket) or socket
    ok, status = oc_status()
    hits = []
    try:
        sessions = oc_sessions() if ok else []
    except Exception as e:  # noqa: BLE001 - OpenCode down or restarting: its seats are unknown, never a traceback
        print(f"  (note: OpenCode's session list is unavailable: {str(e)[:160]})", flush=True)
        ok, sessions = False, []
    for s in sessions:
        md = s.get("metadata") or {}
        on = md.get("socket") or ""
        if session_kinds.has_trait(md.get("kind"), "is_seat") and (ap_core(on) or on) == core and s.get("id") in status:
            hits.append(s)
    return ok, hits + claude_busy_on_socket(socket) + [r for r in agy_session_rows(socket) if r.get("busy")]


def claude_busy_on_socket(socket: str) -> list[dict]:
    """The busy Claude sessions on this socket (a scheduled recovery and unknown ownership count as busy). One fast
    attempt only (oc_claude.busy_on_socket): a Claude host that does not answer is reported loudly and counted as none
    — an OpenCode start never waits on the Claude host, and a Claude start needs that host anyway."""
    known, rows = oc_claude.busy_on_socket(socket)
    if not known:
        print(f"⚠️  the Claude host ({oc_backend.host_socket()}) does not answer: Claude sessions on {socket} could not "
              "be checked", flush=True)
    return rows


# @beacon[
#   id=oc-seat@cmd_fork,
#   role=cmd_fork,
#   slice_labels=opc-basic,opc-opencode-sessions,
#   kind=ast,
#   comment=Route completed base forks through their native owners and stamp seat_fork with registry class and program or inherited owner; keep the caller's helper-row decision model level and History-trimmed exit. Self and return forks retain their own doors.,
# ]
def cmd_fork(a) -> int:
    """Fork an sb snapshot, completed ses pre-pass, or native cc seat through its existing copying owner.
    A native unspecified level stays unspecified in metadata and announcements, never re-resolved from a cast file.
    The inherited actual model determines Dan's model ruling and Kimi admission before the fork.
    `--self` is a Conductor forking itself (cmd_fork_self), never a base fork; `--return-action` is the engine's
    armed return-fork action (cmd_fork_return), the return door's internal launcher form. --line is a seat fork's.
    """
    if getattr(a, "line", None) is not None and (getattr(a, "fork_self", False) or getattr(a, "return_action", None)):
        raise SystemExit("❌ --line belongs to fork --base (the line its socket's work is on); fork --self and "
                         "--return-action start a Conductor fork, which has no socket and no line. Nothing started.")
    if getattr(a, "fork_self", False):
        return cmd_fork_self(a)
    if getattr(a, "return_action", None):
        return cmd_fork_return(a)
    if getattr(a, "timeout", None) is None:
        a.timeout = 540
    a.row = checked_row(getattr(a, "row", None))
    if oc_backend.is_agy_handle(a.base):
        return fork_agy(a)
    if oc_backend.is_claude_handle(a.base):
        return fork_claude(a)
    if getattr(a, "model", None):
        raise SystemExit("❌ fork --model applies to a Claude base (cc-…) only: an OpenCode seat base's forks keep its "
                         "model (create another base for another model)")
    parent_fields: dict = {}  # the parent's own labels or metadata, from the read that resolves it (helper_row)
    if a.parent_seat:
        if oc_backend.is_claude_handle(a.parent_seat):
            a.parent_seat, status = claude_parent(a.parent_seat)
            parent_fields = status.get("labels") or {}
        else:
            parent = resolve_session_id(a.parent_seat)
            a.parent_seat, parent_fields = parent["id"], parent.get("metadata") or {}
    guard_socket(a.socket, getattr(a, "force", False))   # the one socket guard every socket-bound start meets (P9)
    try:
        s = base_session(a.base)
    except SystemExit:
        if refusal := trimmed_refusal(str(a.base).strip()):   # a pre-pass History trimmed: start a new one
            print(refusal)
            return 3
        raise
    md = s["metadata"]
    conversation = a.base.startswith("ses_")
    base = s["id"] if conversation else a.base
    if conversation:
        if oc_backend.same_socket(oc_socket_wait.canonical(a.socket), oc_socket_wait.canonical(md.get("socket") or "")):
            raise SystemExit(f"❌ {a.socket} is the base's own socket: give the fork a new job socket")
        import seat_turn
        turn = seat_turn.turn_end(base)   # a pre-pass whose turn ended on an error is not a completed reading
        if turn.phase != "done":
            raise SystemExit(f"❌ pre-pass {base} is {turn.phase}, not completed: "
                             f"{'; '.join(turn.reasons) or 'reading or inbox work has not ended at idle'}. "
                             f"Wait/inspect it with `{SEAT_HINT} wait {base}` before forking")
        native = s.get("model") or {}
        agent = s.get("agent")
        if not agent or not native.get("providerID") or not native.get("id"):
            raise SystemExit(f"❌ pre-pass {base} has no actual native agent/model; inspect it rather than guess a cast default")
        model = f"{native['providerID']}/{native['id']}"
        base_variant = native.get("variant") or None
        role = "lead"
    else:
        agent, model = md.get("agent"), md.get("model")
        base_variant = md.get("variant") or None
        role = md.get("role") or "lead"
    refuse_claude_base(agent, model, f"a fork of seat base {base}")
    run_number = SocketRunNumber(a.socket) if role == "lead" else None
    day = parked_day(s)
    if conversation and day and day.date() != datetime.now().date():
        print(f"⚠️  pre-pass {base} was created on {day:%Y-%m-%d}; a date/runtime change may make the first call cold. "
              "The copied reading is still available; wait/info report actual reuse.")
    if not conversation and day and day.date() != datetime.now().date():
        print(f"⚠️  seat base {a.base} was parked on {day:%Y-%m-%d}; OpenCode's system prompt carries today's date, so "
              "this fork's first turn will MISS the cache. For a hit, run `create` again today.")
    program = md.get("program")
    if program:
        require_conductor_hold(program)   # a Conductor must still hold the program its fork joins
    then_start(a, program)   # --then-start's check, before anything starts
    cond = conductor_of(program)
    kind = "seat" if role == "lead" else "helper"
    facts: dict = {}
    title = f"{title_prefix(program, cond)} ▸ {kind} · {socket_title(a.socket, a.title, agent=agent, program_worker=bool(program) and kind == 'seat', run_number=run_number, facts=facts)}".strip()
    want = getattr(a, "variant", None)
    variant = want or base_variant
    if want and want != base_variant:
        print(f"⚠️  --variant {want} differs from the base's level ({base_variant or 'default'}): a level/date/runtime "
              "change may make this fork's first call cold; inherited reading remains available.")
    target = getattr(a, "target", None)
    if target is not None and not 0 < target <= 1:
        raise SystemExit(f"❌ --target {target}: a fraction of the window, above 0 and at most 1 (e.g. 0.40)")
    line = vocab.clean_line(getattr(a, "line", None)) or facts.get("line")
    # fork_session merges the base's metadata under these: vocab writes every relationship key (None where unknown), so
    # none of the base's (its stamp, its Conductor, its pre-pass marks) passes for the fork's.
    meta = vocab.opencode(vocab.Start("seat_fork", launch_stamp_for(launcher="oc_seat.fork", program=program, socket=a.socket,
                                                             row=getattr(a, "row", None),
                                                             default=helper_row(parent_fields, launch_form="HELPER.seat")
                                                             if kind == "helper" else None, facts=facts),
                                      program=program, socket=a.socket, line=line, parent=a.parent_seat,
                                      conductor=cond, seat_role="lead" if conversation else None, seat_base=base,
                                      warm_sid=s["id"], manager_session=manager_session(),
                                      accounting_owner=session_kinds.accounting_owner(
                                          "seat_fork", program=program, parent_owner=parent_fields.get("accounting_owner"))),
                          role=role, agent=agent, model=model, variant=variant, context_target=target)
    model_ref = parse_model_ref(model)
    if variant:
        model_ref["variant"] = variant
    gpt62_launch_guard.check_launch(model_ref, agent=agent, allow_gpt62=getattr(a, "allow_gpt62", False))
    rec = getattr(a, "_receipt", None)

    def _on_fork(fork_sid: str) -> None:
        if rec is not None:
            rec.update(session=fork_sid, socket=a.socket, agent=agent, root=program,
                       allocation="created", ignited=False)

    with oc_kimi_seats.launch_gate(model, agent=agent, variant=variant):
        sid = fork_session(s["id"], title, metadata=meta, **({"allocated": _on_fork} if rec is not None else {}))
        if rec is not None:
            rec.update(session=sid, socket=a.socket, agent=agent, root=program,
                       allocation="created", ignited=False)
        level = level_label(variant, agent) if variant or not conversation else "native default (no variant)"
        print(f"🚀 {kind.upper()} {sid} · forked from {base} ({agent}|{model} · "
              f"{level}) · socket {a.socket}"
              + (f" · lead {a.parent_seat}" if a.parent_seat else ""), flush=True)
        if want and want != base_variant:
            set_model(sid, parse_model_ref(f"{model}#{want}"))
        prompt = (fork_claude_prompt(sid=sid, base=base, base_socket=md.get("socket"), socket=a.socket, program=program)
                  if conversation else seat_prompt(sid=sid, base=base, role=role, program=program, socket=a.socket))
        send(sid, prompt, stamp=send_stamp_for("launch", leg=1, socket=a.socket, line=line))
        if rec is not None:
            rec["ignited"] = True
    if (armed := then_start(a, program, sid)) is not None:
        return armed
    if a.no_wait:
        return no_doorbell(sid)
    return rang(sid, do_wait(sid, a.timeout))


def fork_claude_prompt(*, sid: str, base: str, base_socket: str | None, socket: str, program: str | None) -> str:
    """The one message a reading-conversation fork receives on either backend: its identity, that the
    conversation above is the base's and is already read, its own socket's note, and PLAN, THEN READ."""
    async def read_socket():
        async with Workflowy() as wf:
            _, note = await wf.read_note(socket)
            return note

    try:
        body = asyncio.run(read_socket())
        snapshot = (f"\n\n--- your socket's note, as of your start ---\n{body}\n--- end of your socket's note ---\n"
                    "Read it again only if you have reason to think it has changed.\n\n")
    except (Exception, SystemExit):
        snapshot = " "

    prog = f" in program {program}" if program else ""
    theirs = f" The base's socket {base_socket} is not yours to write." if base_socket else ""
    return (f"You are a FORK (session {sid}) of {base}{prog}. Everything above this message is {base}'s conversation: "
            "its reading and its work, carried into this session. Treat it as already read, and do not continue the "
            f"base's own task.{theirs} Your job is the note of {socket}: read it in full now and follow it exactly."
            f"{snapshot}It is your assignment and your authority, and it says where your report goes.\n\n{PLAN_THEN_READ}")


# @beacon[
#   id=oc-seat@fork_claude,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Fork a Claude seat or pre-pass with kind seat_fork and registry birth class plus program or inherited accounting owner; keep native model level role cwd provenance socket guard quota and cap. Persist the exact first-input identity and result boundary before the native start; line comes from explicit input or dispatch facts.,
# ]
def fork_claude(a) -> int:
    """Fork a Claude seat natively: a new top-level Claude Code session holding the base's whole conversation (Claude
    Code's --fork-session through the host), told only that it is a fork and where its job is. Its system prompt is the
    base's stored one and it runs in the base's cwd and role, so its first call reads the base from the prompt cache
    (HIT while the base was read within the hour). Raises SystemExit or oc_backend.SeatError (6 quota, 7 seat cap, 8
    no host or a host without forks)."""
    with claude_hints():
        base, status = claude_parent(a.base)
    record = status["record"]
    if refusal := trimmed_refusal(base, record):    # a trimmed base: nothing to copy, before any guard or launch
        print(refusal)
        return 3
    if record.get("role") not in ("worker", "helper", "base"):
        raise SystemExit(f"❌ {base} is a {record.get('role')} session: `fork --base` forks a seat (a worker, lead seat, "
                         "helper or base), never a Conductor or a Manager (a Claude Manager forks itself: "
                         "`quick --fork-self`)")
    if oc_backend.same_socket(a.socket, record.get("socket")):
        raise SystemExit(f"❌ {a.socket} is the base's own socket: a fork never writes the base's socket. Give it a "
                         "socket of its own (a child of the base's socket, for example)")
    if a.target is not None and not 0 < a.target <= 1:
        raise SystemExit(f"❌ --target {a.target}: a fraction of the window, above 0 and at most 1 (e.g. 0.40)")
    parent = None
    if a.parent_seat:
        parent = (claude_parent(a.parent_seat)[0] if oc_backend.is_claude_handle(a.parent_seat)
                  else resolve_sid(a.parent_seat))
    base_model, base_effort = record.get("requested_model"), record.get("requested_effort")
    explicit_level = a.model and "#" in a.model
    choice = oc_backend.claude_launch_choice(model=a.model or f"anthropic/{base_model}",
                                             variant=a.variant or (None if explicit_level else base_effort))
    if choice["model"] != base_model:
        print(f"⚠️  --model {choice['model']} differs from the base's {base_model}: the prompt cache is per model, so this "
              "fork's first call writes the base's whole conversation again (a cold fork). For a hit, make the base on "
              "the model its forks use.", flush=True)
    elif choice["effort"] != base_effort:
        print(f"   level {choice['effort']} (the base's is {base_effort}): a level change keeps the cache", flush=True)
    guard_socket(a.socket, a.force, claude=True)
    program, agent = record.get("program"), record.get("agent")
    if program:
        require_conductor_hold(program)   # a Conductor must still hold the program its fork joins
    then_start(a, program)   # --then-start's check, before anything starts
    cond = conductor_of(program)
    facts: dict = {}
    full_title = f"{title_prefix(program, cond)} ▸ fork · {socket_title(a.socket, a.title, agent=agent, program_worker=bool(program), facts=facts)}".strip()
    base_labels = status.get("labels") or {}
    line = vocab.clean_line(getattr(a, "line", None)) or facts.get("line")
    # Its Conductor: the lookup's, else (a failed lookup) the one its base worked for, as the host's record kept it.
    owner = cond or ((record["owning_conductor"], None) if record.get("owning_conductor") else None)
    labels, provenance = vocab.claude(vocab.Start("seat_fork", launch_stamp_for(launcher="oc_seat.fork", program=program,
                                                                     socket=a.socket, row=getattr(a, "row", None),
                                                                     facts=facts),
                                            program=program, socket=a.socket, line=line, parent=parent,
                                            conductor=owner, seat_base=base, manager_session=manager_session(),
                                            accounting_owner=session_kinds.accounting_owner(
                                                "seat_fork", program=program,
                                                parent_owner=base_labels.get("accounting_owner"))),
                                title=full_title, variant=choice["effort"], model_ref=choice["model_ref"],
                                **{k: base_labels[k] for k in ("composer", "prompt_sha256") if k in base_labels})
    eid = oc_claude.new_execution_id()
    rec = getattr(a, "_receipt", None)

    def announce(execution_id: str, _record: dict) -> None:
        if rec is not None:
            rec.update(session=execution_id, socket=a.socket, agent=agent, root=program,
                       allocation="created", ignited=False)
        print(f"🍴 FORK {execution_id} · fork of {base} · {agent or '—'} ({choice['model_ref']} · Claude Code on Max) · "
              f"socket {a.socket}" + (f" · lead {parent}" if parent else ""), flush=True)

    mid = str(uuid.uuid4())                             # the input UUID, chosen before the send (P3 E1.3)
    boundary, asks = result_stamp(eid, a.socket, mid, None)
    prompt = fork_claude_prompt(sid=eid, base=base, base_socket=record.get("socket"), socket=a.socket,
                                program=program) + "\n\n" + asks
    with claude_hints():
        first = record_first_input(eid, "claude", prompt, send_stamp_for("launch", leg=1, socket=a.socket, line=line),
                                   socket=a.socket, message_id=mid, result_boundary=boundary)
        res = oc_claude.start(socket_guard=not a.force, model=choice["model"], effort=choice["effort"], system_prompt=None,
                              prompt=first["text"],
                              role=record["role"], cwd=record["cwd"], **provenance, agent=agent,
                              context_target=a.target, labels=labels, execution_id=eid, on_id=announce,
                              fork_from=base, stamp=first["stamp"], message_uuid=first["message_id"])
    if rec is not None:
        rec.update(session=eid, socket=a.socket, agent=agent, root=program, allocation="created", ignited=True)
    print(f"   first message {res['message_uuid'][:8]} · "
          + ("acknowledged by Claude" if res["acknowledged"] else "accepted and durable, not yet acknowledged"),
          flush=True)
    if (armed := then_start(a, program, eid)) is not None:
        return armed
    if a.no_wait:
        return no_doorbell(eid)
    return rang(eid, wait_any(eid, a.timeout))


# @beacon[
#   id=oc-seat@fork_agy,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Fork a Neon seat through its native owner with kind seat_fork and registered birth attribution; retain capability Conductor-base and socket checks model and effort validation exact first-input persistence and one verified delivery.,
# ]
def fork_agy(a) -> int:
    """Fork an Antigravity seat natively through the host's ACP session/fork operation."""
    host = oc_agy.connect()
    if not oc_agy.supports_fork(host):
        raise oc_backend.SeatError("❌ the running host does not expose native Antigravity fork "
                                   "(antigravity_native_fork). Nothing started; activate the updated host first.",
                                   oc_backend.EXIT_NO_HOST)
    base = oc_agy.resolve_id(a.base, host)
    record = oc_agy.state(host, base)
    if record is None:
        raise SystemExit(f"❌ no Antigravity host session {base}")
    base_labels = record.get("labels") or {}
    if record.get("role") == "conductor" or base_labels.get("standing_role") == "conductor":
        raise SystemExit(f"❌ {base} is an Antigravity Conductor session: `fork --base` forks a seat "
                         "(a worker, lead seat or helper), never a Conductor (a Neon Conductor forks itself "
                         "from inside its turn with `oc.sh seat fork --self`). Nothing started.")
    if oc_backend.same_socket(a.socket, record.get("socket")):
        raise SystemExit(f"❌ {a.socket} is the base's own socket: a fork never writes the base's socket. Give it a "
                         "socket of its own (a child of the base's socket, for example)")
    if a.target is not None and not 0 < a.target <= 1:
        raise SystemExit(f"❌ --target {a.target}: a fraction of the window, above 0 and at most 1 (e.g. 0.40)")
    parent = None
    if a.parent_seat:
        if oc_backend.is_agy_handle(a.parent_seat):
            parent = oc_agy.resolve_id(a.parent_seat, host)
        elif oc_backend.is_claude_handle(a.parent_seat):
            parent = claude_parent(a.parent_seat)[0]
        else:
            parent = resolve_sid(a.parent_seat)
    base_model, base_effort = record.get("model"), record.get("effort")
    explicit_level = a.model and "#" in a.model
    choice = oc_backend.agy_launch_choice(
        model=a.model or f"antigravity/{base_model}",
        variant=a.variant or (None if explicit_level else base_effort),
    )
    if choice["model"] != base_model:
        print(f"⚠️  --model {choice['model']} differs from the base's {base_model}: prompt cache is per model.",
              flush=True)
    guard_socket(a.socket, a.force)
    program, agent = record.get("program"), record.get("agent") or choice["agent"]
    if program:
        require_conductor_hold(program)   # a Conductor must still hold the program its fork joins
    then_start(a, program)
    cond = conductor_of(program)
    facts: dict = {}
    full_title = f"{title_prefix(program, cond)} ▸ fork · {socket_title(a.socket, a.title, agent=agent, program_worker=bool(program), facts=facts)}".strip()
    line = vocab.clean_line(getattr(a, "line", None)) or facts.get("line")
    owner = cond or ((base_labels.get("conductor_id"), base_labels.get("conductor_n"))
                     if base_labels.get("conductor_id") else None)
    eid = oc_agy.new_execution_id()
    mid = str(uuid.uuid4())
    boundary = oc_landing.result_boundary(eid, a.socket, mid)
    labels, provenance = vocab.antigravity(
        vocab.Start("seat_fork", launch_stamp_for(launcher="oc_seat.fork", program=program,
                                             socket=a.socket, row=getattr(a, "row", None), facts=facts),
                    program=program, socket=a.socket, line=line, parent=parent,
                    conductor=owner, seat_base=base, manager_session=manager_session(),
                    accounting_owner=session_kinds.accounting_owner(
                        "seat_fork", program=program, parent_owner=base_labels.get("accounting_owner"))),
        title=full_title, variant=choice["effort"], model_ref=choice["model_ref"],
        result_boundary=json.dumps(boundary, ensure_ascii=False, sort_keys=True),
        **{k: base_labels[k] for k in ("prompt_manifest", "native_context_reference") if k in base_labels},
    )
    prompt = (fork_claude_prompt(sid=eid, base=base, base_socket=record.get("socket"),
                                 socket=a.socket, program=program)
              + "\n\n" + oc_agy.result_instructions(boundary))
    stamp = send_stamp_for("launch", leg=1, socket=a.socket, line=line)
    record_first_input(eid, "antigravity", prompt, stamp, message_id=mid, socket=a.socket, result_boundary=boundary)
    rec = getattr(a, "_receipt", None)
    try:
        oc_agy.fork(host, base, host_uuid=eid[4:], model=choice["model"], effort=choice["effort"],
                    agent=agent, program=provenance.get("program"), socket=provenance.get("socket"),
                    parent=provenance.get("parent"), labels=labels, context_target=a.target)
    except oc_backend.SeatError as error:
        if not error.lost:
            raise
        if oc_agy.state(host, eid) is None:
            raise oc_backend.SeatError(
                f"❓ {eid}: native fork outcome is unknown after lost reply; inspect `oc.sh seat info {eid}` "
                "before retrying", oc_backend.EXIT_UNKNOWN, lost=True) from None
    if rec is not None:
        rec.update(session=eid, socket=a.socket, agent=agent, root=program, allocation="created", ignited=False)
    print(f"🍴 FORK {eid} · fork of {base} · {agent or '—'} ({choice['model_ref']} · Antigravity) · "
          f"socket {a.socket}" + (f" · lead {parent}" if parent else ""), flush=True)
    ready = oc_agy.wait_ready(host, eid)
    receipt = oc_agy.deliver(host, eid, ready["generation"], prompt, mid, stamp, result_boundary=boundary)
    if rec is not None:
        rec.update(session=eid, socket=a.socket, agent=agent, root=program, allocation="created", ignited=True)
    print(f"   first message {mid[:8]} · {oc_agy.receipt_state(receipt)}", flush=True)
    if (armed := then_start(a, program, eid)) is not None:
        return armed
    if a.no_wait:
        return no_doorbell(eid)
    return rang(eid, wait_any(eid, a.timeout))


# ------------------------------------------------------------------------------------ quick workers

# The managed runtime folder for quick workers and helpers holds their composer-rendered AGENTS.md.
# OpenCode loads that doctrine from its quick-worker cwd; native backends compose the tracked source directly.
# A `subagent` call cannot choose a folder, which is why this script exists.
QUICK_DIR = str(Path.home() / ".local" / "share" / "opencode-companion" / "quick-worker")


# @beacon[
#   id=oc-seat@quick_prompt,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The fresh quick worker/helper first message: identity and socket, plus every supplied Project Map with the full-render instruction (or, with map_levels N, reading levels 1 to N assigned: render once, standing rules bind, nothing deeper unless the prompt asks), then a nonblank attachment (the boom's brief and material) after one blank line, verbatim; no maps and no attachment leave the original message unchanged.,
# ]
def quick_prompt(*, sid: str, socket: str, program: str | None, helper: bool,
                 as_said: str = "as your instructions file says", map_handles: list[str] | None = None,
                 attachment: str | None = None, map_levels: int | None = None) -> str:
    """The one message a quick worker or quick helper receives: who it is, its session id, and its socket, whose note is
    its prompt. Supplied maps get the shared §3 full-render instruction; with `map_levels` N (1 to 4, --map-levels)
    they get reading levels 1 to N instead (§3's "reading levels, when your prompt names them"): render once, their
    standing rules bind, nothing deeper unless the prompt asks. A nonblank `attachment` (the boom's brief and
    material, any length) follows the line and any map sentence as "\\n\\n" + attachment, verbatim: never trimmed,
    cropped or re-wrapped. A Claude seat's instructions are its system prompt (as_said='as your instructions say');
    without maps, and with no attachment (None, empty or whitespace only), the original message is byte-identical."""
    who = "a QUICK HELPER" if helper else "a QUICK WORKER"
    text = (f"You are {who} (session {sid})" + (f" in program {program}" if program else "") + ". "
            f"Your socket is {socket}: its note is your prompt. Read it in full and follow it, {as_said}.")
    if map_handles and map_levels:
        one = len(map_handles) == 1
        maps = map_handles[0] if one else ", ".join(map_handles[:-1]) + " and " + map_handles[-1]
        levels = "level 1 only" if map_levels == 1 else f"levels 1 to {map_levels}"
        deeper = "" if map_levels == 1 else (f", then read {'it' if one else 'them'} to level {map_levels} as §3 of "
                                             "your instructions says")
        text += (f" Your Project Map{' is' if one else 's are'} {maps}, at reading {levels}: render "
                 f"{'it' if one else 'each'} in full once before you act{deeper}; {'its' if one else 'their'} standing "
                 "rules bind you." + (" Go no deeper unless your prompt asks." if map_levels < 4 else ""))
    elif map_handles:
        if len(map_handles) == 1:
            text += (f" Your Project Map is {map_handles[0]}: render it in full before you act, then read it as §3 "
                     "of your instructions says.")
        else:
            maps = ", ".join(map_handles[:-1]) + " and " + map_handles[-1]
            text += (f" Your Project Maps are {maps}: render each in full before you act, then read them as §3 "
                     "of your instructions says.")
    if attachment and not attachment.isspace():
        text += "\n\n" + attachment
    return text


# @beacon[
#   id=oc-seat@wait_quick_mcp,
#   slice_labels=opc-basic,opc-opencode-sessions,
#   kind=ast,
#   comment=Wait for Workflowy MCP at the quick location or an explicitly supplied inline seat directory before first input; keep the same bounded polling connection repair and catalog settle. This is location readiness rather than per-session ownership.,
# ]
def wait_quick_mcp(max_s: int = 90, *, directory: str | None = None) -> None:
    """Wait until Workflowy MCP is connected for the supplied directory, else QUICK_DIR. A folder's first request starts its OpenCode
    instance, and a prompt sent before its MCP servers connect runs with no Workflowy tools (seen live, 161-a).
    A `failed` status is the repairable one: POST the experimental connect route for the same folder (no request body;
    the route answers 204), re-observe, and retry no faster than the existing 2 s poll and only while max_s remains.
    A connection reported after that POST then settles for five seconds inside max_s and is re-observed, because
    OpenCode's tool catalog lags its connected status (DF-01). Connecting/pending keep waiting; every other status,
    and a failing connect route, refuse visibly with nothing sent."""
    import urllib.parse
    directory = directory or QUICK_DIR
    query = urllib.parse.urlencode({"location[directory]": directory})
    list_path = "/api/mcp?" + query
    connect_path = "/api/experimental/mcp/workflowy/connect?" + query
    t0 = time.time()
    deadline = t0 + max_s
    code = 0
    last_connect = None      # the last POST /connect this wait sent: at most one attempt per 2 s poll interval
    reconnected = False      # a connect POST was sent, so the next connected observation still owes its settle
    settled = False          # that catalog settle was taken and the connection re-observed
    while True:
        if time.time() >= deadline:
            raise SystemExit(f"❌ Workflowy MCP for {directory} not connected after {max_s}s (GET → {code}): nothing sent")
        code, servers = oc_request("GET", list_path)
        if code == 200 and isinstance(servers, list):
            wf = next((s for s in servers if s.get("name") == "workflowy"), None)
            st = ((wf or {}).get("status") or {}).get("status")
            if st == "connected":
                if (not reconnected or settled) and time.time() <= deadline:
                    return
                pause = min(5.0, max(0.0, deadline - time.time()))
                if pause:
                    time.sleep(pause)
                if pause == 5.0:
                    settled = True
                    continue
            elif st == "failed":
                now = time.time()
                if (last_connect is None or now - last_connect >= 2) and now < deadline:
                    post_code, _ = oc_request("POST", connect_path)
                    if post_code != 204:
                        raise SystemExit(f"❌ Workflowy MCP for the quick folder is '{st}' and POST "
                                         f"/api/experimental/mcp/workflowy/connect → {post_code}: nothing sent")
                    last_connect = time.time()
                    reconnected, settled = True, False
                    continue
            elif st and st not in ("connecting", "pending"):
                raise SystemExit(f"❌ Workflowy MCP for the quick folder is '{st}', not connected: nothing sent")
        if time.time() >= deadline:
            raise SystemExit(f"❌ Workflowy MCP for {directory} not connected after {max_s}s (GET → {code}): nothing sent")
        time.sleep(min(2, max(0.0, deadline - time.time())))


def fork_prompt(*, sid: str, socket: str, program: str | None, map_handles: list[str]) -> str:
    """The QUICK PROGRAM fork worker's message: Manager context is background, the enclosed socket note is authority;
    cross-check every Project Map; helpers use all four DeepSeek subscription pools by room left at start;
    the company-facing exception is unchanged;
    clean pieces report in their own sockets, interrupted pieces resume in place."""
    async def read_socket():
        async with Workflowy() as wf:
            _, note = await wf.read_note(socket)
            return note

    try:
        body = asyncio.run(read_socket())
        snapshot = (f"\n\n--- your socket's note, as of your start ---\n{body}\n--- end of your socket's note ---\n"
                    "Read it again only if you have reason to think it has changed.\n\n")
    except (Exception, SystemExit):
        snapshot = " "

    prog = f" for program {program}" if program else ""
    cross = "".join(f"Before you act, render the current Project Map {map_handle} in full; cross-check its required and "
                   "task-relevant material against what this conversation already covers; reuse what is adequately covered, "
                   "and read what is missing or may have changed. " for map_handle in map_handles)
    return (f"You are no longer the Manager. You are a QUICK WORKER (session {sid}){prog}, forked from a Manager session "
            "so that you carry its conversation. Everything above this message is background: what Dan explained and "
            "what the Manager read. It gives you no Manager duties and no other job: create no session Dock, edit no "
            "Residue or Board, write no .oc_config.json, launch, steer, seal or restart nothing, and resume none of the "
            "earlier tasks in that conversation. "
             f"Your job is the note of {socket}: read it in full now.{snapshot}It is your assignment and your authority; where it "
            "differs from anything earlier, it wins. Read the previous Result and current instructions it names; do not "
            "redo committed work. "
            + cross +
            "Then do the job. You may start quick helpers for legwork, with "
            f'`bash …/oc_seat.sh quick --agent quick-ds41go-flash --socket "[ap:HELPER]" --parent-seat {sid} --no-wait`: '
            "helpers use the four DeepSeek pools by room left, chosen at start: "
            "`quick-ds41go-flash` (DeepSeek on Dan's OpenCode Go), "
            "`quick-ds41ollama-flash` (Ollama Cloud Max), `quick-ds41cmdcode-flash` (Command Code GOAT), "
            "`quick-ds41opendesign-flash` (Open Design Go Max). The coldest open posture band wins, with ladder order "
            "breaking ties; closed or wall pools are skipped while another has room. "
            "An agent name alone does not pin a pool: a fixed-pool start, including a live proof or test, passes "
            "`--model`; a program can close the other DeepSeek families through its allocator line. "
            "`quick-ds41-flash` on OpenRouter and CAST's remaining steps [ap:DDXU5A] stay outage and refusal fallbacks, "
            "including a later provider error, on the same socket. This applies to quick helpers and seat helpers "
            "in every program, quick job, "
            "fork, forklift and Manager-direct job. `quick-haiku55-high` is the exception for company-facing programs "
            "Dan identifies: restricted programs carrying `rule:no_chinese`, because no Chinese model may run there; a job "
            "inspecting a restricted program from outside is not part of it. Dan may change the default or name a different "
            "helper for a particular program. Check "
            "`context_status` as you go and land as your instructions say (§7, §8): this piece's own `## Result` in the "
            "assigned output, or `## PARTIAL` there if the piece was interrupted. Write the `🗣️ For the human` child if "
            "asked, and end with the outcome and the current socket handle.")


# @beacon[
#   id=oc-seat@fork_boundary,
#   role=fork_boundary,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The msg_ id a quick program forks the Manager's conversation BEFORE: the first message after the latest user message (every step of a turn is its own assistant message), so the fork holds Dan's request and none of the turn in progress.,
# ]
def fork_boundary(messages: list[dict]) -> str | None:
    """The msg_ id to fork BEFORE: the first message after the latest user message, so the fork holds the conversation
    up to and including Dan's request and none of the turn in progress (every step of a turn is its own assistant
    message). None when nothing follows that user message. Raises ValueError when there is no user message."""
    last = max((i for i, m in enumerate(messages) if msg_type(m) == "user"), default=None)
    if last is None:
        raise ValueError("no user message in the session")
    return messages[last + 1].get("id") if last + 1 < len(messages) else None


def armed_commitment(socket: str) -> dict | None:
    """The Switchboard's live commitment on this socket (spec [ap:VXED27] §16, P9), read without writing anything:
    None when the engine has no store or no commitments yet; raises when the store cannot be read."""
    from engine.store import Store, default_path
    from engine.switchboard import commitments
    if not default_path().exists():
        return None
    store = Store.reader()
    try:
        if not store.read("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sb_commitments'"):
            return None
        return commitments.armed_on(store, socket)
    finally:
        store.close()


# @beacon[
#   id=oc-seat@guard_socket,
#   slice_labels=opc-basic,opc-engine,
#   kind=ast,
#   comment=The one socket guard every socket-bound start meets (cmd_fork's copy folded in, spec VXED27 §16): P9 first, a live Switchboard commitment on the socket refuses every start that is not that commitment's own (OC_SB_COMMITMENT), --force included, naming its cancel line; an unreadable commitments table warns and proceeds without --force. Then one running session per socket, an unreadable OpenCode list refusing an OpenCode start and warning a Claude one.,
# ]
def guard_socket(socket: str, force: bool, *, claude: bool = False, exclude: str | None = None) -> None:
    """P9 (spec [ap:VXED27] §16): while a live Switchboard commitment targets this socket, every start not made by that
    commitment's own action (``OC_SB_COMMITMENT``) is refused, ``--force`` included, with its cancel line. Then one
    running session per socket: refuse while another is busy on it. An OpenCode start also refuses when OpenCode's
    busy list cannot be read (it needs that server anyway). A Claude start (`claude=True`) does not need OpenCode: an
    unreadable OpenCode list is a loud warning and the Claude half of the check still runs, mirroring an OpenCode start
    whose Claude host does not answer. An unreadable commitments table warns and proceeds without --force.
    --force overrides the busy-list refusals, never a live commitment's.
    `exclude` is a native starter's preallocated id, whose first-input recovery record already exists."""
    try:
        armed = armed_commitment(socket)
    except Exception as e:  # noqa: BLE001 — a program must still run from Workflowy without the engine store
        reason = " ".join(str(e).split())[:160]
        print(f"⚠️  the Switchboard's commitments table could not be read ({reason}); proceeding with the socket check",
              flush=True)
        armed = None
    if armed is not None and armed.get("label") != os.environ.get("OC_SB_COMMITMENT"):
        author = armed.get("author_socket") or armed.get("after") or "its author"
        raise SystemExit(f"❌ refusing to start: [ap:{armed['socket']}] is armed by {armed['label']}: the Switchboard "
                         f"starts it when {author} lands clear. Cancel it first: oc.sh switchboard cancel "
                         f"{armed['id']}.")
    known, busy = busy_seats_on_socket(socket)
    busy = [s for s in busy if s.get("id") != exclude]
    if busy and not force:
        rows = "\n".join(f"   {s['id']} · {(s.get('title') or '')[:80]} · BUSY" for s in busy)
        raise SystemExit(f"❌ refusing to start: socket {socket} already has a session that is still running:\n{rows}\n"
                         f"   Wait for it (`oc_seat wait {busy[0]['id']}`), or `--force` only if you are certain.")
    if not known and claude:
        print(f"⚠️  OpenCode does not answer, so OpenCode seats on {socket} were not checked (the Claude seats were); "
              "starting the Claude session anyway", flush=True)
    elif not known and not force:
        raise SystemExit("❌ could not read /api/session/active, so whether a session is already running on "
                         f"{socket} is unknown: nothing started (`--force` only if you are certain)")


# @beacon[
#   id=oc-seat@then_start,
#   slice_labels=opc-basic,opc-engine,
#   kind=ast,
#   comment=--then-start on quick, dispatch and fork (spec VXED27 §18, stage 2): before the author's start, the Switchboard checks the author socket's prompt_for (the program opted in, each target socket and quick agent named, none already armed) and refuses with nothing started; after it, one commitment per entry is armed on the author's session, and the call returns at once (the Switchboard starts the worker when the author lands clear, and wakes the Conductor only when a check fails or the worker lands). The socketless forks (quick --fork-self, fork --self, fork --return-action) have no author socket and refuse the flag in their own flag checks.,
# ]
def then_start(a, program: str | None, sid: str | None = None) -> int | None:
    """``--then-start``: with no ``sid`` the check made before the author starts (SystemExit on a refusal: nothing
    started); with ``sid`` (the started author) each hand-off armed, its lines printed → 0. None when not asked for."""
    if not getattr(a, "then_start", False):
        return None
    from engine.switchboard import Switchboard, SwitchboardError
    by = os.environ.get("CC_CONTEXT_EXECUTION_ID") or os.environ.get("OPENCODE_SESSION_ID") or "terminal"
    try:
        got = Switchboard.open().then_start(program, a.socket, after=sid, by=by)
    except SwitchboardError as refused:
        if sid is None:
            raise SystemExit(f"❌ --then-start refused: {refused}. Nothing started.") from None
        print(f"⚠️  {sid} IS started, but its hand-off was not armed: {refused}. Watch it yourself "
              f"(`{SEAT_HINT} wait {sid}`) and start the worker when it lands.", flush=True)
        return 1
    if sid is None:
        return None
    for c in got:
        print(f"🔗 {c['label']} armed: the Switchboard starts [ap:{c['socket']}] on {c['agent']} when {sid} lands "
              f"clear, and wakes you only if a check fails or once that worker lands. No wait of your own is needed: "
              f"you own its watch (oc.sh switchboard status --program \"{program}\").", flush=True)
    return 0


# @beacon[
#   id=oc-seat@helper_seat,
#   slice_labels=opc-basic,opc-allocator,
#   kind=ast,
#   comment=One helper start choice for quick helpers and new helper bases: ordinary DeepSeek subscription agent names choose the coldest open pool through read_bands and step_down on the helpers ladder with ladder order breaking ties, never landing on OpenRouter cash unless named in allocator cash_routes or the program policy, and skipping Neon when background is set (background_seat_policy). Explicit --model pins a pool unless its program closes it; company-facing uses its own order. closed_families is the one fail-closed Room.allocator read: an unreadable closure refuses the start instead of starting as asked, and the by-room choice still runs on an answered read. One printed explanation; unreadable bands warn while answered closures bind. Non-DeepSeek choices stay as asked unless closed; OC_SEAT_POSTURE=off skips the check.,
# ]
def helper_seat(agent: str, *, model: str | None = None, variant: str | None = None,
                program: str | None = None, background: bool = False) -> tuple[str, str | None, str | None]:
    """(agent, model, variant) for a helper, with or without a program. Ordinary DeepSeek subscription names choose
    by room at start; --model is a deliberate pool choice, subject to the existing program policy. When `background`
    is True (a background parent or stamp from background_seat_policy.background_role), step_down skips Neon even on a
    cached or edited helpers ladder; ordinary parents' helpers keep Neon as today. New helper bases use the same choice
    with cast names, then keep their fixed model for forks. The program's closed families come from the one fail-closed
    Room.allocator read; an unreadable closure refuses the start rather than starting as asked. Unreadable bands warn
    and keep the request unless a known closure requires the old step-down. No new marker or stored helper choice."""
    import oc_seat_posture as posture
    from allocator_providers import deepseek_pools
    if posture.disabled():
        return agent, model, variant
    families = posture.call_families()
    family = posture.family_of(model or posture.model_of_agent(agent), families)
    if not family:
        return agent, model, variant
    closure = posture.closed_families(program)
    from oc_view_research import company_facing

    company = company_facing(program)
    deepseek = family in deepseek_pools()
    closed = family in closure.families
    by_room = deepseek and not model and not company
    if closure.warning:   # the answered read carries no warning; a constructed one is never a licence to start
        raise SystemExit(f"❌ {closure.warning}: no helper seat is started (the program's closure is unreadable).")
    if not (by_room or closed or deepseek and company):
        if deepseek and model:
            print(f"🎛️ this helper starts on {agent} ({family}): explicit --model keeps this pool; "
                  "program closed families still bind.", flush=True)
        return agent, model, variant
    warning = None   # the closed families came from an answered read; only the band read can warn below
    bands, at = None, None
    if deepseek and not company:
        bands, at, error = posture.read_bands()
        if not bands:
            unread = f"posture unreadable ({error or 'no family bands'})"
            warning = f"{warning}; {unread}" if warning else unread
            if not closed:
                print(f"⚠️🎛️ {warning}: {agent} starts as asked.", flush=True)
                return agent, model, variant
    policy, source = posture.read_ladder_policy()
    ladders = policy["ladders"] if policy else None
    if not ladders:
        print(f"⚠️🎛️ the helpers ladder {source} could not be read: {agent} starts as asked.", flush=True)
        return agent, model, variant
    allowed_cash = (policy["cash_routes"] if policy else frozenset()) | closure.cash_seats()
    rung = posture.step_down(agent, closure.families, ladders, families, model=model,
                             company_facing=company, bands=bands, cash_routes=allowed_cash,
                             forbid_neon=background)
    origin = (f"{program}'s allocator line closes {family} ({', '.join(closure.where[family])}): " if closed else "")
    if rung is None:
        raise SystemExit(f"❌ {origin}no rung of the helpers ladder {source} is on an open family "
                         f"(closed: {', '.join(sorted(closure.families)) or 'none'}): no helper seat is open, nothing started. "
                         "Do the legwork yourself, or tell your lead.")
    chosen = rung.agent if agent.startswith("quick-") else rung.agent.removeprefix("quick-")
    reason = ("coldest open DeepSeek pool, ladder order breaks ties" if bands is not None and deepseek and not company
              else "company-facing helpers order" if company else "next open rung")
    band = f" {bands.get(rung.family) or 'unknown'}" if bands is not None else ""
    print(f"{'⚠️' if warning else ''}🎛️ {origin}this helper starts on {chosen} ({rung.family}{band}): {reason} "
          f"on the helpers ladder {source}" + (f" at {at}" if at else "")
          + (f", not {agent}" if chosen != agent else "")
          + (f"; passed over {', '.join(rung.passed)}" if rung.passed else "")
          + (f"; {warning}" if warning else "") + ".", flush=True)
    return (agent, model, variant) if chosen == agent else (chosen, None, None)


def _row_ladder(row: str, roles: dict, ladders: dict) -> str | None:
    """Resolve an oc_stamp row code to its ladder name through oc_stamp.ROWS labels and the allocator's roles map."""
    from oc_allocator_compile import role_ladder
    label = oc_stamp.ROWS.get(row)
    if label:
        ladder = role_ladder(label, roles, ladders)
        if ladder:
            return ladder
    if "." in row:
        family_label = oc_stamp.ROWS.get(row.split(".", 1)[0])
        if family_label:
            return role_ladder(family_label, roles, ladders)
    return None


def resolve_worker_ladder(socket_role: str | None, row: str | None, policy: dict | None) -> tuple[str | None, str | None]:
    """Role source (contract [ap:RV65GY] line 1): socket role (`dispatch.role` / `session_role`) first, else `--row`.
    Maps only through the allocator's `roles:` map (never copied here); returns (ladder_name, role_label)."""
    if not isinstance(policy, dict):
        return None, socket_role or row
    from oc_allocator_compile import role_ladder
    roles = policy.get("roles") or {}
    ladders = policy.get("ladders") or {}
    if socket_role:
        ladder = role_ladder(socket_role, roles, ladders)
        if not ladder:
            mapped_row = oc_stamp.role_row(socket_role)
            if mapped_row:
                ladder = _row_ladder(mapped_row, roles, ladders)
        return ladder, socket_role
    if row:
        return _row_ladder(row, roles, ladders), row
    return None, None


# @beacon[
#   id=oc-seat@worker_seat,
#   slice_labels=opc-basic,opc-allocator,
#   kind=ast,
#   comment=Choose a quick worker's seat against its program's allocator line: an open family starts as asked; a closed DeepSeek pool moves by room on the helpers ladder; a closed explicit seat steps down its role's ladder (socket role first, else --row, through the allocator's roles map) under company-facing no_chinese and named cash only. RESEARCH.explain and the automatic MGR_TOOL.desk_report writer use the prose_writers ladder with the recorded prose-worker default and subscription-only Claude room, and the Desk writer never takes Neon. An unreadable closure refuses the start; no open rung refuses in the caller's shape.,
# ]
def worker_seat(agent: str, *, model: str | None = None, variant: str | None = None, program: str | None = None,
                closure=None, row: str | None = None, socket_role=None,
                read_policy=None) -> tuple[str, str | None, str | None]:
    """(agent, model, variant) for a quick worker started by `oc.sh seat quick` or `oc_relay.Runtime.start_leg` (a
    helper's is helper_seat). `closure` is its program's closed_families, read once at the call site and shared with
    posture lines. RESEARCH.explain and MGR_TOOL.desk_report use the recorded prose worker default and prose_writers
    step_down; the automatic Desk row always excludes Neon. Both keep
    subscription-only Claude quota checks. A DeepSeek pool the program closes moves by room on the helpers ladder (never
    leaving DeepSeek pools; stops when none is open or company-facing). An explicit non-DeepSeek worker whose family the
    program closes steps down its role's ladder (socket role first, else --row, through the allocator's `roles:` map),
    honouring company-facing RULES['no_chinese'] and skipping unnamed OpenRouter cash; unmapped roles warn and start as
    asked, and no open rung refuses in helper shape. Open families and hot bands start as asked."""
    import oc_seat_posture as posture
    from allocator_providers import deepseek_pools
    closure = closure or posture.Closure()
    if closure.warning:   # a constructed warning is never a licence to start: the answered read cannot carry one
        raise SystemExit(f"❌ {closure.warning}: no worker seat is started (the program's closure is unreadable).")
    families = posture.call_families()
    ds_pools = deepseek_pools()
    load_policy = read_policy or posture.read_ladder_policy
    if row in {"RESEARCH.explain", "MGR_TOOL.desk_report"} and not posture.disabled():
        from oc_html import WRITER_AGENT
        from oc_view_research import company_facing, non_chinese_agent
        requested = agent
        default = closure.seats.get("prose worker")
        if default and agent == WRITER_AGENT and not model:
            candidate = str(default).removeprefix("quick-")
            if posture.model_of_agent(f"quick-{candidate}"):
                agent, variant = f"quick-{candidate}", None
            else:
                print(f"⚠️🎛️ the allocator's prose worker seat {default!r} is unreadable; using {agent}.", flush=True)
        family = posture.family_of(model or posture.model_of_agent(agent), families)
        bands, at, error = posture.read_bands()
        warnings = [w for w in (closure.warning, error) if w]
        blocked = set(closure.families) | {f for f, band in (bands or {}).items() if band == "wall"}
        if row == "MGR_TOOL.desk_report":
            blocked.add("neon")  # The automatic Desk writer keeps report fallback, but never Neon.
        # A family's other logins may have room while the selected new-work login is already spending extra usage.
        # Reuse native admission, without spawning, changing accounts or granting that paid allowance to support.
        if "claude" not in blocked and (family == "claude" or family in blocked):
            import oc_backend
            try:
                host = oc_backend.connect(wait=False)
                oc_backend.quota_guard(host, role="worker", labels={"row": row}, out=lambda _line: None)
            except oc_backend.SeatError as exc:
                if exc.exit_code == oc_backend.EXIT_QUOTA:
                    blocked.add("claude")
                    warnings.append(f"selected Claude login has no subscription room ({exc})")
                else:
                    warnings.append(f"selected Claude login could not be checked ({exc})")
        company = company_facing(program)
        if family in blocked or company and not non_chinese_agent(agent):
            policy, source = load_policy()
            ladders = policy["ladders"] if policy else {}
            allowed_cash = (policy["cash_routes"] if policy else frozenset()) | closure.cash_seats()
            rungs = posture.helper_rungs(ladders or {}, company_facing=company, ladder_name="prose_writers")
            if company:
                rungs = [r for r in rungs if non_chinese_agent(r if r.startswith("quick-") else f"quick-{r}")]
            available = {"prose_writers": {"preferred": rungs}}
            rung = posture.step_down(agent, blocked, available, families, company_facing=company, model=model,
                                     bands=bands, ladder_name="prose_writers", cash_routes=allowed_cash)
            if rung is None:
                raise SystemExit(f"❌ no report writer seat is open on the prose_writers ladder {source}; "
                                 f"closed or walled families: {', '.join(sorted(blocked)) or 'none'}. Nothing started.")
            agent, model, variant = rung.agent, None, None
        print(f"🎛️ report writer starts on {agent}: explicit agent or allocator prose worker default, then the next open prose_writers "
              f"rung when closed or walled; Claude uses subscription room only"
              + (f", not {requested}" if agent != requested else "")
              + (f" · posture {at}" if at else "")
              + "".join(f"; {warning}" for warning in warnings) + ".", flush=True)
        return agent, model, variant
    family = posture.family_of(model or posture.model_of_agent(agent), families)
    if not family or family not in closure.families:
        return agent, model, variant
    origin = f"{program}'s allocator line closes {family} ({', '.join(closure.where[family])}): "
    from oc_view_research import company_facing
    company = company_facing(program)
    if family in ds_pools:
        if company:
            raise SystemExit(f"❌ {origin}{program} is company-facing, so no other DeepSeek pool may be chosen: no worker "
                             "seat is open, nothing started. Name another seat with --agent, or ask your Conductor.")
        warnings = [closure.warning] if closure.warning else []
        bands, at, error = posture.read_bands()
        if not bands:
            bands = None
            warnings.append(f"posture unreadable ({error or 'no family bands'})")
        policy, source = load_policy()
        ladders = policy["ladders"] if policy else None
        if not ladders:
            print(f"⚠️🎛️ {origin}the helpers ladder {source} could not be read: {agent} starts as asked.", flush=True)
            return agent, model, variant
        allowed_cash = (policy["cash_routes"] if policy else frozenset()) | closure.cash_seats()
        rung = posture.step_down(agent, closure.families, ladders, families, model=model, bands=bands,
                                 cash_routes=allowed_cash)
        if rung is None or rung.family not in ds_pools:
            shut = ", ".join(f"{pool} {'closed' if pool in closure.families else 'wall'}"
                             for pool in sorted(ds_pools)
                             if pool in closure.families or (bands or {}).get(pool) == "wall")
            raise SystemExit(f"❌ {origin}no DeepSeek pool on the helpers ladder {source} is open"
                             + (f" ({shut})" if shut else "") + ": no worker seat is open, nothing started. "
                             "Name another seat with --agent, or ask your Conductor.")
        chosen = rung.agent if agent.startswith("quick-") else rung.agent.removeprefix("quick-")
        reason = "coldest open DeepSeek pool, ladder order breaks ties" if bands is not None else "next open pool"
        band = f" {bands.get(rung.family) or 'unknown'}" if bands is not None else ""
        print(f"{'⚠️' if warnings else ''}🎛️ {origin}this worker starts on {chosen} ({rung.family}{band}): {reason} "
              f"on the helpers ladder {source}" + (f" at {at}" if at else "") + f", not {agent}"
              + (f"; passed over {', '.join(rung.passed)}" if rung.passed else "")
              + "".join(f"; {warning}" for warning in warnings) + ".", flush=True)
        return chosen, None, None

    # Explicit non-DeepSeek worker on a closed family ([ap:RV65GY] (a), Desk-213 [ap:KERYDI]).
    policy, source = load_policy()
    ladders = policy["ladders"] if policy else None
    if not ladders:
        print(f"⚠️🎛️ {origin}the seat ladders {source} could not be read: {agent} starts as asked.", flush=True)
        return agent, model, variant
    raw_role = socket_role() if callable(socket_role) else socket_role
    ladder_name, role_label = resolve_worker_ladder(raw_role, row, policy)
    if not ladder_name:
        who = repr(role_label) if role_label else "unknown"
        print(f"⚠️🎛️ {origin}role {who} is not mapped to a seat ladder in {source}: {agent} starts as asked.",
              flush=True)
        return agent, model, variant
    warnings = [closure.warning] if closure.warning else []
    bands, at, error = posture.read_bands()
    if not bands:
        bands = None
        warnings.append(f"posture unreadable ({error or 'no family bands'})")
    allowed_cash = (policy["cash_routes"] if policy else frozenset()) | closure.cash_seats()
    rung = posture.step_down(agent, closure.families, ladders, families, company_facing=company,
                             model=model, bands=bands, ladder_name=ladder_name, cash_routes=allowed_cash)
    if rung is None:
        parts = []
        if closure.families:
            parts.append(f"closed: {', '.join(sorted(closure.families))}")
        walled = sorted(f for f, b in (bands or {}).items() if b == "wall" and f not in closure.families)
        if walled:
            parts.append(f"wall: {', '.join(walled)}")
        if company:
            parts.append("company-facing: no Chinese models")
        detail = "; ".join(parts) or "none"
        raise SystemExit(f"❌ {origin}no rung of the {ladder_name} ladder {source} is on an open family "
                         f"({detail}): no worker seat is open, nothing started. "
                         "Name another seat with --agent, or ask your Conductor.")
    chosen = rung.agent if agent.startswith("quick-") else rung.agent.removeprefix("quick-")
    reason = f"company-facing {ladder_name} order" if company else "next open rung"
    band = f" {bands.get(rung.family) or 'unknown'}" if bands is not None else ""
    print(f"{'⚠️' if warnings else ''}🎛️ {origin}this worker ({role_label}) starts on {chosen} ({rung.family}{band}): "
          f"{reason} on the {ladder_name} ladder {source}" + (f" at {at}" if at else "") + f", not {agent}"
          + (f"; passed over {', '.join(rung.passed)}" if rung.passed else "")
          + "".join(f"; {warning}" for warning in warnings) + ".", flush=True)
    return chosen, None, None


# @beacon[
#   id=oc-seat@start_quick,
#   slice_labels=opc-basic,opc-opencode-sessions,
#   kind=ast,
#   comment=Start a registered quick kind through its native owner after the Conductor hold fence; only OpenCode requires installed managed quick-worker doctrine while Claude and Neon compose tracked sources. Preserve birth attribution, exact first-input delivery, admission and allocation receipts; ANALYST.tower is identity only.,
# ]
def start_quick(*, agent: str, socket: str | None, program: str | None = None, title: str | None = None,
                model: str | None = None, variant: str | None = None, target: float | None = None,
                parent_seat: str | None = None, helper: bool = False, force: bool = False,
                lookup_conductor: bool = True, conductor_n: int | None = None,
                map_handles: list[str] | None = None, launcher: str = "oc_seat.quick", row: str | None = None,
                default_row: str | None = None, attachment: str | None = None,
                allow_gpt62: bool = False, line: str | None = None, allocated=None,
                socket_result: bool = True, standing_role: str | None = None, socket_source=None,
                map_levels: int | None = None, system_prompt: str | None = None,
                first_message: str | Callable[[str], str] | None = None, directory: str | None = None,
                extra_metadata: dict | None = None, session_id: str | None = None,
                message_id: str | None = None, kind: str | None = None) -> str:
    """Start one quick worker (or, with parent_seat / helper, a quick helper) → its session id. The id is printed
    before the message is sent, so a failed send still leaves it on screen for reconciliation. Both ids are the
    starter's own: the session id (new_session_id; the server creates the session under it) and the first message's,
    recorded with that message and its stamp before the session is created (record_first_input), so a start cut off
    after the create, or whose send's reply is lost, is finished on that same session with that same input by
    finish_first_input, never repeated. Raises SystemExit, or
    oc_backend.SeatError (with its exit code) on the Claude side. conductor_n numbers a seat started without the
    Conductor lookup (oc_quick's worker, started before its Conductor: row 001). Program workers carry their own
    role/remediation marker after the socket; --title supplies detail. Fresh workers append an optional stored
    per-socket run number; helpers retain name-only titles. Numbering never holds launch preparation. Maps, and
    map_levels (their assigned reading levels, --map-levels), are passed through to the first message on every
    backend, never resolved or inferred by this starter. The launch stamp (launch_stamp_for)
    names `launcher`; its row is `row` (--row), else `default_row` (oc_view's boom and finder), else a helper's
    HELPER.<the parent's t3 row name> (helper_row), else HELPER.<parent kind>, else the worker's declared role.
    `attachment` (text of any length: the boom's brief and material) rides in the first message after the usual line,
    on either backend (quick_prompt); None or blank leaves every byte of the start as it was. `line` (--line) is the
    line its work is on, else typed `dispatch.line` from the socket note read the start already makes; its
    relationship keys are written through engine.meta.vocab.
    A helper's lead is read once (quick_parent), before the backend is chosen, and its program (--program, else the
    lead's) binds its closures. helper_seat chooses ordinary DeepSeek subscription requests by room, even without a
    program; an explicit --model keeps a deliberate pool choice unless closed. A move can cross backends.
    A worker never comes there.
    Dan's model ruling precedes admission; Kimi Code admission covers creation and the accepted first input.
    The host-only Neon alias uses start_quick_agy before any OpenCode agent/provider admission.
    Optional allocated(session=…, socket=…, agent=…) records identity after creation and before delivery.
    An inline OpenCode seat supplies first_message instead of a socket job. Its system_prompt becomes an API-managed
    instruction entry before delivery, its directory is the tool location, and native ids may be allocated by the
    existing offer owner. Extra metadata carries that owner's run facts; an explicit kind owns its birth class
    and accounting owner. Ordinary starts retain their existing defaults."""
    inline = first_message is not None
    if attachment is not None and not isinstance(attachment, str):
        raise SystemExit(f"❌ attachment: text, not {type(attachment).__name__}: nothing started")
    helper = bool(parent_seat) or helper
    parent = quick_parent(parent_seat) if parent_seat else None   # the one read of the lead, for either backend
    bound_program = program or (parent[1] if parent else None)
    if bound_program:
        require_conductor_hold(bound_program)   # before the warm-up, the metadata and the sent message
    from background_seat_policy import background_role, check_launch
    helper_role = "background helper" if parent and parent[0] in _BACKGROUND_PARENTS else None
    if helper:
        is_background = bool(background_role(standing_role=standing_role, row=row or default_row,
                                             launcher=launcher, role=helper_role))
        agent, model, variant = helper_seat(agent, model=model, variant=variant,
                                            program=program or (parent[1] if parent else None),
                                            background=is_background)
    try:
        check_launch(agent=agent, model=model, standing_role=standing_role, row=row or default_row,
                     launcher=launcher, role=helper_role)
    except ValueError as error:
        raise oc_backend.SeatError(f"❌ {error}") from None
    if seat_backend(agent, model) == "antigravity":
        return start_quick_agy(agent=agent, socket=socket, program=program, title=title, model=model,
                               variant=variant, target=target, parent_seat=parent_seat, helper=helper,
                               force=force, lookup_conductor=lookup_conductor, conductor_n=conductor_n,
                               map_handles=map_handles, launcher=launcher, row=row, default_row=default_row,
                               attachment=attachment, line=line, parent=parent,
                               **({"allocated": allocated} if allocated is not None else {}),
                               **({"socket_result": False} if not socket_result else {}),
                                **({"standing_role": standing_role} if standing_role else {}),
                                **({"kind": kind} if kind is not None else {}),
                               **({"socket_source": socket_source} if socket_source is not None else {}),
                               **({"map_levels": map_levels} if map_levels else {}))
    if seat_backend(agent, model) == "claude":
        return start_quick_claude(agent=agent, socket=socket, program=program, title=title, model=model,
                                  variant=variant, target=target, parent_seat=parent_seat, helper=helper,
                                  force=force, lookup_conductor=lookup_conductor, conductor_n=conductor_n,
                                  map_handles=map_handles, launcher=launcher, row=row, default_row=default_row,
                                  attachment=attachment, line=line, parent=parent,
                                  **({"allocated": allocated} if allocated is not None else {}),
                                   **({"socket_result": False} if not socket_result else {}),
                                   **({"standing_role": standing_role} if standing_role else {}),
                                   **({"kind": kind} if kind is not None else {}),
                                  **({"socket_source": socket_source} if socket_source is not None else {}),
                                  **({"map_levels": map_levels} if map_levels else {}))
    if not Path(QUICK_DIR, "AGENTS.md").exists():
        raise SystemExit(f"❌ {QUICK_DIR}/AGENTS.md is missing: the quick workers' instructions live there")
    parent_program = None
    if parent_seat:
        parent_seat, parent_program = parent
    if helper and not default_row:
        default_row = _HELPER_ROWS.get(parent_seat, "HELPER")
    run_number = None if helper or inline else SocketRunNumber(socket)
    if not inline:
        guard_socket(socket, force)
    model_ref = parse_model_ref(model or agent_model(agent))
    embedded = model_ref.get("variant")
    if embedded and variant and embedded != variant:
        raise SystemExit("❌ --model #thinking conflicts with --variant; choose one thinking level")
    variant = variant or embedded or agent_variant(agent)
    if variant:
        model_ref["variant"] = variant
    gpt62_launch_guard.check_launch(model_ref, agent=agent, allow_gpt62=allow_gpt62)
    model_str = f"{model_ref['providerID']}/{model_ref['id']}"
    validate_quick_runtime(model_ref, agent=agent)
    if not program and parent_seat:
        program = parent_program
    cond = conductor_of(program) if lookup_conductor else None
    numbered = seat_number(program, cond, conductor_n)
    resolved_kind = "standing" if standing_role else (kind or ("helper" if helper else "seat"))
    sk = session_kinds.get_kind(resolved_kind)
    if standing_role and not row:
        from engine.seats.roles import load
        default_row = load().role(standing_role).row or default_row
    else:
        default_row = (sk.default_row or default_row) if kind is not None else (default_row or sk.default_row)
    facts: dict = {}
    detail = title if inline else socket_title(socket, title, agent=agent, program_worker=bool(program) and not helper,
                                               quick=True, run_number=run_number, facts=facts, role_read=not helper,
                                               socket_source=socket_source)
    full_title = f"{title_prefix(program, numbered)} ▸ ⚡ quick {'helper' if helper else 'worker'} · {detail or agent}".strip()
    if target is not None and not 0 < target <= 1:
        raise SystemExit(f"❌ --target {target}: a fraction of the window, above 0 and at most 1 (e.g. 0.40)")
    line = vocab.clean_line(line) or facts.get("line")
    meta = vocab.opencode(vocab.Start(resolved_kind, launch_stamp_for(launcher=launcher, program=program, socket=socket, row=row,
                                                             default=default_row, facts=facts),
                                      program=program, socket=socket, line=line, parent=parent_seat,
                                      conductor=numbered, quick=True, manager_session=manager_session(),
                                      accounting_owner=session_kinds.accounting_owner(
                                          resolved_kind, program=program, standing_role=standing_role,
                                          parent_owner=_PARENT_OWNERS.get(parent_seat))),
                          agent=agent, model=model_str, variant=variant, context_target=target,
                          **({"standing_role": standing_role} if standing_role else {}))
    if extra_metadata:
        meta.update({key: value for key, value in extra_metadata.items()
                     if kind is None or key not in ("kind", "lifetime_class", "accounting_owner")})
    if row == "ANALYST.tower":
        meta["optimizer_mode"] = "tower"   # Birth identity only; no optimizer scheduling hook.
    if directory is None:
        wait_quick_mcp()
    else:
        wait_quick_mcp(directory=directory)
    sid = session_id or new_session_id()
    mid = message_id or new_message_id(time.time() * 1000)  # chosen before create and send
    if inline:
        boundary = None
        text = first_message(sid) if callable(first_message) else first_message
    else:
        boundary, result_attachment = result_stamp(sid, socket, mid, attachment, socket_result=socket_result)
        text = quick_prompt(sid=sid, socket=socket, program=program, helper=helper, map_handles=map_handles,
                            attachment=result_attachment, map_levels=map_levels)
    first = record_first_input(sid, "opencode", text,
                               send_stamp_for("launch", leg=1, socket=socket, line=line), socket=socket,
                               message_id=mid, result_boundary=boundary,
                               **({"system_prompt": system_prompt, "directory": directory} if inline else {}))
    with oc_kimi_seats.launch_gate(model_ref, agent=agent, variant=variant):
        code, s = oc_create_session(title=full_title, agent=agent, model=model_ref, metadata=meta,
                                    directory=directory or QUICK_DIR,
                                    id=sid)
        if code != 200 or not isinstance(s, dict) or s.get("id") != sid:
            raise SystemExit(f"❌ creating the quick session → {code}: {str(s)[:300]}")
        if allocated is not None:
            allocated(session=sid, socket=socket, agent=agent)
        if system_prompt is not None:
            code, _ = oc_request("PUT", f"/api/experimental/session/{sid}/instructions/entries/memory-doctrine",
                                 {"value": system_prompt})
            if code != 204:
                raise oc_backend.SeatError(f"❌ {sid}: memory doctrine was not installed ({code}); no input sent")
        print(f"⚡ QUICK {'HELPER' if helper else 'WORKER'} {sid} · {agent} ({model_str} · {level_label(variant, agent)}) · "
              f"socket {socket}" + (f" · lead {parent_seat}" if parent_seat else ""), flush=True)
        send(sid, first["text"], stamp=first["stamp"], id=first["message_id"])
    return sid


def quick_parent(handle: str) -> tuple[str, str | None]:
    """A quick helper's parent seat → (its exact id, its program). Explicit `agy-` and `cc-` handles retain their host
    backend; OpenCode keeps its typo-tolerant resolver. A parent that is itself a helper is refused: one level
    only, quick worker → helper. The same read gives the helper's launch row (helper_row, kept in _HELPER_ROWS)."""
    if oc_backend.is_agy_handle(handle):
        host = oc_agy.connect()
        pid = oc_agy.resolve_id(handle, host)
        record = oc_agy.state(host, pid)
        if record is None:
            raise oc_backend.SeatError(f"❌ no Antigravity parent {pid}")
        labels = record.get("labels") or {}
        parent_fields = labels
        parent_role = record.get("role")
        kind, program = labels.get("kind"), record.get("program")
        _HELPER_ROWS[pid] = helper_row(labels, record.get("role"))
    elif oc_backend.is_claude_handle(handle):
        pid, status = claude_parent(handle)
        kind, program = (status.get("labels") or {}).get("kind"), status.get("program")
        parent_fields = status.get("labels") or {}
        parent_role = (status.get("record") or {}).get("role")
        _HELPER_ROWS[pid] = helper_row(status.get("labels") or {}, (status.get("record") or {}).get("role"))
    else:
        pid = resolve_sid(handle)
        md = (session_of(pid) or {}).get("metadata") or {}
        kind, program = md.get("kind"), md.get("program")
        parent_fields, parent_role = md, None
        _HELPER_ROWS[pid] = helper_row(md)
    from background_seat_policy import background_role
    _PARENT_OWNERS[pid] = parent_fields.get("accounting_owner")
    parent_stamp = oc_stamp.read_launch_stamp(parent_fields) or {}
    background = background_role(standing_role=parent_fields.get("standing_role") or (
                                     "standing" if parent_fields.get("lifetime_class") == "standing" else None),
                                 row=parent_stamp.get("row"), launcher=parent_stamp.get("launcher"),
                                 role=parent_fields.get("memory_role") or parent_fields.get("kind") or parent_role)
    if background:
        _BACKGROUND_PARENTS[pid] = background
    else:
        _BACKGROUND_PARENTS.pop(pid, None)
    if kind == "helper":
        raise SystemExit(f"❌ refusing: {pid} is itself a quick HELPER, and a helper never starts helpers "
                         "(one level only: quick worker → helper). Do the work yourself, or report it in your socket.")
    return pid, program


def compose_quick_prompt(agent: str) -> dict:
    """The Claude quick worker's system prompt (claude_headless.seat_prompt). Doctrine drift is a loud warning on
    stderr and the seat's `prompt_drift` label, never a refusal; residual OpenCode-only text is printed. Only a prompt
    that cannot be composed at all (no agent file, an empty doctrine) is a SeatError, nothing started."""
    from claude_headless.seat_prompt import compose_quick_worker_prompt
    try:
        composed = compose_quick_worker_prompt(agent)
    except ValueError as e:
        raise oc_backend.SeatError(f"❌ {e}") from None
    oc_backend.composition_warnings(composed)
    return composed


def prompt_labels(composed: dict) -> dict:
    """The composer facts a Claude seat's labels carry: composer kind, prompt hash and, after a doctrine drift, the
    skipped overrides (`prompt_drift`, shown by `oc_seat info`)."""
    from claude_headless.seat_prompt import drift_label
    labels = {"composer": composed["kind"], "prompt_sha256": composed["prompt_sha256"][:16]}
    if drift := drift_label(composed):
        labels["prompt_drift"] = drift
    return labels


def _compact_quota_line(line: str) -> str:
    """Keep utilization, account label, and actionable exhaustion/overage/warning fields; drop provenance noise."""
    if not line.startswith("🔋 Max quota:"):
        return line
    body = line[len("🔋 Max quota:"):].strip()
    kept: list[str] = []
    for raw in body.split(" · "):
        seg = raw.strip()
        if not seg:
            continue
        if seg in ("api/oauth/usage", "Claude Code login", "annual native frame"):
            continue
        if seg.startswith(("as of ", "native as of ")):
            continue
        if seg in ("native overage rejected", "native overage unknown"):
            continue
        if seg.startswith("account "):
            seg = re.sub(r"\s*\(login [^)]*\)$", "", seg)
        elif seg.startswith("unknown (no rate-limit frame"):
            seg = "unknown"
        else:
            seg = seg.replace(" (resets ?)", "")
        kept.append(seg)
    return "🔋 Max quota: " + " · ".join(kept) if kept else line


def _claude_start_out(*, fork: bool = False) -> Callable[[str], None]:
    """Filter Claude start chatter: compact the one quota line, hide routine parent fork-login prose, keep warnings."""
    def _emit(line: str) -> None:
        text = str(line)
        if text.startswith("🔋 Max quota:"):
            print(_compact_quota_line(text), flush=True)
            return
        if fork and text.startswith("🔑 fork login:") and " · parent:" in text and "labelled " not in text:
            return
        print(text, flush=True)
    return _emit


def _actionable_posture_lines(lines: list[str]) -> list[str]:
    """Keep only actionable posture warnings on worker starts (never the routine band stamp line)."""
    warnings = [line for line in lines if line.startswith("⚠️")]
    if warnings:
        return warnings
    return [line for line in lines if "unreadable" in line or "failed" in line]


def _is_fork_wait_chatter(line: str, fork: str) -> bool:
    stripped = line.strip()
    if not stripped:
        return True
    if line.startswith(("⚙️ ", "🛫 ", "⏳ ")) and fork in line:
        return True
    if line.startswith((f"· {fork} turn ended", f"✅ {fork} done", f"· {fork} idle ·", f"✅ {fork} idle ·")):
        return True
    if re.match(r"^\s+excludes \$[0-9.]+ copied history\b", line):
        return True
    if re.match(r"^\s+turn\s+\d+:", line):
        return True
    if re.match(r"^\s+\+\d+ more turns · --all$", line):
        return True
    if line.startswith("   🍴 ") and "first-turn cache HIT:" in line and "MISS" not in line:
        return True
    if stripped == "---" or (len(stripped) >= 20 and set(stripped) == {"-"}):
        return True
    return False


def _trim_fork_wait_output(captured: str, fork: str, report: str) -> str:
    """Drop routine polling/turn/warm-cache chatter before a done fork's report; preserve warnings and report verbatim."""
    report_first = report.splitlines()[0] if report else None
    out: list[str] = []
    in_report = False
    for line in captured.splitlines():
        if not in_report and report_first is not None and line == report_first:
            in_report = True
        if in_report or not _is_fork_wait_chatter(line, fork):
            out.append(line)
    return "\n".join(out) + ("\n" if out else "")


# @beacon[
#   id=oc-seat@start_quick_claude,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Start a Claude quick session with registered birth attribution and exact first-input identity. ANALYST.tower also stamps optimizer_mode tower; preserve doctrine, maps, result boundary, native allocation receipts, existing quota admission and compact output.,
# ]
def start_quick_claude(*, agent: str, socket: str, program: str | None = None, title: str | None = None,
                       model: str | None = None, variant: str | None = None, target: float | None = None,
                       parent_seat: str | None = None, helper: bool = False, force: bool = False,
                       lookup_conductor: bool = True, conductor_n: int | None = None,
                       map_handles: list[str] | None = None, launcher: str = "oc_seat.quick", row: str | None = None,
                       default_row: str | None = None, attachment: str | None = None, line: str | None = None,
                       parent: tuple[str, str | None] | None = None, allocated=None, socket_source=None,
                       socket_result: bool = True, map_levels: int | None = None,
                       kind: str | None = None, standing_role: str | None = None) -> str:
    """Start one quick worker or helper as a top-level Claude Code session → its `cc-…` id, printed (as the OpenCode
    start prints its `ses_…`) as soon as the host has registered it. Raises oc_backend.SeatError with its exit code
    (6 Max quota, 7 seat cap, 8 no host, 4/5 never ready) or SystemExit. Program titles keep socket then role/context
    before automatic or explicit detail, then a best-effort per-socket run number; helpers retain the old policy.
    Display failures never refuse, and numbering never waits. Supplied maps pass through to the first message;
    this starter never resolves or infers them. A nonblank `attachment` follows in the same first message, verbatim
    (quick_prompt); the labels never carry it. The launch stamp, the line and the relationship keys join its labels
    through engine.meta.vocab, as start_quick's metadata. Before the launch the preallocated id, the first message, its
    stamp and its pinned UUID are recorded (record_first_input), and deliver sends it under that UUID, so a start cut
    off after the launch, or whose send's reply is lost, is finished by finish_first_input, never repeated.
    `parent`: the lead as start_quick already read it (quick_parent's (id, program)); None reads it here.
    Optional allocated receives the session, socket and agent at native registration, before delivery."""
    if not re.fullmatch(r"quick-[a-zA-Z0-9-]+", agent or ""):
        raise SystemExit("❌ fresh quick workers require a quick-* agent, not a dispatched cast agent")
    choice = oc_backend.claude_launch_choice(agent=agent, model=model, variant=variant)
    helper = bool(parent_seat) or helper
    parent_program = None
    if parent_seat:
        parent_seat, parent_program = parent or quick_parent(parent_seat)
    if helper and not default_row:
        default_row = _HELPER_ROWS.get(parent_seat, "HELPER")
    run_number = None if helper else SocketRunNumber(socket)
    guard_socket(socket, force, claude=True)
    if not program and parent_seat:
        program = parent_program
    composed = compose_quick_prompt(agent)
    cond = conductor_of(program) if lookup_conductor else None
    numbered = seat_number(program, cond, conductor_n)
    resolved_kind = "standing" if standing_role else (kind or ("helper" if helper else "seat"))
    sk = session_kinds.get_kind(resolved_kind)
    if standing_role and not row:
        from engine.seats.roles import load
        default_row = load().role(standing_role).row or default_row
    else:
        default_row = (sk.default_row or default_row) if kind is not None else (default_row or sk.default_row)
    who = "helper" if helper else "worker"
    facts: dict = {}
    full_title = f"{title_prefix(program, numbered)} ▸ ⚡ quick {who} · {socket_title(socket, title, agent=agent, program_worker=bool(program) and not helper, quick=True, run_number=run_number, facts=facts, role_read=not helper, socket_source=socket_source)}".strip()
    line = vocab.clean_line(line) or facts.get("line")
    labels, provenance = vocab.claude(vocab.Start(resolved_kind, launch_stamp_for(launcher=launcher, program=program,
                                                                         socket=socket, row=row, default=default_row,
                                                                         facts=facts),
                                                  program=program, socket=socket, line=line, parent=parent_seat,
                                                  conductor=numbered, quick=True, manager_session=manager_session(),
                                                  accounting_owner=session_kinds.accounting_owner(
                                                      resolved_kind, program=program, standing_role=standing_role,
                                                      parent_owner=_PARENT_OWNERS.get(parent_seat))),
                                      title=full_title, variant=choice["effort"], model_ref=choice["model_ref"],
                                      **({"standing_role": standing_role} if standing_role else {}),
                                      **prompt_labels(composed))
    if row == "ANALYST.tower":
        labels["optimizer_mode"] = "tower"
    eid = oc_claude.new_execution_id()

    def announce(execution_id: str, _record: dict) -> None:
        if allocated is not None:
            allocated(session=execution_id, socket=socket, agent=agent)
        print(f"⚡ QUICK {who.upper()} {execution_id} · {agent} ({choice['model_ref']} · Claude Code on Max) · "
              f"socket {socket}" + (f" · lead {parent_seat}" if parent_seat else ""), flush=True)

    mid = str(uuid.uuid4())                             # the input UUID, chosen before the send (P3 E1.3)
    boundary, result_attachment = result_stamp(eid, socket, mid, attachment, socket_result=socket_result)
    with claude_hints():
        first = record_first_input(eid, "claude", quick_prompt(sid=eid, socket=socket, program=program, helper=helper,
                                                               as_said="as your instructions say",
                                                               map_handles=map_handles, attachment=result_attachment,
                                                               map_levels=map_levels),
                                   send_stamp_for("launch", leg=1, socket=socket, line=line), socket=socket,
                                   message_id=mid, result_boundary=boundary)
        res = oc_claude.start(socket_guard=not force, model=choice["model"], effort=choice["effort"], system_prompt=composed["text"],
                              prompt=first["text"],
                              role="helper" if helper else "worker", cwd=QUICK_DIR, **provenance, agent=agent,
                              context_target=target, labels=labels, execution_id=eid, on_id=announce,
                              out=_claude_start_out(), stamp=first["stamp"], message_uuid=first["message_id"])
    if not res["acknowledged"]:
        print(f"   ⚠️ first message {res['message_uuid'][:8]} · accepted and durable, not yet acknowledged", flush=True)
    return eid


# @beacon[
#   id=oc-seat@start_quick_agy,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Launch the host-only Neon alias using the composer's tracked doctrine and source provenance, not OpenCode's marker-free runtime copy; preserve registered birth attribution, background admission, exact input, native ownership and the never-written preload retry. ANALYST.tower stamps optimizer_mode tower and only the ready execution is published.,
# ]
def start_quick_agy(*, agent: str, socket: str, program=None, title=None, model=None, variant=None, target=None,
                    parent_seat=None, helper=False, force=False, lookup_conductor=True, conductor_n=None,
                    map_handles=None, launcher="oc_seat.quick", row=None, default_row=None, attachment=None,
                    line=None, parent=None, allocated=None, socket_result: bool = True,
                    standing_role: str | None = None, socket_source=None, _mcp_retry=True,
                    map_levels: int | None = None, kind: str | None = None) -> str:
    """Refuse background Neon before effects; preserve ordinary exact-input launch and one safe preload retry.

    allocated receives session, socket and agent after matched registration and
    successful setup, immediately before delivery. Consumers persist that id as
    their live seat, so a discarded preload attempt must not publish it.
    Historical standing labels remain readable, but new background standing roles
    are refused before effects. Ordinary Conductor launch labels are unchanged.
    """
    from background_seat_policy import check_launch
    try:
        check_launch(agent=agent, model=model, standing_role=standing_role, row=row or default_row, launcher=launcher)
    except ValueError as error:
        raise oc_backend.SeatError(f"❌ {error}") from None
    choice = oc_backend.native_quick_worker(agent)
    if not choice or choice.get("backend") != "antigravity":
        raise oc_backend.SeatError(f"❌ no native quick alias {agent}")
    if model or (variant and variant != choice["effort"]):
        raise oc_backend.SeatError(f"❌ this host-only alias names {choice['model']} with {choice['effort']} effort; "
                                   "provider overrides remain on their existing routes")
    standing_role = (standing_role or "").strip() or None
    if parent_seat:
        parent_seat, parent_program = parent or quick_parent(parent_seat)
        program = program or parent_program
    helper = bool(parent_seat) or helper
    default_row = default_row or (_HELPER_ROWS.get(parent_seat, "HELPER") if helper else None)
    resolved_kind = "standing" if standing_role else (kind or ("helper" if helper else "seat"))
    sk = session_kinds.get_kind(resolved_kind)
    if standing_role and not row:
        from engine.seats.roles import load
        default_row = load().role(standing_role).row or default_row
    else:
        default_row = (sk.default_row or default_row) if kind is not None else (default_row or sk.default_row)
    who, facts = ("helper" if helper else "worker"), {}
    tail = socket_title(socket, title, agent=agent, program_worker=bool(program) and not helper,
                        quick=True, facts=facts, role_read=not helper, socket_source=socket_source)
    try:
        check_launch(agent=agent, standing_role=standing_role, row=row or default_row, launcher=launcher,
                     role="background helper" if parent_seat in _BACKGROUND_PARENTS else facts.get("role"))
    except ValueError as error:
        raise oc_backend.SeatError(f"❌ {error}") from None
    line = vocab.clean_line(line) or facts.get("line")
    eid = oc_agy.new_execution_id()
    import uuid
    mid = str(uuid.uuid4())
    if standing_role:
        boundary = None
        result_attachment = attachment
    else:
        boundary = oc_landing.result_boundary(eid, socket, mid)
        if socket_result:
            result_attachment = oc_agy.result_instructions(boundary)
            if attachment and not attachment.isspace():
                result_attachment += "\n\n" + attachment
        else:
            result_attachment = attachment
    first = record_first_input(eid, "antigravity",
                               quick_prompt(sid=eid, socket=socket, program=program, helper=helper,
                                            as_said="as your instructions say", map_handles=map_handles,
                                            attachment=result_attachment, map_levels=map_levels),
                               send_stamp_for("launch", leg=1, socket=socket, line=line), socket=socket,
                               message_id=mid, result_boundary=boundary)
    # No child host contact before the durable first-input record, including cosmetic history.
    run_number = None if helper else SocketRunNumber(socket)
    guard_socket(socket, force, claude=True, exclude=eid)  # no dependence on OpenCode, nor on our own recovery hint
    try:
        from claude_headless.antigravity import compose_quick_worker_prompt
    except ImportError:
        raise oc_backend.SeatError("❌ the native quick-worker composer is not integrated yet; nothing launched",
                                   oc_backend.EXIT_NO_HOST) from None
    try:
        composed = compose_quick_worker_prompt(agent)
    except ValueError as error:
        raise oc_backend.SeatError(f"❌ native quick-worker prompt could not be composed: {error}") from error
    oc_backend.composition_warnings(composed)
    numbered = seat_number(program, conductor_of(program) if lookup_conductor else None, conductor_n)
    full_title = f"{title_prefix(program, numbered)} ▸ ⚡ quick {who} · {tail}".strip()
    if run_number:
        full_title = run_number.stamp(full_title)
    start = vocab.Start(resolved_kind,
                        launch_stamp_for(launcher=launcher, program=program, socket=socket, row=row,
                                         default=default_row, facts=facts),
                        program=program, socket=socket, line=line, parent=parent_seat, conductor=numbered,
                        quick=True, manager_session=manager_session(),
                        accounting_owner=session_kinds.accounting_owner(
                            resolved_kind, program=program, standing_role=standing_role,
                            parent_owner=_PARENT_OWNERS.get(parent_seat)))
    extra_labels = ({"standing_role": standing_role, "result_required": "false"} if standing_role else
                    {"result_boundary": json.dumps(first["result_boundary"], ensure_ascii=False, separators=(",", ":"))})
    labels, provenance = vocab.antigravity(start, title=full_title, variant=choice["effort"],
                                           **extra_labels,
                                           prompt_manifest=json.dumps({k: v for k, v in composed.items() if k != "text"},
                                                                      ensure_ascii=False, separators=(",", ":")),
                                           native_context_reference=json.dumps(choice["context_reference"],
                                                                               ensure_ascii=False, separators=(",", ":")))
    if row == "ANALYST.tower":
        labels["optimizer_mode"] = "tower"
    host = oc_agy.connect()
    try:
        record = oc_agy.call(host, "launch", host_uuid=eid[4:], model=choice["model"], effort=choice["effort"],
                             system_prompt=composed["text"], doctrine_source=composed["doctrine_source"], agent=agent,
                             **provenance, labels=labels, **({"context_target": target} if target is not None else {}))
    except oc_backend.SeatError as error:
        if not error.lost:
            raise
        record = oc_agy.state(host, eid)  # registration is not first-input admission; never launch a replacement
        if record is None:
            raise oc_backend.SeatError(f"❓ {eid}: registration outcome unknown; retain this id and first-input record. "
                                       "Nothing was launched again.", oc_backend.EXIT_UNKNOWN, lost=True) from None
    if not isinstance(record, dict) or record.get("execution_id") != eid:
        raise oc_backend.SeatError(f"❓ {eid}: launch did not return its matched registration",
                                   oc_backend.EXIT_UNKNOWN, lost=True)
    print(f"⚡ QUICK {who.upper()} {eid} · {agent} ({choice['model']} · {choice['effort']} · Antigravity) · "
          f"socket {socket}" + (f" · lead {parent_seat}" if parent_seat else ""), flush=True)
    try:
        ready = oc_agy.wait_ready(host, eid)
    except oc_agy.McpPreloadFailed as error:
        # This is not semantic replay: the native owner has closed and positively
        # recorded that this execution wrote no prompt. Keep its exact input and
        # failed attribution rather than rewriting the old execution as the retry.
        first.update(state="never written", start_failure=error.failure)
        path = first_input_path(eid)
        part = path.with_suffix(".part")
        part.write_text(json.dumps(first, ensure_ascii=False), encoding="utf-8")
        part.replace(path)
        if not _mcp_retry:
            raise
        print(f"   {eid}: mcp_preload_failed · first prompt never written · retrying once with a fresh start",
              flush=True)
        return start_quick_agy(
            agent=agent, socket=socket, program=program, title=title, model=model, variant=variant,
            target=target, parent_seat=parent_seat, helper=helper, force=force,
            lookup_conductor=lookup_conductor, conductor_n=conductor_n, map_handles=map_handles,
            launcher=launcher, row=row, default_row=default_row, attachment=attachment, line=line,
            parent=parent, allocated=allocated, socket_result=socket_result, standing_role=standing_role,
            socket_source=socket_source, _mcp_retry=False, map_levels=map_levels, kind=kind)
    if allocated is not None:
        allocated(session=eid, socket=socket, agent=agent)
    receipt = oc_agy.deliver(host, eid, ready["generation"], first["text"], first["message_id"], first["stamp"])
    state = oc_agy.receipt_state(receipt)
    if state not in ("accepted", "consumed"):
        print(f"   ⚠️ first message {first['message_id'][:8]} · {state}", flush=True)
    return eid


FIRST_INPUT_DAYS = 7   # how long a fresh quick start's first-input record is kept for a later finish_first_input


def new_session_id(now_ms: float | None = None) -> str:
    """A native ses_ id in OpenCode's own descending form (Identifier.descending: twelve hex digits of the low 48 bits
    of NOT(milliseconds·4096 + 1), then fourteen base62), for oc_create_session's `id`: chosen before the create, so
    the first message can name it and be recorded with it before the session exists. The server creates the session
    under it, or returns the existing session that has it."""
    import secrets
    value = ~(int(time.time() * 1000 if now_ms is None else now_ms) * 0x1000 + 1) & ((1 << 48) - 1)
    chars = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
    return "ses_" + f"{value:012x}" + "".join(secrets.choice(chars) for _ in range(14))


def first_input_path(sid: str) -> Path:
    """One fresh quick start's first-input record: one JSON file per session id, under
    ~/.local/state/opencode-companion/first-inputs (OC_FIRST_INPUT_DIR overrides the folder)."""
    folder = Path(os.environ.get("OC_FIRST_INPUT_DIR") or Path.home() / ".local/state/opencode-companion/first-inputs")
    return folder / (re.sub(r"[^A-Za-z0-9_.-]", "_", sid) + ".json")


def result_stamp(session: str, socket: str, input_id: str, attachment: str | None, *,
                 socket_result: bool = True) -> tuple[dict, str | None]:
    """A start's result boundary (P3 [ap:Y1I5DT] E1.3), exactly as Neon's starts stamp it: ``oc_landing.result_boundary``
    for the input chosen before the send, and the attachment its first input carries, which asks for the boundary's
    attribution line first (``oc_agy.result_instructions``) unless ``socket_result`` is False (a file-only seat, no
    Result). → ``(boundary, attachment)``."""
    boundary = oc_landing.result_boundary(session, socket, input_id)
    if not socket_result:
        return boundary, attachment
    text = oc_agy.result_instructions(boundary)
    if attachment and not attachment.isspace():
        text += "\n\n" + attachment
    return boundary, text


# @beacon[
#   id=oc-seat@record_first_input,
#   slice_labels=opc-basic,opc-claude-seats,opc-stores,
#   kind=ast,
#   comment=Persist the exact first input and native ids before creation or delivery; retain socket result boundaries and an inline memory seat's doctrine and directory for same-id recovery. Existing ordinary backend behavior stays unchanged.,
# ]
def record_first_input(sid: str, backend: str, text: str, stamp: dict | None, *, socket: str,
                       message_id: str | None = None, result_boundary: dict | None = None,
                       system_prompt: str | None = None, directory: str | None = None) -> dict:
    """Record one fresh start's first message before its session `sid` is created → the record, whose `message_id`
    is pinned here (new_message_id for OpenCode, a UUID for either native host backend), so the start sends exactly
    this message under exactly this id and a later finish_first_input can send the same. Written whole (a .part file,
    then a rename); records older than FIRST_INPUT_DAYS are removed on the way. A failed write prints one ⚠️ line and
    the existing backends start as before, with no later finish possible. Antigravity instead requires persistence
    before host contact, as its exact-input contract specifies. Its starter can preallocate the message id and
    bind Result attribution to it in this same recovery record; finishing an input never changes that boundary."""
    import uuid
    record = {"v": 1, "backend": backend, "session": sid, "socket": socket,
              "message_id": message_id or (str(uuid.uuid4()) if backend in ("claude", "antigravity")
                                            else new_message_id(time.time() * 1000)),
              "text": text, "stamp": stamp, "recorded_at": time.time()}
    if result_boundary is not None:
        record["result_boundary"] = result_boundary
    if system_prompt is not None:
        record["system_prompt"] = system_prompt
    if directory is not None:
        record["directory"] = directory
    path = first_input_path(sid)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        cutoff = time.time() - FIRST_INPUT_DAYS * 86400
        for old in path.parent.glob("*.json"):
            try:
                if old.stat().st_mtime < cutoff:
                    old.unlink()
            except OSError:
                pass
        part = path.with_suffix(".part")
        part.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
        part.replace(path)
    except OSError as error:
        if backend == "antigravity":
            raise oc_backend.SeatError(f"❌ {sid}: its exact first input could not be persisted "
                                       f"({type(error).__name__}); no host contact was made") from error
        print(f"⚠️  {sid}: its first message was not recorded ({type(error).__name__}); starting as before, but "
              "finish_first_input cannot complete this start if it is cut off", flush=True)
    return record


# @beacon[
#   id=oc-seat@finish_first_input,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Reconcile an interrupted start on its recorded native input identity; present receipts prevent resend and an absent inline memory input reinstalls its recorded doctrine at its original directory before the existing send owner admits it.,
# ]
def finish_first_input(sid: str, *, host=None, out: Callable = print) -> dict:
    """Finish the first message of a session a fresh quick start created (start_quick, start_quick_claude), by the
    record that start wrote before the session existed → {"session", "backend", "message_id", "state", "sent"}.
    Dispatches and forks write the same record before their first send (P3 E1.3: it keeps their result boundary); an
    OpenCode fork's copied history already holds inputs, so its record is refused here as not first.
    Already received (OpenCode: the msg_ id pending in the inbox or delivered in the history, prompt_evidence; Claude:
    the host holds a receipt for the UUID): nothing is sent. Not there: it is sent once, the recorded text and stamp
    under the recorded id, so the native owner admits it once even if the original send was admitted and only its
    reply lost (OpenCode returns the original item for a known id; the Claude host returns its stored receipt).
    It is sent only to a session that has had no input at all: one given another input meanwhile (a job sent by hand)
    is refused, since the recorded message would no longer be first.
    `state` is the message's receipt after this call: OpenCode's delivered, pending or missing (confirm_prompt's
    words); Claude's acknowledged, else the receipt's status (accepted, or uncertain or withheld, which this call never
    resends). `sid` is the exact id the start printed (or the relay's find_session found).
    Raises SystemExit: no record (a start before this entry or by another starter, older than FIRST_INPUT_DAYS, or
    its record was not written), no such OpenCode session, another input already there, the quick folder's
    Workflowy MCP not connected, a full Kimi
    account, a refused send; oc_backend.SeatError from the Claude host (an unknown or ended session is refused by
    wait_ready; deliver's exit codes); OpenCodeError when a receipt cannot be read. Each leaves nothing sent.
    Antigravity queries its exact host receipt and validates original/submitted bytes. A present receipt, even
    uncertain or withheld, never causes another Send. Only a missing durable admission can be completed on the same
    registered host id under the recorded message UUID; its setup readiness is not native consumption."""
    try:
        record = json.loads(first_input_path(sid).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        record = None
    if not isinstance(record, dict) or record.get("session") != sid:
        raise SystemExit(f"❌ {sid}: no first-input record (a start before this entry or by another starter, older "
                         f"than {FIRST_INPUT_DAYS} days, or its record was not written): nothing sent")
    backend, mid, text, stamp = record.get("backend"), record["message_id"], record["text"], record.get("stamp")
    if backend == "antigravity":
        host = host or oc_agy.connect()
        sid = oc_agy.resolve_id(sid, host)
        receipt = oc_agy.call(host, "receipt", execution_id=sid, message_uuid=mid)
        sent = receipt is None
        if sent:
            ready = oc_agy.wait_ready(host, sid)
            if ready.get("last_input_uuid") or ready.get("pending_message_uuids"):
                raise SystemExit(f"❌ {sid} has had another input, so its recorded first message would not be first: "
                                 "nothing sent")
            receipt = oc_agy.deliver(host, sid, ready["generation"], text, mid, stamp)
        receipt = oc_agy.matched_receipt(receipt, sid, mid, text)
        state = oc_agy.receipt_state(receipt)
    elif backend == "claude":
        with claude_hints():
            host = host or oc_claude.connect()
            receipt = host.call("receipt", execution_id=sid, message_uuid=mid, wait=True)
            sent = not receipt
            if sent:
                ready = oc_claude.wait_ready(host, sid, out=out)
                if ready.get("last_input_uuid") or ready.get("pending_message_uuids"):
                    raise SystemExit(f"❌ {sid} has had another input, so its recorded first message would not be "
                                     "first: nothing sent")
                receipt = oc_claude.deliver(host, sid, ready["generation"], text, out=out, stamp=stamp,
                                            message_uuid=mid)
        state = ("acknowledged" if receipt.get("acknowledged") or receipt.get("completed")
                 else str(receipt.get("status") or "accepted"))
    else:
        try:
            session = oc_get(f"/api/session/{sid}") or {}
        except OpenCodeError as error:
            if error.status != 404:
                raise
            raise SystemExit(f"❌ {sid}: no such session (its start never created it): nothing sent") from None
        state, _ = prompt_evidence(sid, mid)
        sent = state == "missing"
        if sent:
            if oc_inbox(sid) or oc_recent_messages(sid, 1):
                raise SystemExit(f"❌ {sid} has had another input, so its recorded first message would not be first: "
                                 "nothing sent")
            model = session.get("model") or {}
            if record.get("directory"):
                wait_quick_mcp(directory=record["directory"])
            else:
                wait_quick_mcp()
            if record.get("system_prompt") is not None:
                code, _ = oc_request("PUT", f"/api/experimental/session/{sid}/instructions/entries/memory-doctrine",
                                     {"value": record["system_prompt"]})
                if code != 204:
                    raise SystemExit(f"❌ {sid}: recorded memory doctrine was not installed ({code}); nothing sent")
            with oc_kimi_seats.launch_gate(model, agent=session.get("agent"), variant=model.get("variant")):
                send(sid, text, stamp=stamp, id=mid)
            state, _ = confirm_prompt(sid, mid)
    out(f"{'📨' if sent else '✅'} {sid}: first message {mid} {state} · "
        + ("sent now, under its recorded id" if sent else "already received; nothing sent"))
    return {"session": sid, "backend": backend, "message_id": mid, "state": state, "sent": sent}


# @beacon[
#   id=oc-seat@validate_claude_quick,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=oc_quick's admission for a Claude quick worker before any write: model/level, the composed prompt (doctrine drift warns), the host and the Max quota guard + seat cap; a dry run reports what a real launch would refuse.,
# ]
def validate_claude_quick(agent: str, *, dry_run: bool = False) -> dict:
    """Read-only checks for a Claude quick worker, run before a quick program writes anything (oc_quick): the agent's
    model and level, its composed prompt, a usable host and the Max quota guard and seat cap (the real start repeats
    the guard under its lock). A dry run prints what a real launch would refuse instead of stopping. → the launch
    choice. Raises oc_backend.SeatError or SystemExit."""
    if not re.fullmatch(r"quick-[a-zA-Z0-9-]+", agent or ""):
        raise SystemExit("❌ fresh quick workers require a quick-* agent, not a dispatched cast agent")
    choice = oc_backend.claude_launch_choice(agent=agent)
    compose_quick_prompt(agent)
    try:
        host = oc_claude.connect()
        oc_backend.quota_guard(host, role="worker")
    except oc_backend.SeatError as e:
        if not dry_run:
            raise
        print(f"⚠️  pending: a real launch would refuse now: {e}", flush=True)
    return choice


def _quick_model_problem(catalog, model_ref: dict) -> tuple[str, bool]:
    """(reason, definite mismatch); an empty reason means the requested model/level/alias checks passed.

    /api/model has no readiness/completeness marker. A missing row, even in a nonempty snapshot, is not proof of
    absence while plugins populate it. Only explicit contradictory model information is a preflight refusal.
    """
    if not isinstance(catalog, list) or any(not isinstance(m, dict) or not isinstance(m.get("providerID"), str)
                                           or not isinstance(m.get("id"), str) for m in catalog):
        return "could not read GET /api/model: malformed model list", False
    if not catalog:
        return "could not read a ready GET /api/model catalog: empty list (plugins may still be loading)", False
    matches = [m for m in catalog if m["providerID"] == model_ref["providerID"] and m["id"] == model_ref["id"]]
    if not matches:
        return f"GET /api/model returned {len(catalog)} models without the requested row (catalog may be incomplete)", False
    if len(matches) != 1:
        return "could not read GET /api/model: duplicate rows for the requested model", False
    model = matches[0]
    if model.get("enabled") is False:
        return f"model {model_ref_str(model_ref)} is explicitly disabled in the live catalog; nothing started", True
    if model.get("enabled") is not True:
        return "could not read GET /api/model: requested model has no boolean enabled value", False
    level = model_ref.get("variant")
    if level:
        variants = model.get("variants")
        if not isinstance(variants, list) or any(not isinstance(v, dict) or not isinstance(v.get("id"), str)
                                                 for v in variants):
            return "could not read GET /api/model: requested model has no usable thinking-level list", False
        if level not in {v["id"] for v in variants}:
            return f"{model_ref_str(model_ref)}: thinking level is not supported by the live model; nothing started", True
    if model_ref["providerID"] == "openai" and model_ref["id"] in ("gpt-6.1-sol-fast", "gpt-6.2-sol-fast"):
        expected_model = model_ref["id"].removesuffix("-fast")
        api_model = model.get("modelID")
        tier = model["body"].get("service_tier") if isinstance(model.get("body"), dict) else None
        if (isinstance(api_model, str) and api_model != expected_model) or (isinstance(tier, str) and tier != "priority"):
            return "Sol Fast is not the live priority-tier alias; refusing to fall back to ordinary Sol", True
        if api_model != expected_model or tier != "priority":
            return "could not read GET /api/model: Sol Fast's alias/priority metadata is incomplete", False
    return "", False


OC_AGENTS_DIR = Path.home() / ".config" / "opencode" / "agents"


def _oc_service_started_at() -> float | None:
    """Start time (epoch seconds) of the OpenCode service process, or None when it cannot be read."""
    try:
        import subprocess
        out = subprocess.run(["ps", "-eo", "lstart=,args="], capture_output=True, text=True, timeout=10).stdout
        for line in out.splitlines():
            if "opencode serve" in line:
                return datetime.strptime(" ".join(line.split()[:5]), "%a %b %d %H:%M:%S %Y").timestamp()
    except Exception:  # noqa: BLE001 — unknown, not evidence either way
        return None
    return None


# @beacon[
#   id=oc-seat@agent_installed,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Is an OpenCode agent loaded? The live /api/agent list first (with backoff: a cold directory graph can serve a partial list); if it still lacks the agent, decide from disk, not timing: installed file older than the running service = loaded (launch; OpenCode itself fails loudly with AgentNotFoundError if not); no file, or a file newer than the service start = genuinely awaiting restart.,
# ]
def agent_installed(agent: str) -> bool:
    """True when OpenCode has (or certainly will have) the agent; False only on positive evidence it does not."""
    read_error = None
    for delay in (0, 0.5, 1, 2):
        if delay:
            time.sleep(delay)
        try:
            if any((a.get("id") or a.get("name")) == agent for a in oc_get("/api/agent")):
                return True
            read_error = None
        except Exception as e:  # noqa: BLE001 — a failed read is not evidence the agent is missing
            read_error = e
    f = OC_AGENTS_DIR / f"{agent}.md"
    if not f.exists():
        if read_error is not None:
            raise read_error
        return False
    started = _oc_service_started_at()
    if started is not None and f.stat().st_mtime > started:
        return False  # written after the service started: it really needs the restart
    print(f"⚠️  /api/agent did not list {agent} (a cold or partial list); its installed file {f} predates the "
          "running service, so launching (OpenCode refuses loudly if the agent were truly missing)")
    return True


# @beacon[
#   id=oc-seat@validate_quick_runtime,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Quick launch preflight: retry cold/partial/failed catalog reads and explicit model mismatches with backoff; unresolved availability warns and keeps the requested model/thinking pinned for OpenCode to validate (never a fallback). Explicit disabled/unsupported/non-priority information still refuses; a quick agent counts as missing only on disk evidence (agent_installed: no installed file, or one newer than the running service) and then requires restart (dry-run reports pending activation).,
# ]
def validate_quick_runtime(model_ref: dict, *, agent: str | None = None, dry_run: bool = False) -> None:
    """Read-only admission shared by quick programs and fresh workers; unknown catalog state warns, never denies.

    The runner waits for plugin activation and validates the pinned selection. Recheck transient mismatches here,
    but do not turn a failed/partial catalog read into a claim that the model is unavailable. No success cache.
    """
    for delay in (0, 0.5, 1, 2):
        if delay:
            time.sleep(delay)
        try:
            reason, definite = _quick_model_problem(oc_models(), model_ref)
        except Exception as e:  # noqa: BLE001 — a failed read is unknown, not model unavailability
            reason, definite = f"could not read GET /api/model: {type(e).__name__}: {str(e)[:240]}", False
        if not reason:
            break
    else:
        if definite:
            raise SystemExit(f"❌ {reason}")
        print(f"⚠️  live catalog check for {model_ref_str(model_ref)} remains unknown after 4 reads: {reason}; "
              "continuing with the requested model/thinking unchanged (OpenCode validates it; no fallback)")
    if agent is not None:
        if not re.fullmatch(r"quick-[a-zA-Z0-9-]+", agent):
            raise SystemExit("❌ fresh quick workers require a quick-* agent, not a dispatched cast agent")
        if not agent_installed(agent):
            message = f"{agent} is not installed; restart OpenCode through restart_oc_server.sh when all sessions are idle"
            if dry_run:
                print(f"⚠️  pending activation: {message} (dry-run only; a real launch refuses before writes)")
            else:
                raise SystemExit(f"❌ {message}; nothing started")


# @beacon[
#   id=oc-seat@start_quick_fork,
#   role=start_quick_fork,
#   slice_labels=opc-basic,opc-opencode-sessions,
#   kind=ast,
#   comment=Copy a verified OpenCode boundary into a seat_fork with explicit registry class and program or inherited owner replacing stale Manager relationships; a Conductor caller must still hold the fork's program; keep model admission allocation hook source history exact first-input id and result boundary unchanged.,
# ]
def start_quick_fork(*, source: str, before: str | None, socket: str, program: str | None = None,
                     title: str | None = None, model: str | None = None, map_handles: list[str] | None = None,
                     force: bool = False, lookup_conductor: bool = True, conductor_n: int | None = None,
                      launcher: str = "oc_seat.fork_self", row: str | None = None,
                      allow_gpt62: bool = False, line: str | None = None, allocated=None) -> str:
    """Fork the Manager's session before `before` (a msg_ id recorded at launch, so every fork of the job copies the same
    conversation) → the fork worker's session id. It keeps the source's agent and model unless `model` is given.
    Existing program and Manager-direct titles gain only an optional stored per-socket run number; the restamp
    cross-checks every supplied Project Map. Every launch-stamp and relationship key is written through
    engine.meta.vocab (the copied Manager metadata has none of its own to keep): `launcher` (oc_quick's fork route
    passes its own), row from --row or the declared role, the line from --line or typed `dispatch.line` in the socket note.
    A Conductor caller must still hold the fork's program before the fork is made.
    Dan's model ruling and Kimi admission use the final model, not the source's agent name."""
    if program:
        require_conductor_hold(program)
    refuse_claude_fork(source)
    source = resolve_sid(source)
    src = session_of(source)
    if not src:
        raise SystemExit(f"❌ no session {source}: the Manager session this job forks is gone (start a fresh worker)")
    if not before:
        raise SystemExit("❌ a fork worker needs its boundary (--before msg_…): the message the fork stops before")
    if before not in {m.get("id") for m in oc_messages(source)}:
        raise SystemExit(f"❌ {before} is not a message of {source}: nothing forked")
    run_number = SocketRunNumber(socket)
    guard_socket(socket, force)
    cond = conductor_of(program) if lookup_conductor else None
    numbered = seat_number(program, cond, conductor_n)
    prefix = title_prefix(program, numbered) or f"Manager-Session-{manager_session()}"   # no program: the Manager forking itself
    facts: dict = {}
    full_title = f"{prefix} ▸ ⚡ quick fork worker · {socket_title(socket, title, agent=src.get('agent'), program_worker=bool(program), quick=True, run_number=run_number, facts=facts, role_read=True)}"
    src_model = model_ref_str(src.get("model"))
    line = vocab.clean_line(line) or facts.get("line")
    meta = vocab.opencode(vocab.Start("seat_fork", launch_stamp_for(launcher=launcher, program=program, socket=socket,
                                                               row=row, facts=facts),
                                      program=program, socket=socket, line=line, conductor=numbered, quick=True,
                                      fork=True, forked_from=source, before=before, manager_session=manager_session(),
                                      accounting_owner=session_kinds.accounting_owner(
                                          "seat_fork", program=program,
                                          parent_owner=(src.get("metadata") or {}).get("accounting_owner"))),
                          agent=src.get("agent") or "", model=model or src_model)
    final_model = parse_model_ref(model) if model else (src.get("model") or {})
    gpt62_launch_guard.check_launch(final_model, agent=src.get("agent"), allow_gpt62=allow_gpt62)
    with oc_kimi_seats.launch_gate(final_model, agent=src.get("agent"), variant=final_model.get("variant")):
        def _on_fork(fork_sid: str) -> None:
            if allocated is not None:
                allocated(session=fork_sid, socket=socket, agent=src.get("agent"))
        sid = fork_session(source, full_title, metadata=meta, before=before,
                           **({"allocated": _on_fork} if allocated is not None else {}))
        if allocated is not None:
            allocated(session=sid, socket=socket, agent=src.get("agent"))
        print(f"⚡ QUICK FORK WORKER {sid} · fork of {source} before {before} · {src.get('agent')} ({src_model}) · "
              f"socket {socket}", flush=True)
        if model:
            set_model(sid, parse_model_ref(model))
            print(f"⚠️  --model {model}: a model other than the source's rewrites the whole inherited context into its cache "
                  "on the first call")
        mid = new_message_id(time.time() * 1000)        # the input id, chosen before the send (P3 E1.3)
        boundary, asks = result_stamp(sid, socket, mid, None)
        first = record_first_input(sid, "opencode", fork_prompt(sid=sid, socket=socket, program=program,
                                                                map_handles=map_handles or []) + "\n\n" + asks,
                                   send_stamp_for("launch", leg=1, socket=socket, line=line), socket=socket,
                                   message_id=mid, result_boundary=boundary)
        send(sid, first["text"], stamp=first["stamp"], id=first["message_id"])
    return sid


def refuse_claude_fork(source: str) -> None:
    """The OpenCode fork route copies an OpenCode conversation; Claude (cc-) and Antigravity (agy-) sessions cannot be forked into OpenCode."""
    if oc_backend.is_agy_handle(source):
        raise SystemExit(f"❌ {source} is an Antigravity session: an Antigravity conversation cannot be forked into "
                         f"OpenCode. Use native `oc.sh seat fork --base {source} --socket \"[ap:JOB]\"` (or "
                         "`oc.sh seat fork --self` from inside an Antigravity Conductor). Nothing started.")
    if oc_backend.is_claude_handle(source):
        raise SystemExit(f"❌ {source} is a Claude Code session: a Claude conversation cannot be forked into OpenCode. "
                         "A Claude Manager forks itself into a quick worker with `oc.sh seat quick --fork-self "
                         "--title 'short words'` in the background (no id, no job text); a quick program uses the fresh or scouted route, "
                         "with the context written into the job.")


# ------------------------------------------------------------------------------------ a Manager forks itself (either runtime)

MANAGER_FORK_ROOM = 0.65
"""D4: --fork-self refuses once the Manager's previous completed call is past this share of its window. The fork
starts where the Manager stands, against the worker's land-by; past it, a fresh quick worker has more room, and
--allow-high-context forks anyway (check_fork_room)."""


def check_fork_room(used: float | None, *, allow_high_context: bool, instead: str, who: str = "Manager") -> None:
    """--fork-self's one context gate on either runtime, and a Conductor's fork --self's (`who`): past
    MANAGER_FORK_ROOM, refuse with `instead` (the runtime's fresh-worker route; a Conductor's handoff) and the
    emergency flag; with --allow-high-context, one ⚠️ line naming the context, then on.
    An unknown reading is not a refusal: the caller warns and forks."""
    if not isinstance(used, (int, float)) or used <= MANAGER_FORK_ROOM:
        return
    if allow_high_context:
        print(f"⚠️ forking at {used:.0%} of the {who}'s window, past the {MANAGER_FORK_ROOM:.0%} limit "
              "(--allow-high-context)", flush=True)
        return
    raise SystemExit(f"❌ the {who} is at {used:.0%} of its window, past the {MANAGER_FORK_ROOM:.0%} fork limit: "
                     f"{instead}, or, in an emergency, run the same call again with `--allow-high-context`. "
                     "Nothing started.")

MAX_LIVE_MANAGER_FORKS = 12
"""At most this many live (busy) forks of one Manager at a time (Dan's ruling), counted inside the seat start lock
(oc_claude.start's precheck), so no burst of calls passes it together."""

QUICK_RULES = f"{QUICK_DIR}/AGENTS.md"
"""The quick worker's rules: a Manager fork reads them at its start (its system prompt stays the Manager's)."""

FORK_TAIL_WINDOWS = (1 << 20, 1 << 23, 1 << 26)
"""How much of the end of the Manager's transcript the main-chain check reads, widening until it finds the newest
step: 1 MiB, then 8, then 64 (a step's own tool results can be large)."""

FORK_CALL_WAIT_S = 120.0
"""How long the one call looks for its own Bash call in the Manager's transcript (manager_fork_call), polling every
FORK_CALL_POLL_S. A call's entry appears only once its whole assistant message has streamed, and several fork calls in
one message can take tens of seconds to stream; in the background the wait costs nothing."""

FORK_CALL_POLL_S = 0.25

FORK_CALL_MAX_AGE_S = 600.0
"""A matching call whose transcript entry is older than this process by more than this is never its proof (an earlier
identical call: a deliberate repeat proves itself by its own, newer entry)."""

FORK_CALL_SETTLE_AFTER_S = 2.0
FORK_CALL_SETTLE_S = 5.0
"""An older (or undated) match settles this long, inside the proof's budget, for the retry's own entry to flush."""

FORK_WAIT_MAX = 3000
"""The one call's default --max: seconds before a clean Manager still-running outcome and exact re-arm."""

FORK_RESULT_TAIL = 20000
"""A fork's result is its final message: both bells print it whole up to this many characters."""

FORK_DOORBELLS = seat_roles.FORK_DOORBELLS
"""Every fork's bells (`quick --fork-self --doorbell …`, `wait --fork … --doorbell …`; none is the call's own): auto,
the default, reads the committed ring mode for one quick program; launch never waits for a program's stop;
program waits for one quick program's stop."""
DEFAULT_FORK_DOORBELL = seat_roles.DEFAULT_FORK_DOORBELL
FORKLIFT_DOORBELLS, DEFAULT_FORKLIFT_DOORBELL = FORK_DOORBELLS, DEFAULT_FORK_DOORBELL   # the older names

RESULT_TAG = seat_roles.SHARED_RESULT_TAG
"""Every fork's result page carries it, so it joins the program-sifting lens the finder digs in."""
FORK_RESULT_TAG = seat_roles.fork_receipt_tag("quick_fork")
"""Typed kind tag on a quick fork worker's receipt page before it launches a Conductor."""
FORKLIFT_TAG = seat_roles.fork_receipt_tag("forklift")
"""Typed kind tag on a forklift receipt page (at launch or once retitle_launched promotes it)."""

CLAIM_POLL_S = 5.0
"""How often a doorbell that claimed its program's stop from the inbox looks at the inbox's record."""

FORK_RECEIPT_WAIT_S = 20.0
"""How long the one call gives its receipt (the cache-only session-Dock lookup and one capture) before it falls back:
the fork then creates its own, as its opening note says."""

_SESSION_DOCK_NAME = re.compile(r"^\s*(?:\[ap:[A-Z0-9]+\]\s*)?Manager-Session-(\d{1,4})(?:-([a-z]))?(?=\s|$)")


def fork_receipt_name(title: str, forklift: bool) -> str:
    """The fork's one result Anchor Point: a quick fork worker's 🍴 Result, a forklift's 🚜 receipt."""
    return f"{'🚜 Forklift' if forklift else '🍴 Result'} · {title}"


def fork_receipt_stub(title: str, sid: str, forklift: bool) -> str:
    """The one line the call writes into the receipt; nothing below it once the fork has ended means it died first."""
    return f"Created by {'forklift' if forklift else 'quick fork worker'} \"{title}\" ({sid})."


def session_dock_row(rows, nnn: int, letter: str | None = None) -> dict | None:
    """Pure. The one uncompleted row named `Manager-Session-NNN` (with letter, `…-NNN-x`); None for none or several."""
    hits = [r for r in rows or [] if isinstance(r, dict) and not r.get("completed") and r.get("uuid")
            and (m := _SESSION_DOCK_NAME.match(r.get("name") or "")) and int(m.group(1)) == nnn
            and (m.group(2) or None) == letter]
    return hits[0] if len(hits) == 1 else None


async def receipt_dock(wf, session: str, deliberate: bool) -> str | None:
    """The session Dock a fork's receipt goes in, from cache-only child inventories; None unless certain. A primary
    stamp read from the config must be the newest Manager-Session Dock (a stale number never lands in an older
    session's Dock); a deliberate --session NNN may be older; a sub-session NNN-x is its sub-Dock inside NNN."""
    try:
        nnn, letter = parse_session_id(session)
    except ValueError:
        return None
    _, rows = await cached_children(wf, MANAGER_SESSIONS_DOCK)
    parent = session_dock_row(rows, int(nnn))
    if not parent:
        return None
    if letter is None:
        newest = newest_session_index(r.get("name", "") for r in rows)
        return parent["uuid"] if deliberate or newest == int(nnn) else None
    _, kids = await cached_children(wf, parent["uuid"])
    sub = session_dock_row(kids, int(nnn), letter)
    return sub["uuid"] if sub else None


# @beacon[
#   id=oc-seat@fork_receipt,
#   slice_labels=opc-claude-seats,opc-fork-lane,
#   kind=ast,
#   comment=Pre-create a Manager fork's socket-kind result AP (🍴 Result or, with the forklift hint, 🚜 Forklift · title, ap_id auto, tagged sift-programs--expand plus the typed prog-fork-result or prog-forklift tag, one stub line naming the fork) in the session Dock the cache shows for certain, through the light stdlib client under a hard FORK_RECEIPT_WAIT_S bound; any doubt, failure or timeout falls back with one ⚠️ line and None, so the fork creates its own. Never blocks the fork.,
# ]
def fork_receipt(*, title: str, sid: str, forklift: bool, session: str) -> str | None:
    """The fork's result Anchor Point, made before its first message names it → its AP-ID, or None after one ⚠️ line
    (no certain session Dock, a Workflowy error, or FORK_RECEIPT_WAIT_S passed): the fork then creates its own.
    Tagged RESULT_TAG plus FORKLIFT_TAG / FORK_RESULT_TAG and stamped socket."""
    async def create() -> str:
        async with WorkflowyHTTP() as wf:
            dock = await receipt_dock(wf, session, deliberate=bool(_SESSION_OVERRIDE))
            if not dock:
                raise LookupError(f"no certain Manager-Session-{session} Dock in the cache")
            tags = [RESULT_TAG, FORKLIFT_TAG if forklift else FORK_RESULT_TAG]
            reply = note_json(await wf.call("anchor", "point.capture", {
                "parent_handle": dock, "name": fork_receipt_name(title, forklift),
                "content": fork_receipt_stub(title, sid, forklift), "ap_id": "auto", "tags": tags,
                "record_kind": "socket"})) or {}
            ap = (reply.get("detail") or {}).get("ap_id") or reply.get("ap_id")
            if reply.get("success") is False or not re.fullmatch(r"\[ap:[A-Z0-9]+\]", str(ap or "")):
                raise RuntimeError(f"the capture returned no AP-ID: {json.dumps(reply)[:160]}")
            return ap

    try:
        return run_bounded(create, FORK_RECEIPT_WAIT_S)
    except Exception as e:  # noqa: BLE001 — a receipt is never the reason a fork does not start
        why = (f"no reply within {FORK_RECEIPT_WAIT_S:.0f}s; if an empty one appears, it is this call's"
               if isinstance(e, TimeoutError) else str(e).splitlines()[0][:160] if str(e) else type(e).__name__)
        print(f"⚠️ {fork_receipt_name(title, forklift)} not pre-created ({why}): the fork creates its own", flush=True)
        return None


def drop_fork_receipt(receipt: str) -> None:
    """A launch refused before the fork exists deletes the receipt this call made; a failed delete is one ⚠️ line."""
    async def drop() -> None:
        async with WorkflowyHTTP() as wf:
            reply = note_json(await wf.call("node", "delete", {"node_handle": receipt})) or {}
            if reply.get("success") is False:
                raise RuntimeError(json.dumps(reply.get("error"))[:160])

    try:
        run_bounded(drop, FORK_RECEIPT_WAIT_S)
    except Exception as e:  # noqa: BLE001
        print(f"   ⚠️ its pre-created receipt {receipt} could not be deleted ({str(e)[:160] or type(e).__name__}): "
              "it stays empty", flush=True)


def _wf_ack(raw: Any) -> dict:
    """Accept decoded client acknowledgements and confirmed live JSON-string envelopes."""
    if isinstance(raw, dict):
        if raw.get("success") is False:
            raise RuntimeError(f"Workflowy write was not confirmed: {raw}")
        return raw
    ack = note_json(raw)
    if not isinstance(ack, dict) or ack.get("success") is not True:
        raise RuntimeError(f"Workflowy write was not confirmed: {raw}")
    return ack


def _report_json_value(value: str) -> Any:
    """Read a JSON value or a UTF-8 JSON file, with '-' as the command's one stdin source."""
    text = str(value)
    if not text.lstrip().startswith(("{", "[")):
        text = read_text_source(value, strip=False, allow_empty=True)
    return json.loads(text)


def _report_payload(a: argparse.Namespace) -> dict[str, Any]:
    """Merge structured options, then validate with the fork writer's own codecs before any persistent write."""
    import inspect
    from engine.seats import forks

    payload = _report_json_value(a.report_json) if getattr(a, "report_json", None) else {}
    if not isinstance(payload, dict):
        raise ValueError("--report-json must contain one JSON object")
    payload = dict(payload)
    for name in ("fork_session", "manager_session_num", "manager_session_sub", "manager_session_id",
                 "fork_kind", "route_kind", "route_summary", "ring_mode", "ring_reason",
                 "pending_program_ap", "pending_reason"):
        value = getattr(a, name, None)
        if value is not None:
            payload[name] = value
    if getattr(a, "receipt", None) is not None:
        payload["receipt_ap"] = a.receipt
    if not payload.get("fork_session"):
        payload["fork_session"] = own_session_id()
    if getattr(a, "report_file", None):
        # Optional narrative is stored as the route summary, never parsed as routing or ring authority.
        narrative = read_text_source(a.report_file, strip=False, allow_empty=True).strip("\n")
        if payload.get("route_summary") is None:
            payload["route_summary"] = narrative
    if getattr(a, "program_json", None) is not None:
        rows = _report_json_value(a.program_json)
        payload["programs"] = [rows] if isinstance(rows, dict) else rows
    programs = payload.get("programs", ())
    if not isinstance(programs, (list, tuple)):
        raise ValueError("programs must be a JSON array of structured program rows")
    programs = list(programs)
    for spec in getattr(a, "program_item", None) or ():
        if spec.lstrip().startswith("{"):
            item = json.loads(spec)
        else:
            disposition, sep, tail = spec.partition("=")
            if not sep:
                raise ValueError("--program-item is a JSON object or DISPOSITION=AP[=NOTE]")
            program, note_sep, note = tail.partition("=")
            item = {"disposition": disposition, "program_ap": program or None}
            if note_sep:
                item["note"] = note
        programs.append(item)
    payload["programs"] = programs
    # Binding rejects unknown or missing fields without opening or initializing engine.sqlite3.
    bound = inspect.signature(forks.ForkReports.record).bind(None, **payload)
    bound.apply_defaults()
    payload = dict(bound.arguments)
    payload.pop("self")
    payload["fork_session"] = forks._session(payload["fork_session"], "fork_session")
    payload["manager_session_id"] = forks._session(payload["manager_session_id"], "manager_session_id")
    payload["manager_session_num"] = forks._manager_num(payload["manager_session_num"])
    payload["manager_session_sub"] = forks._manager_sub(payload["manager_session_sub"])
    forks._enum(payload["fork_kind"], seat_roles.fork_kinds(), "fork_kind")
    forks._enum(payload["route_kind"], seat_roles.route_kinds(), "route_kind")
    if payload["ring_mode"] is not None:
        forks._enum(payload["ring_mode"], ("now", "at_end"), "ring_mode")
    for name in ("receipt_ap", "human_page_ap", "pending_program_ap"):
        payload[name] = forks._ap(payload[name], name)
    if payload["receipt_ap"] is None:
        raise ValueError("Give --receipt or receipt_ap inside --report-json")
    forks._program_rows(programs)
    if payload["reported_at"] is not None and not math.isfinite(float(payload["reported_at"])):
        raise ValueError("reported_at must be a finite epoch timestamp")
    if payload["expected_version"] is not None:
        payload["expected_version"] = int(payload["expected_version"])
    return payload


# @beacon[
#   id=oc-seat@cmd_report,
#   slice_labels=opc-claude-seats,opc-fork-lane,
#   kind=ast,
#   comment=Validate structured fork fields with the seats writer codecs and commit ForkReports.record in engine.sqlite3 before any Workflowy call. Capture and commit the human link under CAS then append only render_report_markdown output; typed fork identity drives retitling and the receipt stays two lines.,
# ]
def cmd_report(a: argparse.Namespace) -> int:
    """Commit the fork report first, then render its Workflowy mirror one-way.

    File/stdin inputs trim only surrounding newlines. A failed mirror write leaves the committed row authoritative
    and names any captured human child for repair without replaying an uncertain Workflowy write.
    """
    from engine.seats.forks import ForkReports, render_report_markdown
    from engine.store import Store

    no_human = getattr(a, "no_human", False)
    if not no_human and not getattr(a, "human_file", None):
        raise SystemExit("Give --human-file ‹plain human account›, or --no-human for a boom-only result.")
    sources = [getattr(a, name, None) for name in ("report_json", "program_json", "report_file")]
    if not no_human:
        sources.append(a.human_file)
    if sum(str(value) == "-" for value in sources) > 1:
        raise SystemExit("Use stdin for only one report input; put the other inputs in files.")
    try:
        human = "" if no_human else read_text_source(a.human_file, strip=False, allow_empty=True).strip("\n")
        if not no_human and not human.strip():
            raise ValueError("Give a non-empty human account, or --no-human")
        payload = _report_payload(a)
    except (OSError, UnicodeError, ValueError, TypeError, OverflowError) as e:
        raise SystemExit(f"Invalid fork report: {e}. Nothing was written.") from None
    receipt = payload["receipt_ap"]
    title = getattr(a, "title", None) or payload.get("route_summary") or payload["fork_session"] or "Fork report"
    child = payload.get("human_page_ap")
    try:
        with Store.open() as store:
            committed = ForkReports(store).record(**payload)
    except Exception as e:
        print(f"Fork report could not be committed for {receipt}: {e}", file=sys.stderr)
        return 1

    async def save() -> str:
        nonlocal child, committed
        async with WorkflowyHTTP() as wf:
            if not no_human and not child:
                ack = _wf_ack(await wf.call("anchor", "point.capture", {
                    "parent_handle": receipt, "name": f"🗣️ For the human · {title}", "tags": ["prog-human"],
                    "ap_id": "auto", "content": f"{human}\n\nFull record → {receipt}", "record_kind": "human",
                }))
                ap = (ack.get("detail") or {}).get("ap_id") or ack.get("ap_id")
                from engine.seats.forks import _ap
                child = _ap(ap, "human_page_ap")
                if child is None:
                    raise RuntimeError("child capture returned no AP-ID")
                payload.update(human_page_ap=child, expected_version=committed["version"],
                               reported_at=committed["reported_at"])
                with Store.open() as store:
                    committed = ForkReports(store).record(**payload)
            body = render_report_markdown(committed)
            _wf_ack(await wf.call("node", "append_note", {
                "node_handle": receipt, "text": body, "separator": "\n\n",
            }))
            return body

    try:
        body = asyncio.run(save())
    except Exception as e:  # Workflowy recovers its own invocations; do not repeat either write here.
        print(f"Report committed, but Workflowy mirror not confirmed for {receipt}: {e}", file=sys.stderr)
        if child:
            print(f"Human child {child} is already saved. Read the receipt before repairing its append; "
                  "reuse that child, do not capture another.", file=sys.stderr)
        else:
            print("Read the receipt's children before retrying an uncertain capture.", file=sys.stderr)
        return 1
    renamed = retitle_launched(receipt, body, title=title, fork_session=committed["fork_session"], record=committed)
    parts = [f"✅ report appended → {receipt}", "no human child" if no_human else f"human → {child}",
             f"{len(body.encode('utf-8'))} B"]
    if renamed:
        parts.append(f"retitled {renamed}")
    print(" · ".join(parts))
    print(f"Final message: {receipt} on line 1, then your account"
          + (f" with For the human → {child}." if child else "."))
    return 0


def own_session_id(environ: dict | None = None) -> str | None:
    """This process's own conversation: OPENCODE_SESSION_ID inside an OpenCode session's shell, else the Claude host's
    CC_CONTEXT_EXECUTION_ID (the nearest runtime wins where both are set, as start_manager_fork reads them)."""
    env = os.environ if environ is None else environ
    oc, cc = env.get("OPENCODE_SESSION_ID"), env.get("CC_CONTEXT_EXECUTION_ID")
    if oc and (not cc or oc_doorbell.nearest_runtime(env) == "opencode"):
        return oc
    return cc or None


# @beacon[
#   id=oc-seat@cmd_fork_reads,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=`oc.sh seat fork-reads`, run from inside a Manager fork: waits up to --max seconds for its saved routing and launch groups (oc_fork_packet.wait_saved) and prints one line per file (group · path · bytes · items, naming any item not gathered); exit 2 names what was not saved and where to read it instead; exit 1 for bad use.,
# ]
def cmd_fork_reads(a: argparse.Namespace) -> int:
    """The fork's held-back reads, once saved → 0 and one line per file; 2 when a group is not saved by --max (each
    missing item's source named, to read directly); 1 for bad use (no fork id)."""
    fork = getattr(a, "fork", None) or own_session_id()
    if not fork:
        print("❌ fork-reads runs inside a Manager fork (its id comes from its environment), or takes --fork ‹id›.",
              file=sys.stderr)
        return 1
    groups = oc_fork_packet.LATER if a.group == "all" else (a.group,)
    receipt = oc_fork_packet.wait_saved(fork, time.monotonic() + max(0, a.max)) or {}
    files = receipt.get("files") if isinstance(receipt.get("files"), dict) else {}
    items = [r for r in receipt.get("items") or [] if isinstance(r, dict)]
    missing = []
    for group in groups:
        saved = files.get(group) or {}
        if not saved.get("path") or not Path(saved["path"]).is_file():
            missing.append(group)
            continue
        names = saved.get("items") or []
        lost = [r["name"] for r in items if r.get("group") == group and r.get("status") not in ("ok", "cut")]
        print(f"{group} · {saved['path']} · {saved.get('bytes', '?')} B · {len(names)} items"
              + (f" ({len(lost)} not gathered: {', '.join(lost)}: its row in the file says how to read each)"
                 if lost else ""), flush=True)
    if not missing:
        return 0
    sources = [f"{r.name} ({oc_fork_packet._source(r)})" for r in oc_fork_packet.READS
               if r.group in missing and r.kind != "text"]
    print(f"⚠️ not saved within {a.max} s: the {' and '.join(missing)} group{'s' if len(missing) > 1 else ''} of "
          f"{fork}. Read them yourself: {'; '.join(sources)}"
          + ("; the launch doctrine went with its group: launch only as ⚡ QUICK PROGRAM [ap:XUWU84] *For the "
             "Manager* says" if "launch" in missing else "") + ".", flush=True)
    return 2


_NODE_TAGS = re.compile(r"(?:^|\s)#([\w-]+)")


def _display_body(name: str) -> str:
    """Display-only subject extracted from a receipt heading (AP-ID, trailing tags and leading prefix stripped)."""
    text = re.sub(r"^\s*\[ap:[A-Za-z0-9]+\]\s*", "", name or "")
    text = re.sub(r"(?:\s+#[\w-]+)+\s*$", "", text).strip()
    if "·" in text:
        text = text.split("·", 1)[1].strip()
    return text


# @beacon[
#   id=oc-seat@retitle_launched,
#   slice_labels=opc-claude-seats,opc-fork-lane,
#   kind=ast,
#   comment=Use typed fork_session or report record across cc- ses_ and agy- with launched_conductors to rename and re-tag a launched quick-fork receipt as a forklift; no prose identity parsing.,
# ]
def retitle_launched(receipt: str, report: str | Mapping[str, Any] | None = None, *, title: str | None = None,
                     fork_session: str | None = None, record: Mapping[str, Any] | None = None,
                     store: Any = None) -> str | None:
    """Promote a launched fork's typed receipt across all runtimes, never inferring identity from report prose.

    Already promoted or untagged live receipts are left alone. A courtesy failure prints one warning and never
    fails the committed report. ``store`` is accepted for callers already carrying the typed record.
    """
    fork = fork_session or (record or {}).get("fork_session")
    if not fork and isinstance(report, Mapping):
        fork = report.get("fork_session")
    if not fork:
        return None
    try:
        if not launched_conductors(fork)[0]:
            return None

        async def rename() -> str | None:
            async with WorkflowyHTTP() as wf:
                name = receipt
                if hasattr(wf, "read_note"):
                    name, _ = await wf.read_note(receipt)
                    tags = set(_NODE_TAGS.findall(name or ""))
                    if FORKLIFT_TAG in tags or FORK_RESULT_TAG not in tags:
                        return None
                subject = (title or "").strip() or _display_body(name or "")
                if not subject:
                    return None
                new = f"🚜 Forklift · {subject}"
                _wf_ack(await wf.call("node", "edit", {"node_handle": receipt, "name": new,
                                                      "replace_emoji": True}))
                _wf_ack(await wf.call("tag", "batch", {"operations": [
                    {"handle": receipt, "operation": "remove", "tags": [FORK_RESULT_TAG]},
                    {"handle": receipt, "operation": "add", "tags": [FORKLIFT_TAG]},
                ]}))
                return new
        return run_bounded(rename, FORK_RECEIPT_WAIT_S)
    except Exception as e:  # noqa: BLE001 — the report has landed; the title is a courtesy for findability
        print(f"⚠️ {receipt} not retitled 🚜 Forklift ({(str(e) or type(e).__name__).splitlines()[0][:160]})",
              file=sys.stderr)
        return None


PLAN_THEN_READ = (
    "**Plan your reading, then read.** Every reply you make re-reads this whole conversation, so the expensive thing "
    "here is a round trip, not a read, and thinking costs less than either. Before your next tool call, write your "
    "reading list in this reply, one line per read: what it is and why this job needs it. Writing the reason is your "
    "thinking time: it replaces the pause you would otherwise get between one read and the next. Mark a **meta read** "
    "as one: a read made only to find out what to read next (a Project Map, a Slice Catalog, a headings-only render, "
    "a size check, a search), with what you expect it to tell you. Do not guess the read a meta read leads to: it "
    "waits for the next round, when you know its target. Then, in the same reply, make every read on the list as "
    "parallel tool calls. When they return, think about what they say; if they point to further reads, plan those the "
    "same way, only reads that depend on what you just learned, and make them together in one more reply. Aim for two "
    "or three rounds in all. Keep each line short. The goal is fewer round trips, not fewer reads: never drop a read "
    "the job needs to save a call."
)


def _native(text: str, runtime: str, *, tools: bool = True) -> str:
    """The shared fork text in native tool spelling; one runtime overlay, never another fork prompt owner."""
    if runtime == "antigravity":
        text = (text.replace("the Claude Manager conversation", "the Antigravity Manager conversation")
                .replace("role worker, Claude Code", "role worker, Antigravity")
                .replace("Leave the Agent and SendMessage tools unused",
                         "Leave native subagent and swarm tools unused")
                .replace("Bash `timeout` 300000", "`run_command` with a foreground wait for this bounded launch")
                .replace("in one Bash call", "in one `run_command` call")
                .replace("In one Bash call", "In one `run_command` call")
                .replace("(Read with `allow_large: true`)", "(`view_file`, using line windows for long files)")
                .replace("one `node.edit` search/replace", "one `mcp_workflowy_node` (`verb: edit`) search/replace")
                .replace("`node.append_note`", "`mcp_workflowy_node` (`verb: append_note`)")
                .replace("`context_status`", "`mcp_context_context_status`")
                .replace("only when you are approaching 70%", "when your native advisory landing guidance calls for it"))
        if tools:
            text += (
                " Use the native tools actually exposed: `mcp_workflowy_node`, `mcp_workflowy_anchor`, "
                "`run_command`, `manage_task` and `mcp_context_context_status` (no arguments). "
                "A long wait runs as a tracked background `run_command`, not a daemon or a detached shell; "
                "keep its task for the completion wake. Your private workspace is not a project: use absolute "
                "repository paths. The parent's running tasks and pending input are not new work in this child.")
        return text
    if runtime != "opencode":
        return text
    text = (text.replace("the Claude Manager conversation", "the OpenCode Manager conversation")
            .replace("role worker, Claude Code", "role worker, OpenCode")
            .replace("Leave the Agent and SendMessage tools unused", "Leave the `subagent` tool unused (never for program work)")
            .replace("Bash `timeout` 300000", "the `shell` tool, `timeout: 300000`")
            .replace("in one Bash call", "in one `shell` call")
            .replace("In one Bash call", "In one `shell` call")
            .replace("(Read with `allow_large: true`)", "(`read`, by offset windows when one read returns only part)")
            .replace("one `node.edit` search/replace", "one `workflowy_node` (`verb: edit`) search/replace")
            .replace("`node.append_note`", "`workflowy_node` (`verb: append_note`)"))
    if tools:
        text += (" Use the tools you actually have: `workflowy_node` (`verb: read`/`edit`) and `workflowy_anchor` "
                 "(`verb: point.capture`, with `ap_id: auto`). Except for the clause's foreground relay wait, "
                 "long waits use `shell` with `background: true`; "
                 "the completion notification is the doorbell, never a native subagent for program work.")
    return text


# @beacon[
#   id=oc-seat@launch_doctrine,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=The shared launch-read doctrine for Claude OpenCode and native Manager forks: keep the existing job and shape Brief launch obligations, reusable allocator address (`oc.sh ask allocator`), and auto RING rule, adapting tool spelling in place; held-back reads remain separate from the first message.,
# ]
def launch_doctrine(*, sid: str, session: str, title: str, forklift: bool, bell: str,
                    runtime: str = "claude") -> str:
    """The one launch doctrine with runtime wording adapted by _native; launch scope and auto RING remain unchanged."""
    ring = (
        "\n\n**Your RING line, when you launched exactly one quick program: does your report wake the Manager now?** "
        "A ring wakes the Manager, which then reads its whole conversation again, so ring at your own end only when "
        "your report is worth that now. Write `RING: NOW` when it holds something Dan should hear before the program "
        "finishes: a question or a decision only he can give; your answer to something he asked (his \"I could have "
        "sworn …\" answered \"the option never existed\"); a finding that changes what he does next or that he can use "
        "at once (the delete he asked for already exists behind press-and-hold); a restart, cost or action he will "
        "owe; a surprise (a narrower scope, another route, a launch that nearly did not happen). Write `RING: AT END` "
        "for a routine launch, whose report records what was asked and how you seeded it and can wait for the "
        "program's result: the call then rings once, when the program stops, with your final message above the "
        "program's. When unsure, ring now. It is the last line of your report, and so of your final message, alone "
        "and in exactly this form: `RING: NOW · ‹why, a few words›` or `RING: AT END · ‹why, a few words›`. With "
        "nothing launched, a full program, or two or more programs, the call rings when you finish whatever it says; "
        "a missing or malformed line rings now."
        if bell == "auto" else "")
    return _native(
        f"""**Launch doctrine: for each program you launch.** You launch for the Manager, one program at a time, by ⚡ QUICK PROGRAM [ap:XUWU84] *For the Manager* (in this group): a quick program, or a full one only when Dan's words ask for one. A full program starts job-seeded, launched like a quick one: you write its job and run `oc.sh quick --full`; its Conductor reads the Toolkit and writes the whole StageConfiguration. You write no StageConfiguration, SkyView or seed of your own and read no seeding page. Reuse doctrine and material already read, not live overlap observations. The other reads in this group are a Manager's preparatory checks, run fresh as you started: don't run them again except where this says to. Items not gathered, or meters reading stale, are how network or host trouble shows. Residue and the Board are as this conversation holds them.

Before each launch, do the allocator's seed step from these reads: write the *Allocator seed advice* block, the cast and the lines into the job, quick or full, choosing each seat (the Conductor and the worker too) from the seat ladders' rungs the posture leaves open; `oc.sh quick` prints the same check at launch. When unsure, you may ask the allocator (`oc.sh ask allocator --when-idle 300 --max 540`; its status is on the `Allocator:` line of `oc.sh managers`, in this group); you never have to. A full program's launch writes its own entry on the status page [ap:153CP4]; a quick one gets an entry only through the queue flags. Dan's words on priority, speed, cost or care go in `--queue-note-file Q` (his words, quoted), with `--queue-class`, `--queue-care` or `--queue-hold-file H` as he gave them; none is required, and a full launch with no note only warns. A real blocker means do not launch that program: say why in your report. Minor issues and soft signals are not a launch gate; mention them in your final message.

You write each program's job file, and for a full program whose shape Dan spoke about, its shape Brief file; the launch writes everything else under this session's Dock, the one this conversation captures into, with that session's number (it is {session} by the shared stamp; where they differ, the Dock this conversation uses and its number win). A job carries the template's `## Readings` block (readings that are the Manager's or the fork's, not Dan's): every reading of his words, default or choice, the Manager's or yours, that the job rests on, one line each and attributed, so none of them reaches the program as his. **The shape Brief:** when Dan said anything about how a full program should be shaped (pieces, models and levels, audits and their bar, chain or round numbers, a stop such as "show me the shape first", a piece he wants or does not want), write it beside the job and pass it with `--brief-file`: a first line `Written by ‹your session id› (fork of Manager-Session-NNN), for the Conductor only.`, then `## Dan's words on the shape (verbatim)`, each line his words exactly, quoted, with its session and time, then `## Readings (the fork's, not Dan's)`, one line each. Quote him; never put his words into Toolkit terms in their place (a reading may sit beside them); add no support piece he did not name. *📖 Program words* in your system prompt is for recognising his words, not translating them. The shape never goes into the job: workers read the job, only the Conductor reads the Brief. An obligation on workers that he stated (scope, writes, "halt before merge") also stays in the job's *May change*. No shape words: no Brief. New Anchor Points beyond those records are allowed, slightly discouraged but encouraged when of clear value: only local Anchor Points in this session's Dock. Each opens with `{fork_receipt_stub(title, sid, forklift)}` so curation picks it up; your result lists them. Edit no other existing Anchor Point: your writes remain your programs' own records (the launch commands write the status-page entries). Residue, curation, other steering and the Board stay the primary Manager's.

Launch each program once, in the foreground: write its job file (and any shape Brief file) and launch it in one Bash call (quoted heredocs into `/mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/jobs/quick-‹slug›.md` and, for a Brief, `…/jobs/brief-‹slug›.md`, then the launch on those files): `oc.sh quick … --parent "‹that Dock›" --session ‹its number› --row ‹CODE› --title-file T --authority-file A --purpose-file P [--queue-note-file Q]`, and for a full program `oc.sh quick --full …` with `[--brief-file B]`, no `--route` and no worker flags (Bash `timeout` 300000; --row is the job's codebook row, e.g. RESEARCH.measure or IMPL.primary, every code in this group). A good Purpose says for Dan what the program is for, why he wants it, his words where they carry it and what he said he would do with the result: one paragraph, two at most. Write that paragraph once into the Purpose file and repeat it in your report immediately after its `Worker:` line, one per program you launched. Skip QUICK PROGRAM's background launch and its doorbell step: you answer no one, and the Manager's call is the doorbell. `oc.sh quick` writes each program's card and no Board row; the Manager adds a full program's Board row from your report. Write nothing to the Board, Residue or .oc_config.json. If a decision only Dan can make is missing, stop before that launch and ask it in your final message, with your recommendation; if a launch is refused or its outcome is uncertain, report it and never run it again. **Stay available to a full program's Conductor:** its root note records your session, and it may ask you once, early, what Dan meant, with its draft shape. Answer from your own copy of the conversation, one line per question: `Q1 · Dan: "…" (Manager-Session-NNN, ~HH:MM)` for his words, `Q1 · the fork's reading: …` for yours, `Q1 · not settled: Dan's` when neither covers it; then say whether the draft shape contradicts anything Dan said, and where. Never answer for what was said after your copy ends: that is the Manager's.

In your report, each program you launched has its `- created` line and, below the `For the human →` line, its root, its job (and shape Brief), the worker and Conductor ids and the launch line; then every other Anchor Point you created, minor issues and the choices you made. The human file says what you launched or why you did not, the choices you made for Dan, your answer to anything he asked and anything he must decide.""" + ring, runtime, tools=False)


# @beacon[
#   id=oc-seat@manager_fork_prompt,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Every Manager fork's first message and inherited-read menu leads reading plans straight to tools and closes through structured seat report fields committed before the one-way receipt. Preserve identity routing launch authority native wording and the final receipt-first human account.,
# ]
def manager_fork_prompt(*, sid: str, manager: str, session: str, model: str, effort: str, cwd: str,
                        title: str, tool_use_id: str, forklift: bool, bell: str, runtime: str = "claude",
                        receipt: str | None = None) -> str:
    """One text for every Manager fork, including native tool and advisory wording. No socket or job is passed: the fork's
    assignment is the conversation up to its creating call, named by title and tool_use id. Its result lives in one
    local AP; `receipt` is that AP when the call pre-created it (fork_receipt): seat report appends below its stub
    rather than replacing it; None keeps create-your-own. The fork decides as it goes: do the job, run a boom, steer,
    follow up, or launch zero, one or several quick programs (a full program on Dan's words only), after reading its
    launch group, whose Launch doctrine (launch_doctrine) holds what a launch obliges. `forklift` (the call's hint)
    keeps today's labels and asks for both held-back groups in the first batch; nothing else.
    Seat report commits typed identity, routing, ring choice and program dispositions before capturing the human
    child and rendering the receipt one-way. The final message leads with the AP-ID and carries the account for
    the Manager, not operational parser input; a fork boom keeps its own byte-exact output. Helpers try
    Go, Ollama, Command Code and Open Design by room left at start; only OpenRouter and later steps are outage fallbacks.
    The company-facing exception stays.
    This overrides the socket clauses; the reader-keyed FORK prefix stays unchanged. The starters append the
    `always` group (the quick worker's rules) and the held-back menu after this text, so every sentence the readers
    key on stays first and the packet is never respelled."""
    bell = {
        "auto": "It runs on in the Manager's background as its doorbell: when you finish, it rings the Manager and "
                "prints your final message, with every launch line if you launched programs; for the one quick "
                "program you launch, your RING line (the launch doctrine) may make it ring once instead, when that "
                "program stops.",
        "launch": "It runs on in the Manager's background as its doorbell: when you finish, it rings the Manager and "
                  "prints your final message, with every launch line if you launched programs.",
        "program": "It runs on in the Manager's background as its doorbell: when you finish, it rings the Manager and "
                   "prints your final message; if you launched exactly one quick program, it waits for that "
                   "program's stop and rings once then, printing your final message with the program's.",
        "none": "It has returned, ringing nothing: the Manager reads your final message when it looks.",
        "foreground": "It has returned; the Manager rings its own doorbell on you.",
    }[bell]
    call = "--fork-self --forklift" if forklift else "--fork-self"
    head = (f"You are a FORK (session {sid}) of {manager}, the Claude Manager conversation of Manager-Session-"
            f"{session}, copied just after the call that started you. You are a fork of the Manager, doing one job for it. Everything above "
            "is that conversation, what Dan said and what the Manager read and did, and you hold it as your own. "
            "One difference survives the copy: Dan's own messages are his words, and what the Manager wrote about what "
            "he said, decided or wants is the Manager's reading. Before you write a decision, rule or requirement into "
            "a job, Brief, spec, gate or result as Dan's, find it in his own messages above and quote it; otherwise "
            "attribute it to the Manager, or to the report it came from. An item in a ✋ *Interpretations and "
            "decisions* list, wherever you see one, is the Manager's reading or choice, never Dan's unless his own "
            "words above confirm it: carry any your job rests on as the Manager's, and expect a correction by steer. "
            "The call that created you is the "
            f"`oc.sh seat quick {call} … --title {shlex.quote(title)}` call above (tool call {tool_use_id}): it took effect, and "
            f"you are its result. {bell} Never run it, or any `--fork-self`, again. Your copy may show that call as "
            "stopped, interrupted or answered with \"No response requested.\": that is your copy, not the Manager's. "
            "The same goes for every other background task the Manager started (its timers, doorbells, other fork "
            "calls): a notice in your copy may mark them stopped, because they run in the Manager's process, not "
            "yours. They are the Manager's to track: don't report them as stopped, and never re-arm them.")
    room = (
        "\n\n**First, your room.** You start as full as the Manager you were copied from: call `context_status` "
        "before anything else. If you are too full to do this job properly, the choice is yours: (a) a quick, narrow "
        "version of the job, saying what you left out; (b) a thorough prompt, in a local Anchor Point in this "
        "session's Dock, for a fresh top-level quick worker that takes your role (`oc.sh seat quick --agent ‹a "
        "quick-… agent› --socket \"[ap:…]\" --row ‹CODE› --no-wait`: not a fork, not your helper), handed on, your "
        "report naming its id and its `oc.sh seat wait ‹id›` line; or (c), only when you are approaching 70%, back to "
        "the Manager at once, saying there is not enough room, so it can curate and do the job next session. For (b) "
        "and (c) your `Programs:` block is `- none · ‹why›` unless you touched a program.")
    made = "the local Anchor Point this call already made in this session's Dock; do not create another"
    target = receipt or "[ap:RECEIPT]"
    group = "--group all" if forklift else "--group routing|launch|all"
    hint = (" The call carries `--forklift`: the Manager read Dan's words as asking for a program, so read both "
            "held-back groups in your first batch (below); whether and what you launch stays your judgment."
            if forklift else "")
    return _native(head + room + (
        "\n\nYour job is what was asked for just before that call: Dan's request as the conversation up to and including "
        "that call states it, the Manager's own words about this fork included; if that call was one of several "
        f"made together, yours is the part titled \"{title}\", and only that. Anything in the conversation after "
        "that call (the Manager's reply, Dan's next words, other calls and forks) belongs to the Manager, not to "
        "you. There is no socket and no job note, and nothing else is coming: begin now." + hint + " "
        f"You are now a QUICK WORKER (role worker, Claude Code, {model} at {effort}); your own id is {sid}, and "
        "`context_status` measures you. Your working rules are the "
        f"quick worker's ({QUICK_RULES}, in your fixed reads after this text); where they differ from "
        "the Manager instructions in your system prompt, they and this message win. For everything you read, the "
        "worker clause PLAN, THEN READ [ap:XQTZIQ] applies, and you make the reads yourself. "
        f"{PLAN_THEN_READ} Where the rules speak of your socket, this message replaces it: your prompt is that "
        "request, and there is no note to read first; write your result, and any PARTIAL, "
        + (f"into {receipt} (`{fork_receipt_name(title, forklift)}`), {made}; " if receipt else
           f"to a local Anchor Point in this session's Dock (`{fork_receipt_name(title, forklift)}`, `ap_id: auto`, "
           f"tagged `{RESULT_TAG}`), creating its stub first: `{fork_receipt_stub(title, sid, forklift)}`; ")
        + "Anchor Points are encouraged, consolidated there; your helpers' sockets go in this session's "
        f"Dock, the one this conversation captures into (its number is {session} by the shared stamp; where they "
        "differ, the Dock this conversation uses and its number win). None of the Manager's duties are yours: "
        "you do not talk to Dan, create no session Dock or sub-session, edit no Residue, Board or .oc_config.json, "
        "and curate and hand off nothing. A reading plan is commentary, not a final answer: make its tool calls "
        "in the same turn and keep working through the report below. Do not end a turn just to announce a plan.\n\n"
        "**What this fork may turn into.** Your job is Dan's request, on its topic. Programs are how such work is "
        "carried, and which ones is yours to decide. You may answer it yourself; find the programs the topic belongs "
        "to and ask them, tell them, follow up with them or resume them; or start one or more quick programs, after "
        "your launch reads (a full program only when his words ask for one). Programs his request names come first: "
        "a program he named takes the request as its follow-up, exactly as ⚡ QUICK PROGRAM's *Follow-ups* says. A "
        "program you chose is offered it, and may decline. With a live Conductor, run `oc.sh ask \"[ap:PROG]\" --max "
        f"540 --when-idle 300` with the text `Offer from fork {sid} (Manager-Session-{session}): Dan did not name your "
        "program; I chose it for his request below. Reply TAKE and I record it as your follow-up, or DECLINE: ‹your "
        "reason›.`, then Dan's words verbatim. On TAKE, write its `↪ Follow-up` child with the line `Chosen by fork "
        f"{sid}; taken by Conductor -NNN (Q&A [ap:…])`, then the steer. On DECLINE, or no answer within the wait, the "
        "request stays yours: a new quick program, another program that fits, or back to the Manager with what you "
        "tried and the reason. With no live Conductor there is no offer. A sealed program reopens only on Dan's words "
        "while its root is live; once archived, a new quick program names it as reading. PROGRAM ENGAGEMENT "
        "[ap:FWSV8B], in your routing reads, gives the guidelines for all of this, and they are guidelines. "
        "Whatever you do, the "
        "`Programs:` lines of your report name every program you engaged, resumed, created or were declined by, or "
        "say `none`. Beyond that request you steer, wait on, seal, resume, cancel or restart nothing.\n\n"
        "**Your reads.** The quick worker's rules follow this text. The call also gathers two groups of reads as you "
        "start and saves each as a file, listed in the table after the rules: *routing* (🚦 PARALLEL PROGRAMS "
        "[ap:8TRTVQ] and its two program views, `oc.sh view --running --records` and `oc.sh view --recent 30 "
        "--records`, fresh as you started, and PROGRAM ENGAGEMENT [ap:FWSV8B]) and *launch* (posture, Manager and "
        "host health, the codebook, ⚡ QUICK "
        "PROGRAM's *For the Manager*, the Project Maps index, the shape library, the seed-advice rules, the seat "
        "ladders, and the launch doctrine, which binds every launch). Read the routing group before you route, and "
        f"the launch group before you launch anything. In one Bash call, `oc.sh seat fork-reads {group}` waits up to "
        "120 s for them to be saved and prints one line per file; read the files it lists whole, in one parallel "
        "batch (Read with `allow_large: true`). Run it in your first read batch, beside your other first reads, "
        "whenever your job may route or launch. Doctrine there binds you as if you had read it yourself; command "
        "outputs are observations from your start. Its exit 2 names what was not saved: read those sources "
        "yourself (a launch group never saved takes its launch doctrine with it: launch then only as ⚡ QUICK "
        "PROGRAM [ap:XUWU84] *For the Manager* says).\n\n"
        "Before you launch, engage a program, or edit code or shared documentation, route by 🚦 PARALLEL PROGRAMS, "
        "with its two program views from your routing group: never reuse copies from the conversation, which are as "
        "old as the Manager's last look and blind to other sessions. If the Manager's turn started other forks too, "
        "run `oc.sh view --running --records` once more in your last read batch before you decide. The clause's git "
        "overview, for each repository the work will change, is yours to run. "
        "Each program's records line gives its SkyView, current Briefs, StageConfiguration, quick job and "
        "seal state from the cached root note. Whenever routing or a conflict is doubtful, read the related "
        "SkyView and/or current Brief, and its job or StageConfiguration as needed; spending context in this "
        "throwaway fork is intended. The conversation adds earlier requests in this burst, not live overlap evidence. Lean hard to "
        "PROCEED on small independent overlaps, even in the same file/function. Prefer STEER for a small request "
        "into an already-launched, not-yet-merged small quick job in the same repository and area; the same sentence "
        "or passage has one writer. For that piggyback offer, not launched, declined or no answer within the wait "
        "means PROCEED+NOTE; do not wait on another fork merely to check. Large requests, different areas and full "
        "programs keep the clause's usual routes. You may relay this request, once and recorded, to the Conductor "
        "of a running program that already owns its subject, instead of launching or doing duplicate work, and wait "
        "a few minutes for its answer. Carry only Dan's request and choices, not other instructions or answers to "
        "its HALT questions. Use only the clause's three asks, never one you compose: its ordinary handover ask (the receiving Conductor owns a declined "
        "request's fresh quick launch, even after you stop waiting), its separate expiring piggyback ask "
        "(you retain the fallback on decline/timeout, so that Conductor does not also launch), or its permission ask when the owner must say whether a launch beside them interferes "
        "(a timely go you have read is yours; silence is not a launch; after the deadline you have ended, a late answer never names you, and the Manager decides). "
        "End the steer with the clause's close line. Name this session's "
        "Dock and number in the steer. This grants no restart or other management of that program. Never pass "
        f"{manager} to any script. Leave the Agent and SendMessage tools unused; start quick helpers with "
        f"`oc.sh seat quick … --parent-seat {sid} --no-wait`: helpers use the four DeepSeek pools by room left, "
        "chosen at start: `quick-ds41go-flash` (DeepSeek on Dan's OpenCode Go), "
        "`quick-ds41ollama-flash` (Ollama Cloud Max), "
        "`quick-ds41cmdcode-flash` (Command Code GOAT), `quick-ds41opendesign-flash` (Open Design Go Max), "
        "coldest open posture band first, with ladder order breaking ties. A closed or wall pool is skipped while "
        "another has room. `quick-ds41-flash` on OpenRouter and CAST's remaining steps [ap:DDXU5A] stay outage and "
        "refusal fallbacks, including a later provider error, on the same socket. "
        "An agent name alone does not pin a pool: fixed-pool starts, including live proofs and tests, pass "
        "`--model`; a program can close the other DeepSeek families through its allocator line. "
        "This applies to quick helpers and seat helpers in every program, quick job, fork, forklift and Manager-direct job; "
        "`quick-haiku55-high` is the exception for restricted/company-facing programs (e.g. rule:no_chinese, "
        "where no Chinese model may run there), and Dan may change the default or name a "
        f"different helper for a particular program. {cwd} is not your project: use absolute paths in "
        "the repository the request names.\n\n"
        "**Your report.** Write structured JSON for `oc.sh seat report --report-json`, never a prose routing "
        "template. Its required fields are "
        f"`fork_session: {sid}`, `manager_session_id: {manager}`, "
        f"`manager_session_num: {int(parse_session_id(session)[0])}`, "
        f"`manager_session_sub: {json.dumps(parse_session_id(session)[1] or '')}`, "
        f"`fork_kind: {'forklift' if forklift else 'quick_fork'}`, and `route_kind` from "
        "`steered|waiting|ask_dan|launched|boom|done`. Use `launched` when you launched a program, `boom` for "
        "a boom-only answer, otherwise the actual disposition. Put the clause's route comparison and the outcome "
        "(done, partial or failed), evidence, files, commits and anything the Manager must decide or do into "
        "`route_summary` (or a literal narrative file passed as `--report-file` when no summary is set). "
        "For each program you engaged, resumed, created or were declined by, add a `programs` item with "
        "`program_ap`, `disposition` (`engaged|resumed|created|declined|none`) and `note`: its phrase, the "
        "Purpose paragraph you gave each launch, its job and shape Brief, worker and Conductor ids, launch line, "
        "Q&A or steer links, and any declined reason and what you did instead. With no program, record one "
        "`{disposition: none, program_ap: null, note: why no program was needed}` item. Record a pending "
        "steered handover in `pending_program_ap` and `pending_reason`, not a parenthesized prose hint. "
        "For one quick program, commit `ring_mode: now|at_end` and `ring_reason` according to the launch "
        "doctrine's choice; its displayed RING line is only a one-way mirror of those fields. A final-message "
        "line never sets the doorbell: without a committed row it returns needs attention with no ring. "
        "The separate human file is short and stands alone: what you did or found, each program you created "
        "by its phrase, and anything Dan must decide. "
        "In one Bash call, write the title, human and JSON UTF-8 files in project scratch and run "
        f'`oc.sh seat report --receipt "{target}" --title-file ‹title file› '
        '--human-file ‹human file› --report-json ‹JSON file›`. The command commits SQLite FIRST, captures the one '
        "`🗣️ For the human` child titled for this fork (`prog-human`, `ap_id: auto`, no `Created by` line), "
        "commits its AP-ID, adds its `Full record →` backlink, and appends the rendered receipt below the stub. "
        "It prints a two-line receipt naming the human child's AP-ID, not the report body. End with the "
        "receipt's AP-ID first, then your account with `For the human → [ap:…]` filled in, under 20,000 "
        "characters. The doorbell prints that message; the Manager quotes and links the child to Dan. "
        "A fork boom appends each boom's own final output to the receipt byte for byte "
        "(`node.append_note` with `text_file`) and writes no human child: it finishes with the same structured "
        "command and `--no-human` in place of the human file, so its rendered report lands below that output."), runtime)


# @beacon[
#   id=oc-seat@fork_first_message,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Assembles a fork's first message: the one text, then the always group whole (the quick worker's rules), then the menu of held-back reads (item · group · size cap · the file its group is saved to). Sent at once: the starters never wait for the routing and launch gather.,
# ]
def fork_first_message(prompt: str, first: "oc_fork_packet.Packet", fork: str) -> str:
    """The text, the `always` group's frame, and the held-back menu (oc_fork_packet.menu), in that order."""
    return "\n\n".join([
        prompt, first.parts.get("always") or first.text,
        "===== HELD-BACK READS · gathered as you start, saved by group · `oc.sh seat fork-reads` lists them =====\n"
        + oc_fork_packet.menu(fork) + "\n===== END OF HELD-BACK READS ====="])


def fork_call_refusal(why: str, *, forklift: bool = False) -> SystemExit:
    """A refusal of the one call before any fork: Nothing started, and the fallback chain (UnitSpec [ap:MAUHDF] §6.3)."""
    return SystemExit(f"❌ --fork-self (the one call): {why}. Nothing started. Tell Dan in a line and fall back: a fresh "
                      "quick worker with the context written into its socket"
                      + (", or launch the program yourself" if forklift else "") + ". A manager-quick or native "
                      "subagent shares the Manager's environment but not its conversation: it starts a fresh quick "
                      "worker (--agent quick-…) or reports in its socket.")


def _shell_words(command: str) -> list[str] | None:
    """Shell words, preserving quoted titles and splitting punctuation; an unsplittable command never matches."""
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    try:
        return list(lexer)
    except ValueError:
        return None


def _entry_time(entry) -> float | None:
    """A transcript entry's `timestamp` (ISO 8601) in epoch seconds; None when it has none that parses."""
    stamp = entry.get("timestamp") if isinstance(entry, dict) else None
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp() if isinstance(stamp, str) else None
    except ValueError:
        return None


def _fork_call_blocks(path: Path, oldest: float, *, main_chain: bool = True,
                      needle: str = "--fork-self") -> tuple[list[tuple[dict, dict]], bool, bool]:
    """Bash calls whose command holds `needle` (`--fork-self`; a Conductor's door: `--self`) in one transcript tail,
    oldest first → ([(entry, block)], any assistant tool_use,
    any Agent/Task tool_use). Only `assistant` entries count; main_chain skips isSidechain, while a subagent file's
    guard reads every assistant entry. Agent/Task prompts and request blobs never prove a call; TaskStop never trips
    the subagent-layout check. Widen until past `oldest` or the whole file. OSError propagates to P2's named refusal."""
    size = path.stat().st_size
    calls, seen, subagent = [], False, False
    for window in FORK_TAIL_WINDOWS:
        start = max(0, size - window)
        with path.open("rb") as f:
            f.seek(start)
            lines = f.read(size - start).split(b"\n")
        entries = []
        for raw in lines[1:] if start else lines:   # a window's first line may be cut
            try:
                entries.append(json.loads(raw))
            except ValueError:
                continue   # blank, or a line still being written
        calls, seen, subagent = [], False, False
        for entry in entries:
            if not isinstance(entry, dict) or entry.get("type") != "assistant" \
                    or (main_chain and entry.get("isSidechain") is True):
                continue
            message = entry.get("message") if isinstance(entry.get("message"), dict) else {}
            content = message.get("content")
            for block in content if isinstance(content, list) else []:
                if not isinstance(block, dict) or block.get("type") != "tool_use":
                    continue
                seen = True
                subagent |= block.get("name") in ("Agent", "Task")
                command = block["input"].get("command") if isinstance(block.get("input"), dict) else None
                if block.get("name") == "Bash" and isinstance(command, str) and needle in command:
                    calls.append((entry, block))
        first = next((t for t in map(_entry_time, entries) if t is not None), None)
        if not start or (seen and first is not None and first < oldest):
            break
    return calls, seen, subagent


# @beacon[
#   id=oc-seat@manager_fork_call,
#   slice_labels=opc-claude-seats,opc-fork-lane,
#   kind=ast,
#   comment=Self-fork invocation matcher for Manager and Conductor doors. Neon Manager forks pass a host-bound native_witness (exact CommandLine check only, no transcript scan or age rule); Claude forks scan the caller's JSONL transcript tail (1/8/64 MiB), poll 0.25 s up to 120 s (FORK_CALL_WAIT_S), drop entries older than 600 s (FORK_CALL_MAX_AGE_S), settle matches older than 2 s for 5 s, skip labels.fork_call via claimed_fork_calls, and inspect subagents jsonl files.,
# ]
def manager_fork_call(transcript: str | None, title: str, *, forklift: bool = False, budget: float = FORK_CALL_WAIT_S,
                      sleep: Callable = time.sleep, clock: Callable = time.monotonic,
                      claimed: Callable[[], set] | None = None, now: float | None = None,
                      door: "ForkCallDoor | None" = None, native_witness: dict | None = None) -> tuple[str, str, bool]:
    """The Manager's own call that started this process → (its entry's uuid, its tool_use id, whether it runs in the
    background). Match shell words for --fork-self, this exact title and kind; skip claimed calls (re-read claimed()
    for each unclaimed-looking match) and entries older than FORK_CALL_MAX_AGE_S before wall-time `now`. Old/undated
    matches settle up to FORK_CALL_SETTLE_S within the monotonic budget before the subagent guard. A newer or
    incomparable matching subagent call, a missing subagents folder after Agent/Task, or any OSError refuses loudly.
    Polled until found or `budget`; raises SystemExit (Nothing started, the fallback chain). `door` proves another
    door's call the same way (a Conductor's fork --self: conductor_fork_door), in its own words; None is the
    Manager's, unchanged. A supplied native_witness is the Host's already-bound
    current invocation; only its immutable original CommandLine is matched, with no transcript search or age rule."""
    if door is None:
        def title_words(words: list[str]) -> bool:
            return ("--fork-self" in words and ("--forklift" in words) == forklift and
                    (f"--title={title}" in words or any(a == "--title" and b == title
                                                       for a, b in zip(words, words[1:]))))
        door = ForkCallDoor("Manager", "--fork-self", title_words, "`--fork-self` and exactly this title and kind",
                            lambda why: fork_call_refusal(why, forklift=forklift),
                            "a manager-quick or native subagent's call lives in its own transcript")
    who, refuse = door.who, door.refuse
    if native_witness is not None:
        original = native_witness.get("original_args") or {}
        words = _shell_words(original.get("CommandLine", ""))
        if not words or not door.matches(words):
            raise refuse("the bound native invocation's original shell words do not hold " + door.wanted)
        generation = native_witness["generation"]
        call = f"generation-{generation}:{native_witness['tool_call_id']}"
        return native_witness["native_session_id"], call, True

    def matches(block: dict) -> bool:
        words = _shell_words(block["input"]["command"])
        return bool(words and door.matches(words))

    try:
        path = Path(transcript) if transcript else None
        if path is None or not path.is_file():
            raise refuse(f"the {who}'s transcript is not on disk ({transcript or 'no path on its host record'})")
        now = time.time() if now is None else now
        oldest = now - FORK_CALL_MAX_AGE_S
        taken: set = set()
        t0, settle_until = clock(), None
        while True:
            calls, seen, subagent = _fork_call_blocks(path, oldest, needle=door.needle)
            if not seen:
                raise refuse(f"the {who}'s transcript is not in the form this script reads (its tail holds no "
                             "main-chain assistant tool call)")
            found = [(entry, block) for entry, block in calls if block.get("id") and matches(block)
                     and ((stamp := _entry_time(entry)) is None or stamp >= oldest)]
            if claimed is not None and any(block["id"] not in taken for _, block in found):
                taken |= set(claimed())
            found = [m for m in found if m[1]["id"] not in taken]
            elapsed = clock() - t0
            if found:
                entry, block = found[-1]
                stamp = _entry_time(entry)
                fresh = stamp is not None and now - stamp <= FORK_CALL_SETTLE_AFTER_S
                if not fresh and settle_until is None:
                    settle_until = min(budget, elapsed + FORK_CALL_SETTLE_S)
                if fresh or elapsed >= settle_until:
                    subdir = path.with_suffix("") / "subagents"
                    try:
                        subpaths = sorted(p for p in subdir.iterdir() if p.name.endswith(".jsonl"))
                    except FileNotFoundError:
                        if subagent:
                            raise refuse("the subagent transcripts are not where this script reads them") from None
                        subpaths = []
                    for subpath in subpaths:
                        for subentry, subblock in _fork_call_blocks(subpath, oldest, main_chain=False,
                                                                    needle=door.needle)[0]:
                            if matches(subblock):
                                substamp = _entry_time(subentry)
                                if stamp is None or substamp is None or substamp > stamp:
                                    raise refuse(f"a subagent of this {who} made this call (its own transcript holds "
                                                 f"it); a subagent's call never forks the {who}")
                    return str(entry.get("uuid") or ""), str(block["id"]), block["input"].get("run_in_background") is True
            if elapsed >= budget:
                raise refuse(f"no Bash call holding {door.wanted} is in the {who}'s "
                             f"own main chain after {budget:.0f}s ({door.subagents}; a call that already made a fork, "
                             "or one from before this call, is not its proof)")
            sleep(min(FORK_CALL_POLL_S, max(0.0, budget - elapsed)))
    except OSError as e:
        raise refuse(f"the {who}'s transcript could not be read ({e})") from None


class ForkCallDoor(NamedTuple):
    """What manager_fork_call proves for one door, in its words: `who` calls (Manager, Conductor), `needle` a command
    must hold to be read at all, `matches` its shell words, `wanted` names that call in the not-found refusal, `refuse`
    makes the refusal (Nothing started and the door's fallback), `subagents` says where a subagent's call lives."""
    who: str
    needle: str
    matches: Callable[[list[str]], bool]
    wanted: str
    refuse: Callable[[str], SystemExit]
    subagents: str


def fork_rows(host) -> list[dict]:
    """The summaries every Manager-fork check reads: on a host that answers the questions, v1 `list window_days` over
    oc_claude.UNSENT_GRACE (the kept set, tombstones included, plus everything active since: [ap:BQKQDF] items 18 and
    46), which holds every busy fork, every unsent start the live count holds and every fork a call within the proof's
    age bound (FORK_CALL_MAX_AGE_S) made; an older host keeps today's default window."""
    if oc_backend.asks_questions(host):
        return list_all(host.call, window_days=(oc_claude.UNSENT_GRACE + 60) / 86400, summary=True)
    return list_all(host.call, summary=True)


# @beacon[
#   id=oc-seat@live_manager_forks,
#   slice_labels=opc-manager,opc-claude-seats,opc-fork-lane,
#   kind=ast,
#   comment=Count a Manager's live forks by ID prefix: cc- reads fork_rows and counts seat_busy or unsent starts within oc_claude.UNSENT_GRACE (3900 s) unless <sock>.failed-fork-inputs/<eid> releases an unsent failure; agy- uses parent selection and oc_agy.socket_occupied; ses_ delegates to oc_manager_fork.live_forks.,
# ]
def live_manager_forks(host, manager: str, rows: list[dict] | None = None) -> list[dict]:
    """The Manager's busy forks, plus unsent starts within oc_claude.UNSENT_GRACE. Summary rows retain the input and
    launch fields; if either is absent, read state for this Manager's forks only (`rows`: already listed, else
    fork_rows). A definite unsent failure's exact-id marker releases its slot; accepted input overrides that marker.
    Native OpenCode forks use their active/inbox/allocated-start facts; Antigravity uses its stored parent selector
    and existing occupancy projection, never Claude input-failure markers or another lifecycle rule."""
    if manager.startswith("agy-"):
        if rows is None:
            rows = oc_agy.select(host, "parent", manager)
        return [r for r in rows if (
            (r.get("forked_from") or (r.get("labels") or {}).get("forked_from")) == manager
            and (r.get("occupied") if "occupied" in r else oc_agy.socket_occupied(r)))]
    if manager.startswith("ses_"):
        from oc_manager_fork import live_forks
        return live_forks(manager, rows)
    if rows is None:
        rows = fork_rows(host)
    live, now = [], time.time()
    for r in rows:
        if not isinstance(r, dict) or r.get("forked_from") != manager:
            continue
        if not oc_backend.seat_busy(r) and ("last_input_uuid" not in r or "first_launched_at" not in r):
            r = {**r, **(host.call("state", execution_id=r["execution_id"]) or {})}
        if not r.get("last_input_uuid") and oc_claude._fork_input_failure(host, r["execution_id"]).is_file():
            if "last_input_uuid" not in r:
                r = {**r, **(host.call("state", execution_id=r["execution_id"]) or {})}
            if not r.get("last_input_uuid"):
                continue
        launched = r.get("first_launched_at")
        if oc_backend.seat_busy(r) or (not r.get("last_input_uuid") and isinstance(launched, (int, float))
                                       and now - launched < oc_claude.UNSENT_GRACE):
            live.append(r)
    return live


# @beacon[
#   id=oc-seat@fork_precheck,
#   slice_labels=opc-claude-seats,opc-fork-lane,
#   kind=ast,
#   comment=In-lock self-fork admission check (inside oc_backend.start_lock on Claude or oc_manager_fork.start_lock on Neon): enforces MAX_LIVE_MANAGER_FORKS (12) via live_manager_forks, populates informational Conductor beside forks (labels.fork_source=='conductor'), and scans rows for duplicate labels.fork_call.,
# ]
def fork_precheck(me: str, call: str, *, cap: int | None, beside: list | None = None) -> Callable:
    """The self-fork's admission check, run by oc_claude.start inside the seat start lock (so no burst passes it
    together): one read (fork_rows) for the base's live forks, at most `cap` of them (the Manager's door:
    MAX_LIVE_MANAGER_FORKS; None for a Conductor's, whose one-at-a-time is doctrine, §14), and one fork per call (the
    proved call's tool id as a fork_call label). `beside` (a Conductor's door) is filled from the same read with the
    base's live Conductor forks, so two calls seconds apart cannot both miss each other; listing them never refuses.
    Raises SystemExit, Nothing started. Native agy callers use the same check over the stored parent selector,
    inside their existing per-Manager start and claim lock."""
    def precheck(h) -> None:
        """Inside the start lock: one read (fork_rows) for live forks and one fork per call."""
        rows = oc_agy.select(h, "parent", me) if me.startswith("agy-") else fork_rows(h)
        if beside is not None:   # §6: the door only tells the base and the new fork
            try:
                beside[:] = [r for r in live_manager_forks(h, me, rows)
                             if (r.get("labels") or {}).get("fork_source") == "conductor"]
            except oc_backend.SeatError as e:
                print(f"⚠️  this Conductor's live forks could not be listed ({str(e).splitlines()[0][:160]}); "
                      "forking anyway", flush=True)
        if cap is not None:
            live = live_manager_forks(h, me, rows)
            if len(live) >= cap:
                lines = "\n".join(f"   {r.get('execution_id')} · {((r.get('labels') or {}).get('title') or '')[:80]}"
                                  for r in live)
                raise SystemExit(f"❌ {len(live)} forks of this Manager are still live (at most {cap}):\n"
                                 f"{lines}\n   Wait for one, or use a fresh quick worker (--agent quick-…). Nothing started.")
        made = [r for r in rows if isinstance(r, dict) and (r.get("labels") or {}).get("fork_call") == call]
        if made:
            raise SystemExit(f"❌ this call already made a fork: {made[0].get('execution_id')} (tool call {call}); one "
                             "call makes one fork. Nothing started.")
    return precheck


def claimed_fork_calls(host) -> set:
    """The tool ids that already made a fork, from native metadata or the Claude host's labels (fork_rows: every fork a
    call young enough to be a proof can have made)."""
    if host is None:
        return {str(s["metadata"]["fork_call"]) for s in oc_sessions()
                if (s.get("metadata") or {}).get("fork_call")}
    return {str(r["labels"]["fork_call"]) for r in fork_rows(host)
            if isinstance(r, dict) and isinstance(r.get("labels"), dict) and r["labels"].get("fork_call")}


# @beacon[
#   id=oc-seat@start_manager_fork,
#   slice_labels=opc-claude-seats,opc-manager,opc-fork-lane,
#   kind=ast,
#   comment=Manager self-fork router across Neon (_start_manager_fork_agy), OpenCode (oc_manager_fork.start), and Claude: on Claude proves the call via manager_fork_call (transcript scan), passes fork_precheck(cap=MAX_LIVE_MANAGER_FORKS) into oc_claude.start with role='worker', CC_CONTEXT_BINDING, and immutable labels (fork_source='manager', fork_call, fork_entry), and saves fork packets and pre-created receipt AP.,
# ]
def start_manager_fork(*, title: str, forklift: bool = False, doorbell: str | None = None,
                       variant: str | None = None, environ: dict | None = None,
                       allow_high_context: bool = False, model: str | None = None,
                       row: str | None = None, login: str | None = None,
                       allow_gpt62: bool = False) -> "ManagerFork":
    """Fork the calling Manager into a quick fork worker (or, `forklift`, a forklift), printed as soon as the
    host has registered it. The Manager is found from this process's own environment (CC_CONTEXT_EXECUTION_ID, set by
    the host for that conversation's process tree), so its id is never typed; CC_CONTEXT_BINDING proves to the host
    that the call comes from inside it. Prove this title/kind call, check room (check_fork_room; allow_high_context
    forks past it with one line), and pass the live-count/claim precheck into oc_claude.start's lock. No socket or job text; Unit 2's note uses the conversation as the job. The one
    Workflowy write is the fork's result AP (fork_receipt), made after the room check because the first message names
    it; a launch refused before the fork exists deletes it (drop_fork_receipt), an unknown outcome keeps it, and a
    failed pre-creation leaves the fork to create its own. Once the caller is proved a Manager its call begins the
    gather of the fork's held-back groups (routing, launch), bounded by FORK_PACKET_WAIT_S plus the gatherer's 2 s
    grace; the first message carries the always group and the menu and is sent at once, and the groups are saved,
    with the fork's Launch doctrine, when the gather lands (ManagerFork.saver, joined by cmd_quick before it exits).
    Inherit the Manager's model/level unless variant sets the fork's launch effort (native fork cache kept). A Claude
    fork's `model` (anthropic/M[#level], as `fork --base --model`) runs it on another model through the same native
    fork, level the Manager's unless #level or variant, with one cold-cache line (the cache is per model); anything
    but anthropic/*, or any model on an OpenCode Manager, is refused before the host is touched.
    login (parent/default/enrolled label) is local to a Claude self-fork; parent is the default.
    allow_gpt62 explicitly overrides Dan's model ruling for an OpenCode experiment fork only.
    Returns ManagerFork. Raises SystemExit, or oc_backend.SeatError (5 unknown launch outcome, 6 quota, 7 seat cap,
    8 no usable host). A pre-announcement exit 5 names the allocated id to inspect, never claims Nothing started;
    other pre-announcement refusals keep that line. No retry or existence lookup. The launch stamp (both runtimes):
    launcher oc_seat.fork_self, the forklift hint's oc_seat.forklift with FORKLIFT.seed_launch; `row` (--row) overrides.
    Native Neon shares this entry through its invocation-bound adapter, with advisory context and the existing fork engine."""
    env = os.environ if environ is None else environ
    if env.get("AGY_CONTEXT_EXECUTION_ID") and oc_doorbell.nearest_runtime(env) == "antigravity":
        return _start_manager_fork_agy(
            title=title, forklift=forklift, doorbell=doorbell, variant=variant, model=model, row=row,
            login=login, env=env)
    if env.get("OPENCODE_SESSION_ID") and (not env.get("CC_CONTEXT_EXECUTION_ID") or
                                          oc_doorbell.nearest_runtime(env) == "opencode"):
        if login is not None:
            raise SystemExit("❌ --login applies only to a Claude Manager's self-fork; OpenCode forks are unchanged. "
                             "Nothing started.")
        if model:
            raise SystemExit(f"❌ --model {model}: an OpenCode Manager's fork keeps the Manager's model (--variant still "
                             "sets its level); --model on --fork-self is for a Claude Code Manager. Nothing started.")
        from oc_manager_fork import start
        return start(title=title, forklift=forklift, doorbell=doorbell, variant=variant, environ=env,
                     seat=sys.modules[__name__], allow_high_context=allow_high_context,
                     **({"row": row} if row else {}), **({"allow_gpt62": True} if allow_gpt62 else {}))
    me, binding = env.get("CC_CONTEXT_EXECUTION_ID"), env.get("CC_CONTEXT_BINDING")
    if not me or not binding:
        raise SystemExit("❌ --fork-self runs only inside a Claude Code Manager's own turn or an OpenCode Manager's "
                         "own shell (no native calling-session environment). Anyone else starts a fresh quick worker "
                         "(--agent quick-…). Nothing started.")
    if model:
        try:
            provider = oc_backend.model_parts(model)["provider"]
        except oc_backend.SeatError as e:
            raise SystemExit(f"{e}. Nothing started.") from None
        if provider != "anthropic":
            raise SystemExit(f"❌ --model {model}: a Claude Manager's fork runs on Claude Code, which takes only "
                             "anthropic/* models (a native fork never changes runtime). Nothing started.")
    try:
        host = oc_claude.connect(env.get("CC_CONTEXT_HOST_SOCKET") or None)   # the host that owns this conversation
        if not oc_claude.host_manager_forks(host):
            raise oc_backend.SeatError("❌ this Claude host predates Manager forks (its health has no `manager_fork`): "
                                       "they activate at Dan's next guarded host restart. Nothing started.",
                                       oc_backend.EXIT_NO_HOST)
        record = host.call("state", execution_id=me)
    except oc_backend.SeatError as e:
        if "Nothing started" in str(e):
            raise
        raise oc_backend.SeatError(f"{e}\n   Nothing started.", e.exit_code) from None
    if record.get("role") != "Manager":
        raise SystemExit(f"❌ --fork-self works only from a Claude Manager: {me} is a {record.get('role')} session. A "
                         "fork never forks; a quick worker starts helpers with `oc.sh seat quick … --parent-seat` and "
                         "its own id. Nothing started.")
    pending = oc_fork_packet.begin()   # every group; only `always` goes into the first message
    now = oc_claude.current_settings(record)
    explicit_level = bool(model) and "#" in model
    try:
        choice = oc_backend.claude_launch_choice(model=model or f"anthropic/{now['model']}",
                                                 variant=variant or (None if explicit_level else now["effort"]))
    except oc_backend.SeatError as e:
        raise oc_backend.SeatError(f"{e}\n   Nothing started.", e.exit_code) from None
    try:
        entry, call, background = manager_fork_call(record.get("native_transcript_path_expected"), title,
                                                    claimed=lambda: claimed_fork_calls(host), forklift=forklift)
    except oc_backend.SeatError as e:
        raise oc_backend.SeatError(f"{e}\n   Nothing started.", e.exit_code) from None
    ctx = oc_claude.context_report(host, me, record)
    used = ctx.get("fraction_used") if ctx.get("ok") else None
    check_fork_room(used, allow_high_context=allow_high_context,
                    instead="a fork starts where the Manager stands and would have little room to work. Use a fresh "
                            "quick worker instead (`oc.sh seat quick --agent quick-opus55-xhigh --socket \"[ap:JOB]\" "
                            "--no-wait`), with the context it needs written into its socket")
    if not isinstance(used, (int, float)):
        print(f"⚠️  the Manager's context reading is unknown ({ctx.get('reason') or 'no reading'}); forking anyway",
              flush=True)

    precheck = fork_precheck(me, call, cap=MAX_LIVE_MANAGER_FORKS)

    from claude_headless.controls import compare_model
    if compare_model(choice["model"], now["model"]) != "match":
        size = ctx.get("occupancy_tokens") if ctx.get("ok") else None
        print(f"⚠️  --model {choice['model']} (the Manager runs {now['model']}): a cold cache, since the prompt cache is "
              "per model, so the fork's first call writes the Manager's whole conversation again"
              + (f" (~{size / 1000:.0f}K tokens)" if isinstance(size, int) else ""), flush=True)
    session = manager_session()
    kind = "🚜 forklift" if forklift else "⚡ quick fork worker"
    full_title = f"Manager-Session-{session} ▸ {kind} · {title}"
    stamp = manager_fork_stamp(forklift=forklift, row=row)
    eid = oc_claude.new_execution_id()
    started, savers = [], []
    receipt = fork_receipt(title=title, sid=eid, forklift=forklift, session=session)   # the prompt must name it
    bell = "none" if doorbell == "none" else "foreground" if not background else doorbell or DEFAULT_FORK_DOORBELL
    texts = {oc_fork_packet.LAUNCH_DOCTRINE: launch_doctrine(sid=eid, session=session, title=title,
                                                             forklift=forklift, bell=bell)}

    def announce(execution_id: str, _record: dict) -> None:
        started.append(execution_id)
        print(f"{'🚜 FORKLIFT' if forklift else '🍴 QUICK FORK WORKER'} {execution_id} · {choice['model_ref']} · {title}"
              + (f" · {'receipt' if forklift else 'result'} {receipt}" if receipt else ""), flush=True)
        savers.append(oc_fork_packet.save_when_ready(pending, execution_id, texts))

    first = oc_fork_packet.gather("always")
    prompt = fork_first_message(manager_fork_prompt(
        sid=eid, manager=me, session=session, model=choice["model"], effort=choice["effort"], cwd=record["cwd"],
        title=title, tool_use_id=call, forklift=forklift, bell=bell, receipt=receipt), first, eid)
    labels, provenance = vocab.claude(
        vocab.Start("manager_fork", stamp, quick=True, forked_from=me, fork_source="manager", fork_point="call",
                    fork_entry=entry, fork_call=call, fork_mode="background" if background else "foreground",
                    forklift=True if forklift else None, manager_session=session),
        title=full_title, composer="manager", variant=choice["effort"], model_ref=choice["model_ref"],
        result=receipt or None,   # oc_ask files the fork's own 💬 Q&As here (oc_managers.identity_of)
        fork_packet=first.label)
    try:
        with claude_hints():
            res = oc_claude.start(model=choice["model"], effort=choice["effort"], system_prompt=None, prompt=prompt,
                                  role="worker", cwd=record["cwd"], **provenance, labels=labels, execution_id=eid,
                                  on_id=announce, out=_claude_start_out(fork=True), fork_from=me,
                                  fork_self_binding=binding, host=host, precheck=precheck,
                                  stamp=send_stamp_for("launch", leg=1),
                                  **({"login": login} if login is not None else {}))
    except (SystemExit, oc_backend.SeatError) as e:
        if not started:
            exit_code = e.exit_code if isinstance(e, oc_backend.SeatError) else e.code
            if exit_code == oc_backend.EXIT_UNKNOWN:
                print(f"   ⚠️ the launch outcome is unknown: check oc.sh seat info {eid} before calling again.", flush=True)
                if receipt:
                    print(f"   its pre-created {fork_receipt_name(title, forklift)} {receipt} is kept: still only its "
                          "stub line means the fork never started", flush=True)
            else:
                if "Nothing started" not in str(e):
                    print("   Nothing started.", flush=True)
                if receipt:
                    drop_fork_receipt(receipt)
        raise
    if not res["acknowledged"]:
        print(f"   ⚠️ first message {res['message_uuid'][:8]} · accepted and durable, not yet acknowledged", flush=True)
    return ManagerFork(eid, call, background, savers[0] if savers else None)


# @beacon[
#   id=oc-seat@_start_manager_fork_agy,
#   slice_labels=opc-manager,opc-claude-seats,opc-fork-lane,
#   kind=ast,
#   comment=Neon Manager self-fork using host-bound AGY_CONTEXT_TOOL_CALL_ID/BINDING witness (oc_agy fork_call -> manager_fork_call native_witness, zero transcript scan), serialized under oc_manager_fork.start_lock with fork_precheck(cap=MAX_LIVE_MANAGER_FORKS), packet/receipt setup, and oc_agy.fork.,
# ]
def _start_manager_fork_agy(*, title: str, forklift: bool, doorbell: str | None, variant: str | None,
                            model: str | None, row: str | None, login: str | None, env: dict) -> "ManagerFork":
    """Native start adapter with explicit and inherited levels kept distinct; no second fork or delivery owner."""
    from oc_manager_fork import start_lock
    me = oc_agy.exact_id(env.get("AGY_CONTEXT_EXECUTION_ID") or "")
    binding = env.get("AGY_CONTEXT_BINDING")
    call_id, call_binding = env.get("AGY_CONTEXT_TOOL_CALL_ID"), env.get("AGY_CONTEXT_TOOL_CALL_BINDING")
    try:
        generation = int(env.get("AGY_CONTEXT_GENERATION", ""))
    except ValueError:
        generation = None
    if not me or not binding or not call_id or not call_binding or generation is None:
        raise fork_call_refusal("this native shell has no invocation-bound calling environment", forklift=forklift)
    if login is not None:
        raise SystemExit("❌ --login applies only to a Claude Manager's self-fork. Nothing started.")
    host = oc_agy.connect(env.get("AGY_CONTEXT_HOST_SOCKET") or None)
    if not (getattr(host, "health", None) or {}).get("antigravity_manager_fork_call"):
        raise oc_backend.SeatError(
            "❌ this host does not expose invocation-bound native Manager fork calls. Nothing started.",
            oc_backend.EXIT_NO_HOST)
    witness = oc_agy.call(host, "fork_call", execution_id=me, generation=generation, binding=binding,
                          tool_call_id=call_id, tool_call_binding=call_binding)
    entry, call, background = manager_fork_call(None, title, forklift=forklift, native_witness=witness)
    record = oc_agy.state(host, me)
    own = record.get("labels") or {}
    choice = oc_backend.agy_launch_choice(model or f"antigravity/{record['model']}", variant,
                                          inherited_variant=record["effort"])
    session = own.get("manager_session") or manager_session()
    pending = oc_fork_packet.begin()
    eid, mid = oc_agy.new_execution_id(), str(uuid.uuid4())
    bell = "none" if doorbell == "none" else doorbell or DEFAULT_FORK_DOORBELL
    first = oc_fork_packet.gather("always")
    receipt, saver, launched = None, None, False
    try:
        with start_lock(me) as (claims, save):
            if call in claims:
                raise fork_call_refusal(
                    f"this call already made or attempted a fork: {claims[call].get('id') or 'outcome unknown'}",
                    forklift=forklift)
            fork_precheck(me, call, cap=MAX_LIVE_MANAGER_FORKS)(host)
            # Revalidate the same invocation, not a newest matching command, inside the existing claim lock.
            oc_agy.call(host, "fork_call", execution_id=me, generation=generation, binding=binding,
                        tool_call_id=call_id, tool_call_binding=call_binding)
            receipt = fork_receipt(title=title, sid=eid, forklift=forklift, session=session)
            prompt = fork_first_message(manager_fork_prompt(
                sid=eid, manager=me, session=session, model=choice["model"], effort=choice["effort"],
                cwd=record["cwd"], title=title, tool_use_id=call, forklift=forklift, bell=bell,
                receipt=receipt, runtime="antigravity"), first, eid)
            kind = "🚜 forklift" if forklift else "⚡ quick fork worker"
            labels, provenance = vocab.claude(
                vocab.Start("manager_fork", manager_fork_stamp(forklift=forklift, row=row), quick=True,
                            forked_from=me, fork_source="manager", fork_point="call", fork_entry=entry,
                            fork_call=call, fork_mode="background", forklift=True if forklift else None,
                            manager_session=session),
                title=f"Manager-Session-{session} ▸ {kind} · {title}", composer="manager",
                variant=choice["effort"], model_ref=choice["model_ref"], result=receipt or None,
                fork_packet=first.label)
            labels["result_required"] = "false"
            claims[call] = {"state": "starting", "id": eid, "entry": entry}
            save()  # A lost fork reply must never allocate another child for this invocation.
            oc_agy.fork(host, me, host_uuid=eid[4:], model=choice["model"], effort=choice["effort"],
                        agent=record.get("agent") or choice["agent"], parent=me, labels=labels,
                        context_target=record.get("context_target"), fork_self_binding=binding)
            launched = True
            claims[call]["state"] = "allocated"
            save()
            print(f"{'🚜 FORKLIFT' if forklift else '🍴 QUICK FORK WORKER'} {eid} · {choice['model_ref']} · {title}"
                  + (f" · {'receipt' if forklift else 'result'} {receipt}" if receipt else ""), flush=True)
            texts = {oc_fork_packet.LAUNCH_DOCTRINE: launch_doctrine(
                sid=eid, session=session, title=title, forklift=forklift, bell=bell, runtime="antigravity")}
            saver = oc_fork_packet.save_when_ready(pending, eid, texts)
            ready = oc_agy.wait_ready(host, eid)
            ack = oc_agy.deliver(host, eid, ready["generation"], prompt, mid, send_stamp_for("launch", leg=1),
                                 only_if_idle=True)
            claims[call].update(state="sent", message=mid)
            save()
    except (SystemExit, oc_backend.SeatError) as error:
        unknown = isinstance(error, oc_backend.SeatError) and error.exit_code == oc_backend.EXIT_UNKNOWN
        if not launched and receipt and not unknown:
            drop_fork_receipt(receipt)
        if unknown:
            print(f"⚠️ the fork or first-input outcome is unknown: inspect {eid}; no launch or Send was repeated.",
                  flush=True)
        raise
    ack_state = oc_agy.receipt_state(ack)
    if ack_state not in ("accepted", "consumed"):
        print(f"   ⚠️ first message {mid[:8]} · {ack_state}", flush=True)
    return ManagerFork(eid, call, background, saver)


class ManagerFork(NamedTuple):
    """A fork the one call started: its id, the creating call's tool_use id, whether that call runs in the
    Manager's background (then the call itself is the fork's doorbell), and the thread saving its held-back reads
    (oc_fork_packet.save_when_ready), which the call joins before its process ends."""
    eid: str
    tool_use_id: str
    background: bool
    saver: threading.Thread | None = None


def settle_packet(fork: "ManagerFork", *, announce: bool = False) -> None:
    """Let the fork's held-back reads finish saving before this process ends (their gather is bounded by
    FORK_PACKET_WAIT_S plus its grace); a doorbell that ran past that finds it long done."""
    saver = getattr(fork, "saver", None)
    if saver is None or not saver.is_alive():
        return
    if announce:
        print(f"   saving {fork.eid}'s held-back reads before this call returns (up to "
              f"{oc_fork_packet.FORK_PACKET_WAIT_S + 5:.0f} s)", flush=True)
    saver.join(oc_fork_packet.FORK_PACKET_WAIT_S + 5)


# ------------------------------------------------------------------------------------ a Conductor forks itself

CONDUCTOR_FORK_OPENCODE_RELEASED = True
"""Rulings R3 and R12 ([ap:Q5N5IY], [ap:H1MAS7]) kept this False until the OpenCode door was implemented and tested;
U3 P2 releases it with the tested doors (spec [ap:1AJIEE] §6.3: no permanently dark branch, and no new policy decision
afterwards) — `fork --self` now runs an OpenCode Conductor's own fork through oc_manager_fork.start_conductor, and the
return door (start_return_conductor_fork) shares the transaction. The refusal itself stays in the code (a build that
re-darkens the door flips this one line back), and test_oc_seat_conductor_fork proves both states."""

CONDUCTOR_FORK_ROOM_INSTEAD = "hand off: your successor forks with a fresh window"
"""What a Conductor past MANAGER_FORK_ROOM is told (§9.4), in check_fork_room's refusal."""

_AP_HANDLE = re.compile(r"\[ap:[A-Za-z0-9]+\]")


def conductor_fork_refusal(why: str) -> SystemExit:
    """A refusal of a Conductor's own fork --self before any fork (§9.10 item 5, §10): Nothing started, and the
    fallback, which is today's: the Conductor handles the return itself."""
    return SystemExit(f"❌ fork --self: {why}. Nothing started. Handle the return yourself, as before the Conductor "
                      "fork, and say so in one line of the state page.")


def _flag_values(words: list[str], flag: str) -> list[str]:
    """Every value a shell word list gives `flag` (`--flag V` or `--flag=V`), in order."""
    values = []
    for i, word in enumerate(words):
        if word == flag and i + 1 < len(words):
            values.append(words[i + 1])
        elif word.startswith(flag + "="):
            values.append(word[len(flag) + 1:])
    return values


def conductor_fork_door(returns: list[str], note: str | None) -> ForkCallDoor:
    """manager_fork_call's proof for a Conductor's call: shell words `fork` and `--self` with exactly these --return
    words, in order, and exactly this --note (none when it has none); the refusal names a Conductor's fallback."""
    def matches(words: list[str]) -> bool:
        return ("fork" in words and "--self" in words and _flag_values(words, "--return") == list(returns)
                and _flag_values(words, "--note") == ([] if note is None else [note]))
    return ForkCallDoor("Conductor", "--self", matches, "`fork --self` and exactly these --return and --note words",
                        conductor_fork_refusal, "a native subagent's call lives in its own transcript")


def _fork_returns(row: dict) -> str:
    """A Conductor fork's returns as its labels carry them: the manual door's R9 string of output handles; a return
    fork's fork_return_ids (the JSON-encoded ordered episode-id list) render as their count, so the `forks` line keeps
    one shape for both doors; `a note` for a --note-only fork."""
    labels = row.get("labels") or {}
    ids = labels.get("fork_return_ids")
    if isinstance(ids, str) and ids:
        try:
            returns = json.loads(ids)
        except ValueError:
            returns = None
        if isinstance(returns, list):
            return f"{len(returns)} return(s)" if returns else "no returns"
    handles = str(labels.get("returns") or "").split()
    return ", ".join(handles) if handles else "a note"


def _fork_since(row: dict) -> str:
    at = row.get("first_launched_at")
    return time.strftime("%H:%MZ", time.gmtime(at)) if isinstance(at, (int, float)) else "an unknown time"


# @beacon[
#   id=oc-seat@conductor_fork_prompt,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=A Conductor fork's one first message, contract [ap:CCKOJZ] §9.6 as written (LOCK, ruling R7), sent alone (no packet, no result page, no quick-worker doctrine): who it is and whose, its returns and note, 📥 When a worker returns or (quick, by the root's policy.profile) ⚡ QUICK PROGRAM's For the Conductor step 5 and The next worker with quick_state for ConductorState, the three differences, the account's form, and the Beside you line while another fork of its base is live. One symbol for both runtimes (ruling R12).,
# ]
def conductor_fork_prompt(*, sid: str, base: str, n: int, program: str, returns: list[str], note: str | None,
                          quick: bool, beside: list[str] = (), runtime: str = "claude") -> str:
    """The text of §9.6 for fork `sid` of Conductor `base` (-`n` of `program`), its wrapped lines joined: a full
    program's, or the quick variant (`quick`: the root's policy.profile now, never the base's immutable quick_program
    label). `beside`: one `‹id› is handling ‹its returns› since HH:MMZ` per other live fork of this base. `runtime`
    (claude | opencode) spells the text for that runtime's tools through _native; §9.6 names no runtime's tool, so
    both read the same today."""
    if runtime not in ("claude", "opencode", "antigravity"):
        raise ValueError(f"runtime {runtime!r}: claude, opencode or antigravity")
    state = "`quick_state`" if quick else "ConductorState"
    how = ("⚡ QUICK PROGRAM [ap:XUWU84] says (*For the Conductor* step 5 and *The next worker*)" if quick else
           "📥 When a worker returns [ap:IFLO88] says")
    text = (
        f"You are a CONDUCTOR FORK (session {sid}) of {base}, Conductor -{n:03d} of {program}, copied just after the "
        "call that started you. Everything above is that Conductor's conversation, and you hold it as your own: its "
        "Toolkit reading, its program, its accounts of earlier returns and everything said to it. You are the "
        "Conductor for one piece of work, and then you end.\n\n"
        f"The work: handle what the call above named. Returns: {', '.join(returns) if returns else 'none'}. "
        f"Note: {note if note else 'none'}. Do what {how}, all of it, exactly as you would in your own turn and with "
        "the authority you hold: read what came back, rule and record what the DECISION block requires, persist "
        "Ledger items, write the next socket (its dispatch, a prompt author's socket with its prompt_for, or the "
        f"prompt itself), and update {state} and the card's progress line.\n\n"
        "Three things differ from your own turn.\n"
        f"1. Your copy of {state} is as old as the base's last read of it. Read the page as it stands before you "
        "rely on it or edit it, and edit it by targeted edits, never by replacing the note. Read again, by need, any "
        "page an account above says has changed since.\n"
        "2. You start nothing that outlives you and wait on nothing but your own short legwork: no oc_seat.sh "
        "dispatch, fork, quick or resume, no relay start or resume, no map refresh, no registry, no self-resume, no "
        "steer, no question to the Manager. Write the in_flight row of every seat that must start (status: starting) "
        "and a next_step that holds the commands; the base runs them. A helper or a quick check you need in order "
        f"to decide is yours to start and collect in the foreground (--parent-seat {sid}).\n"
        "3. You end with your account to the base, as your last message, and then you stop. The call above took "
        "effect and you are its result: never run it, or any fork --self, again. Anything in the conversation after "
        "that call is the base's, not yours.\n\n"
        "Your account, written as you would end a turn: what came back and what it means · Decided (each ruling, "
        "with its DECISION) · Wrote (every page you created or changed, by handle) · Still running, and what to "
        "expect · For the Manager or Dan (a question with your recommendation, or none) · Doubts (or none) · Read "
        "again and again (a Toolkit page later returns will need too, or none) · Run now: a fenced block, one exact "
        "command per line, in order, each with what it starts and whose in_flight row takes its id; then \"Then:\" "
        "what follows each return. It says nothing the pages do not hold.")
    if beside:
        text += f"\nBeside you: {'; '.join(beside)}. Read {state} again just before each edit."
    return text if runtime == "antigravity" else _native(text, runtime, tools=False)


def root_is_quick(program: str) -> bool:
    """Whether Room.program(program) reads kind quick: the first message's variant. Never a Workflowy read and never
    the base's `quick_program` label, which stays true after a promotion."""
    from engine.room import Room
    try:
        room = Room.open()
        try:
            return (room.program(program).get("data") or {}).get("kind") == "quick"
        finally:
            room.store.close()
    except Exception:  # noqa: BLE001 — an unreadable Room is not a quick program
        return False


class ConductorFork(NamedTuple):
    """The ordinary manual fork's unchanged native id, creating call and background doorbell tuple."""
    eid: str
    tool_use_id: str
    background: bool


class EngineConductorFork(ConductorFork):
    """The same native tuple with acknowledged engine custody; ordinary manual callers keep the three-field API."""

    def __new__(cls, eid, tool_use_id, background, action):
        fork = super().__new__(cls, eid, tool_use_id, background)
        fork.action = action
        return fork


# @beacon[
#   id=oc-seat@start_conductor_fork,
#   slice_labels=opc-claude-seats,opc-fork-lane,opc-room-api,opc-data-questions,
#   kind=ast,
#   comment=Conductor self-fork router across Neon (_start_conductor_fork_agy), OpenCode (oc_manager_fork.start_conductor), and Claude: fences on index-only Room.holds (require_conductor_hold), proves the Claude call via manager_fork_call (transcript scan), transfers adopted wakes via _manual_transfer, or launches role='worker' with fork_source='conductor' label (cap-excluded) and fork_precheck(cap=None, beside=...).,
# ]
def start_conductor_fork(*, returns: list[str], note: str | None, variant: str | None = None,
                         allow_high_context: bool = False, environ: dict | None = None) -> ConductorFork:
    """Fork the calling Conductor where it stands, printed as soon as the host has registered the fork. The Conductor
    is found from this process's environment (CC_CONTEXT_EXECUTION_ID / AGY_CONTEXT_EXECUTION_ID with its private
    binding proving the call comes from inside it, or OPENCODE_SESSION_ID); it must be its program's live bound
    Conductor (index-only Room.holds, using its host-proven caller identity). Its program and number come from its own
    labels (program_core, registry_n), the first message's variant from the root's policy.profile. No socket, no job text, no Workflowy
    write. On any backend whose current wake delivered returns of an adopted program (spec [ap:1AJIEE] §6.3), the same
    validated call transfers them into the engine's serial handling action and launches its attempt 1 when that
    action's turn comes (_manual_transfer, _wait_manual_turn); otherwise today's fork, unchanged. Returns
    ConductorFork. Raises SystemExit, or oc_backend.SeatError (2 still queued at the wait's end, 5 unknown launch
    outcome, 6 quota, 8 no usable host); the seat cap (7) never applies to a Conductor fork."""
    env = os.environ if environ is None else environ
    nearest = oc_doorbell.nearest_runtime(env)
    if env.get("AGY_CONTEXT_EXECUTION_ID") and (not env.get("CC_CONTEXT_EXECUTION_ID") or nearest == "antigravity"):
        return _start_conductor_fork_agy(returns=returns, note=note, variant=variant,
                                         allow_high_context=allow_high_context, env=env)
    if env.get("OPENCODE_SESSION_ID") and (not env.get("CC_CONTEXT_EXECUTION_ID") or nearest == "opencode"):
        from conductor_fence import require_conductor_hold
        require_conductor_hold(session=env["OPENCODE_SESSION_ID"])
        if not CONDUCTOR_FORK_OPENCODE_RELEASED:    # R3: refused here, nothing in oc_manager_fork is called
            raise SystemExit("❌ fork --self: the Conductor fork is not released on OpenCode yet; read the return "
                             "yourself, as before. Nothing started.")
        from oc_manager_fork import start_conductor     # U2's door: the Manager's native door, widened
        return start_conductor(returns=returns, note=note, variant=variant, allow_high_context=allow_high_context,
                               environ=env, seat=sys.modules[__name__])
    me, binding = env.get("CC_CONTEXT_EXECUTION_ID"), env.get("CC_CONTEXT_BINDING")
    if not me or not binding:
        raise SystemExit("❌ fork --self runs only inside a Claude Code or Antigravity Conductor's own turn "
                         "(no native calling-session environment). Nothing started.")
    try:
        host = oc_claude.connect(env.get("CC_CONTEXT_HOST_SOCKET") or None)   # the host that owns this conversation
        if not (oc_claude.host_manager_forks(host) and oc_claude.host_conductor_forks(host)):
            raise oc_backend.SeatError("❌ this Claude host predates Conductor forks (its health has no "
                                       "`conductor_fork`): they activate at the next guarded host restart; read the "
                                       "return yourself. Nothing started.", oc_backend.EXIT_NO_HOST)
        record = host.call("state", execution_id=me)
    except oc_backend.SeatError as e:
        if "Nothing started" in str(e):
            raise
        raise oc_backend.SeatError(f"{e}\n   Nothing started.", e.exit_code) from None
    role, own = record.get("role"), record.get("labels") or {}
    if role != "conductor":
        if role == "Manager":
            why = (f"{me} is a Manager session; a Manager forks itself with `oc.sh seat quick --fork-self --title "
                   "'short words'`")
        elif own.get("kind") == "fork" or session_kinds.has_trait(own.get("kind"), "is_fork") or record.get("forked_from"):
            why = (f"{me} is a fork, and a fork never forks: write the in_flight rows and the next_step; the base "
                   "runs them")
        else:
            why = (f"{me} is a {role} session; a worker or lead seat starts helpers with `oc.sh seat quick … "
                   "--parent-seat` and its own id")
        raise SystemExit(f"❌ fork --self is a Conductor's own: {why}. Nothing started.")
    core, n = own.get("program_core"), own.get("registry_n")
    if not (isinstance(core, str) and core and type(n) is int and 1 <= n <= 999):
        raise conductor_fork_refusal(f"{me}'s host record carries no program_core and registry_n labels")
    program = f"[ap:{core}]"
    from conductor_fence import require_conductor_hold
    require_conductor_hold(program, session=me,
                           caller={"session": me, "role": "conductor", "program": program, "labels": own})
    now = oc_claude.current_settings(record)
    try:
        choice = oc_backend.claude_launch_choice(model=f"anthropic/{now['model']}", variant=variant or now["effort"])
        entry, call, background = manager_fork_call(record.get("native_transcript_path_expected"), "",
                                                    claimed=lambda: claimed_fork_calls(host),
                                                    door=conductor_fork_door(returns, note))
    except oc_backend.SeatError as e:
        raise oc_backend.SeatError(f"{e}\n   Nothing started.", e.exit_code) from None
    ctx = oc_claude.context_report(host, me, record)
    used = ctx.get("fraction_used") if ctx.get("ok") else None
    check_fork_room(used, allow_high_context=allow_high_context, instead=CONDUCTOR_FORK_ROOM_INSTEAD, who="Conductor")
    if not isinstance(used, (int, float)):
        print(f"⚠️  the Conductor's context reading is unknown ({ctx.get('reason') or 'no reading'}); forking anyway",
              flush=True)
    target = record.get("context_target")
    if not isinstance(target, (int, float)):   # R6: the base's Conductor target, 0.70 for Claude Opus
        window = ctx.get("window_tokens") if ctx.get("ok") else None
        target = profile_target(context_profile(choice["model"]),
                                window if isinstance(window, int) and window > 0 else 1_000_000, role="conductor")
    adopted = _manual_transfer(program, me, record, call=call, choice=choice, n=n)
    if adopted is not None:   # spec [ap:1AJIEE] §6.3: an adopted return's self-call feeds the engine's serial lane
        return _start_adopted_manual_fork(adopted, host=host, me=me, binding=binding, n=n, program=program,
                                          core=core, choice=choice, call=call, background=background,
                                          cwd=record["cwd"], target=target, words=returns)
    try:
        quick = root_is_quick(program)
    except (Exception, SystemExit) as e:  # noqa: BLE001 — the variant is part of the contract: never guessed
        raise conductor_fork_refusal(f"the root note of {program} could not be read for its policy.profile "
                                     f"({(str(e) or type(e).__name__).splitlines()[0][:160]})") from None
    beside: list[dict] = []   # filled inside the start lock (fork_precheck), read by the first message and announce
    eid = oc_claude.new_execution_id()
    labels, _ = vocab.claude(
        vocab.Start("conductor_fork", launch_stamp_for(launcher="oc_seat.fork_self_conductor", program=program,
                                                       default="CONDUCTOR.fork"),
                    program=program, conductor=(me, n), fork_source="conductor", forked_from=me,
                    fork_point="call", fork_call=call),
        title=f"{program}-{n:03d} ▸ 🍴 Conductor fork · {', '.join(returns) if returns else 'note'}",
        program_core=core, returns=" ".join(returns), variant=choice["effort"], model_ref=choice["model_ref"])
    def prompt() -> str:   # composed by oc_claude.start after its lock, from the in-lock beside list
        return conductor_fork_prompt(sid=eid, base=me, n=n, program=program, returns=returns, note=note, quick=quick,
                                     beside=[f"{r.get('execution_id')} is handling {_fork_returns(r)} since "
                                             f"{_fork_since(r)}" for r in beside])
    started = []

    def announce(execution_id: str, _record: dict) -> None:
        started.append(execution_id)
        print(f"🍴 CONDUCTOR FORK {execution_id} · fork of {me} (Conductor -{n:03d} of {program}) · "
              f"{choice['model_ref']} · returns: {', '.join(returns) if returns else 'none'}"
              + (" · note" if note else ""), flush=True)
        for r in beside:
            print(f"⚠️ beside: {r.get('execution_id')} on {_fork_returns(r)}, since {_fork_since(r)}", flush=True)

    try:
        with claude_hints():
            res = oc_claude.start(model=choice["model"], effort=choice["effort"], system_prompt=None, prompt=prompt,
                                  role="worker", cwd=record["cwd"], socket=None, program=program,
                                  context_target=target, labels=labels, execution_id=eid, on_id=announce,
                                  fork_from=me, fork_self_binding=binding, host=host,
                                  precheck=fork_precheck(me, call, cap=None, beside=beside),
                                  stamp=send_stamp_for("launch", leg=1))
    except (SystemExit, oc_backend.SeatError) as e:
        if not started:
            exit_code = e.exit_code if isinstance(e, oc_backend.SeatError) else e.code
            if exit_code == oc_backend.EXIT_UNKNOWN:
                print(f"   ⚠️ the launch outcome is unknown: check oc.sh seat info {eid} before calling again.",
                      flush=True)
            elif "Nothing started" not in str(e):
                print("   Nothing started.", flush=True)
        raise
    print(f"   first message {res['message_uuid'][:8]} · "
          + ("acknowledged by Claude" if res["acknowledged"] else "accepted and durable, not yet acknowledged"),
          flush=True)
    if not background:
        print("⚠️  this call runs in the foreground: its wait below is bounded by --max; run fork --self in the "
              "background (Bash run_in_background: true, timeout: 3600000) so that its end wakes you", flush=True)
    return ConductorFork(eid, call, background)


MANUAL_TURN_POLL_S = 2.0
"""How often an adopted manual self-call reads its engine action while it waits for that action's turn."""


def _turn_pause(seconds: float) -> None:
    """One pause of the adopted manual self-call's wait for its action's turn (tests replace it)."""
    time.sleep(seconds)


# @beacon[
#   id=oc-seat@_manual_transfer,
#   slice_labels=opc-claude-seats,opc-engine,
#   kind=ast,
#   comment=The adopted manual self-call's transfer on every backend (spec 1AJIEE §§5.2, 6.3): submit this wake's exact input, captured current-turn proof and chosen variant through the Switchboard's return-fork-manual verb, never an engine-store connection in the seat process. OpenCode resolves its input only after the verb confirms prior deliveries. An acknowledged action owns page settlement and its completion, so the caller buys no second wait or wake; no delivery or no adoption preserves the ordinary manual fork.,
# ]
def _manual_transfer(program: str, me: str, record: dict | None = None, *, call: str, choice: dict, n: int,
                     input_id: str | Callable[[], str | None] | None = None) -> dict | None:
    """Transfer this wake's delivered episodes through the engine verb; never open its store in the seat script."""
    resolved = input_id if input_id is not None else (
        record.get("last_input_uuid") if isinstance(record, dict) else None)
    if not resolved:
        return None
    try:
        from engine.switchboard import return_actions
        if callable(resolved):
            if not (_manual_fork_call("has-deliveries", program=program, base=me) or {}).get("delivered"):
                return None
            resolved = resolved()
            if not resolved:
                return None
        variant = choice.get("effort")
        got = _manual_fork_call(
            "transfer", program=program, base=me, input_id=resolved, tenure={"session": me, "number": n},
            proof={"call": call, "variant": variant if isinstance(variant, str) and variant.strip() else None,
                   "model_ref": choice["model_ref"], "door": return_actions._witness(os.getpid())})
    except oc_backend.SeatError:
        raise                                      # an uncertain transfer is reconciled, never a second manual start
    except Exception as e:  # noqa: BLE001 — the engine unreadable: the manual fork, exactly as before
        print(f"⚠️  the engine's return actions could not be read ({_first_line(e)}); forking as a manual call",
              flush=True)
        return None
    return got


def _manual_fork_call(operation: str, **request):
    """One request through the existing external-script engine doorway; the temporary file is always removed."""
    import tempfile
    import oc_switchboard

    fd, path = tempfile.mkstemp(prefix="oc-manual-fork-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump({"operation": operation, **request}, out, ensure_ascii=False)
        code, text = oc_switchboard.run_verb(["return-fork-manual", "--file", path])
    finally:
        Path(path).unlink(missing_ok=True)
    if code:
        raise oc_backend.SeatError(f"The engine's manual fork {operation} is unresolved (exit {code}): {text}",
                                   oc_backend.EXIT_UNKNOWN)
    try:
        return json.loads(text)
    except ValueError:
        raise oc_backend.SeatError(f"The engine's manual fork {operation} returned no readable receipt.",
                                   oc_backend.EXIT_UNKNOWN) from None


def _wait_manual_turn(adopted: dict, *, call: str, background: bool):
    """Wait until an adopted manual handling action has armed attempt 1 (shared by Claude, Antigravity and OpenCode
    manual doors): returns an already-launched ConductorFork on a repeated call, or its stored packet record when this
    call may launch attempt 1. Every observation uses the engine verb, not an outside store connection."""
    action = adopted["action"]
    print(f"🍴 the engine's return action {action} now carries {', '.join(adopted.get('returns') or [])} "
          f"(entry manual{', joined' if adopted.get('joined') else ''}"
          + (f"; queued behind action {adopted['queued_behind']}" if adopted.get("queued_behind") else "")
          + "): the engine settles its one page; this call launches its fork when its turn comes", flush=True)
    deadline = time.monotonic() + FORK_WAIT_MAX
    while True:
        status = _manual_fork_call("status", action=action) or {}
        launched = status.get("manual_launch") or {}
        if launched.get("native_id") and launched.get("state") != "refused":
            print(f"   its attempt 1 is already {launched['native_id']}: nothing more is launched", flush=True)
            return EngineConductorFork(launched["native_id"], call, background, action)
        if status.get("state") != "intended":
            raise SystemExit(f"❌ fork --self: the engine's action {action} for these returns is already "
                             f"{status.get('state')}. Nothing started.")
        if status.get("phase") in ("launch", "launch_unknown") and int(status.get("attempt") or 0) == 1:
            return status["record"]
        if time.monotonic() >= deadline:
            raise oc_backend.SeatError(f"⏳ the engine's action {action} is still waiting for its turn; this call "
                                       "ends without launching, and the engine hands these returns back to you when "
                                       "their turn comes. Nothing started.", oc_backend.EXIT_RUNNING)
        _turn_pause(MANUAL_TURN_POLL_S)


# @beacon[
#   id=oc-seat@_start_adopted_manual_fork,
#   slice_labels=opc-claude-seats,opc-fork-lane,
#   kind=ast,
#   comment=Launch an adopted manual Claude Conductor fork at its engine-owned serial turn with role='worker' and fork_source='conductor' label, CC_CONTEXT_BINDING, common return packet, and switchboard before/after receipts so repeated calls join without a second launch or wait.,
# ]
def _start_adopted_manual_fork(adopted: dict, *, host, me: str, binding: str, n: int, program: str, core: str,
                               choice: dict, call: str, background: bool, cwd: str, target,
                               words: list[str]) -> ConductorFork:
    """Launch the engine-owned manual attempt at its turn and return its action, without a completion doorbell."""
    import conductor_fork_return
    action = adopted["action"]
    waited = _wait_manual_turn(adopted, call=call, background=background)
    if isinstance(waited, ConductorFork):
        return waited
    record = waited
    eid = oc_claude.new_execution_id()
    labels, _ = vocab.claude(
        vocab.Start("conductor_fork", launch_stamp_for(launcher="oc_seat.fork_self_conductor", program=program,
                                                       default="CONDUCTOR.fork"),
                    program=program, conductor=(me, n), fork_source="conductor", forked_from=me,
                    fork_point="call", fork_call=call),
        title=f"{program}-{n:03d} ▸ 🍴 Conductor fork · {', '.join(words) if words else 'note'}",
        program_core=core, returns=" ".join(words), variant=choice["effort"], model_ref=choice["model_ref"])
    prompt = conductor_fork_return.conductor_fork_return_prompt(sid=eid, base=me, n=n, program=program,
                                                                record=record)
    beside: list[dict] = []
    started = []

    def announce(execution_id: str, _record: dict) -> None:
        started.append(execution_id)
        print(f"🍴 CONDUCTOR FORK {execution_id} · fork of {me} (Conductor -{n:03d} of {program}) · "
              f"{choice['model_ref']} · the engine's action {action}, attempt 1", flush=True)

    _manual_fork_call("launched", action=action, attempt=1, native_id=eid, state="launching")
    try:
        with claude_hints():
            res = oc_claude.start(model=choice["model"], effort=choice["effort"], system_prompt=None, prompt=prompt,
                                  role="worker", cwd=cwd, socket=None, program=program, context_target=target,
                                  labels=labels, execution_id=eid, on_id=announce, fork_from=me,
                                  fork_self_binding=binding, host=host,
                                  precheck=fork_precheck(me, call, cap=None, beside=beside),
                                  stamp=send_stamp_for("launch", leg=1))
    except (SystemExit, oc_backend.SeatError) as e:
        code = e.exit_code if isinstance(e, oc_backend.SeatError) else e.code
        if not started and code != oc_backend.EXIT_UNKNOWN and not getattr(e, "lost", False):
            _manual_fork_call("launched", action=action, attempt=1, native_id=eid, state="refused", why=_first_line(e))
            if "Nothing started" not in str(e):
                print("   Nothing started.", flush=True)
        elif code == oc_backend.EXIT_UNKNOWN or getattr(e, "lost", False):
            print(f"   ⚠️ the launch outcome is unknown: the engine's action {action} keeps {eid} and reconciles it.",
                  flush=True)
        raise
    _manual_fork_call("launched", action=action, attempt=1, native_id=eid, state="launched")
    print(f"   first message {res['message_uuid'][:8]} · "
          + ("acknowledged by Claude" if res["acknowledged"] else "accepted and durable, not yet acknowledged"),
          flush=True)
    return EngineConductorFork(eid, call, background, action)


def _start_adopted_manual_fork_agy(adopted: dict, *, host, me: str, binding: str, n: int, program: str, core: str,
                                   choice: dict, call: str, record: dict, target, words: list[str]) -> ConductorFork:
    """Launch attempt 1 of the engine's manual handling action on Antigravity from inside this call, using its live
    ``fork_self_binding`` (never stored) and the common page prompt; engine receipts travel only through its verb."""
    import conductor_fork_return
    action = adopted["action"]
    waited = _wait_manual_turn(adopted, call=call, background=True)
    if isinstance(waited, ConductorFork):
        return waited
    action_record = waited
    own = record.get("labels") or {}
    eid = oc_agy.new_execution_id()
    mid = str(uuid.uuid4())
    labels, _ = vocab.antigravity(
        vocab.Start("conductor_fork", launch_stamp_for(launcher="oc_seat.fork_self_conductor", program=program,
                                                       default="CONDUCTOR.fork"),
                    program=program, conductor=(me, n), fork_source="conductor", forked_from=me, fork_point="call"),
        title=f"{program}-{n:03d} ▸ 🍴 Conductor fork · {', '.join(words) if words else 'note'}",
        program_core=core, returns=" ".join(words), variant=choice["effort"], model_ref=choice["model_ref"],
        result_required="false")
    for k in ("prompt_manifest", "native_context_reference"):
        if k in own:
            labels[k] = own[k]
    prompt = conductor_fork_return.conductor_fork_return_prompt(
        sid=eid, base=me, n=n, program=program, record=action_record, runtime="antigravity")
    started = []
    _manual_fork_call("launched", action=action, attempt=1, native_id=eid, state="launching")
    try:
        oc_agy.fork(host, me, host_uuid=eid[4:], model=choice["model"], effort=choice["effort"],
                    agent=record.get("agent") or choice["agent"], program=program, socket=None, parent=me,
                    labels=labels, context_target=target, fork_self_binding=binding)
        started.append(eid)
        print(f"🍴 CONDUCTOR FORK {eid} · fork of {me} (Conductor -{n:03d} of {program}) · "
              f"{choice['model_ref']} · the engine's action {action}, attempt 1", flush=True)
        ready = oc_agy.wait_ready(host, eid)
        receipt = oc_agy.deliver(host, eid, ready["generation"], prompt, mid, send_stamp_for("launch", leg=1))
    except (SystemExit, oc_backend.SeatError) as e:
        code = e.exit_code if isinstance(e, oc_backend.SeatError) else e.code
        if not started and code != oc_backend.EXIT_UNKNOWN and not getattr(e, "lost", False):
            _manual_fork_call("launched", action=action, attempt=1, native_id=eid, state="refused", why=_first_line(e))
            if "Nothing started" not in str(e):
                print("   Nothing started.", flush=True)
        elif code == oc_backend.EXIT_UNKNOWN or getattr(e, "lost", False):
            print(f"   ⚠️ the launch outcome is unknown: the engine's action {action} keeps {eid} and reconciles it.",
                  flush=True)
        raise
    _manual_fork_call("launched", action=action, attempt=1, native_id=eid, state="launched")
    print(f"   first message {mid[:8]} · {oc_agy.receipt_state(receipt)}", flush=True)
    return EngineConductorFork(eid, mid, True, action)


# @beacon[
#   id=oc-seat@_start_conductor_fork_agy,
#   slice_labels=opc-claude-seats,opc-fork-lane,opc-room-api,
#   kind=ast,
#   comment=Neon Conductor self-fork fenced on index-only Room.holds with AGY_CONTEXT_BINDING and call key 'agy:' + last_input_uuid (no manager_fork_call scan), supporting adopted manual transfer or direct oc_agy.fork with conductor_fork labels and beside listing.,
# ]
def _start_conductor_fork_agy(*, returns: list[str], note: str | None, variant: str | None = None,
                              allow_high_context: bool = False, env: dict) -> ConductorFork:
    """Native Conductor self-fork with fresh Room currency, fencing with the host-proven caller identity;
    a supplied variant is explicit."""
    me = oc_agy.exact_id(env.get("AGY_CONTEXT_EXECUTION_ID") or "")
    binding = env.get("AGY_CONTEXT_BINDING")
    if not me or not binding:
        raise SystemExit("❌ fork --self runs only inside an Antigravity Conductor's own turn "
                         "(missing AGY_CONTEXT_EXECUTION_ID or AGY_CONTEXT_BINDING). Nothing started.")
    try:
        host = oc_agy.connect(env.get("AGY_CONTEXT_HOST_SOCKET") or None)
        if not oc_agy.supports_fork(host):
            raise oc_backend.SeatError("❌ this host predates native Antigravity Conductor forks (its health has no "
                                       "`antigravity_native_fork`): activate the updated host first; read the return "
                                       "yourself. Nothing started.", oc_backend.EXIT_NO_HOST)
        record = oc_agy.state(host, me)
    except oc_backend.SeatError as e:
        if "Nothing started" in str(e):
            raise
        raise oc_backend.SeatError(f"{e}\n   Nothing started.", e.exit_code) from None
    if not isinstance(record, dict):
        raise conductor_fork_refusal(f"{me} is not on the Antigravity host")
    own = record.get("labels") or {}
    if own.get("kind") == "fork" or session_kinds.has_trait(own.get("kind"), "is_fork") or record.get("forked_from"):
        raise SystemExit(f"❌ fork --self is a Conductor's own: {me} is a fork, and a fork never forks: write the "
                         "in_flight rows and the next_step; the base runs them. Nothing started.")
    if record.get("role") != "conductor" and own.get("standing_role") != "conductor":
        raise SystemExit(f"❌ fork --self is a Conductor's own: {me} is a {record.get('role') or 'worker'} session; "
                         "a worker starts helpers with `oc.sh seat quick … --parent-seat` and its own id. Nothing started.")
    core, n = own.get("program_core"), own.get("registry_n")
    if not (isinstance(core, str) and core and type(n) is int and 1 <= n <= 999):
        raise conductor_fork_refusal(f"{me}'s host record carries no program_core and registry_n labels")
    program = f"[ap:{core}]"
    from conductor_fence import require_conductor_hold
    require_conductor_hold(program, session=me,
                           caller={"session": me, "role": "conductor", "program": program, "labels": own})
    try:
        choice = oc_backend.agy_launch_choice(f"antigravity/{record['model']}", variant,
                                              inherited_variant=record.get("effort"))
    except oc_backend.SeatError as e:
        raise oc_backend.SeatError(f"{e}\n   Nothing started.", e.exit_code) from None
    ctx = oc_agy.context_of(host, me, record)
    used = (ctx.get("advisory") or {}).get("fraction_used") if ctx.get("ok") else None
    check_fork_room(used, allow_high_context=allow_high_context, instead=CONDUCTOR_FORK_ROOM_INSTEAD, who="Conductor")
    if not isinstance(used, (int, float)):
        print(f"⚠️  the Conductor's context reading is unknown ({ctx.get('reason') or 'no reading'}); forking anyway",
              flush=True)
    target = record.get("context_target")
    if not isinstance(target, (int, float)):
        target = 0.90
    agy_call = f"agy:{record.get('last_input_uuid') or ''}"
    adopted = _manual_transfer(program, me, record, call=agy_call, choice=choice, n=n)
    if adopted is not None:   # spec [ap:1AJIEE] §6.3: an adopted return's self-call feeds the engine's serial lane
        return _start_adopted_manual_fork_agy(adopted, host=host, me=me, binding=binding, n=n, program=program,
                                              core=core, choice=choice, call=agy_call, record=record, target=target,
                                              words=returns)
    try:
        quick = root_is_quick(program)
    except (Exception, SystemExit) as e:  # noqa: BLE001
        raise conductor_fork_refusal(f"the root note of {program} could not be read for its policy.profile "
                                     f"({(str(e) or type(e).__name__).splitlines()[0][:160]})") from None
    beside: list[dict] = []
    try:
        prog_rows = oc_agy.select(host, "program", program)  # stored cards, never the unfiltered list
        for row in prog_rows:
            rlabels = row.get("labels") or {}
            if (oc_backend.conductor_fork(rlabels)
                    and (row.get("forked_from") == me or rlabels.get("conductor_id") == me)
                    and (row.get("busy") or oc_agy.socket_occupied(row))):
                beside.append(row)
    except oc_backend.SeatError as e:
        print(f"⚠️  this Conductor's live forks could not be listed ({str(e).splitlines()[0][:160]}); forking anyway",
              flush=True)
    eid = oc_agy.new_execution_id()
    mid = str(uuid.uuid4())
    labels, _ = vocab.antigravity(
        vocab.Start("conductor_fork", launch_stamp_for(launcher="oc_seat.fork_self_conductor", program=program,
                                                       default="CONDUCTOR.fork"),
                    program=program, conductor=(me, n), fork_source="conductor", forked_from=me, fork_point="call"),
        title=f"{program}-{n:03d} ▸ 🍴 Conductor fork · {', '.join(returns) if returns else 'note'}",
        program_core=core, returns=" ".join(returns), variant=choice["effort"], model_ref=choice["model_ref"],
        result_required="false")
    for k in ("prompt_manifest", "native_context_reference"):
        if k in own:
            labels[k] = own[k]
    prompt = conductor_fork_prompt(
        sid=eid, base=me, n=n, program=program, returns=returns, note=note, quick=quick,
        beside=[f"{r.get('execution_id')} is handling {_fork_returns(r)} since {_fork_since(r)}" for r in beside],
        runtime="antigravity",
    )
    started = []
    try:
        oc_agy.fork(host, me, host_uuid=eid[4:], model=choice["model"], effort=choice["effort"],
                    agent=record.get("agent") or choice["agent"], program=program, socket=None, parent=me,
                    labels=labels, context_target=target, fork_self_binding=binding)
        started.append(eid)
        print(f"🍴 CONDUCTOR FORK {eid} · fork of {me} (Conductor -{n:03d} of {program}) · "
              f"{choice['model_ref']} · returns: {', '.join(returns) if returns else 'none'}"
              + (" · note" if note else ""), flush=True)
        for r in beside:
            print(f"⚠️ beside: {r.get('execution_id')} on {_fork_returns(r)}, since {_fork_since(r)}", flush=True)
        ready = oc_agy.wait_ready(host, eid)
        receipt = oc_agy.deliver(host, eid, ready["generation"], prompt, mid, send_stamp_for("launch", leg=1))
    except (SystemExit, oc_backend.SeatError) as e:
        if not started:
            exit_code = e.exit_code if isinstance(e, oc_backend.SeatError) else e.code
            if exit_code == oc_backend.EXIT_UNKNOWN:
                print(f"   ⚠️ the launch outcome is unknown: check oc.sh seat info {eid} before calling again.",
                      flush=True)
            elif "Nothing started" not in str(e):
                print("   Nothing started.", flush=True)
        raise
    print(f"   first message {mid[:8]} · {oc_agy.receipt_state(receipt)}", flush=True)
    return ConductorFork(eid, mid, True)


# -------------------------------------------------------------------------- the return-triggered door


# @beacon[
#   id=oc-seat@start_return_conductor_fork,
#   slice_labels=opc-claude-seats,opc-fork-lane,
#   kind=ast,
#   comment=Launch an engine-armed return-fork action (oc_seat fork --return-action) across Claude (fork_return_proof, idle base), Neon (idle oc_agy.fork), and OpenCode (oc_manager_fork.start_conductor_return): adopts replays, preserves lost-reply receipts, leaves open-turn bases Pending, and raises BoundaryMoved on settled OpenCode drift.,
# ]
def start_return_conductor_fork(action_id: str, *, runtime=None) -> dict:
    """Launch the engine's armed return-fork action (spec [ap:1AJIEE] §5.2's internal form): resolve the action and
    its stored packet/choice (conductor_fork_return.resolve_return_action, read-only from the engine's store), then
    fork the base the arm names through that base's own backend — a Claude or Antigravity base here, an OpenCode one
    through oc_manager_fork.start_conductor_return (`runtime` names the calling seat module, as oc_manager_fork's
    doors do). No socket, no job text, no Workflowy write; the caller never waits or rings a doorbell (the engine's
    detached action watches the fork). → {"execution_id", "action", "attempt", "candidate", "backend", "adopted"}."""
    import conductor_fork_return
    record = conductor_fork_return.resolve_return_action(action_id)
    base = str(record["base"]["id"])
    backend = ("claude" if oc_backend.is_claude_handle(base)
               else "antigravity" if oc_backend.is_agy_handle(base)
               else "opencode")
    result = {"action": record["action"], "attempt": record["attempt"], "candidate": record["candidate"],
              "backend": backend, "adopted": False, "execution_id": None}
    if backend == "claude":
        result.update(_start_return_conductor_fork_claude(record))
    elif backend == "antigravity":
        result.update(_start_return_conductor_fork_agy(record))
    else:
        from oc_manager_fork import start_conductor_return
        result.update(start_conductor_return(record=record, seat=runtime or sys.modules[__name__]))
    return result


def _first_line(e) -> str:
    return (str(e) or type(e).__name__).splitlines()[0][:160]


def _return_forks_of(host, core: str) -> list[dict]:
    """The program's Conductor forks, asked not scanned (oc_claude_view.program_members, as `oc_seat forks` reads
    them): the door's adoption check runs over exactly the rows the listing reads."""
    from oc_claude_view import observer_call, program_members
    with claude_hints():
        members = program_members(observer_call(host), core)
    return [r for r in (members or {}).values() if oc_backend.conductor_fork(r.get("labels"))]


# @beacon[
#   id=oc-seat@_start_return_conductor_fork_claude,
#   slice_labels=opc-room-api,opc-claude-seats,
#   kind=ast,
#   comment=Validate the Claude return arm against its native base and fresh Room holder before adoption or launch. Retain generation and return proofs, receipts, pending turns and the stored common packet.,
# ]
def _start_return_conductor_fork_claude(record: dict) -> dict:
    """The Claude door: fresh Room currency, the idle base's snapshot, distinct return proof, registry-stamped return identity and stored packet
    as the first message, and the door's retained receipts. See start_return_conductor_fork."""
    import conductor_fork_return as returns_door
    action, attempt, candidate = record["action"], record["attempt"], record["candidate"]
    me, program = str(record["base"]["id"]), record["program"]
    refuse = lambda why: returns_door.refuse(why, action)  # noqa: E731

    def adopt(row: dict) -> dict:
        print(f"🍴 CONDUCTOR FORK {row.get('execution_id')} already carries return action {action} (attempt "
              f"{attempt}); adopting it", flush=True)
        return {"execution_id": row.get("execution_id"), "adopted": True}

    try:
        host = oc_claude.connect()
        if not oc_claude.host_return_forks(host):
            raise oc_backend.SeatError("❌ this Claude host predates return forks (its health has no `return_fork`): "
                                       "they activate at Dan's next guarded host restart. Nothing started.",
                                       oc_backend.EXIT_NO_HOST)
        base = host.call("state", execution_id=oc_claude.exact_id(me))
    except oc_backend.SeatError as e:
        if "Nothing started" in str(e):
            raise
        raise oc_backend.SeatError(f"{e}\n   Nothing started.", e.exit_code) from None
    if not isinstance(base, dict) or not base.get("native_uuid"):
        raise refuse(f"the action's base {me} is not on the host")
    if base.get("role") != "conductor":
        raise refuse(f"the action's base {me} is a {base.get('role')} session, not a Conductor")
    own = base.get("labels") or {}
    core, n = own.get("program_core"), own.get("registry_n")
    if core != ap_core(program) or n != record["base"].get("number"):
        raise refuse(f"the action's base {me} does not carry the arm's program and Conductor number")
    if record["base"].get("generation") is None:
        raise refuse("the arm names no base generation for a Claude base")
    if record["base"]["generation"] != base.get("generation"):
        raise refuse(f"the arm's base generation {record['base']['generation']} is stale: {me} is at generation "
                     f"{base.get('generation')}")
    try:
        import oc_meta
        bound = oc_meta.room_holder(program)
    except Exception as e:  # noqa: BLE001 — an unreadable registry proves nothing
        raise refuse(f"the registry of {program} could not be read ({_first_line(e)})") from None
    if not bound or bound[0] != me:
        raise refuse(f"{me} is not the live Conductor {program}'s registry binds ("
                     + (f"its live row is {bound[0]}, -{int(bound[1]):03d}" if bound else "it has no live row") + ")")
    for row in _return_forks_of(host, core):
        labels = row.get("labels") or {}
        if labels.get("fork_action") == action and labels.get("fork_attempt") == attempt:
            if labels.get("fork_creation_key") == candidate:
                return adopt(row)
            raise refuse(f"a different candidate ({labels.get('fork_creation_key')}) already forked for action "
                         f"{action} attempt {attempt}: an input conflict, never a second fork")
    with returns_door.action_receipts(action) as (claims, save):
        claim = claims.get(f"attempt:{attempt}")
        if claim and claim.get("id"):
            retained = str(claim["id"])
            try:
                found = host.call("state", execution_id=retained)
            except oc_backend.SeatError:
                found = None
            if isinstance(found, dict) and found.get("execution_id") == retained and \
                    oc_backend.conductor_fork(found.get("labels")):
                return adopt(found)
            raise refuse(f"this action's earlier launch of {retained} is neither on the host nor settled: its "
                         f"outcome is unknown (state {claim.get('state')}); inspect `oc.sh seat info {retained}` "
                         "and never launch a second fork for it")
        from claude_headless.host import fork_blockers
        if blockers := fork_blockers(base):
            raise returns_door.Pending(f"{me} cannot be forked now ({'; '.join(blockers)}); the base's turn must "
                                       "settle first")
        ctx = oc_claude.context_report(host, me, base)
        used = ctx.get("fraction_used") if ctx.get("ok") else None
        check_fork_room(used, allow_high_context=bool(record.get("allow_high_context")),
                        instead=CONDUCTOR_FORK_ROOM_INSTEAD, who="Conductor")
        if not isinstance(used, (int, float)):
            print(f"⚠️  the Conductor's context reading is unknown ({ctx.get('reason') or 'no reading'}); forking "
                  "anyway", flush=True)
        now = oc_claude.current_settings(base)
        choice = oc_backend.claude_launch_choice(model=f"anthropic/{now['model']}",
                                                 variant=record.get("variant") or now["effort"])
        eid = record.get("native_id") or oc_claude.new_execution_id()
        labels = returns_door.return_labels(program=program, core=core, n=n, base_id=me, record=record,
                                            choice=choice)
        labels["title"] = returns_door.fork_title(program=program, n=n, record=record)
        labels.update(oc_stamp.claude_labels(launch_stamp_for(launcher="oc_seat.fork_return_conductor",
                                                              program=program, default="CONDUCTOR.fork")))
        target = base.get("context_target")
        if not isinstance(target, (int, float)):   # R6: the base's Conductor target, as the manual door's
            window = ctx.get("window_tokens") if ctx.get("ok") else None
            target = profile_target(context_profile(choice["model"]),
                                    window if isinstance(window, int) and window > 0 else 1_000_000,
                                    role="conductor")
        prompt = returns_door.conductor_fork_return_prompt(sid=eid, base=me, n=n, program=program, record=record,
                                                           runtime="claude")
        started = []

        def announce(execution_id: str, _record: dict) -> None:
            started.append(execution_id)
            print(f"🍴 CONDUCTOR FORK {execution_id} · fork of {me} (Conductor -{n:03d} of {program}) · "
                  f"{choice['model_ref']} · return action {action} (attempt {attempt}, "
                  f"{len(record['returns'])} return(s))", flush=True)

        try:
            with claude_hints():
                res = oc_claude.start(model=choice["model"], effort=choice["effort"], system_prompt=None,
                                      prompt=prompt, role="worker", cwd=base["cwd"], socket=None, program=program,
                                      context_target=target, labels=labels, execution_id=eid, on_id=announce,
                                      fork_from=me, host=host,
                                      fork_return_proof=returns_door.proof_facts(record),
                                      stamp=send_stamp_for("launch", leg=1))
        except oc_backend.SeatError as e:
            if e.exit_code == oc_backend.EXIT_UNKNOWN:
                claims[f"attempt:{attempt}"] = {"state": "allocated", "id": eid, "candidate": candidate}
                save()
                raise
            from claude_headless.errors import FORK_UNAVAILABLE
            if e.code == FORK_UNAVAILABLE and not e.lost:   # the in-lock race an input won between the checks and the lock
                raise returns_door.Pending(f"{me} cannot be forked now ({_first_line(e)}); the base's turn must "
                                           "settle first") from None
            if not started and "Nothing started" not in str(e):
                print("   Nothing started.", flush=True)
            raise
        claims[f"attempt:{attempt}"] = {"state": "sent", "id": eid, "message": res["message_uuid"],
                                        "candidate": candidate}
        save()
        print(f"   first message {res['message_uuid'][:8]} · "
              + ("acknowledged by Claude" if res["acknowledged"] else "accepted and durable, not yet acknowledged"),
              flush=True)
        return {"execution_id": eid}


# @beacon[
#   id=oc-seat@_start_return_conductor_fork_agy,
#   slice_labels=opc-room-api,opc-claude-seats,
#   kind=ast,
#   comment=Validate the Neon return arm against its native base and fresh Room holder before adoption or launch. Preserve native generation proofs, conflict and receipt handling, pending busy turns, inherited levels and the common page prompt.,
# ]
def _start_return_conductor_fork_agy(record: dict) -> dict:
    """The Antigravity return door (idle base, ``oc_agy.fork(..., fork_self_binding=None)``): stamps the registry's
    Conductor-fork class and owner, validates the arm against the host record and fresh Room holder, checks adoption/conflict and retained receipts, leaves a busy base pending
    (never spending an attempt), resolves explicit versus inherited levels, and delivers the common page prompt."""
    import conductor_fork_return as returns_door
    action, attempt, candidate = record["action"], record["attempt"], record["candidate"]
    me, program = str(record["base"]["id"]), record["program"]
    refuse = lambda why: returns_door.refuse(why, action)  # noqa: E731

    def adopt(row: dict) -> dict:
        print(f"🍴 CONDUCTOR FORK {row.get('execution_id')} already carries return action {action} (attempt "
              f"{attempt}); adopting it", flush=True)
        return {"execution_id": row.get("execution_id"), "adopted": True}

    try:
        host = oc_agy.connect()
        if not oc_agy.supports_fork(host):
            raise oc_backend.SeatError("❌ this host predates native Antigravity Conductor forks (its health has no "
                                       "`antigravity_native_fork`): activate the updated host first. Nothing started.",
                                       oc_backend.EXIT_NO_HOST)
        base = oc_agy.state(host, oc_agy.exact_id(me) or me)
    except oc_backend.SeatError as e:
        if "Nothing started" in str(e):
            raise
        raise oc_backend.SeatError(f"{e}\n   Nothing started.", e.exit_code) from None
    if not isinstance(base, dict) or not base.get("native_session_id"):
        raise refuse(f"the action's base {me} is not on the Antigravity host")
    own = base.get("labels") or {}
    if own.get("kind") == "fork" or session_kinds.has_trait(own.get("kind"), "is_fork") or base.get("forked_from"):
        raise refuse(f"the action's base {me} is a fork, and a fork never forks")
    if base.get("role") != "conductor" and own.get("standing_role") != "conductor":
        raise refuse(f"the action's base {me} is a {base.get('role') or 'worker'} session, not a Conductor")
    core, n = own.get("program_core"), own.get("registry_n")
    if core != ap_core(program) or n != record["base"].get("number"):
        raise refuse(f"the action's base {me} does not carry the arm's program and Conductor number")
    if record["base"].get("generation") is None:
        raise refuse("the arm names no base generation for an Antigravity base")
    if record["base"]["generation"] != base.get("generation"):
        raise refuse(f"the arm's base generation {record['base']['generation']} is stale: {me} is at generation "
                     f"{base.get('generation')}")
    try:
        import oc_meta
        bound = oc_meta.room_holder(program)
    except Exception as e:  # noqa: BLE001 — an unreadable registry proves nothing
        raise refuse(f"the registry of {program} could not be read ({_first_line(e)})") from None
    if not bound or bound[0] != me:
        raise refuse(f"{me} is not the live Conductor {program}'s registry binds ("
                     + (f"its live row is {bound[0]}, -{int(bound[1]):03d}" if bound else "it has no live row") + ")")
    try:
        prog_rows = oc_agy.select(host, "program", program)  # stored cards, never the unfiltered list
    except oc_backend.SeatError as e:
        raise oc_backend.SeatError(f"{e}\n   Nothing started.", e.exit_code) from None
    for row in prog_rows:
        labels = row.get("labels") or {}
        if (oc_backend.conductor_fork(labels) and labels.get("fork_action") == action
                and labels.get("fork_attempt") == attempt):
            if labels.get("fork_creation_key") == candidate:
                return adopt(row)
            raise refuse(f"a different candidate ({labels.get('fork_creation_key')}) already forked for action "
                         f"{action} attempt {attempt}: an input conflict, never a second fork")
    with returns_door.action_receipts(action) as (claims, save):
        claim = claims.get(f"attempt:{attempt}")
        if claim and claim.get("id"):
            retained = str(claim["id"])
            try:
                found = oc_agy.state(host, retained)
            except oc_backend.SeatError:
                found = None
            if isinstance(found, dict) and found.get("execution_id") == retained and \
                    oc_backend.conductor_fork(found.get("labels")):
                return adopt(found)
            raise refuse(f"this action's earlier launch of {retained} is neither on the host nor settled: its "
                         f"outcome is unknown (state {claim.get('state')}); inspect `oc.sh seat info {retained}` "
                         "and never launch a second fork for it")
        from claude_headless.agy_lifecycle import agy_fork_blockers
        completed = True if (base.get("final_response") or base.get("last_input_result_boundary")
                             or base.get("last_input_uuid")) else None
        if blockers := agy_fork_blockers(base, self_call=False, has_completed_turn=completed):
            raise returns_door.Pending(f"{me} cannot be forked now ({'; '.join(blockers)}); the base's turn must "
                                       "settle first")
        ctx = oc_agy.context_of(host, me, base)
        used = (ctx.get("advisory") or {}).get("fraction_used") if ctx.get("ok") else None
        check_fork_room(used, allow_high_context=bool(record.get("allow_high_context")),
                        instead=CONDUCTOR_FORK_ROOM_INSTEAD, who="Conductor")
        if not isinstance(used, (int, float)):
            print(f"⚠️  the Conductor's context reading is unknown ({ctx.get('reason') or 'no reading'}); forking "
                  "anyway", flush=True)
        choice = oc_backend.agy_launch_choice(f"antigravity/{base['model']}",
                                              record.get("variant"), inherited_variant=base.get("effort"))
        eid = record.get("native_id") or oc_agy.new_execution_id()
        mid = str(uuid.uuid4())
        labels = returns_door.return_labels(program=program, core=core, n=n, base_id=me, record=record,
                                            choice=choice)
        labels["title"] = returns_door.fork_title(program=program, n=n, record=record)
        labels["result_required"] = "false"
        labels.update(oc_stamp.claude_labels(launch_stamp_for(launcher="oc_seat.fork_return_conductor",
                                                              program=program, default="CONDUCTOR.fork")))
        for k in ("prompt_manifest", "native_context_reference"):
            if k in own:
                labels[k] = own[k]
        target = base.get("context_target")
        if not isinstance(target, (int, float)):
            target = 0.90
        prompt = returns_door.conductor_fork_return_prompt(sid=eid, base=me, n=n, program=program, record=record,
                                                           runtime="antigravity")
        started = []
        try:
            oc_agy.fork(host, me, host_uuid=eid[4:], model=choice["model"], effort=choice["effort"],
                        agent=base.get("agent") or choice["agent"], program=program, socket=None, parent=me,
                        labels=labels, context_target=target)
            started.append(eid)
            claims[f"attempt:{attempt}"] = {"state": "allocated", "id": eid, "candidate": candidate}
            save()
            print(f"🍴 CONDUCTOR FORK {eid} · fork of {me} (Conductor -{n:03d} of {program}) · "
                  f"{choice['model_ref']} · return action {action} (attempt {attempt}, "
                  f"{len(record['returns'])} return(s))", flush=True)
            ready = oc_agy.wait_ready(host, eid)
            receipt = oc_agy.deliver(host, eid, ready["generation"], prompt, mid, send_stamp_for("launch", leg=1))
        except oc_backend.SeatError as e:
            if e.exit_code == oc_backend.EXIT_UNKNOWN or e.lost:
                claims[f"attempt:{attempt}"] = {"state": "allocated", "id": eid, "candidate": candidate}
                save()
                raise
            from claude_headless.errors import FORK_UNAVAILABLE
            if not started and e.code == FORK_UNAVAILABLE and not e.lost:
                raise returns_door.Pending(f"{me} cannot be forked now ({_first_line(e)}); the base's turn must "
                                           "settle first") from None
            if not started and "Nothing started" not in str(e):
                print("   Nothing started.", flush=True)
            raise
        claims[f"attempt:{attempt}"] = {"state": "sent", "id": eid, "message": mid, "candidate": candidate}
        save()
        print(f"   first message {mid[:8]} · {oc_agy.receipt_state(receipt)}", flush=True)
        return {"execution_id": eid}


def _fork_end_lines(fork: str) -> list[str]:
    """The cache line (HIT or MISS) and the fork's final context, read once after it ended."""
    if oc_backend.is_agy_handle(fork):
        try:
            host = oc_agy.connect(wait=False)
            record = oc_agy.state(host, oc_agy.resolve_id(fork, host)) or {}
            cache = oc_agy.fork_cache(record)
            ctx = oc_agy.context_of(host, record.get("execution_id") or fork, record)
        except Exception as e:  # noqa: BLE001 — the account is printed; these two lines are a courtesy
            return [f"   (its cache and context could not be read: {(str(e) or type(e).__name__).splitlines()[0][:160]})"]
        return ([f"   {cache['line']}"] if cache else []) + [f"   final {oc_agy.context_line(ctx)}"]
    try:
        host = oc_claude.connect(require_seats=False, wait=False)
        record = host.call("state", execution_id=fork, wait=False) or {}
        cache = oc_claude.fork_cache(record)
        ctx = oc_claude.context_report(host, fork, record, wait=False)
    except Exception as e:  # noqa: BLE001 — the account is printed; these two lines are a courtesy
        return [f"   (its cache and context could not be read: {(str(e) or type(e).__name__).splitlines()[0][:160]})"]
    return ([f"   {cache['line']}"] if cache else []) + [f"   final {oc_claude._context_line(ctx)}"]


# @beacon[
#   id=oc-seat@conductor_fork_exit,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=R18 ([ap:S6HN3P]): the very last line of `oc_seat.sh fork --self` and of `oc_seat.sh wait --fork` on a Conductor fork is `🍴 fork exit N`, N the process's real exit code, on every path that ends the call (0, 2, 4, 5, the refusals 1, 6, 7, 8, a crash's 1), so a call piped through tail still shows the fork's outcome. A refusal's SystemExit text and a SeatError keep their stream and wording; the code is returned unchanged.,
# ]
def conductor_fork_exit(run: Callable[[], int]) -> int:
    """Run a Conductor fork's door (`fork --self`) or its bell (`wait --fork` on a Conductor fork) and end the output
    with one line, `🍴 fork exit N`, N the exit code this process returns ([ap:S6HN3P] R18: a base that pipes the call
    through `tail` still sees the fork's outcome). A SystemExit's text goes to stderr and gives 1, as Python would; a
    SeatError is printed by oc_backend.report and gives its own code (5, 6, 7, 8); an unexpected error prints its
    traceback and gives 1. The code itself is returned unchanged (an Outcome stays an Outcome)."""
    try:
        code = run()
    except oc_backend.SeatError as e:
        code = oc_backend.report(e)
    except SystemExit as e:
        if e.code is None or isinstance(e.code, int):
            code = e.code or 0
        else:
            print(e.code, file=sys.stderr, flush=True)
            code = 1
    except Exception:  # noqa: BLE001 — a crash still ends on its exit line, with Python's own traceback and code
        import traceback
        traceback.print_exc()
        sys.stderr.flush()
        code = 1
    print(f"🍴 fork exit {int(code)}", flush=True)
    return code


# @beacon[
#   id=oc-seat@conductor_fork_wait,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Wait for a Conductor fork through its native owner with the caller's program hold checked at arm time and every lap. Retirement returns 9 and unknown authority 5. Preserve the whole account, native cache and context lines, exact re-arms, mirrored wait row and the engine-owned adopted-action recovery notice.,
# ]
def conductor_fork_wait(fork: str, *, max_s: int) -> int:
    """Wait on Conductor fork `fork` and print its account ([ap:CCKOJZ] §9.2, §10). Exit codes: 0 the account is
    printed · 2 still running at `max_s` · 4 needs attention (no account: `oc.sh seat info`, then a fresh fork with the
    same returns and a note; for attempt 1 of an adopted manual handling action, the engine's own retry instead,
    [ap:1AJIEE] §6.3, §6.5) · 5 UNKNOWN. The wait's own progress lines are printed only when no account follows (on
    OpenCode do_wait's prints are held for that, and printed at once if the wait raises)."""
    refused, superseded = _arm_conductor_wait(None)
    if refused is not None:
        return refused
    rearm = f"--fork {fork} --max {FORK_WAIT_MAX}"
    final: list[str] = []
    lines: list[str] = []
    claude = oc_backend.is_claude_handle(fork)
    agy = oc_backend.is_agy_handle(fork)
    from engine.switchboard import waiting
    with waiting(fork):   # stage 1's row for this wait too (spec VXED27 §18, [ap:E9JV6R] point 6), best-effort, quiet
        if claude:
            try:
                with claude_hints():
                    code = oc_claude.wait(fork, max_s=max_s, tail=FORK_RESULT_TAIL, result_text=final,
                                          out=lines.append, superseded=superseded)
            except ConductorHoldUnknown as error:
                return _unknown_wait(error)
        elif agy:
            try:
                code = oc_agy.wait_turn(fork, max_s=max_s, tail=FORK_RESULT_TAIL, result_text=final,
                                        out=lines.append, superseded=superseded)
            except ConductorHoldUnknown as error:
                return _unknown_wait(error)
        else:   # an OpenCode Conductor fork: do_wait's own lines held like the above
            import contextlib
            import io
            held = io.StringIO()
            try:
                with contextlib.redirect_stdout(held):
                    code = wait_any(fork, max_s, tail=FORK_RESULT_TAIL, result_text=final, superseded=superseded)
            except BaseException:
                print(held.getvalue(), end="", flush=True)
                raise
            lines = held.getvalue().splitlines()
    report = final[-1].strip() if final else ""
    adopted = _adopted_manual_action(fork) if code in (oc_backend.EXIT_DONE, oc_backend.EXIT_ATTENTION) else None
    if adopted is not None and not (code == oc_backend.EXIT_DONE
                                    and bool(adopted.get("return_page_ap"))):
        for line in lines:   # spec [ap:1AJIEE] §§6.3, 6.5: the engine owns these returns; one handler, the engine
            print(line, flush=True)
        print(f"⚠️ Conductor fork {fork} ended without a page. It is attempt 1 of the engine's return action "
              f"{adopted['action']}, which holds these returns: the engine reconciles it (a page this attempt already "
              "landed is used), otherwise retries once by itself (attempt 2, its packet naming what this attempt "
              "produced), and hands the returns back to you only by its own notice. Nothing for you to run now: start "
              f"no fork for these returns and leave them to the engine (`oc.sh seat info {fork}` shows what this "
              "attempt did).", flush=True)
        return oc_backend.EXIT_ATTENTION
    if code == oc_backend.EXIT_DONE and report:
        print("── account ──", flush=True)
        print(report, flush=True)
        # On OpenCode do_wait computes no HIT/MISS line for a fork (fork_cache_account is a seat's) and no final
        # context: its idle summary and the first new turn's cache read/write stand in for them.
        for line in _fork_end_lines(fork) if (claude or agy) else [
                f"   {line.strip()}" for line in lines if line.startswith(f"✅ {fork} idle")
                or line.startswith("    turn  0:")]:
            print(line, flush=True)
        return oc_doorbell.Outcome(0, f"🍴 Conductor fork {fork} ended: its account is above")
    for line in lines:
        print(line, flush=True)
    if code in (oc_backend.EXIT_DONE, oc_backend.EXIT_ATTENTION):
        note = shlex.quote(f"fork {fork} died on this return")
        print(f"⚠️ needs attention: Conductor fork {fork} ended without its account. Look (`oc.sh seat info {fork}`), "
              f"then fork again with the same --return and `--note {note}`; a second failure: handle the return "
              "yourself.", flush=True)
        return oc_backend.EXIT_ATTENTION
    if code in (oc_backend.EXIT_RUNNING, oc_backend.EXIT_UNKNOWN):
        return rang(fork, code, wait=rearm)
    return code


def _adopted_manual_action(fork: str) -> dict | None:
    """The engine's adopted manual handling action whose attempt 1 is Conductor fork `fork` (spec [ap:1AJIEE] §6.3:
    the fork --self call transferred its delivered returns there), read read-only from the engine's store; None (today's
    wait words) when there is no store, no such action, or it cannot be read."""
    try:
        from engine.store import Store, default_path
        if not default_path().exists():
            return None
        from engine.switchboard.conductor_forks import manual_attempt_of
        store = Store.reader()
        try:
            return manual_attempt_of(store, fork)
        finally:
            store.close()
    except Exception:  # noqa: BLE001 — unreadable proves no adoption: the wait keeps today's words
        return None


def conductor_fork_of(sid: str, claude: bool) -> bool:
    """Whether session `sid` is a Conductor fork (its labels or metadata: oc_backend.conductor_fork), for `wait --fork`;
    unreadable is False (the Manager fork's bell then answers as today)."""
    try:
        if oc_backend.is_agy_handle(sid):
            host = oc_agy.connect(wait=False)
            record = oc_agy.state(host, oc_agy.resolve_id(sid, host)) or {}
            return oc_backend.conductor_fork(record.get("labels"))
        if claude:
            record = oc_claude.connect(require_seats=False, wait=False).call(
                "state", execution_id=oc_claude.exact_id(sid), wait=False) or {}
            return oc_backend.conductor_fork(record.get("labels"))
        return oc_backend.conductor_fork((oc_get(f"/api/session/{sid}", timeout=20) or {}).get("metadata"))
    except Exception:  # noqa: BLE001
        return False


# @beacon[
#   id=oc-seat@cmd_fork_self,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=`fork --self` keeps the literal current-turn proof and public flags. An acknowledged adopted handling action owns the fork's page, retry, watches and named or batch wakes, so this command returns after launch without a second completion wait. Ordinary and unadopted manual forks retain their caller-owned wait and existing exits; --note remains the named inline-only exception.,
# ]
def cmd_fork_self(a) -> int:
    """Start a manual fork; wait only when the engine has not acknowledged custody of its returns."""
    given = [flag for flag, value in (("--base", getattr(a, "base", None)), ("--socket", getattr(a, "socket", None)),
                                      ("--parent-seat", getattr(a, "parent_seat", None)),
                                      ("--title", getattr(a, "title", None)), ("--no-wait", getattr(a, "no_wait", False)),
                                      ("--timeout", getattr(a, "timeout", None) is not None),
                                      ("--force", getattr(a, "force", False)),
                                      ("--target", getattr(a, "target", None) is not None),
                                      ("--model", getattr(a, "model", None)), ("--row", getattr(a, "row", None)),
                                      ("--allow-gpt62", getattr(a, "allow_gpt62", False)),
                                      ("--then-start", getattr(a, "then_start", False))) if value]   # no author socket
    if given:
        raise SystemExit(f"❌ fork --self takes only --return, --note, --max, --variant and --allow-high-context: the "
                         "fork is this Conductor's own conversation, model and level, and the call is its doorbell "
                         f"({', '.join(given)} given). Nothing started.")
    returns, note = list(getattr(a, "returns", None) or []), getattr(a, "note", None)
    bad = [r for r in returns if not _AP_HANDLE.fullmatch(r)]
    if bad:
        raise SystemExit(f"❌ --return takes the handle of an output that returned, \"[ap:…]\" ({bad[0]!r} given). "
                         "Nothing started.")
    if not returns and not (note or "").strip():
        raise SystemExit("❌ fork --self needs at least one --return \"[ap:‹output›]\" (an output that returned) or a "
                         "--note 'short words' (one line, single-quoted; a message the fork must act on). Nothing started.")
    maximum = getattr(a, "max", None)
    fork = start_conductor_fork(returns=returns, note=note, variant=getattr(a, "variant", None),
                                allow_high_context=getattr(a, "allow_high_context", False))
    rec = getattr(a, "_receipt", None)
    if rec is not None:
        rec.update(session=fork.eid, allocation="created", ignited=True)
    if getattr(fork, "action", None) is not None:
        print(f"   Engine action {fork.action} owns the page and its completion; no caller-owned wait.", flush=True)
        return 0
    return conductor_fork_wait(fork.eid, max_s=FORK_WAIT_MAX if maximum is None else maximum)


def cmd_fork_return(a) -> int:
    """`oc_seat fork --return-action ‹id› [--no-wait]` (spec [ap:1AJIEE] §5.2, the engine's internal launcher form):
    launch the armed return-fork action and return — the engine's detached action watches the fork, so this call
    never waits and never rings a doorbell. Exit 0 the fork started or was adopted · 2 the base's turn holds the
    action pending (retry once it settles) · 5 the launch outcome is unknown · 1 refused, Nothing started."""
    import conductor_fork_return
    action = getattr(a, "return_action", None)
    given = [flag for flag, value in (("--socket", getattr(a, "socket", None)),
                                      ("--parent-seat", getattr(a, "parent_seat", None)),
                                      ("--title", getattr(a, "title", None)),
                                      ("--return", getattr(a, "returns", None)),
                                      ("--note", getattr(a, "note", None)),
                                      ("--max", getattr(a, "max", None)),
                                      ("--timeout", getattr(a, "timeout", None) is not None),
                                      ("--force", getattr(a, "force", False)),
                                      ("--target", getattr(a, "target", None) is not None),
                                      ("--variant", getattr(a, "variant", None)),
                                      ("--model", getattr(a, "model", None)), ("--row", getattr(a, "row", None)),
                                      ("--allow-high-context", getattr(a, "allow_high_context", False)),
                                      ("--allow-gpt62", getattr(a, "allow_gpt62", False)),
                                      ("--then-start", getattr(a, "then_start", False))) if value]   # no author socket
    if given:
        raise SystemExit(f"❌ fork --return-action takes only the engine's action id (and --no-wait): the arm's stored "
                         f"packet, model and variant are the action's own, and the engine watches the fork "
                         f"({', '.join(given)} given). Nothing started.")
    try:
        result = start_return_conductor_fork(action)
    except conductor_fork_return.Pending as pending:
        print(f"⏳ {pending}. The return-fork action stays pending with the engine: rerun `oc.sh seat fork "
              f"--return-action {action}` once the base's turn settles.", flush=True)
        return oc_backend.EXIT_RUNNING
    rec = getattr(a, "_receipt", None)
    if rec is not None:
        rec.update(session=result["execution_id"],
                   allocation="adopted" if result["adopted"] else "created",
                   ignited=True)
    if result["adopted"]:
        return 0
    print(f"   the engine's action {result['action']} (attempt {result['attempt']}) is launched as "
          f"{result['execution_id']}; the engine watches it: no doorbell was rung", flush=True)
    return 0


FORKS_LIMIT = 10


# @beacon[
#   id=oc-seat@cmd_forks,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=`oc_seat forks "[ap:ROOT]" [--live] [--all]`: a program's Conductor forks (labels fork_source conductor) across Claude members (oc_claude_view.program_members), Antigravity members (stored cards by indexed select on program; a host without select is refused, never listed whole), and once CONDUCTOR_FORK_OPENCODE_RELEASED its OpenCode sessions: id, base and number, returns, started, live or its state; default keeps all live forks plus newest 10 finished via oc_common.cap_list (--all shows every historical fork; --live keeps only running ones). What a successor reads at its start (§10).,
# ]
def cmd_forks(a) -> int:
    """List the Conductor forks of one program, oldest first (contract [ap:CCKOJZ] §9.2's companion read)."""
    core = ap_core(a.root or "")
    if not core:
        raise SystemExit("❌ forks takes a program root, \"[ap:ROOT]\"")
    program = f"[ap:{core}]"
    from oc_claude_view import observer_call, program_members
    try:
        with claude_hints():
            host = oc_claude.connect(require_seats=False, wait=False)
            rows = [r for r in program_members(observer_call(host), core).values()
                    if oc_backend.conductor_fork(r.get("labels"))]
            if oc_agy.supported(host):
                agy_raw = oc_agy.select(host, "program", program)  # stored cards, never the unfiltered list
                for r in agy_raw:
                    if not oc_backend.conductor_fork(r.get("labels")):
                        continue
                    rows.append({
                        **r,
                        "first_launched_at": r.get("first_launched_at") or r.get("created"),
                        "live": bool(r.get("busy")) if "busy" in r else oc_agy.socket_occupied(r),
                        "state": r.get("phase") or r.get("state") or "ended",
                    })
    except Exception as e:  # noqa: BLE001 — a host that does not answer lists nothing, loudly
        raise SystemExit(f"❌ forks: the Claude host does not answer ({(str(e) or type(e).__name__).splitlines()[0][:160]}"
                         f"): the Conductor forks of [ap:{core}] are unknown") from None
    if CONDUCTOR_FORK_OPENCODE_RELEASED:   # U2's OpenCode leg, dark with its door: native forks, `live` by status
        from oc_manager_fork import program_forks
        try:
            rows += program_forks(core)
        except Exception as e:  # noqa: BLE001 — OpenCode that does not answer lists nothing, loudly
            raise SystemExit(f"❌ forks: OpenCode does not answer ({(str(e) or type(e).__name__).splitlines()[0][:160]}"
                             f"): the Conductor forks of [ap:{core}] are unknown") from None

    def busy(r: dict) -> bool:
        return r["live"] if "live" in r else oc_backend.seat_busy(r)
    ordered = sorted(rows, key=lambda r: r.get("first_launched_at") or 0)
    footer = None
    if getattr(a, "live", False):
        shown = [r for r in ordered if busy(r)]
    elif getattr(a, "all", False):
        shown = ordered
    else:
        live_rows = [r for r in ordered if busy(r)]
        finished_rows = [r for r in ordered if not busy(r)]
        shown_finished, footer = cap_list(finished_rows, FORKS_LIMIT, flag="--all", noun="finished", tail=True)
        shown = sorted(live_rows + shown_finished, key=lambda r: r.get("first_launched_at") or 0)
    if not shown:
        print(f"no {'live ' if getattr(a, 'live', False) else ''}Conductor forks of [ap:{core}]", flush=True)
        return 0
    for r in shown:
        labels = r.get("labels") or {}
        n, at = labels.get("conductor_n"), r.get("first_launched_at")
        started = time.strftime("%Y-%m-%d %H:%MZ", time.gmtime(at)) if isinstance(at, (int, float)) else "?"
        print(f"🍴 {r.get('execution_id')} · base {labels.get('conductor_id') or r.get('forked_from') or '?'}"
              + (f" (Conductor -{n:03d})" if type(n) is int else "")
              + f" · returns: {_fork_returns(r)} · started {started} · "
              + ("live" if busy(r) else str(r.get("state") or "ended")), flush=True)
    if footer:
        print(footer, flush=True)
    return 0


def fork_before(messages: list[dict], before: str | None, source_busy: bool | None) -> str:
    """The msg_ id a fork stops before. Given: it must be one of the source's messages. Omitted: derived with
    fork_boundary, which is right only from inside the source's own turn (the Manager forking itself, Dan's request its
    latest user message), so the source must be running now. Raises ValueError naming the reason."""
    if before:
        if before not in {m.get("id") for m in messages}:
            raise ValueError(f"{before} is not a message of the source session")
        return before
    if not source_busy:
        raise ValueError("--before omitted, but the source session is not running a turn (or whether it is is unknown); "
                         "the boundary is derived only from inside the source's own turn: pass --before msg_…")
    derived = fork_boundary(messages)
    if not derived:
        raise ValueError("nothing follows the source's latest user message, so the fork has no stable boundary: "
                         "run this from inside its turn, or pass --before msg_…")
    return derived


def resolve_maps(handles: list[str]) -> list[str]:
    """Resolve all --map handles before anything starts; collapse aliases by UUID and keep AP-IDs where available."""
    async def _resolve() -> list[str]:
        maps, seen = [], set()
        async with Workflowy() as wf:
            for handle in handles:
                txt = await wf.call("node", "resolve", {"node_handle": handle})
                try:
                    j, _ = json.JSONDecoder().raw_decode((txt or "").lstrip())
                except (json.JSONDecodeError, ValueError):
                    j = None
                if not isinstance(j, dict) or not j.get("match_count") or not j.get("uuid"):
                    raise SystemExit(f"❌ --map {handle} does not resolve: nothing started")
                if j["uuid"] not in seen:
                    ap = str(j.get("ap_id") or "")
                    maps.append(ap if ap_core(ap) else str(j["uuid"]))
                    seen.add(j["uuid"])
        return maps
    return asyncio.run(_resolve())


# @beacon[
#   id=oc-seat@infer_maps,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Best-effort Project Map inference from the user's configured location: find repositories named by absolute job paths, search each direct map once for exact repository roots, retain AP-IDs in job order and print one outcome line; never blocks a start on missing or unreadable map evidence.,
# ]
async def infer_maps(job_text: str | None = None, *, socket: str | None = None,
                     wf: Workflowy | None = None) -> list[str]:
    """Infer maps for a top-level quick job, using a supplied Workflowy connection or opening one. A socket supplies
    the job text for a direct seat; oc_quick passes its already-read file. Missing/unreadable evidence returns [] and
    every invocation prints exactly one line. Explicit --map resolution remains separate and strict."""
    def reply(text: str) -> dict:
        obj, _ = json.JSONDecoder().raw_decode((text or "").lstrip())
        if not isinstance(obj, dict):
            raise ValueError("unexpected Workflowy reply")
        if obj.get("success") is False or obj.get("error"):
            raise ValueError(str(obj.get("error") or "Workflowy read failed"))
        return obj

    def no_map(reason: str) -> tuple[list[str], str]:
        return [], f"🗺️ no Project Map added ({reason})"

    def repositories(text: str) -> list[str]:
        roots = []
        starts = list(re.finditer(r"(?<![\w])(?:/mnt/[A-Za-z]/|[A-Za-z]:[\\/])", text))
        for i, start in enumerate(starts):
            end = starts[i + 1].start() if i + 1 < len(starts) else len(text)
            raw = re.split(r'''[\r\n`"<>|]''', text[start.start():end], maxsplit=1)[0]
            raw = raw.strip().rstrip(".,;:!?)]}' ")
            if re.match(r"^[A-Za-z]:[\\/]", raw):
                raw = f"/mnt/{raw[0].lower()}/" + raw[3:].replace("\\", "/")
            while raw:
                path = Path(raw)
                # A file, a missing file and a missing subdirectory all start at their nearest existing ancestor.
                while not path.exists() and path != path.parent:
                    path = path.parent
                if not path.is_dir():
                    path = path.parent
                while path != path.parent and not (path / ".git").exists():
                    path = path.parent
                if (path / ".git").exists():
                    root = str(path.resolve())
                    if root not in roots:
                        roots.append(root)
                    break
                # Unquoted prose can follow a path; try its shorter whitespace boundaries without losing spaces
                # inside a real directory name. This never scans a directory's contents.
                parts = raw.rsplit(None, 1)
                raw = parts[0] if len(parts) == 2 else ""
        return roots

    async def infer(client: Workflowy) -> tuple[list[str], str]:
        config = reply(await client.call("system", "config.get", {}))
        location = config.get("project_maps_location")
        if not isinstance(location, str) or not location.strip():
            return no_map("no location set")
        text = job_text
        if text is None:
            _, text = await client.read_note(socket)
        roots = repositories(text)
        if not roots:
            return no_map("the job names no repository")
        alternatives = []
        for i, root in enumerate(roots):
            forms = [re.escape(root)]
            windows = re.fullmatch(r"/mnt/([A-Za-z])(?:/(.*))?", root)
            if windows:
                segments = [windows[1] + ":", *(windows[2] or "").split("/")]
                forms.append(r"[\\/]".join(re.escape(part) for part in segments))
            alternatives.append(f"(?P<repo_{i}>" + "|".join(forms) + ")")
        query = "(?:" + "|".join(alternatives) + r")(?![\w\-/\\]|\.\w)"
        pattern = re.compile(query, re.I)
        matches, seen = [], set()
        for child in await client.children(location.strip()):
            handle = child["uuid"]
            result = await client.call("node", "search", {"root_handle": handle, "query": query,
                                      "is_regex": True, "context_lines": 0, "max_matches": 1})
            # node.search is a compact text report; accept structured fixtures/older replies as well.
            try:
                count = reply(result).get("returned_matches", 0)
            except json.JSONDecodeError:
                footer = re.search(r"\breturned_matches=(\d+)", result)
                if not footer:
                    raise ValueError("unreadable node.search reply")
                count = int(footer[1])
            if int(count) < 1:
                continue
            identity = reply(await client.call("node", "resolve", {"node_handle": handle}))
            uuid = identity.get("uuid")
            if not uuid or not identity.get("match_count"):
                raise ValueError(f"map {handle} is unreadable")
            if uuid in seen:
                continue
            seen.add(uuid)
            ap = str(identity.get("ap_id") or "")
            found = ap if ap_core(ap) else str(uuid)
            hit = pattern.search(result)
            order = int(hit.lastgroup.removeprefix("repo_")) if hit else len(roots)
            matches.append((order, found))
        if not matches:
            return no_map("no map under the location names " + ", ".join(roots))
        matches.sort(key=lambda row: row[0])   # stable: maps of the same repository keep their location order
        maps = [handle for _, handle in matches]
        named_roots = [root for i, root in enumerate(roots) if any(order == i for order, _ in matches)] or roots
        return maps, (f"🗺️ Project Map {', '.join(maps)} added (the job names {', '.join(named_roots)}); "
                      "--no-map to omit")

    try:
        if wf is not None:
            maps, line = await infer(wf)
        else:
            async with Workflowy() as client:
                maps, line = await infer(client)
    except (Exception, SystemExit) as e:
        maps, line = no_map("location unreadable: " + (" ".join(str(e).split())[:160] or type(e).__name__))
    print(line, flush=True)
    return maps


STANDING_PACK = "standing-pack.md"
"""A job naming a file whose path ends so carries its program's standing rules itself (a Conductor's worker standing
pack, read instead of the map): a fresh seat's default then adds no Project Map; --map or --map-levels still do."""


def socket_job_text(socket: str | None) -> str | None:
    """The socket's whole note, read once for a fresh seat's map default (the standing-pack check, then inference);
    None with no socket or on any failure, which leaves the earlier default (inference reads the socket itself)."""
    if not socket:
        return None

    async def _read() -> str:
        async with Workflowy() as wf:
            _, note = await wf.read_note(socket)
            return note
    try:
        return asyncio.run(_read())
    except (Exception, SystemExit):   # an unreadable job never prevents a start
        return None


def _program_policy_maps(program: str | None) -> list[str]:
    """The Project Maps Room's policy for a program names, for a fresh worker's first message or a fork's restamp;
    [] when none or unreadable. Promotions keep their maps (policy_maps carries the legacy scalar map too)."""
    if not program:
        return []
    from oc_common import policy_maps
    from engine.room import Room
    try:
        room = Room.open()
        try:
            data = room.policy(program).get("data") or {}
        finally:
            room.store.close()
    except Exception:  # noqa: BLE001 — an unavailable default map never prevents a start
        return []
    return policy_maps(data.get("policy")) if isinstance(data.get("policy"), dict) else []


# @beacon[
#   id=oc-seat@cmd_quick,
#   role=cmd_quick,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Validate --kind against the reloadable catalog before launch and refuse its contracted self-fork or standing-role conflicts; otherwise preserve existing model row login map posture helper-selection proof and doorbell owners. Forward kind and standing role identically to each native starter without enabling Phase A2 boundaries.,
# ]
def cmd_quick(a) -> int:
    """Start a fresh quick seat/OpenCode fork, or the Manager's one socketless, title-keyed fork call (P1).
    Valid inline --fork-self calls read no stdin. File titles load during argparse, then refuse here before any
    start; the old socket form retains its stale-prompt teaching line. Allow variant and model/login
    (start_manager_fork checks the runtime).
    None rings nothing; a foreground call returns
    its warning/re-arm; a background call owns its bell. getattr defaults also support direct Namespace callers."""
    from oc_common import map_arguments
    timeout = 540 if getattr(a, "timeout", None) is None else getattr(a, "timeout")
    fork_self, forklift = getattr(a, "fork_self", False), getattr(a, "forklift", False)
    doorbell, maximum = getattr(a, "doorbell", None), getattr(a, "max", None)
    socket, title = getattr(a, "socket", None), getattr(a, "title", None)
    allow_high_context = getattr(a, "allow_high_context", False)
    fork_from, before = getattr(a, "fork_from", None), getattr(a, "before", None)
    maps, no_map = getattr(a, "map", None), getattr(a, "no_map", False)
    map_levels = getattr(a, "map_levels", None)
    agent, program = getattr(a, "agent", None), getattr(a, "program", None)
    parent_seat, helper = getattr(a, "parent_seat", None), getattr(a, "helper", False)
    model, variant, target = getattr(a, "model", None), getattr(a, "variant", None), getattr(a, "target", None)
    force, no_wait = getattr(a, "force", False), getattr(a, "no_wait", False)
    row, line = getattr(a, "row", None), getattr(a, "line", None)
    login = getattr(a, "login", None)
    standing_role = getattr(a, "standing_role", None)
    kind_arg = getattr(a, "kind", None)
    if kind_arg is not None and fork_self:
        raise SystemExit("❌ --kind cannot be combined with --fork-self")
    if kind_arg is not None:
        try:
            session_kinds.get_kind(kind_arg)
        except session_kinds.UnknownSessionKind:
            raise SystemExit(f"❌ unknown session kind {kind_arg!r}; registered: "
                             + ", ".join(sk.name for sk in session_kinds.list_kinds())) from None
    if standing_role and kind_arg is not None and kind_arg != "standing":
        raise SystemExit("❌ --standing-role requires --kind standing when --kind is given")
    if not fork_self:
        stray = [flag for flag, value in (("--forklift", forklift), ("--doorbell", doorbell),
                                          ("--max", maximum is not None),
                                          ("--allow-high-context", allow_high_context),
                                          ("--login", login is not None)) if value]
        if stray:
            raise SystemExit(f"❌ {', '.join(stray)} belong to the one-call `--fork-self` (no socket or job text); a "
                             "quick helper names its lead with --parent-seat. Nothing started.")
    if fork_self:
        if getattr(a, "title_from_file", False):
            raise SystemExit("❌ --fork-self refuses --title-file: its caller proof matches the inline title in the "
                             "shell call. Use --title 'short words' (one line, single-quoted). Nothing started.")
        if socket is not None:
            raise SystemExit("❌ --fork-self has no socket form: the fork is this conversation, and its job is what "
                              "was just asked. Run oc.sh seat quick --fork-self [--forklift] --title 'short words' in the "
                             "background (Bash run_in_background: true, timeout: 3600000): the call is its doorbell. "
                             "A Manager meeting this refusal has an old system prompt, started before the merge; "
                             "a fresh Manager Session has the new one. "
                             "Nothing started.")
        given = [flag for flag, value in (("--fork-from", fork_from), ("--before", before), ("--map", maps),
                                          ("--no-map", no_map), ("--map-levels", map_levels),
                                          ("--agent", agent), ("--program", program),
                                          ("--parent-seat", parent_seat), ("--helper", helper),
                                          ("--target", target is not None),
                                          ("--no-wait", no_wait), ("--timeout", getattr(a, "timeout", None) is not None),
                                          ("--force", force), ("--line", line is not None),   # no socket, no line
                                           ("--standing-role", bool(standing_role)),
                                           ("--kind", kind_arg is not None),
                                          ("--then-start", getattr(a, "then_start", False))) if value]   # no author socket
        if given:
            raise SystemExit(f"❌ --fork-self takes only --title, --forklift, --doorbell, --max, --variant, --model, --login, "
                              "--row, --allow-gpt62 and --allow-high-context: "
                             "the fork is the Manager's own conversation and model (unless --model anthropic/…; level "
                             "inherited unless --variant), and the "
                             f"call is its doorbell ({', '.join(given)} given). Nothing started.")
        if not (title or "").strip():
            raise SystemExit("❌ --fork-self needs --title 'short words' (one line, single-quoted, its own for each fork). "
                             "Nothing started.")
        row = checked_row(row, required=not forklift, where=(
            "`oc.sh seat quick --fork-self`, a Manager's fork (with the --forklift hint its row defaults to "
            "FORKLIFT.seed_launch)"))
        fork = start_manager_fork(title=title, forklift=forklift, doorbell=doorbell, variant=variant,
                                  allow_high_context=allow_high_context, model=model, row=row,
                                  **({"allow_gpt62": True} if getattr(a, "allow_gpt62", False) else {}),
                                  **({"login": login} if login is not None else {}))
        rec = getattr(a, "_receipt", None)
        if rec is not None:
            rec.update(session=fork.eid, allocation="created", ignited=True)
        max_s = FORK_WAIT_MAX if maximum is None else maximum
        rearm = f"--fork {fork.eid}{fork_flag(doorbell)} --max {max_s}"
        word = "🚜 forklift" if forklift else "🍴 fork"
        if doorbell == "none":
            print(f"{'🚜 FORKLIFT' if forklift else '🍴 QUICK FORK WORKER'} {fork.eid} · {title} started · no doorbell "
                  f"(--doorbell none): read its final message: oc.sh seat info {fork.eid} "
                  f"--tail {FORK_RESULT_TAIL}", flush=True)
            print(oc_doorbell.seat_wake_line(fork.eid, "--doorbell none", wait=rearm), flush=True)
            settle_packet(fork, announce=True)
            return oc_doorbell.Outcome(0, f"{word} started: {title} · {fork.eid}; no doorbell was requested.")
        if not fork.background:
            print(oc_doorbell.seat_wake_line(fork.eid, "this call ran in the foreground, so it is no doorbell",
                                             wait=rearm), flush=True)
            settle_packet(fork, announce=True)
            return oc_doorbell.Outcome(0, f"{word} started: {title} · {fork.eid}; re-arm with "
                                          f"`{oc_doorbell.SEAT} wait {rearm}`.")
        caller, note = oc_doorbell.identify_caller(f"Manager-Session-{manager_session()}")
        if note:
            print(note, flush=True)
        try:
            return fork_wait(fork.eid, doorbell=doorbell, max_s=max_s, caller=caller)
        finally:
            settle_packet(fork)
    if not fork_from and before:
        raise SystemExit("❌ --before belongs to the fork route (--fork-from)")
    if map_levels and fork_from:
        raise SystemExit("❌ --map-levels assigns a fresh seat's map reading levels; a fork worker (--fork-from) "
                         "cross-checks its maps in full. Nothing started.")
    if map_levels and no_map:
        raise SystemExit("❌ --map-levels sets the reading levels of the maps a seat is given; --no-map gives none: "
                         "choose one. Nothing started.")
    then_start(a, program)   # --then-start's check, before anything starts
    row = checked_row(row, required=not (program or parent_seat or helper or
                                        (kind_arg and session_kinds.get_kind(kind_arg).default_row)), where=(
        "`oc.sh seat quick --fork-from` with no --program, a Manager's fork worker" if fork_from else
        "`oc.sh seat quick` with no --program, --parent-seat or --helper, a Manager-direct quick worker"))
    if fork_from:
        if parent_seat or helper:
            raise SystemExit("❌ --fork-from starts a fork worker, never a helper")
        if variant or target is not None:
            raise SystemExit("❌ with --fork-from the fork keeps the Manager's model and level; to change them pass "
                             "--model provider/model#variant")
        refuse_claude_fork(fork_from)
        source = resolve_sid(fork_from)
        ok, status = oc_status()
        try:
            before = fork_before(oc_messages(source), before, (source in status) if ok else None)
        except ValueError as e:
            raise SystemExit(f"❌ {source}: {e}: nothing started")
        if not getattr(a, "before", None):
            print(f"   fork boundary: before {before} (the first message after the latest user message)", flush=True)
        if maps:
            map_handles = resolve_maps(map_arguments(maps))
        elif no_map:
            map_handles = []
        else:
            try:
                map_handles = _program_policy_maps(program)
            except (Exception, SystemExit):
                map_handles = []
        rec = getattr(a, "_receipt", None)

        def _on_allocated(*, session, socket, agent):
            if rec is not None:
                rec.update(session=session, socket=socket, agent=agent, root=program,
                           allocation="created", ignited=False)

        seal_warning(program)
        sid = start_quick_fork(source=source, before=before, socket=socket, program=program, title=title,
                                model=model, map_handles=map_handles, force=force, row=row, line=line,
                                **({"allow_gpt62": True} if getattr(a, "allow_gpt62", False) else {}),
                                **({"allocated": _on_allocated} if rec is not None else {}))
        if rec is not None:
            rec.update(session=sid, socket=socket, root=program, allocation="created", ignited=True)
    else:
        if not agent:
            raise SystemExit("❌ --agent is required (a quick-* agent), unless --fork-from starts a fork worker")
        map_handles = []
        if maps:
            map_handles = resolve_maps(map_arguments(maps))
        elif not no_map and not (parent_seat or helper):
            job = None if map_levels else socket_job_text(socket)   # --map-levels asks for the default maps
            if job is not None and STANDING_PACK in job:
                print("🗺️ no Project Map added (the job names a standing pack); --map or --map-levels to add one",
                      flush=True)
            else:
                try:
                    map_handles = _program_policy_maps(program)
                except (Exception, SystemExit):
                    pass   # an unavailable default map never prevents a start
                if not map_handles:
                    map_handles = asyncio.run(infer_maps(job, socket=socket) if job is not None
                                              else infer_maps(socket=socket))
        if map_levels and not map_handles:
            print(f"🗺️ --map-levels {map_levels} unused: no Project Map was added", flush=True)
        socket_source = None
        if not (parent_seat or helper):
            import oc_seat_posture as posture   # the program's closures, read once: worker_seat, then the warning
            try:
                closure = posture.Closure() if posture.disabled() else posture.closed_families(program)
            except Exception as error:  # noqa: BLE001 — an unreadable closure refuses the start, never starts as asked
                raise SystemExit(f"❌ {program}: {error}: nothing started") from None
            company = False
            if not posture.disabled() and program:
                from oc_view_research import company_facing
                company = company_facing(program)
            role_box: dict = {"done": False, "role": None, "source": None}
            policy_box: list = []

            def read_socket_role() -> str | None:
                if not role_box["done"]:
                    role_box["done"] = True
                    if program and socket:
                        try:
                            src = program_title_source(socket)
                            role_box["source"] = src
                            role_box["role"] = title_role(src[0], src[1])
                        except Exception as exc:  # noqa: BLE001 — role read failure falls back to --row
                            role_box["source"] = exc
                return role_box["role"]

            def read_policy_once():
                if not policy_box:
                    policy_box.append(posture.read_ladder_policy())
                return policy_box[0]

            agent, model, variant = worker_seat(agent, model=model, variant=variant, program=program, closure=closure,
                                                row=row, socket_role=read_socket_role, read_policy=read_policy_once)
            socket_source = role_box["source"]
            warning_ladder = "implementers"
            cached_ladders = None
            cached_cash = None
            cached_source = None
            if not posture.disabled():
                if row == "RESEARCH.explain":
                    warning_ladder = "prose_writers"
                elif policy_box:
                    pol, pol_src = policy_box[0]
                    if pol:
                        cached_ladders, cached_cash, cached_source = pol["ladders"], pol["cash_routes"], pol_src
                        mapped, _ = resolve_worker_ladder(role_box["role"], row, pol)
                        if mapped:
                            warning_ladder = mapped
            for posture_line in _actionable_posture_lines(posture.posture_lines(
                    [(warning_ladder, "worker", model or posture.model_of_agent(agent))],
                    flag="--agent", closure=closure, company_facing=company,
                    **({"ladders": cached_ladders, "cash_routes": cached_cash, "ladders_source": cached_source}
                       if cached_ladders is not None else {}))):
                print(posture_line, flush=True)
        rec = getattr(a, "_receipt", None)

        def _on_allocated(*, session, socket, agent):
            if rec is not None:
                rec.update(session=session, socket=socket, agent=agent, root=program,
                           allocation="created", ignited=False)

        seal_warning(program)
        sid = start_quick(agent=agent, socket=socket, program=program, title=title, model=model,
                          variant=variant, target=target, parent_seat=parent_seat, helper=helper, force=force,
                          map_handles=map_handles, row=row, line=line,
                          **({"map_levels": map_levels} if map_levels and map_handles else {}),
                          **({"allow_gpt62": True} if getattr(a, "allow_gpt62", False) else {}),
                          **({"allocated": _on_allocated} if rec is not None else {}),
                           **({"standing_role": standing_role} if standing_role else {}),
                           **({"kind": kind_arg} if kind_arg is not None else {}),
                          **({"socket_source": socket_source} if socket_source is not None else {}))
        if rec is not None:
            rec.setdefault("agent", agent)
            rec.update(session=sid, socket=socket, root=program, allocation="created", ignited=True)
    if (armed := then_start(a, program, sid)) is not None:
        return armed
    if no_wait:
        return no_doorbell(sid)
    return rang(sid, wait_any(sid, timeout))


# ------------------------------------------------------------------------------------ fresh seats: dispatch

CAST_CWD = str(Path.home())
"""A Claude cast worker's working directory: neutral, no repository (workers use absolute paths), as for a Claude
Conductor. An OpenCode one is created with no directory, so it gets the server's own (the home folder) and reads
~/AGENTS.md, the worker instructions, exactly as a seat base, its forks and a Conductor's subagent workers did."""


def dispatch_prompt(*, sid: str, socket: str, program: str, lead: bool, pre_pass: bool = False) -> str:
    """The one message a fresh seat receives: who it is and its session id (a Claude seat's instructions use it), then
    the same one line every worker gets: read the Primary Worker Clause, then the socket. A lead seat is told that no
    seat base precedes it (a forked one is told the opposite). Pre-passes also get PLAN, THEN READ."""
    if lead:
        who = (f"You are a LEAD SEAT (session {sid}) in program {program}, started fresh: there is no seat base, so "
               "nothing comes before this message; your role and your instructions are in your socket.")
    else:
        who = f"You are a worker (session {sid}) in program {program}, a session of your own."
    message = f"{who}\n\nRead {PRIMARY_WORKER_CLAUSE}, then read {socket} and follow it exactly."
    return f"{message}\n\n{PLAN_THEN_READ}" if pre_pass else message


def cast_agent(agent: str) -> None:
    """A fresh seat runs a CAST agent (CAST [ap:DDXU5A]): a registered catalog entry with `mode: subagent` that is neither
    a quick agent (its doctrine is the quick-worker folder: `oc_seat quick`) nor the Manager's own. Else: a loud stop
    before anything starts."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", agent or ""):
        raise SystemExit(f"❌ {agent!r} is not an agent name")
    if agent.startswith("quick-"):
        raise SystemExit(f"❌ {agent} is a quick agent: start it with `oc_seat quick` (its doctrine is the quick-worker "
                         "folder's); `dispatch` starts a cast agent (CAST [ap:DDXU5A])")
    spec = agent_catalog.get_agent(agent)
    if spec is None:
        raise SystemExit(f"❌ unregistered cast agent {agent!r} in config/agents.toml: use a registered cast agent name "
                         "(CAST [ap:DDXU5A])")
    if agent.startswith("manager") or spec.mode != "subagent":
        raise SystemExit(f"❌ {agent} is not a cast worker agent: the Manager's agents and the conductor are never "
                         "dispatched (CAST [ap:DDXU5A])")


def validate_cast_runtime(model_ref: dict, agent: str) -> None:
    """An OpenCode fresh seat's read-only checks: the model is enabled in the live catalog at a supported level (as for
    a quick worker), and the cast agent is installed in OpenCode (a new file waits for an idle restart)."""
    validate_quick_runtime(model_ref)
    if not agent_installed(agent):
        raise SystemExit(f"❌ {agent} is not installed in OpenCode; restart OpenCode through restart_oc_server.sh when "
                         "all sessions are idle; nothing started")


def compose_cast_prompt(agent: str) -> dict:
    """A Claude fresh seat's system prompt (claude_headless.seat_prompt.compose_cast_worker_prompt). Same warnings and
    refusals as compose_quick_prompt: doctrine drift warns loudly, never refuses."""
    from claude_headless.seat_prompt import compose_cast_worker_prompt
    try:
        composed = compose_cast_worker_prompt(agent)
    except ValueError as e:
        raise oc_backend.SeatError(f"❌ {e}") from None
    oc_backend.composition_warnings(composed)
    return composed


# @beacon[
#   id=oc-seat@start_dispatch,
#   slice_labels=opc-basic,opc-claude-seats,opc-opencode-sessions,
#   kind=ast,
#   comment=Dispatch a fresh top-level worker or lead through its backend owner; OpenCode creates an explicit-model default-location session with program socket line and pre-pass metadata, prints one concise worker header before delivery, then sends the first prompt under existing admission and under a msg_ id minted before the send, whose result boundary (P3 E1.3, result_stamp) is kept in the first-input record and whose attribution line the prompt asks for. A Conductor caller must still hold the program, checked before creation. A pre-pass reads once for later native forks rather than creating an sb base.,
# ]
def start_dispatch(*, agent: str, socket: str, program: str, lead: bool = False, title: str | None = None,
                   model: str | None = None, variant: str | None = None, target: float | None = None,
                   force: bool = False, lookup_conductor: bool = True, pre_pass: bool = False,
                   row: str | None = None, allow_gpt62: bool = False, line: str | None = None,
                   allocated=None) -> str:
    """Start one fresh seat → its session id (`ses_…` or `cc-…`), printed before the first message is sent so a failed
    send still leaves it on screen. No seat base, no fork, no subagent: Dan's rule is that every program agent is a
    top-level session started by a script. Raises SystemExit, or oc_backend.SeatError (exit codes 4–8) on Claude.
    A Conductor that no longer holds `program` is refused before creation; every other caller passes unchanged.
    The unchanged socket handle is followed by its own role/remediation marker, then automatic or --title detail
    and a best-effort stored per-socket run number; numbering never waits or refuses. A lead pre-pass reads the
     socket's background assignment once and gets PLAN, THEN READ; independent jobs later fork its conversation. Launch stamp:
    oc_seat.dispatch; row --row, else PREPASS.base for a pre-pass, else the socket's role through ROLE_ROWS; the line
    --line, else typed `dispatch.line` in its socket note; the relationship keys through engine.meta.vocab.
    Dan's model ruling precedes admission; Kimi Code admission stays held through creation and the first send."""
    cast_agent(agent)
    if not ap_core(program or ""):
        raise SystemExit("❌ --program \"[ap:PROG]\" is required: a dispatched worker belongs to a program")
    require_conductor_hold(program)
    if target is not None and not 0 < target <= 1:
        raise SystemExit(f"❌ --target {target}: a fraction of the window, above 0 and at most 1 (e.g. 0.40)")
    if pre_pass and not lead:
        raise SystemExit("❌ --pre-pass marks a LEAD pre-pass seat: give --lead too")
    if seat_backend(agent, model) == "claude":
        return start_dispatch_claude(agent=agent, socket=socket, program=program, lead=lead, title=title,
                                     model=model, variant=variant, target=target, force=force,
                                     lookup_conductor=lookup_conductor, pre_pass=pre_pass, row=row, line=line,
                                     **({"allocated": allocated} if allocated is not None else {}))
    run_number = SocketRunNumber(socket)
    guard_socket(socket, force)
    model_ref = parse_model_ref(model or agent_model(agent))
    embedded = model_ref.get("variant")
    if embedded and variant and embedded != variant:
        raise SystemExit("❌ --model #thinking conflicts with --variant; choose one thinking level")
    explicit = variant or embedded
    variant = explicit or agent_variant(agent)
    if variant:
        model_ref["variant"] = variant
    gpt62_launch_guard.check_launch(model_ref, agent=agent, allow_gpt62=allow_gpt62)
    model_str = f"{model_ref['providerID']}/{model_ref['id']}"
    validate_cast_runtime(model_ref, agent)
    cond = conductor_of(program) if lookup_conductor else None
    seat_role = "lead" if lead else "worker"
    facts: dict = {}
    full_title = f"{title_prefix(program, cond)} ▸ {'seat' if lead else 'worker'} · {socket_title(socket, title, agent=agent, program_worker=True, run_number=run_number, facts=facts)}".strip()
    line = vocab.clean_line(line) or facts.get("line")
    meta = vocab.opencode(vocab.Start("seat", launch_stamp_for(launcher="oc_seat.dispatch", program=program,
                                                               socket=socket, row=row,
                                                               default="PREPASS.base" if pre_pass else None,
                                                               facts=facts),
                                      program=program, socket=socket, line=line, conductor=cond, fresh=True,
                                      seat_role=seat_role, pre_pass=True if pre_pass else None,
                                      manager_session=manager_session()),
                          agent=agent, model=model_str, variant=variant, context_target=target)
    with oc_kimi_seats.launch_gate(model_ref, agent=agent, variant=variant):
        code, s = oc_create_session(title=full_title, agent=agent, model=model_ref, metadata=meta)
        if code != 200 or not isinstance(s, dict) or not s.get("id"):
            raise SystemExit(f"❌ creating the session → {code}: {str(s)[:300]}")
        sid = s["id"]
        if allocated is not None:
            allocated(session=sid, socket=socket, agent=agent)
        print(f"🚀 {'LEAD SEAT' if lead else 'WORKER'} {sid} · {agent} ({model_str} · {level_label(explicit, agent)}) · "
              f"fresh · socket {socket}" + (" · PRE-PASS" if pre_pass else ""), flush=True)
        mid = new_message_id(time.time() * 1000)        # the input id, chosen before the send (P3 E1.3)
        boundary, asks = result_stamp(sid, socket, mid, None)
        first = record_first_input(sid, "opencode", dispatch_prompt(sid=sid, socket=socket, program=program, lead=lead,
                                                                    pre_pass=pre_pass) + "\n\n" + asks,
                                   send_stamp_for("launch", leg=1, socket=socket, line=line), socket=socket,
                                   message_id=mid, result_boundary=boundary)
        send(sid, first["text"], stamp=first["stamp"], id=first["message_id"])
    return sid


# @beacon[
#   id=oc-seat@start_dispatch_claude,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Starts a fresh Claude Code Max seat with the cast prompt and launch stamp, adding PLAN THEN READ to a pre-pass's first message. Its first input's UUID is chosen before the send and its result boundary (P3 E1.3, result_stamp) kept with the first-input record, the attribution line asked for in the input. Prints one compact quota line and one concise header, omitting routine acknowledged-delivery chatter while warning on unacknowledged delivery. The native owner admits and acknowledges the launch, and optional allocated(session, socket, agent) fires at registration before delivery. Labels and record fields through engine.meta.vocab, with the line.,
# ]
def start_dispatch_claude(*, agent: str, socket: str, program: str, lead: bool = False, title: str | None = None,
                          model: str | None = None, variant: str | None = None, target: float | None = None,
                          force: bool = False, lookup_conductor: bool = True, pre_pass: bool = False,
                          row: str | None = None, line: str | None = None, allocated=None) -> str:
    """One fresh seat as a top-level Claude Code session → its `cc-…` id, printed as soon as the host has registered it.
    Role `worker` (append; Bash/Read/Edit/Write/Grep/Glob/WebFetch/WebSearch/TaskStop, no Agent) for a worker and
    a lead seat alike; the first message says which. Title keeps socket then own role/remediation marker before
    automatic or --title detail and a best-effort stored per-socket run number; unavailable role/number evidence
    never refuses a launch, and numbering never waits. pre_pass labels a lead seat a pre-pass: author jobs fork it, and
    resume refuses it without --extend. Its first message includes PLAN, THEN READ. The launch stamp, the line and the
    relationship keys match start_dispatch's, in the host's spelling (engine.meta.vocab)."""
    choice = oc_backend.claude_launch_choice(agent=agent, model=model, variant=variant)
    run_number = SocketRunNumber(socket)
    guard_socket(socket, force, claude=True)
    composed = compose_cast_prompt(agent)
    cond = conductor_of(program) if lookup_conductor else None
    who = "LEAD SEAT" if lead else "WORKER"
    facts: dict = {}
    full_title = f"{title_prefix(program, cond)} ▸ {'seat' if lead else 'worker'} · {socket_title(socket, title, agent=agent, program_worker=True, run_number=run_number, facts=facts)}".strip()
    line = vocab.clean_line(line) or facts.get("line")
    labels, provenance = vocab.claude(
        vocab.Start("seat", launch_stamp_for(launcher="oc_seat.dispatch", program=program, socket=socket, row=row,
                                             default="PREPASS.base" if pre_pass else None, facts=facts),
                    program=program, socket=socket, line=line, conductor=cond, fresh=True,
                    seat_role="lead" if lead else "worker", pre_pass=True if pre_pass else None,
                    manager_session=manager_session()),
        title=full_title, variant=choice["effort"], model_ref=choice["model_ref"], **prompt_labels(composed))
    eid = oc_claude.new_execution_id()

    def announce(execution_id: str, _record: dict) -> None:
        if allocated is not None:
            allocated(session=execution_id, socket=socket, agent=agent)
        print(f"🚀 {who} {execution_id} · {agent} ({choice['model_ref']} · Claude Code on Max) · fresh · "
              f"socket {socket}" + (" · PRE-PASS" if pre_pass else ""), flush=True)

    mid = str(uuid.uuid4())                             # the input UUID, chosen before the send (P3 E1.3)
    boundary, asks = result_stamp(eid, socket, mid, None)
    with claude_hints():
        first = record_first_input(eid, "claude", dispatch_prompt(sid=eid, socket=socket, program=program, lead=lead,
                                                                  pre_pass=pre_pass) + "\n\n" + asks,
                                   send_stamp_for("launch", leg=1, socket=socket, line=line), socket=socket,
                                   message_id=mid, result_boundary=boundary)
        res = oc_claude.start(socket_guard=not force, model=choice["model"], effort=choice["effort"], system_prompt=composed["text"],
                              prompt=first["text"],
                              role="worker", cwd=CAST_CWD, **provenance, agent=agent, context_target=target,
                              labels=labels, execution_id=eid, on_id=announce, out=_claude_start_out(),
                              stamp=first["stamp"], message_uuid=first["message_id"])
    if not res["acknowledged"]:
        print(f"   ⚠️ first message {res['message_uuid'][:8]} · accepted and durable, not yet acknowledged", flush=True)
    return eid


# @beacon[
#   id=oc-seat@cmd_dispatch,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=`oc_seat dispatch`: start fresh program workers and lead pre-passes through start_dispatch with an explicit GPT-6.2 replay override when supplied; preserve checked rows the warning-only seal notice and the caller's wait or no-wait doorbell. Independent author jobs fork the completed pre-pass.,
# ]
def cmd_dispatch(a) -> int:
    a.row = checked_row(getattr(a, "row", None))
    seal_warning(a.program)
    then_start(a, a.program)   # --then-start's check, before anything starts
    rec = getattr(a, "_receipt", None)

    def _on_allocated(*, session, socket, agent):
        if rec is not None:
            rec.update(session=session, socket=socket, agent=agent, root=a.program,
                       allocation="created", ignited=False)

    sid = start_dispatch(agent=a.agent, socket=a.socket, program=a.program, lead=a.lead, title=a.title, model=a.model,
                         variant=a.variant, target=a.target, force=a.force,
                         pre_pass=getattr(a, "pre_pass", False), row=getattr(a, "row", None),
                         line=getattr(a, "line", None),
                         **({"allow_gpt62": True} if getattr(a, "allow_gpt62", False) else {}),
                         **({"allocated": _on_allocated} if rec is not None else {}))
    if rec is not None:
        rec.update(session=sid, socket=a.socket, agent=a.agent, root=a.program, allocation="created", ignited=True)
    if (armed := then_start(a, a.program, sid)) is not None:
        return armed
    if a.no_wait:
        return no_doorbell(sid)
    return rang(sid, wait_any(sid, a.timeout))


# @beacon[
#   id=oc-seat@cmd_socket,
#   role=cmd_socket,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=List ordinary OpenCode Claude and Antigravity socket sessions newest first with each backend state; pure read without doorbell boilerplate.,
# ]
def cmd_socket(a) -> int:
    ok, status = oc_status()
    try:
        sessions = oc_sessions()
    except OSError:
        sessions, ok = [], False
    rows = socket_rows(a.socket, sessions, ok, status)
    if not ok:
        print("⚠️  could not read /api/session/active: busy or idle is unknown for every OpenCode row below")
    if not rows:
        print(f"(no session was ever started on {a.socket})")
        return 0
    for created, sid, state, kind, title in rows:
        print(f"{sid} · {state} · {kind} · created {hms(created)} · {title[:90]}")
    return 0


def socket_rows(socket: str, sessions: list[dict], ok: bool, status: dict) -> list[tuple]:
    """Every session ever started on one socket, both backends, newest first: (created ms, id, BUSY · idle · ? · trimmed into 📦 History, kind,
    title). `sessions`/`ok`/`status` are OpenCode's list and /api/session/active (oc_status)."""
    core = ap_core(socket) or socket
    rows = []
    for s in sessions:
        md = s.get("metadata") or {}
        on = md.get("socket") or ""
        if on and (ap_core(on) or on) == core:
            flavour = (" · fork" if md.get("fork") else " · quick" if md.get("quick") else
                       f" · fresh {md.get('seat_role') or ''}".rstrip() if md.get("fresh") else "")
            state = ("BUSY" if s["id"] in status else "idle") if ok else "?"
            rows.append(((s.get("time") or {}).get("created") or 0, s["id"], state, f"{md.get('kind') or '?'}{flavour}",
                         s.get("title") or ""))
    for c in claude_sessions_on_socket(socket):
        created = int(float(c.get("created") or 0) * 1000)          # host records: epoch seconds
        lab = c.get("labels") or {}
        flavour = " · quick" if c.get("quick") else (f" · fresh {lab.get('seat_role') or ''}".rstrip() if lab.get("fresh")
                                                    else "")
        rows.append((created, c["id"], "BUSY" if c.get("busy") else "trimmed into 📦 History" if c.get("archived") else "idle",
                      f"{c.get('kind') or '?'}{flavour} · Claude Code", c.get("title") or ""))
    for c in agy_session_rows(socket):
        rows.append((int(c["created"] * 1000), c["id"], c["state"], f"{c['kind']} · quick · Antigravity",
                     c["title"]))
    rows.sort(key=lambda r: r[0], reverse=True)
    return rows


def agy_session_rows(socket: str) -> list[dict]:
    """Keep the host's collection phase separate from independent socket occupancy/work facts."""
    try:
        records = oc_agy.sessions_on_socket(socket)
    except oc_backend.SeatError as error:
        # Optional neighbour discovery never blocks an existing backend's launch.
        if oc_backend.host_socket().exists():
            print(f"⚠️ Antigravity sessions on {socket} are unknown: {error}", flush=True)
        # Reuse the existing first-input recovery records, not a second registry.
        # A known native launch must never drop into the socket-note-only done rule
        # merely because its host observer is unavailable.
        rows = []
        root = first_input_path("agy-").parent
        if root.is_dir():
            for path in root.glob("agy-*.json"):
                try:
                    first = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if first.get("backend") == "antigravity" and oc_backend.same_socket(first.get("socket"), socket):
                    rows.append({"id": first["session"], "socket": socket,
                                 "created": first.get("recorded_at") or 0, "title": "Native host state unavailable",
                                 "kind": "seat", "busy": True, "state": "?", "labels": {}})
        return rows
    rows = []
    for record in records:
        phase = record.get("phase") or "unknown"
        labels = record.get("labels") or {}
        occupied = oc_agy.socket_occupied(record)
        rows.append({"id": record["execution_id"], "socket": record.get("socket"),
                     "created": record.get("created_at") or record.get("first_launched_at") or 0,
                     "title": labels.get("title") or "", "kind": labels.get("kind") or "seat",
                     "busy": occupied, "phase": phase,
                     "state": "?" if phase == "unknown" else "BUSY" if occupied else phase,
                     "labels": labels})
    return rows


def claude_sessions_on_socket(socket: str) -> list[dict]:
    """Every Claude session ever started on this socket (oc_claude.sessions_on_socket), newest first. One fast attempt
    (the reader's own policy, never a wait: an optional listing must not inherit a host restart's wait). No Claude host
    at all → none; a host that does not answer → none, said loudly."""
    try:
        return oc_claude.sessions_on_socket(socket)
    except oc_backend.SeatError as e:
        if e.exit_code == oc_backend.EXIT_NO_HOST and not oc_backend.host_socket().exists():
            return []
        print(f"⚠️  Claude sessions on {socket} are not listed: {str(e).splitlines()[0][:200]}", flush=True)
        return []


# ------------------------------------------------------------------------------------ wait

def proxy_retry_state(sid: str) -> dict:
    """One short shared status read: concurrent exact retries and unresolved relay facts, or explicit unavailable."""
    from oc_stream_status import read_status
    return read_status(sid, timeout=3)


def fmt_retry_state(s: dict) -> str:
    """Compatibility entry point, using the same formatter as the boom."""
    from oc_stream_status import format_retry
    return format_retry(s)


def _error_words(err, retry: dict | None = None) -> str | None:
    """One OpenCode error object (an assistant message's, or the idle marker's own) as one line: its type, status and
    retry, then its message; None for none."""
    if not err:
        return None
    if not isinstance(err, dict):
        return str(err)[:300]
    bits = [str(err.get("type") or "error")]
    if err.get("status"):
        bits.append(str(err["status"]))
    if (retry or {}).get("attempt"):
        bits.append(f"(after retry {retry['attempt']})")
    msg = str(err.get("message") or "").strip().replace("\n", " ")
    return " ".join(bits) + (f": {msg[:300]}" if msg else "")


def _last_api_error(msgs: list[dict]) -> str | None:
    """The error on the session's newest assistant message, if it ended on one (e.g. a 429 the proxy finally passed on),
    as one line; None when it ended cleanly."""
    for m in reversed(msgs or []):
        if msg_type(m) == "assistant":
            return _error_words(m.get("error"), m.get("retry"))
    return None


# @beacon[
#   id=oc-seat@_turn_error,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The OpenCode adapter's one error reader (private: _turn_end, and info for its last-turn line): the error on the newest assistant message, else the server's closing idle marker's own (a turn that failed before writing an assistant message), else that marker's outcome failed → {category, text}: category interrupted when the marker says OpenCode interrupted the turn, else failed. None for a clean end. The error's words never decide.,
# ]
def _turn_error(msgs: list[dict]) -> dict | None:
    """How the session's newest turn ended, when on an error its server recorded → ``{"category", "text"}``; None for a
    clean end. The newest assistant message's error first (the line `wait` and `info` have always printed), else the
    closing idle marker's own error, else that marker's outcome ``failed``. The category is the marker's outcome
    (oc_seat.outcome_of): ``interrupted`` (OpenCode stopped the turn) or ``failed``."""
    idle = msgs[-1] if msgs and msg_type(msgs[-1]) == "idle" else {}
    outcome = outcome_of(msgs)
    text = (_last_api_error(msgs) or _error_words(idle.get("error"))
            or ("OpenCode reported that the turn failed" if outcome == "failed" else None))
    if not text:
        return None
    return {"category": "interrupted" if outcome == "interrupted" else "failed", "text": " ".join(text.split())}


def outcome_of(msgs: list[dict]) -> str:
    """How the session's last run ended, from the server's closing `idle` marker: succeeded · failed · interrupted."""
    o = (msgs[-1].get("outcome") if msgs and msg_type(msgs[-1]) == "idle" else None) or "?"
    return str(o.get("type") or o) if isinstance(o, dict) else str(o)


def own_shells(sid: str, session: dict | None = None) -> list[dict]:
    """The session's own RUNNING background shells (OpenCode's shell tool with `background: true`, which resumes the
    session when one ends), through oc_client's shared loaded-location registry read. An evicted folder is never
    booted and runs no shell. [] when none; raises when unreadable."""
    from oc_client import oc_running_shells
    if session is None:
        session = oc_get(f"/api/session/{sid}", timeout=20)
    location = session.get("location") if isinstance(session, dict) else None
    directory = location.get("directory") if isinstance(location, dict) else None
    if not directory:
        return []
    return oc_running_shells(directories=[directory], timeout=10, get=oc_get).get(sid, [])


def shell_reason(shells: list[dict]) -> str:
    """One stable phrase (ids and command heads, no clock) naming an idle session's running background shells."""
    named = "; ".join(f"{sh.get('id') or '?'} `{' '.join(str(sh.get('command') or '').split())[:80]}`"
                      for sh in shells[:3])
    more = f" (+{len(shells) - 3} more)" if len(shells) > 3 else ""
    return f"idle, waiting on its own background shell{'s' if len(shells) > 1 else ''} {named}{more}"


UNSENT_GRACE = 120.0


# @beacon[
#   id=oc-seat@do_wait,
#   role=do_wait,
#   slice_labels=opc-basic,opc-seat-lifecycle,opc-opencode-sessions,opc-host-callers,
#   kind=ast,
#   comment=Follow OpenCode's stored cards with the canonical verdict and a Conductor hold fence at arm time and each lap. Preserve Manager doorbells, final accounting and exits; retirement returns 9 and unread authority returns 5, never completion. No session is interrupted, archived or deleted.,
# ]
def do_wait(sid: str, max_s: int, after: int = 0, superseded=None, tail: int = 1500,
            result_text: list[str] | None = None, *, all_turns: bool = False) -> int:
    """Follow to idle, then report the session's own new turns. `after` > 0 (a follow-up via `resume`) skips the first
    `after` own turns, so only the follow-up's turns/cost/text are reported. Any cache account remains explicitly
    the original fork's first NEW call, derived before slicing, not a follow-up warmth claim.
    While busy, prints the proxy's retry state whenever it changes; every return but done prints the one relay
    marker (oc_relay_marker) from that lap's short proxy read when it says something; `seat info SID --relay` has
    the exact list. Observation adds no wake or native done proof.
    The exit codes
    are the Claude wait's where they mean the same: a server that cannot be read is UNKNOWN (5 at --max, observed
    again until then: a restarting server comes back), never "still running"; `superseded` as in oc_claude.wait.
    A turn that ended on an error is attention, exit 4, as on Claude (seat_turn.turn_end's reading, its error printed);
    `tail` is the result budget on either runtime; Manager forks also signal interrupted work with exit 4.
    Callers that need typed end facts read seat_turn.turn_end; no prompt text binds an outcome."""
    refused, superseded = _arm_conductor_wait(superseded)
    if refused is not None:
        return refused
    from oc_relay_marker import relay_marker
    from oc_stream_status import retry_lines
    import seat_turn
    t0 = time.time()
    deadline = time.monotonic() + max_s
    seen, said, rs, phase = None, None, None, None
    noted = None
    observer = seat_turn._hold_observer.set(lambda: seat_turn._check_handover(superseded))
    try:
        seat_turn._check_handover(superseded)
        for current in seat_turn.follow(sid, deadline=deadline):
            rs = proxy_retry_state(sid)  # still one short read per lap, also available on handover/gone returns
            seat_turn._check_handover(superseded)
            turn = seat_turn.turn_end(sid, record=current)
            phase, msgs = turn.phase, turn.evidence.get("messages") or []
            reason = "; ".join(_dedupe_reasons(turn.reasons[1:] if turn.error else turn.reasons))   # an error's own line: once, below
            if phase == "gone":
                raise SystemExit(f"❌ {sid}: {reason}")
            if phase == "unknown" and reason != said:
                print(f"❓ {sid} unknown: {reason}", flush=True)
            elif phase != "unknown" and reason and reason != noted:
                print(f"{'⚙️ ' if phase in ('running', 'waiting') else '  '} {sid} {reason}", flush=True)
            if phase != "unknown":
                noted = reason
            said = reason if phase == "unknown" else None
            lines = tuple(retry_lines(rs, sid, since=t0 - 60))
            if lines and lines != seen:
                for line in lines:
                    print(line, flush=True)
                seen = lines
            if phase in ("done", "attention"):
                break
        else:
            turn = seat_turn._card_turn(current, evidence=turn.evidence, watched=seat_turn._watched(sid))
            phase = turn.phase
            reason = "; ".join(turn.reasons[1:] if turn.error else turn.reasons)
            for line in retry_lines(rs, sid, only_backoff=True):
                print(line)
            if phase == "unknown":
                print(f"❓ {sid} UNKNOWN after {max_s}s: {reason}. Never treat it as done; read its socket for landed "
                      f"work, and call `{SEAT_HINT} wait {sid} --max {max_s}` again.")
                return oc_backend.EXIT_UNKNOWN
            print(f"⏳ {sid} still {phase} after {max_s}s" + (f" ({reason})" if reason else "")
                  + f" — call `{SEAT_HINT} wait {sid} --max {max_s}` again")
            return 2
        api_err = turn.error["text"] if turn.error else None
        if api_err:
            print(f"❌ {sid} idle on {api_err}")
        code, session = oc_request("GET", f"/api/session/{sid}")
        if code != 200 or not isinstance(session, dict):
            raise SystemExit(f"❌ {sid} idle, but session accounting is unavailable (GET → {code}); no cost claimed")
        meta = session.get("metadata") or {}
        try:
            asst, inherited = split_session_turns(session, msgs)
        except (ValueError, TypeError, AttributeError, OverflowError) as e:
            line = format_fork_cache(fork_cache_account(session, msgs), original=bool(after))
            if line:
                print(line)
            raise SystemExit(f"❌ {sid} idle, but {e}; no cost claimed") from e
        account_line = format_fork_cache(fork_cache_account(session, msgs), original=bool(after))
        if after:
            asst, inherited = asst[after:], []
        total = sum(msg_cost(m) for m in asst)
        print(f"{'⚠️ ' if phase == 'attention' else '✅' if result_text is None else '·'} {sid} idle · "
              f"{meta.get('kind', 'session')} · {len(asst)} turn(s) · "
              f"${total:.4f} · outcome {outcome_of(msgs)}" + (" · follow-up only (earlier turns excluded)" if after else ""))
        if inherited:
            copied_cost = sum(msg_cost(m) for m in inherited)
            print(f"   excludes ${copied_cost:.4f} copied history ({len(inherited)} turn(s)); charged in the source session(s)")
        shown_turns, more_turns = cap_list(
            list(enumerate(asst)), None if all_turns else 3, tail=True, flag="--all", noun="turns"
        )
        for k, m in shown_turns:
            try:
                print(fmt_turn(k, m))
            except (ValueError, TypeError, AttributeError, OverflowError):
                print(f"    turn {k:>2}: token details unavailable · ${msg_cost(m):.4f}")
        if more_turns:
            print(f"   {more_turns}")
        if account_line:
            print(account_line)
        final = msg_text(asst[-1]).strip() if asst else ""
        if result_text is not None:
            result_text.append(final)
        if final:
            print("---")
            print(final[-tail:])
        manager = meta.get("fork_source") == "manager"
        if manager and not final:
            print(f"⚠️ needs attention: {sid} ended without a final Result.")
        if phase == "attention" or (manager and (outcome_of(msgs) == "interrupted" or not final)):
            return oc_backend.EXIT_ATTENTION
        return 0
    except ConductorHoldUnknown as error:
        return _unknown_wait(error)
    except seat_turn._HandedOver as error:
        print(str(error), flush=True)
        return oc_backend.EXIT_HANDED_OVER
    finally:
        seat_turn._hold_observer.reset(observer)
        marker = relay_marker(rs, sid) if phase not in ("done", "attention", "gone") else None
        if marker:
            print(marker, flush=True)


# @beacon[
#   id=oc-seat@wait_any,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Route waits through the native owner with the shared Conductor hold callback armed once, including direct callers outside cmd_wait. Preserve tail, final text and existing outcomes; unread authority is unknown and supersession is handed over.,
# ]
def wait_any(sid: str, max_s: int, superseded=None, tail: int | None = None,
             result_text: list[str] | None = None) -> int:
    """Wait through the id's backend, optionally returning final text; typed facts use seat_turn.turn_end."""
    refused, superseded = _arm_conductor_wait(superseded)
    if refused is not None:
        return refused
    extra = {"result_text": result_text} if result_text is not None else {}
    try:
        if oc_backend.is_agy_handle(sid):
            return oc_agy.wait(sid, max_s=max_s, superseded=superseded, **extra,
                               **({"tail": tail} if tail is not None else {}))
        if oc_backend.is_claude_handle(sid):
            with claude_hints():
                return oc_claude.wait(sid, max_s=max_s, superseded=superseded, **extra,
                                      **({"tail": tail} if tail is not None else {}))
        return do_wait(sid, max_s, superseded=superseded, **extra, **({"tail": tail} if tail is not None else {}))
    except ConductorHoldUnknown as error:
        return _unknown_wait(error)


def rang(target: str, code: int, *, wait: str | None = None, why: str = oc_doorbell.WAIT_ENDED) -> int:
    """A wait that returned while `target` still runs (2 still running, 5 UNKNOWN) leaves the caller no doorbell:
    print the one wake line (oc_doorbell.seat_wake_line; `wait` = its re-arm arguments) and pass the code through."""
    if code in (oc_backend.EXIT_RUNNING, oc_backend.EXIT_UNKNOWN):
        if code == oc_backend.EXIT_RUNNING:
            headline = (f"⏳ still running: {target}; re-arm with `{oc_doorbell.SEAT} wait "
                        f"{wait or f'{target} --max {oc_doorbell.WAKE_MAX}'}`.")
            print(headline, flush=True)
            code = oc_doorbell.Outcome(code, headline)
        print(oc_doorbell.seat_wake_line(target, why, wait=wait), flush=True)
    return code


QUICK_RESULT_WAIT_S = 20


# @beacon[
#   id=oc-seat@quick_result,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=A stopped quick Conductor's ring line: its program root from its own record (Claude host labels or OpenCode metadata, unless given), then one live read of the root's quick_state through the light client → `📌 result [ap:…] · quick_state ‹state› · program [ap:ROOT]`. Not a quick Conductor, or anything unreadable: prints nothing.,
# ]
def quick_result(sid: str, root: str | None = None) -> None:
    """Print the program's result handle from its root's quick_state once its quick Conductor `sid` has stopped, so the
    Manager's next read is exact (a later leg's Result, not the job its Conductor's last line may name)."""
    try:
        if root is None:
            if oc_backend.is_claude_handle(sid):
                r = oc_claude.connect(require_seats=False, wait=False).call("state", execution_id=sid, wait=False) or {}
                labels = r.get("labels") if isinstance(r.get("labels"), dict) else {}
                role = r.get("role")
                core = labels.get("program_core")
                root = r.get("program") or (f"[ap:{core}]" if core else None)
            else:
                labels = (oc_get(f"/api/session/{sid}", timeout=20) or {}).get("metadata") or {}
                role, root = labels.get("kind"), labels.get("program")
            if "conductor" not in (role, labels.get("kind")) or not labels.get("quick_program") or not root:
                return

        from engine.room import Room
        room = Room.open()
        try:
            kind = (room.program(root).get("data") or {}).get("kind")
        finally:
            room.store.close()
        if kind != "quick":
            return

        async def read() -> str:
            async with WorkflowyHTTP() as wf:
                return (await wf.read_note(root))[1]
        note = run_bounded(read, QUICK_RESULT_WAIT_S)
        state = ((extract_yaml_block(note, "quick_state") or {}).get("quick_state")
                 or (extract_yaml_block(note, "policy") or {}).get("quick_state") or {})
        if not isinstance(state, dict):
            state = {}
    except Exception:  # noqa: BLE001 — a courtesy line: the Conductor's own last line still names its job
        return
    if state.get("state"):
        result = state.get("result")
        print(f"📌 {'result ' + str(result) if result else 'no result yet'} · quick_state {state['state']} · "
              f"program {root}", flush=True)


def no_doorbell(sid: str) -> int:
    """A `--no-wait` start returns while its session runs, and a top-level session never notifies its starter: the
    one wake line, then 0."""
    print(oc_doorbell.seat_wake_line(sid, oc_doorbell.NO_NOTICE), flush=True)
    return 0


def _ring_on(target: str, caller, *, keep_others: bool = False, force: bool = False):
    """A Manager's Bell on one target (oc_doorbell.arm), its lines printed; the caller checks `refused` (exit 9)."""
    bell = oc_doorbell.arm(target, caller, keep_others=keep_others, force=force)
    for line in bell.lines:
        print(line, flush=True)
    return bell


# @beacon[
#   id=oc-seat@launched_conductors,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Find a forklift's Conductors only by typed launched_by facts: retain existing Claude and OpenCode readers, and for a native Manager fork include stored native worker or Conductor role selections with standing_role conductor. Fast unavailable-source reads stay qualified; no registry mutation or successor inference.,
# ]
def launched_conductors(fork: str, *, host=None) -> tuple[list[dict], str | None]:
    """The Conductors whose `launched_by` names `fork` → ([{id, backend, root, quick, ignited}], why OpenCode could not
    be read, or None). A native OpenCode forklift also tolerates an unavailable Claude host, reporting it; the Claude
    half is one fast attempt (never a wait), because a lookup must not hang a doorbell that has already rung.
    A record counts as ignited once an input was sent to it (Claude: its host `state` carries
    last_input_uuid; OpenCode: a user message in its history or inbox); one that never was is a launch that failed
    after its record existed. Asks inventory by launched_by on a host that answers the questions and keeps today's
    two-week bound on those rows (the host's own default window, [ap:BQKQDF] item 59: all ages answered differently
    on the live store), else exhausts the default-window Claude summary pages; reads no registry. A native fork
    includes native launches by their stored role and exact launched_by label, never a title or report guess."""
    found = []
    claude_unknown = None
    asked = False
    try:
        host = host or oc_claude.connect(require_seats=False, wait=False)   # a lookup: one fast attempt, never a wait
        call = lambda method, **params: host.call(method, wait=False, **params)  # noqa: E731
        asked = oc_backend.asks_questions(host)
        if asked:   # the fork's own rows, under today's two-week bound (list_view's default window; item 59)
            from claude_headless.client import ask_inventory
            from claude_headless.host import list_view
            records = list_view(oc_backend.question_pages(ask_inventory, call, "launched_by", fork, fields="summary"), {})
        else:
            records = list_all(call, summary=True)
    except oc_backend.SeatError as e:
        if not fork.startswith(("ses_", "agy-")):
            raise
        records = []
        claude_unknown = "Claude host unavailable: " + str(e).splitlines()[0][:160]
    for r in records:
        labels = r.get("labels") if isinstance(r, dict) and isinstance(r.get("labels"), dict) else {}
        if labels.get("launched_by") != fork or "conductor" not in (r.get("role"), labels.get("kind")):
            continue
        eid = str(r.get("execution_id") or "")
        state = r if asked else (host.call("state", execution_id=eid, wait=False) or {})
        found.append({"id": eid, "backend": "claude", "root": r.get("program") or labels.get("program_core") or "?",
                      "quick": bool(labels.get("quick_program")), "ignited": bool(state.get("last_input_uuid"))})
    native_unknown = None
    if fork.startswith("agy-"):
        try:
            native_host = oc_agy.connect(wait=False)
            native_rows = []
            for role in ("worker", "conductor"):
                native_rows.extend(oc_agy.select(native_host, "role", role))
            for record in native_rows:
                labels = record.get("labels") or {}
                if labels.get("launched_by") != fork or "conductor" not in (
                        record.get("role"), labels.get("standing_role")):
                    continue
                found.append({"id": record["execution_id"], "backend": "antigravity",
                              "root": record.get("program") or labels.get("program_core") or "?",
                              "quick": bool(labels.get("quick_program")), "ignited": bool(record.get("last_input_uuid"))})
        except (oc_backend.SeatError, OSError) as error:
            native_unknown = "Antigravity host unavailable: " + str(error).splitlines()[0][:160]
    try:
        for s in oc_sessions():
            md = s.get("metadata") if isinstance(s.get("metadata"), dict) else {}
            if md.get("kind") != "conductor" or md.get("launched_by") != fork:
                continue
            sid = str(s.get("id") or "")
            ignited = any(msg_type(m) == "user" for m in oc_messages(sid)) or bool(oc_inbox(sid))
            found.append({"id": sid, "backend": "opencode", "root": md.get("program") or "?",
                          "quick": bool(md.get("quick_program")), "ignited": ignited})
    except Exception as e:  # noqa: BLE001 — unreachable, timed out, refused: a Sol Conductor cannot be ruled out
        return found, "; ".join(filter(None, [claude_unknown, native_unknown,
                                               str(e).splitlines()[0][:160] if str(e) else type(e).__name__]))
    return found, "; ".join(filter(None, [claude_unknown, native_unknown])) or None


PENDING_OWNER = ("Pending moves no launch to you: an ordinary handover stays its Conductor's even late, and you launch "
                 "it only after telling that Conductor by steer that you are taking it; after a permission ask, "
                 "launch from its ready line or say no.")


def note_pending_relay(record: Mapping[str, Any]) -> str | None:
    """File a committed pending relay for the covering inbox's batch (the engine sends it: nothing to wake).

    Not a pending route: None. Otherwise one line for the Manager: held for the batch, or (no inbox covers, or the
    filing failed) the pending line is the Manager's in this wake. Either way PENDING_OWNER reaches the
    Manager: the notice moves no launch, and silence is never turned into one."""
    if not record.get("pending_program_ap"):
        return None
    receipt = record.get("receipt_ap") or ""
    program = record["pending_program_ap"]
    why = str(record.get("pending_reason") or "")[:300]
    text = (f"Forklift ended STEERED pending → {program or '?'}, receipt {receipt}; nobody has launched."
            + (f" Its route: {why}" if why else "") + f" {PENDING_OWNER}")
    yours = "📥 {}: this pending line is yours in this wake, not closed by the relay. " + PENDING_OWNER
    try:
        import oc_inbox_agent
        filed = oc_inbox_agent.pending_relay(receipt, text, program=program)
    except Exception:  # noqa: BLE001 — the headline still reaches the Manager; nothing launches from here
        return yours.format("pending relay not filed")
    if not filed.get("filed"):
        if filed.get("why") == "already":
            return f"📥 pending relay already held for the inbox's batch ({receipt})."
        return yours.format("no inbox covers")
    held = f"{oc_inbox_agent.TOKEN}{filed['n']}"
    return f"📥 pending relay held as {held} for the inbox's batch: act on it there."


def inbox_watching(cid: str) -> str | None:
    """The engine's line for a program it watches (oc_launch registered it at its Conductor's start), or None: then a
    doorbell behaves exactly as before."""
    try:
        import oc_inbox_agent
        return oc_inbox_agent.watching_line(cid)
    except Exception:  # noqa: BLE001 - unreadable: the doorbell stands as before
        return None


def fork_flag(doorbell: str | None) -> str:
    """The `--doorbell` a fork's re-arm must carry: none for the default (auto) and for none (the call's own)."""
    return "" if doorbell in (None, "none", DEFAULT_FORK_DOORBELL) else f" --doorbell {doorbell}"


forklift_flag = fork_flag   # the older name


# @beacon[
#   id=oc-seat@ring_choice,
#   slice_labels=opc-claude-seats,opc-fork-lane,
#   kind=ast,
#   comment=Pure auto doorbell routing from the committed seats_fork_reports row: at_end selects program end and other stored modes select launch; preserve the committed reason without reading prose.,
# ]
def ring_choice(record: Mapping[str, Any]) -> tuple[str, str]:
    """The committed report's ring mode and reason, never a final-message parser."""
    if not isinstance(record, Mapping):
        raise TypeError("ring_choice requires a committed fork report mapping")
    return ("end" if record.get("ring_mode") == "at_end" else "now",
            str(record.get("ring_reason") or "").strip())


def closing_message(target: str) -> None:
    """Print a stopped Conductor's whole final message (a zero-second wait); a target running again prints nothing."""
    import contextlib
    import io
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            code = wait_any(target, 0, tail=FORK_RESULT_TAIL)
    except Exception:  # noqa: BLE001 — a courtesy: the stop's own summary and result line are already printed
        return
    if code in (oc_backend.EXIT_DONE, oc_backend.EXIT_ATTENTION):
        print(buf.getvalue(), end="", flush=True)


# @beacon[
#   id=oc-seat@inbox_claim_wait,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Claim the watched quick program's stop with this call's identity and the committed receipt AP instead of scraping report text. Preserve primary handover release and delivery receipt settlement; print the whole stop before the after hook marks it printed.,
# ]
def inbox_claim_wait(fork: str, conductor: dict, *, report: str, max_s: float, call: dict, handed=None,
                     receipt: str | None = None,
                     primary: Callable[[], tuple[bool | None, str]] | None = None,
                     clock: Callable = time.monotonic, sleep: Callable | None = None) -> int | None:
    """Wait for the program's stop through the engine's watch (the one detector), so the stop reaches the Manager
    once: by this call, settled on its receipt, or (gone, released, no receipt) by the batch. `call` is
    this call's own identity (oc_call_receipt.own_call); `primary`() → (still the current primary?, why not). → the
    outcome, or None when the claim is refused."""
    import oc_inbox_agent
    cid, root = conductor["id"], conductor["root"]
    try:
        got = oc_inbox_agent.claim(cid, fork=fork, call=call, program=None if root == "?" else root,
                                   receipt=receipt)
    except Exception as e:  # noqa: BLE001 — an unreadable inbox record: ring now; its watch keeps the stop
        print(f"   (its stop could not be claimed from the inbox: {(str(e) or type(e).__name__).splitlines()[0][:160]})",
              flush=True)
        return None
    if not isinstance(got, Mapping):
        if getattr(got, "ok", False):
            return oc_doorbell.Outcome(0, f"🚜 forklift launched: {root} · {cid} · "
                                         f"{getattr(got, 'message', 'claimed')}")
        return None
    if not got.get("claimed"):
        print(f"   (its stop could not be claimed from the inbox: {got.get('why')})", flush=True)
        return None
    key, title = got["key"], got.get("title") or "The inbox agent"
    print(f"📥 {title} watches {root} (Conductor {cid}); this doorbell has claimed its stop and rings once, when it "
          "stops, with the fork's report above. The stop counts as delivered only once this call's own notice is "
          "in your conversation; if the call ends first, or its notice never arrives, the inbox's batch carries it.",
          flush=True)
    t0, delivered, look = clock(), None, {}
    try:
        while True:
            gone = handed() if handed else None
            if gone:
                print(gone, flush=True)
                return oc_backend.EXIT_HANDED_OVER
            look = oc_inbox_agent.claimed(key)
            if look["state"] == "ready":
                ok, why = primary() if primary else (True, "")
                if ok is not True:
                    print(f"📥 {oc_inbox_agent.TOKEN}{look['item']['n']}: its program stopped, but {why}: this "
                          f"doorbell lets go, and {title}'s batch carries the stop to the current primary.", flush=True)
                    return oc_doorbell.Outcome(0, f"🚜 forklift launched: {root} · {cid}; its stop goes to the "
                                                  "current primary in the inbox's batch")
                delivered = oc_inbox_agent.begin_delivery(key, look["item"]["n"], fork=fork)
                if delivered:
                    break
                look = oc_inbox_agent.claimed(key)    # no longer ours to take: look once more, never spin
                if look["state"] == "ready":
                    look = {**look, "state": "theirs"}
            if look["state"] == "lost":
                print(f"🔕 another doorbell has claimed {root}'s stop (a newer re-arm): stop here.", flush=True)
                return oc_backend.EXIT_HANDED_OVER
            if look["state"] in ("gone", "theirs"):
                item = look.get("item") or {}
                if look["state"] == "gone":
                    print(f"📥 {title} no longer watches {root}: its stop is yours to hear.", flush=True)
                    print(oc_doorbell.seat_wake_line(cid, "the inbox dropped its watch",
                                                     wait=f"{cid} --max {oc_doorbell.WAKE_MAX} --tail {FORK_RESULT_TAIL}"),
                          flush=True)
                else:
                    print(f"📥 its stop is already {title}'s ({oc_inbox_agent.TOKEN}{item.get('n')}, "
                          f"{item.get('state')}): the inbox's batch carries it, or did.", flush=True)
                return oc_doorbell.Outcome(0, f"🚜 forklift launched: {root} · {cid}; its stop is the inbox's")
            left = max_s - (clock() - t0)
            if left <= 0:
                try:        # its stop reaches the Manager on duty only while the engine still watches it
                    kept = oc_inbox_agent.watching(key) is not None
                except Exception:  # noqa: BLE001 — unreadable: the re-arm line, so the stop is never unheard
                    kept = False
                headline = (f"⏳ still running: {root} ({cid}); this doorbell let go of its stop, which "
                            f"{title}'s batch carries: arm nothing." if kept else
                            f"⏳ still running: {root} ({cid}); no inbox covers its stop now: re-arm on its Conductor.")
                print(headline, flush=True)
                if not kept:
                    print(oc_doorbell.seat_wake_line(cid, "no inbox covers its stop",
                                                     wait=f"{cid} --max {oc_doorbell.WAKE_MAX} --tail {FORK_RESULT_TAIL}"),
                          flush=True)
                return oc_doorbell.Outcome(oc_backend.EXIT_RUNNING, headline)
            (sleep or time.sleep)(min(CLAIM_POLL_S, left))
    finally:
        if not delivered:
            try:
                oc_inbox_agent.release(key)   # a stop it had claimed returns to the batch, which the engine sends
            except Exception:  # noqa: BLE001 — a gone claim lapses anyway: settle_claims returns its stop to the batch
                pass
    n = delivered["n"]
    stop = f"its program stopped ({oc_inbox_agent.TOKEN}{n}): {delivered.get('summary')}"
    target = (look.get("watch") or {}).get("target") or cid
    closing_message(target)
    quick_result(target, None if root == "?" else root)
    print(f"🏁 {stop}", flush=True)   # the stop marker opens (headline) and closes the report: a cut preview keeps one
    # Printed and flushed first, then marked: settle_claims settles only once the stop's own text is in the Manager's
    # conversation (oc_inbox_agent.stop_marker), never on a bare notice.
    return oc_doorbell.Outcome(0, f"🚜 forklift launched: {root} · {cid}; {stop}",
                               after=lambda: oc_inbox_agent.delivered_printed(n))


def manager_is_primary(conversation: str) -> tuple[bool | None, str]:
    """(whether `conversation` is the current primary Manager's, why not): the conversation the inbox's batches go to
    (oc_managers.current_target, primary). Unreadable is (None, why): a claimed stop then rides the batch."""
    try:
        import asyncio
        import oc_managers
        state = asyncio.run(oc_managers.manager_state())
        duty = oc_managers.current_target(state, primary=True)
    except Exception as e:  # noqa: BLE001
        return None, f"the current primary could not be read ({(str(e) or type(e).__name__).splitlines()[0][:160]})"
    current = (duty.get("conversation") or {}).get("id")
    if not current:
        return None, f"no current primary is known ({duty.get('why') or 'no conversation'})"
    if current != conversation:
        return False, f"this Manager is no longer the current primary (Manager-Session-{duty.get('id')} is)"
    return True, ""


# @beacon[
#   id=oc-seat@claim_identity,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=The capability gate of the end-ringing forklift bell, all from what answers now: a proven Manager caller, this call's own identity (oc_call_receipt.own_call: a background call of that Manager), its receipt readable (probe), and that Manager the current primary. Any piece missing returns why, and the doorbell rings at the launch as before; nothing is switched by a flag.,
# ]
def claim_identity(caller) -> tuple[dict | None, str]:
    """→ (this call's identity for its Manager-side receipt, "") or (None, why the stop stays the inbox's batch's)."""
    import oc_call_receipt
    if caller is None:
        return None, "only a Manager's own call can wait for its program's end"
    call, why = oc_call_receipt.own_call()
    if call is None:
        return None, why
    if call.get("manager") != caller.conversation:
        return None, "this call is not the calling Manager's own"
    why = oc_call_receipt.probe(call)
    if why:
        return None, why
    ok, why = manager_is_primary(caller.conversation)
    if ok is not True:
        return None, why
    return call, ""


# @beacon[
#   id=oc-seat@fork_wait,
#   slice_labels=opc-claude-seats,opc-fork-lane,
#   kind=ast,
#   comment=The Manager fork bell reads only the committed Room.fork_report row for receipt routing ring mode and pending disposition; absent or unreadable rows return attention without ringing. Preserve native one-time continuation output trimming launch lookup handover and Inbox claim settlement.,
# ]
def fork_wait(fork: str, *, doorbell: str | None, max_s: int, caller,
              keep_others: bool = False, force: bool = False, clock: Callable = time.monotonic,
              sleep: Callable | None = None) -> int:
    """A Manager fork's doorbell (UnitSpec [ap:MAUHDF] P5/P6, contract [ap:NO3P6I] §2.7). `caller` is
    oc_doorbell.identify_caller's result: a Manager's waiter registers a Bell on the fork's target, then, waiting on a
    quick program without an inbox, on its Conductor's (the exact string `wait` arms for its re-arm); None waits
    unregistered, as `wait` does. Whichever Bell is armed is disarmed in the end. Exit codes: 0 · 2 · 4 · 5 · 9 as
    `wait`'s. A fork with a committed report and no launched program is 0 on any route; an absent row or failed
    wait is 4 without a ring; a Conductor it created that never ignited, with none that did, is 4. A steered pending report
    files one inbox item while the inbox covers or is starting (note_pending_relay), else the line is the Manager's
    in this wake; it never launches. One quick program: `doorbell` None is auto, whose committed ring mode picks launch or
    program (ring_choice), auto's program needing a covering inbox; program waits for its stop, claimed from the
    inbox's watch while it covers and the receipt answers (claim_identity, inbox_claim_wait, the Bell staying on the
    fork), else (explicit program, no inbox) its Conductor's first stop under the Conductor's Bell; a refused claim
    takes that no-inbox path when nothing watches its program any more (the engine silent, its watch closed: auto rings
    now with its Conductor's re-arm, program waits on its Conductor). Two or more programs ring once, now, with every launch line. Both waits print
    FORK_RESULT_TAIL; after either lookup, re-check handover before announcements or phase 2. Native Manager forks
    are socketless worker turns, so their existing wait_turn reader supplies the final account.
    Final messages are display only; no routing, ring choice or report presence is inferred from their text.
    A zero-tool native Manager fork receives one stable-receipt continuation; re-arms follow that same input."""
    from engine.switchboard import waiting   # stage 1's own row for this wait (spec VXED27 §18): quiet
    t0 = clock()
    doorbell = doorbell or DEFAULT_FORK_DOORBELL
    rearm = f"--fork {fork}{fork_flag(doorbell)} --max {max_s}"
    fork_form = f"{oc_doorbell.WAIT_ENDED}; a fork's doorbell is this form, not the plain wait above"
    bell = None
    mirror = waiting(fork)
    try:
        if caller:
            bell = _ring_on(fork, caller, keep_others=keep_others, force=force)
            if bell.refused:
                return oc_backend.EXIT_HANDED_OVER
        import contextlib
        import io
        final: list[str] = []
        native = oc_backend.is_agy_handle(fork)
        message_uuid = None
        while True:
            buf = io.StringIO()
            try:
                with contextlib.redirect_stdout(buf):
                    if native:
                        code = oc_agy.wait_turn(fork, max_s=max(0, max_s - (clock() - t0)),
                                               superseded=bell.handed_over if bell else None,
                                               tail=FORK_RESULT_TAIL, result_text=final, message_uuid=message_uuid)
                    else:
                        code = wait_any(fork, max_s, bell.handed_over if bell else None,
                                        tail=FORK_RESULT_TAIL, result_text=final)
            except BaseException:
                if partial := buf.getvalue():
                    print(partial, end="", flush=True)
                raise
            captured = buf.getvalue()
            report = final[-1].strip() if final else ""
            try:
                committed = _load_fork_report(fork) if code == oc_backend.EXIT_DONE else None
            except Exception as error:  # unreadable SQLite is attention, never permission to use final prose
                if captured:
                    print(captured, end="" if captured.endswith("\n") else "\n", flush=True)
                print(f"⚠️ needs attention: {fork}'s committed seats_fork_reports row could not be read: {error}. "
                      "Inspect `oc.sh room fork get`, then use `oc.sh seat report` or "
                      "`oc.sh room fork import-inflight` to recover.", flush=True)
                return oc_backend.EXIT_ATTENTION
            reported = committed is not None
            if not native or code != oc_backend.EXIT_DONE or reported or message_uuid is not None:
                shown = (_trim_fork_wait_output(captured, fork, report)
                         if (code == oc_backend.EXIT_DONE and reported) else captured)
                if shown:
                    print(shown, end="" if shown.endswith("\n") else "\n", flush=True)
                break
            # A new input, not a replay of the fork or its first Send. Its stable UUID
            # makes another doorbell observe the same one-time continuation.
            host = oc_agy.connect()
            record = oc_agy.state(host, fork) or {}
            coverage = record.get("hook_coverage") or {}
            labels = record.get("labels") or {}
            message_uuid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{fork}:manager fork plan continuation"))
            if labels.get("fork_source") != "manager":
                if captured:
                    print(captured, end="" if captured.endswith("\n") else "\n", flush=True)
                break
            if oc_agy.call(host, "receipt", execution_id=fork, message_uuid=message_uuid) is not None:
                continue  # Admission can precede prompt(): follow the existing input, never send it again.
            if coverage.get("state") != "observed" or (coverage.get("counts") or {}).get("PreToolUse") != 0:
                if captured:
                    print(captured, end="" if captured.endswith("\n") else "\n", flush=True)
                break
            if bell and (gone := bell.handed_over()):
                if captured:
                    print(captured, end="" if captured.endswith("\n") else "\n", flush=True)
                print(gone, flush=True)
                return oc_backend.EXIT_HANDED_OVER
            print(f"↪ {fork} ended with no tool calls and no report; continuing once.", flush=True)
            oc_agy.deliver(
                host, fork, record["generation"],
                "Your last turn announced a reading plan but made no tool calls and did not finish the job. "
                "Continue the existing assignment now: make the planned reads, do the work, run oc.sh seat report, "
                "with --report-json to commit its structured fields, then finish with the receipt AP-ID first "
                "and your account. Do not repeat a launch or any already completed work. If you cannot proceed, "
                "write that outcome through seat report instead of ending on another plan.",
                message_uuid, only_if_idle=True)
        if code == oc_backend.EXIT_HANDED_OVER:
            return code
        if code in (oc_backend.EXIT_RUNNING, oc_backend.EXIT_UNKNOWN):
            try:
                running = [c for c in launched_conductors(fork)[0] if c["ignited"]]
            except Exception:  # noqa: BLE001 — naming its programs is a courtesy; the fork's re-arm is the doorbell
                running = []
            if bell and (gone := bell.handed_over()):
                print(gone, flush=True)
                return oc_backend.EXIT_HANDED_OVER
            outcome = rang(fork, code, wait=rearm, why=fork_form)
            for c in running:
                print(f"   a program it launched is already running: {c['id']} · {c['root']} · "
                      f"{'quick' if c['quick'] else 'full'}; its own re-arm: `oc.sh seat wait {c['id']} --max {max_s} "
                      f"--tail {FORK_RESULT_TAIL}`", flush=True)
            return outcome
        if code not in (oc_backend.EXIT_DONE, oc_backend.EXIT_ATTENTION):
            return code
        # A native terminal outcome and the committed SQLite report are separate required facts.
        if code == oc_backend.EXIT_ATTENTION or not reported:
            print(f"⚠️ needs attention: {fork} ended without "
                  + ("a successful Result." if code == oc_backend.EXIT_ATTENTION else
                     "a committed seats_fork_reports row. Use `oc.sh seat report`, or "
                     "`oc.sh room fork import-inflight` for an unsettled pre-cutover receipt."), flush=True)
            return oc_backend.EXIT_ATTENTION
        hinted = committed.get("fork_kind") == "forklift"
        try:
            found, unknown = launched_conductors(fork)
        except Exception as e:  # noqa: BLE001 — the report names what it created; the bell then rings now
            found, unknown = [], (str(e) or type(e).__name__).splitlines()[0][:160]
        if bell and (gone := bell.handed_over()):
            print(gone, flush=True)
            return oc_backend.EXIT_HANDED_OVER
        ignited = [c for c in found if c["ignited"]]
        never = [c for c in found if not c["ignited"]]
        for c in never:
            print(f"   ⚠️ created by this fork but never ignited: {c['id']} · {c['root']}", flush=True)
        if unknown:
            print(f"   ⚠️ could not check every runtime for programs this fork launched ({unknown}): its "
                  "committed program dispositions follow", flush=True)
            for item in committed.get("programs") or ():
                print(f"   {item['disposition']} {item.get('program_ap') or ''}"
                      + (f" · {item['note']}" if item.get("note") else ""), flush=True)
        word = "🚜 forklift" if ignited or hinted else "🍴 fork"
        if not ignited:
            if never:
                print(f"{word} {fork} ended; its Conductor {', '.join(c['id'] for c in never)} was created but never "
                      "ignited: its final message above says why, its result's AP-ID first", flush=True)
                return oc_backend.EXIT_ATTENTION
            route = committed["route_kind"]
            receipt = committed.get("receipt_ap") or fork
            label = {"steered": "steered", "waiting": "waiting", "ask_dan": "asking Dan"}.get(route)
            if label:
                summary = committed.get("route_summary") or committed.get("pending_program_ap") or receipt
                headline = f"{word} {label}: {summary} · {receipt}"
            else:
                headline = f"{word} done: {receipt}"
            print(headline, flush=True)
            if route == "steered" and (note := note_pending_relay(committed)):
                print(note, flush=True)
            return oc_doorbell.Outcome(0, headline)
        for c in ignited:
            print(f"🚀 launched: {c['id']} · {c['root']} · {'quick' if c['quick'] else 'full'}", flush=True)
        if len(ignited) > 1:   # one ring, now, with every launch line: no AT END wait follows several Conductors
            for c in ignited:
                watched = inbox_watching(c["id"]) if c["quick"] else None
                if watched:
                    print(watched, flush=True)
                elif c["quick"]:
                    print(oc_doorbell.seat_wake_line(c["id"], "the fork's doorbell rang at its end",
                                                     wait=f"{c['id']} --max {oc_doorbell.WAKE_MAX} "
                                                          f"--tail {FORK_RESULT_TAIL}"), flush=True)
            return oc_doorbell.Outcome(0, f"🚜 forklift launched {len(ignited)} programs: "
                                          + "; ".join(f"{c['root']} · {c['id']}" for c in ignited))
        conductor = ignited[0]
        cid, root = conductor["id"], conductor["root"]
        inbox = inbox_watching(cid)   # its launch registered the program with the covering inbox agent's bell
        mode = doorbell
        if doorbell == "auto" and conductor["quick"]:
            choice, why = ring_choice(committed)
            mode = "program" if choice == "end" else "launch"
            print(f"🔔 its committed ring mode: {'AT END' if choice == 'end' else 'NOW'}"
                  + (f" · {why}" if why else ""),
                  flush=True)
        if mode == "program" and conductor["quick"] and inbox:
            call, why_not = claim_identity(caller)   # every piece the end-ringing bell needs, as it answers now
            outcome = None
            if call is None:
                print(f"   (this doorbell rings now: {why_not}; the inbox's batch carries its program's stop)",
                      flush=True)
            else:
                outcome = inbox_claim_wait(fork, conductor, report=report, receipt=committed.get("receipt_ap"),
                                           max_s=max(0, int(max_s - (clock() - t0))),
                                           call=call, handed=bell.handed_over if bell else None,
                                           primary=lambda: manager_is_primary(caller.conversation), clock=clock,
                                           sleep=sleep or time.sleep)
                if outcome is None:   # refused: the engine may no longer watch it (silent, or its watch closed)
                    inbox = inbox_watching(cid)   # still watched (only the claim's write failed): the batch's
            if outcome is not None:
                return outcome
        if doorbell == "auto" and mode == "program" and conductor["quick"] and not inbox:
            print("   (no inbox agent watches its program: this doorbell rings now, with its Conductor's re-arm)",
                  flush=True)
            mode = "launch"   # no batch to fall back on: exactly today's default
        if inbox:
            print(inbox, flush=True)
        if mode == "launch":
            if conductor["quick"] and not inbox:
                print(oc_doorbell.seat_wake_line(cid, "the fork's doorbell rang at its launch",
                                                 wait=f"{cid} --max {oc_doorbell.WAKE_MAX} --tail {FORK_RESULT_TAIL}"),
                      flush=True)
            return oc_doorbell.Outcome(0, f"🚜 forklift launched: {root} · {cid}")
        if not conductor["quick"]:
            print("   a full program's doorbell rings at its launch only", flush=True)
            return oc_backend.EXIT_DONE
        if inbox:   # no claim was tried (claim_identity said why): the engine watches it, its stop riding the batch
            return oc_doorbell.Outcome(0, f"🚜 forklift launched: {root} · {cid} · the inbox agent "
                                          "watches its program")
        if bell:
            bell.disarm()
            bell = None
        if caller:
            bell = _ring_on(oc_claude.exact_id(cid) if conductor["backend"] == "claude" else cid, caller,
                            keep_others=keep_others, force=force)
            if bell.refused:
                return oc_backend.EXIT_HANDED_OVER
        print(f"🔔 this doorbell now waits on its quick program's Conductor {cid}: it rings when it stops", flush=True)
        code = wait_any(cid, max(0, int(max_s - (clock() - t0))), bell.handed_over if bell else None,
                        tail=FORK_RESULT_TAIL)
        if code in (oc_backend.EXIT_DONE, oc_backend.EXIT_ATTENTION):
            quick_result(cid, conductor["root"] if conductor["root"] != "?" else None)
        return rang(cid, code, wait=f"{cid} --max {max_s} --tail {FORK_RESULT_TAIL}")
    finally:
        mirror.close()
        if bell:
            bell.disarm()


forklift_wait = fork_wait   # the older name


# @beacon[
#   id=oc-seat@conductor_hold_answer,
#   slice_labels=opc-addressing,opc-engine,opc-seat-lifecycle,
#   kind=ast,
#   comment=The caller read as a Conductor bound to a program: one index-only Room.me, then one index-only Room.holds answer, both readers closed. None for Managers, workers, helpers and operators, and for any identity the engine cannot read, so only a Conductor pays the hold question.,
# ]
def conductor_hold_answer():
    """(program, session, Room.holds answer) when this process is a bound Conductor; None for every other identity."""
    try:
        from engine.room import Room
        room = Room.open()
        try:
            me = room.me(index_only=True)
            data = me.get("data") if isinstance(me.get("data"), dict) else {}
            program, session = data.get("program"), data.get("session")
            if me.get("ok") is not True or data.get("lifetime_class") != "conductor" or not program or not session:
                return None
            return program, session, room.holds(f"program:{program}", session=session, role="conductor",
                                                index_only=True)
        finally:
            room.store.close()
    except Exception:  # noqa: BLE001 — an unreadable identity shows no Conductor, as Room.me's not_found does
        return None


# @beacon[
#   id=oc-seat@conductor_wait_fence,
#   slice_labels=opc-addressing,opc-engine,opc-seat-lifecycle,
#   kind=ast,
#   comment=Arm-time retired-Conductor fence for one seat wait: a held Conductor arms, a definitive retirement prints Room's canonical refusal and returns EXIT_HANDED_OVER, and unreadable holder authority returns EXIT_UNKNOWN instead of waiting blind. Every other caller arms today's wait unchanged.,
# ]
def conductor_wait_fence():
    """(program, session, exit code) before a wait is armed; (None, None, None) for a non-Conductor caller."""
    found = conductor_hold_answer()
    if found is None:
        return None, None, None
    program, session, holds = found
    data = holds.get("data") if isinstance(holds.get("data"), dict) else {}
    if holds.get("ok") is True and data.get("ok") is True:
        return program, session, None
    if data.get("ok") is False:
        print(data.get("refusal") or f"You are retired: a successor holds {program}; end your turn.", flush=True)
        return program, session, oc_backend.EXIT_HANDED_OVER
    why = (holds.get("error") or {}).get("message") or data.get("refusal") or "the holder authority is unreadable"
    print(f"❓ {program}: {why}", flush=True)
    print(f"   a wait cannot prove you still hold {program}: end it as UNKNOWN, then end your turn.", flush=True)
    return program, session, oc_backend.EXIT_UNKNOWN


# @beacon[
#   id=oc-seat@conductor_wait_superseded,
#   slice_labels=opc-addressing,opc-engine,opc-seat-lifecycle,
#   kind=ast,
#   comment=The poll-lap callback one Conductor wait arms: a successor's definitive retirement returns Room's own refusal line, a still-held seat returns None, and unreadable holder authority raises ConductorHoldUnknown so the wait ends UNKNOWN and never as a completion or a fabricated handover.,
# ]
def conductor_wait_superseded(program: str, session: str):
    """One Conductor wait's `superseded` callback, with the line seat_turn prints when a successor holds the seat."""
    from conductor_fence import conductor_wait_superseded as shared

    ask = shared(program, session)

    def superseded():
        if not ask():
            return None
        try:
            from conductor_fence import room_hold_refusal
            line = room_hold_refusal(program, session)
        except Exception:  # noqa: BLE001 — the retirement already stands; the fallback line still carries it
            line = None
        return line or f"You are retired: a successor holds {program}; end your turn."
    superseded._conductor_fenced = True
    return superseded


def _wait_superseded(*checks):
    """One poll-lap callback from several: the first line wins, and only a line ends the wait."""
    live = [check for check in checks if check]
    if not live:
        return None
    if len(live) == 1:
        return live[0]

    def superseded():
        for check in live:
            line = check()
            if line:
                return line
        return None
    superseded._conductor_fenced = any(getattr(check, "_conductor_fenced", False) for check in live)
    return superseded


def _unknown_wait(error):
    print(f"❓ {error.program}: {error.why}; this wait ends as UNKNOWN, never as completion.", flush=True)
    return oc_backend.EXIT_UNKNOWN


def _arm_conductor_wait(superseded):
    """Reuse an already-armed hold callback; every direct wait entry otherwise arms its caller's hold once."""
    if getattr(superseded, "_conductor_fenced", False):
        return None, superseded
    program, session, refused = conductor_wait_fence()
    if refused is not None:
        return refused, superseded
    hold = conductor_wait_superseded(program, session) if program else None
    return None, _wait_superseded(superseded, hold)


# @beacon[
#   id=oc-seat@cmd_wait,
#   slice_labels=opc-claude-seats,opc-seat-lifecycle,opc-opencode-sessions,opc-host-callers,
#   kind=ast,
#   comment=Route blocking waits by native ID socket or fork through the backend presenters on seat_turn.follow; ses_ reaches do_wait. Retain Manager doorbells and mirrored Switchboard waiting rows; ID-less socket observation keeps its separate note owner. A Conductor caller is fenced at arm time and on every poll lap by Room.holds: a successor ends the wait with EXIT_HANDED_OVER, unreadable authority as EXIT_UNKNOWN.,
# ]
def cmd_wait(a) -> int:
    """Re-arm either runtime's session/socket/fork bell. --tail applies to either backend (default 1500, a
    Manager's 20000); fork_wait owns its two Bells and uses the full fork-result tail. `--fork SID` and its older
    spelling `--forklift SID` are the same fork bell. A Conductor's wait is checked against its program's hold before
    it arms and on every poll lap: a successor retires it at once, and an unreadable answer ends it as UNKNOWN."""
    if bool(a.sid) == bool(a.socket):
        raise SystemExit("❌ wait takes one target: a session id (ses_… or cc-…) or --socket \"[ap:JOB]\""
                         + (", not both" if a.sid else ""))
    forklift = getattr(a, "forklift", False)
    if getattr(a, "doorbell", None) and not forklift:
        raise SystemExit("❌ --doorbell auto|launch|program belongs to a fork's bell (`wait --fork SID "
                         "[--doorbell auto|launch|program]`)")
    if forklift and not (a.sid and (oc_backend.is_claude_handle(a.sid) or oc_backend.is_agy_handle(a.sid)
                                    or a.sid.startswith("ses_"))):
        raise SystemExit("❌ --fork takes the fork's own id: `wait --fork ses_…|cc-…|agy-… "
                         "[--doorbell auto|launch|program] --max 3000`")
    claude = bool(a.sid) and oc_backend.is_claude_handle(a.sid)
    agy = bool(a.sid) and oc_backend.is_agy_handle(a.sid)
    sid = None if a.socket else a.sid if claude or agy else resolve_sid(a.sid)
    if agy and not oc_agy.exact_id(sid):
        try:
            sid = oc_agy.resolve_id(sid, oc_agy.connect(wait=False))
        except oc_backend.SeatError as error:
            print(str(error), flush=True)
            code = (oc_backend.EXIT_UNKNOWN if error.exit_code in (oc_backend.EXIT_UNKNOWN, oc_backend.EXIT_NO_HOST)
                    else oc_backend.EXIT_ERROR)
            return rang(a.sid, code)
    caller, note = oc_doorbell.identify_caller(f"Manager-Session-{manager_session()}")
    if note:
        print(note, flush=True)
    return oc_doorbell.manager_notice(lambda: _wait_target(a, sid, claude, caller, forklift),
                                      manager=caller is not None, target=a.socket or sid)


def _wait_target(a, sid, claude, caller, forklift) -> int:
    """The existing cmd_wait target dispatch, inside the Manager-only notification boundary. `--fork` on a Conductor
    fork (conductor_fork_of) re-arms its own bell (conductor_fork_wait), never a Manager fork's. A Conductor caller is
    checked against its program before anything is armed, and every poll lap of the wait that follows carries the same
    hold, so a successor ends it at once and unreadable authority ends it UNKNOWN."""
    program, session, refused = conductor_wait_fence()
    if refused is not None:
        return refused
    hold = conductor_wait_superseded(program, session) if program else None
    if forklift:
        if conductor_fork_of(sid, claude):
            def bell() -> int:
                if getattr(a, "doorbell", None):
                    raise SystemExit("❌ --doorbell belongs to a Manager fork's bell: a Conductor fork's bell rings "
                                     "when it ends, with its account")
                return conductor_fork_wait(oc_claude.exact_id(sid) if claude else sid, max_s=a.max)
            return conductor_fork_exit(bell)   # R18: its last line is `🍴 fork exit N`
        return fork_wait(oc_claude.exact_id(sid) if claude else sid, doorbell=a.doorbell, max_s=a.max, caller=caller,
                         keep_others=a.keep_others, force=a.force)
    bell = None
    if caller:
        target = (oc_socket_wait.canonical(a.socket) if a.socket else oc_claude.exact_id(sid) if claude else sid)
        bell = oc_doorbell.arm(target, caller, keep_others=a.keep_others, force=a.force)
        for line in bell.lines:
            print(line, flush=True)
        if bell.refused:
            return oc_backend.EXIT_HANDED_OVER
    superseded = _wait_superseded(bell.handed_over if bell else None, hold)
    tail = getattr(a, "tail", None)
    if tail is None:   # a Manager's bell prints the whole final message, as a fork bell does
        tail = FORK_RESULT_TAIL if caller else 1500
    flags = (" --keep-others" if getattr(a, "keep_others", False) else "") + (" --force" if getattr(a, "force", False) else "")
    try:
        if a.socket:
            label = oc_socket_wait.canonical(a.socket)
            return rang(f"the job on {label}", socket_wait(a.socket, a.max, superseded=superseded),
                        wait=f'--socket "{label}" --max {oc_doorbell.WAKE_MAX}{flags}')
        rearm = f"{sid} --max {oc_doorbell.WAKE_MAX}" + (f" --tail {tail}" if tail != 1500 else "") + flags
        from engine.switchboard import waiting   # stage 1's own row for this wait (spec VXED27 §18): quiet
        with waiting(sid):
            if claude:
                with claude_hints():
                    code = oc_claude.wait(sid, max_s=a.max, superseded=superseded, tail=tail)
            elif oc_backend.is_agy_handle(sid):
                code = oc_agy.wait(sid, max_s=a.max, superseded=superseded, tail=tail)
            else:
                code = do_wait(sid, a.max, superseded=superseded, tail=tail,
                               **({"all_turns": True} if getattr(a, "all", False) else {}))
        if code in (oc_backend.EXIT_DONE, oc_backend.EXIT_ATTENTION) and not oc_backend.is_agy_handle(sid):
            quick_result(sid)
        return rang(sid, code, wait=rearm)
    except ConductorHoldUnknown as unknown:
        print(f"❓ {unknown.program}: {unknown.why}", flush=True)
        print("   holder authority is unreadable: this wait ends as UNKNOWN, never as a completion; read your "
              "program's record and end your turn.", flush=True)
        return oc_backend.EXIT_UNKNOWN
    finally:
        if bell:
            bell.disarm()


def _socket_sessions(label: str) -> tuple[list[dict], bool, dict, str | None]:
    """OpenCode's sessions and busy map for a socket wait: (sessions, active known, status, why unknown)."""
    try:
        sessions = oc_sessions()
    except Exception as e:  # noqa: BLE001  — a restart or an outage: its sessions on the socket are not known
        why = f"the OpenCode server could not be read ({str(e).splitlines()[0][:160] if str(e) else type(e).__name__})"
        print(f"❓ {label}: {why}; an OpenCode session on this socket cannot be ruled out", flush=True)
        return [], False, {}, why
    ok, status = oc_status()
    return sessions, ok, status, None


def _socket_delegate(label: str, sid: str, why: str, max_s: int, superseded) -> int:
    """The id wait a socket doorbell delegates to; at 2 or 5 cmd_wait's wake line names the socket form."""
    print(f"🔔 {label}: {why}; waiting on {sid}", flush=True)
    return wait_any(sid, max_s, superseded=superseded)


def _socket_pick(label: str, socket: str, listing: tuple, max_s: int, superseded) -> int | None:
    """Case 1: sessions on the socket → the id wait on the newest busy one, else the newest; None when there is none."""
    sessions, ok, status, _ = listing
    rows = socket_rows(socket, sessions, ok, status)
    if not rows:
        return None
    busy = [r for r in rows if r[2] == "BUSY"]
    _, sid, state, kind, _ = (busy or rows)[0]
    return _socket_delegate(label, sid, f"{len(rows)} session(s) on this socket, the newest {'busy ' if busy else ''}"
                            f"one is {kind} ({state.lower()})", max_s, superseded)


def _manager_subagents(since: float | None, opencode_unknown: str | None):
    """Case 3's liveness: the Claude host's live Manager conversations that may still run the job's subagent. A host
    that cannot be read — including a missing socket — raises: UNKNOWN, never evidence that no Manager holds the
    subagent (§10.3), because a live generation can outlive its host."""
    def holders() -> list[tuple[str, str]]:
        if opencode_unknown:
            raise RuntimeError(opencode_unknown)                 # an OpenCode subagent cannot be ruled out
        host = oc_claude.connect(require_seats=False, wait=False)   # an observer lap: one fast attempt, never a wait
        call = lambda method, **params: host.call(method, wait=False, **params)  # noqa: E731
        if oc_backend.asks_questions(host):   # v1 live Managers, kept tombstones included ([ap:BQKQDF] item 40)
            return oc_socket_wait.subagent_holders(list_all(call, live=True, role="Manager"), since)
        return oc_socket_wait.subagent_holders(list_all(call), since)
    return holders


def _socket_quota() -> str | None:
    try:
        return oc_claude._quota(oc_claude.connect(require_seats=False, wait=False))   # observer: one fast attempt
    except oc_backend.SeatError:
        return None


# @beacon[
#   id=oc-seat@socket_wait,
#   slice_labels=opc-claude-seats,opc-seat-lifecycle,opc-opencode-sessions,opc-host-callers,
#   kind=ast,
#   comment=Resolve a socket bell under one observer budget: typed boom publication first, native metadata sessions next, then legacy OpenCode manager-quick prompt matching, else note polling. Delegated 90 s note and holder reads differ from 5 s local handover checks and typed boom receipt polls; none turns Result-heading text into native lifecycle proof.,
# ]
def socket_wait(socket: str, max_s: int, superseded=None) -> int:
    """Typed boom publication first, then the established socket cases under one absolute observer recovery budget."""
    from workflowy_invocation import (ObservationBudget, ObservationBudgetExpired, current_observation_budget,
                                      observer_recovery_budget)
    from engine.switchboard import waiting   # stage 1's own row for this wait (spec VXED27 §18): quiet
    budget = current_observation_budget() or ObservationBudget(time.monotonic() + max_s, clock=time.monotonic)
    label = socket = oc_socket_wait.canonical(socket)        # `ap:JOB`, `[ap:job]` … all match the sessions' `[ap:JOB]`
    with waiting(socket), observer_recovery_budget(budget):
        typed = oc_socket_wait.boom_wait(socket, budget.remaining(), superseded=superseded, hint=SEAT_HINT)
        if typed is not None:
            return typed
        listing = _socket_sessions(label) if budget.remaining() > 0 else ([], False, {}, None)
        picked = (_socket_pick(label, socket, listing, max(0, int(budget.remaining())), superseded)
                  if budget.remaining() > 0 else None)
        if picked is not None:
            return picked
        try:
            budget.check()
            created = oc_socket_wait.socket_created(socket)
        except oc_socket_wait.SocketGone as e:
            raise SystemExit(f"❌ no such socket {label}: {e}") from None
        except ObservationBudgetExpired as e:
            print(f"❓ {label} UNKNOWN: the socket's creation time could not be read ({e}). Never treat it as done; "
                  f'call `{SEAT_HINT} wait --socket "{label}" --max {max_s}` again.', flush=True)
            return oc_backend.EXIT_UNKNOWN
        except Exception as e:  # noqa: BLE001 — watch reads it again and says UNKNOWN if it still cannot
            created = None
            print(f"❓ {label}: the socket's creation time could not be read ({str(e).splitlines()[0][:160]})", flush=True)
        sessions, opencode_unknown = listing[0], listing[3]
        child = None
        if not opencode_unknown and budget.remaining() > 0:
            try:
                child = oc_socket_wait.opencode_quick_child(socket, sessions, since=created)
            except Exception as e:  # noqa: BLE001
                opencode_unknown = f"the OpenCode server could not be read ({str(e).splitlines()[0][:160]})"
            if child:
                return _socket_delegate(label, child, "an OpenCode Manager's manager-quick child is on this socket",
                                        max(0, int(budget.remaining())), superseded)

        def recheck(remaining: float) -> int | None:
            budget.check()
            listing = _socket_sessions(label)
            budget.check()
            return _socket_pick(label, socket, listing, int(min(remaining, budget.remaining())), superseded)
        return oc_socket_wait.watch(socket, budget.remaining(), read=lambda: oc_socket_wait.read_socket(socket),
                                    holders=_manager_subagents(created, opencode_unknown), created=created,
                                    quota=_socket_quota, recheck=recheck, superseded=superseded, hint=SEAT_HINT)


# @beacon[
#   id=oc-seat@cmd_state,
#   slice_labels=opc-basic,opc-seat-lifecycle,opc-opencode-sessions,opc-room-api,
#   kind=ast,
#   comment=Read one canonical Room-backed lifecycle verdict through seat_turn.read_state and emit seat-state/1 JSON or its canonical line; no backend phase adapter or proxy silence decides it. Known phases including gone return 0, unknown returns 5 and handle errors return 1.,
# ]
def cmd_state(a) -> int:
    """Read-only, non-blocking lifecycle state for any Claude, OpenCode, or Antigravity seat."""
    import seat_turn
    want_json = bool(getattr(a, "json", False))
    try:
        canonical_id, backend, turn = seat_turn.read_state(a.sid)
    except seat_turn.HandleError as e:
        if want_json:
            raw = str(a.sid or "").strip()
            low = raw.lower()
            backend = ("antigravity" if low.startswith("agy-") else
                       "claude" if (low.startswith("cc-") or oc_backend._CANONICAL.fullmatch(low)) else
                       "opencode")
            err_turn = seat_turn.TurnEnd(
                "unknown",
                error={"category": e.code, "text": e.message},
                reasons=(e.message,),
            )
            print(json.dumps(seat_turn.state_dict(raw, backend, err_turn), ensure_ascii=False))
        else:
            print(e.message, file=sys.stderr)
        return oc_backend.EXIT_ERROR
    if want_json:
        print(json.dumps(seat_turn.state_dict(canonical_id, backend, turn), ensure_ascii=False))
    else:
        print(seat_turn.format_state_line(canonical_id, backend, turn))
        for reason in turn.reasons:
            print(f"   - {reason}")
    return oc_backend.EXIT_UNKNOWN if turn.phase == "unknown" else oc_backend.EXIT_DONE


def _dedupe_reasons(reasons) -> list[str]:
    counts: dict[str, int] = {}
    for reason in reasons or ():
        text = str(reason)
        counts[text] = counts.get(text, 0) + 1
    return [f"{text} (×{n})" if n > 1 else text for text, n in counts.items()]


# @beacon[
#   id=oc-seat@cmd_info,
#   role=cmd_info,
#   slice_labels=opc-basic,opc-seat-lifecycle,opc-opencode-sessions,opc-room-api,
#   kind=ast,
#   comment=Publish independent OpenCode proxy facts before the single canonical Room-backed read through seat_turn.read_state, then print canonical state, deduplicated reasons and concise backend status (last message only with --tail, raw host/session diagnostics only with --diagnostics). Reuse stored session and terminal-message evidence; diagnostic history never decides phase.,
# ]
def cmd_info(a) -> int:
    """Print the canonical lifecycle verdict via seat_turn.read_state, then concise backend status.

    For OpenCode handles, print independent proxy observation lines before native reads so a blocked server never hides
    proxy relay state (§7.1); reread only if canonical_id differs from a.sid.
    """
    import seat_turn
    is_opencode = not oc_backend.is_agy_handle(a.sid) and not oc_backend.is_claude_handle(a.sid)
    full = bool(getattr(a, "relay", False))
    diag = bool(getattr(a, "diagnostics", False))
    tail = int(getattr(a, "tail", 0) or 0)
    if is_opencode:
        from oc_relay_marker import info_lines
        rs = proxy_retry_state(a.sid)
        for line in info_lines(rs, a.sid, full=full):
            print("   " + line, flush=True)
    try:
        canonical_id, backend, turn = seat_turn.read_state(a.sid)
    except seat_turn.HandleError as e:
        raise SystemExit(e.message) from None
    print(seat_turn.format_state_line(canonical_id, backend, turn), flush=True)
    for reason in _dedupe_reasons(turn.reasons):
        print(f"   - {reason}", flush=True)
    if backend == "antigravity":
        oc_agy.info(canonical_id, tail=tail, turn=turn, diagnostics=diag)
        return 0
    if backend == "claude":
        with claude_hints():
            oc_claude.info(canonical_id, tail=tail, turn=turn, diagnostics=diag)
        return 0
    if not is_opencode or canonical_id != a.sid:
        from oc_relay_marker import info_lines
        rs = proxy_retry_state(canonical_id)
        for line in info_lines(rs, canonical_id, full=full):
            print("   " + line, flush=True)
    s = (turn.evidence or {}).get("session")
    if not isinstance(s, dict):
        return 0
    msgs = (turn.evidence or {}).get("messages")
    if msgs is None:
        try:
            msgs = oc_messages(canonical_id)
        except Exception:  # noqa: BLE001 — secondary diagnostics only; verdict already printed
            msgs = []
    md = s.get("metadata") or {}
    if s.get("title"):
        print(f"   {s['title']}", flush=True)
    bits = [f"socket={md.get('socket') or '—'}", f"kind={md.get('kind') or '?'}"]
    if s.get("parentID"):
        bits.append(f"parent={s['parentID']}")
    bits.append(f"model={model_ref_str(s.get('model'))}")
    bits.append(f"messages={len(msgs)}")
    done = [m for m in msgs if msg_type(m) == "assistant" and (m.get("time") or {}).get("completed")]
    if done:
        t = tok(done[-1])
        used = t["input"] + t["cache_read"] + t["cache_write"] + t["output"]
        if used > 0:
            model_id = ((s.get("model") or {}).get("id") or (s.get("model") or {}).get("modelID")) if isinstance(s.get("model"), dict) else ""
            win = (context_profile(model_id or "") or {}).get("window")
            bits.append(f"context={used:,}/{win:,} ({used / win:.0%})" if win else f"context={used:,}")
    ts = (s.get("time") or {}).get("updated") or (s.get("time") or {}).get("created")
    if ts:
        bits.append(f"last {hms(ts)}")
    if msgs and msg_type(msgs[-1]) == "idle":
        bits.append(f"outcome {outcome_of(msgs)}")
    print("   " + " · ".join(bits), flush=True)
    if turn.error:
        print(f"   ❌ last turn ended on {turn.error['text']}", flush=True)
    account_line = format_fork_cache(fork_cache_account(s, msgs))
    if account_line:
        print(account_line, flush=True)
    if tail > 0:
        last = next((m for m in reversed(msgs) if msg_type(m) == "assistant"), None)
        text = msg_text(last).strip() if last else ""
        if text:
            print("---", flush=True)
            print(text[-tail:], flush=True)
    if diag:
        print("--- diagnostics ---", flush=True)
        print(f"   id={s.get('id')} · directory={s.get('directory') or '—'} · time={json.dumps(s.get('time'), ensure_ascii=False)}", flush=True)
        print(f"   metadata={json.dumps(md, ensure_ascii=False, sort_keys=True)}", flush=True)
    return 0


# ------------------------------------------------------------------------------------ resume (a follow-up)

FOLLOW_UP_CLAUSE = "[ap:BQP053]"   # ↩️ FOLLOW-UP ON AN EXISTING SEAT (the seat's side); conductor guidance [ap:4OHHH0]


def seat_context(msgs: list[dict], model_id: str, window: int | None = None,
                 land_by: float | None = None, target: float | None = None,
                 provider_id: str | None = None, *, role: str = "worker") -> tuple[int, int, float]:
    """(tokens in use, window, role target) from the server's own accounting: the prompt the seat's LAST completed turn was
    served (input + cache read + cache write) plus what it wrote (output), i.e. what its next turn starts from. Window and
    land_by come from the same profile table the context_status tool uses (plugins/context-status.ts), the window from
    the server's catalog when the profile names none (as the tool does), and a target stamped on the seat at fork
    (metadata.context_target) beats the profile, exactly as in the tool; --window / --land-by override both.
    Seats default to the worker profile; a known Conductor or primary keeps its own role target."""
    prof = context_profile(model_id)
    win = int(window or prof.get("window") or catalog_window(provider_id, model_id) or 1_000_000)
    lb = float(land_by or target or profile_target(prof, win, role=role))
    done = [m for m in msgs if msg_type(m) == "assistant" and (m.get("time") or {}).get("completed")]
    if not done:
        return 0, win, lb
    t = tok(done[-1])
    return t["input"] + t["cache_read"] + t["cache_write"] + t["output"], win, lb


def follow_up_prompt(sid: str, socket: str) -> str:
    return (f"FOLLOW-UP from your conductor (session {sid}). Your earlier work is above; the socket named here is "
            f"this run's instruction. First read {FOLLOW_UP_CLAUSE} and check your context with context_status. "
            f"Then read your current socket {socket} and follow it; it may be a new flat leg or the same interrupted piece.")


# @beacon[
#   id=oc-seat@follow_up_text,
#   slice_labels=opc-seat-lifecycle,opc-program-core,
#   kind=ast,
#   comment=Build follow-up message text for cmd_resume and cmd_resume_claude with the pre-send oc_landing.result_boundary attribution line stamped on the follow-up's input (matching cmd_resume_agy) whenever it names a socket owing a Result; caller-provided messages (BACK, relays) pass unchanged, and no first-input record is written.,
# ]
def follow_up_text(sid: str, socket: str | None, input_id: str, message: str | None, labels: dict | None) -> str:
    """A follow-up's text with the result boundary stamped on its own input at send time (P3 [ap:Y1I5DT] E1.3, the
    Conductor's ruling [ap:TELNDI] 1), exactly as Neon's resume does (cmd_resume_agy): the standard follow-up asks for
    the boundary's attribution line for ``input_id`` (chosen before the send) when it names a socket and its seat owes
    a Result (no ``result_required: false`` label); a caller's own ``message`` (BACK, a relay) is sent unchanged."""
    if message is not None:
        return message
    text = follow_up_prompt(sid, socket)
    if socket and not oc_agy._result_not_required({"labels": labels or {}}):
        text += "\n\n" + oc_agy.result_instructions(oc_landing.result_boundary(sid, socket, input_id))
    return text


# Typed follow-up capability table owned beside cmd_resume: flipped here when a backend gains follow-up support.
BACKEND_CAPABILITIES = {
    "opencode": {"resume": True},
    "claude": {"resume": True},
    "antigravity": {"resume": True},
}


def session_backend(sid: str | None) -> str:
    """Backend owning a live session handle (`agy-` -> antigravity, `cc-`/UUID -> claude, else opencode)."""
    if oc_backend.is_agy_handle(sid):
        return "antigravity"
    if oc_backend.is_claude_handle(sid):
        return "claude"
    return "opencode"


def backend_supports_resume(sid: str | None) -> bool:
    """Typed capability fact: whether cmd_resume supports follow-ups for `sid`'s backend."""
    return bool(BACKEND_CAPABILITIES.get(session_backend(sid), {}).get("resume"))


# @beacon[
#   id=oc-seat@cmd_resume,
#   role=cmd_resume,
#   slice_labels=opc-basic,opc-opencode-sessions,
#   kind=ast,
#   comment=Send a follow-up to the same native session through its backend owner; OpenCode checks foreground active inventory and context before optional level switch and stamped input, sent under a msg_ id chosen before the send whose result boundary the standard follow-up text asks for (P3 E1.3, follow_up_text, as Neon's resume does), then waits only for new own turns. Pre-pass extension is explicit and a History-trimmed session exits 3 rather than being recreated; existing admission and sender scopes remain intact.,
# ]
def cmd_resume(a) -> int:
    """Existing follow-up owner with role-aware context targets; --extend adds background in place and reports the native level,
    including an unspecified native default, rather than rereading a cast file. Optional in-process message
    and sender inputs change only the follow-up text and sender identity, never the guards or scoped wait.
    The output-only resume_scope attribute exposes that wait's exact scope before the send.
    Resuming an idle Kimi worker is new active work and goes through launch admission.
    """
    a.row = checked_row(getattr(a, "row", None), nothing="Nothing sent.")
    if oc_backend.is_agy_handle(a.sid):
        return cmd_resume_agy(a)
    if oc_backend.is_claude_handle(a.sid):
        return cmd_resume_claude(a)
    if getattr(a, "model", None):
        raise SystemExit(f"❌ resume --model is not implemented yet for OpenCode sessions ({a.sid}); nothing sent. "
                         "(--variant still switches an OpenCode seat's thinking level.)")
    typed = str(a.sid or "").strip()
    try:
        a.sid = resolve_sid(a.sid)
    except SystemExit:
        if refusal := trimmed_refusal(typed):    # gone from OpenCode because History trimmed it: a fresh seat
            print(refusal)
            return 3
        raise
    code, session = oc_request("GET", f"/api/session/{a.sid}")
    if code != 200 or not isinstance(session, dict):
        if refusal := trimmed_refusal(a.sid):
            print(refusal)
            return 3
        raise SystemExit(f"❌ no session {a.sid} on the server (GET → {code})")
    if (session.get("metadata") or {}).get("pre_pass") and not getattr(a, "extend", False) and not a.check_only:
        raise SystemExit(f"❌ {a.sid} is a pre-pass: author jobs fork it (`{SEAT_HINT} fork --base {a.sid} --socket "
                         "\"[ap:JOB]\"`). To extend its reading on purpose, pass --extend. Nothing sent.")
    _, status = oc_status()
    if a.sid in status:
        raise SystemExit(f"❌ {a.sid} is busy: a follow-up goes only to an idle seat (wait for it first)")
    msgs = oc_messages(a.sid)
    mdl = session.get("model") or {}
    agent, provider, model_id = session.get("agent"), mdl.get("providerID"), mdl.get("id")
    prior = mdl.get("variant") if mdl.get("variant") not in (None, "", "default") else None
    variant = getattr(a, "variant", None) or prior   # a follow-up keeps the seat's own thinking level unless told otherwise
    if not (provider and model_id):
        raise SystemExit(f"❌ {a.sid} carries no model; refusing to guess one")
    stamped = (session.get("metadata") or {}).get("context_target")
    try:
        stamped = float(stamped) if stamped not in (None, "") else None
    except (TypeError, ValueError):
        stamped = None
    from oc_common import context_role
    used, win, lb = seat_context(msgs, model_id, a.window, a.land_by, stamped if stamped and 0 < stamped <= 1 else None,
                                 provider_id=provider, role=context_role(session))
    pct = used / win
    kind = (session.get("metadata") or {}).get("kind") or "session"
    print(f"🧮 {a.sid} · {kind} · {agent or '?'}|{provider}/{model_id} · context {used:,} / {win:,} tokens = {pct:.0%} "
          f"(land_by {lb:.0%})")
    if pct >= lb and not a.force:
        print(f"⛔ at or past land_by: do NOT resume this seat. Fork a fresh seat with the continuation as its task.")
        rec = getattr(a, "_receipt", None)
        if rec is not None:
            rec.update(session=a.sid, socket=a.socket, agent=agent, ignited=False)
        return 3
    if a.check_only:
        rec = getattr(a, "_receipt", None)
        if rec is not None:
            rec.update(session=a.sid, socket=a.socket, agent=agent)
        return 0
    try:
        before = len(split_session_turns(session, msgs)[0])
    except ValueError as e:
        raise SystemExit(f"❌ {a.sid}: {e}; cannot separate the follow-up's turns") from e
    a.resume_scope = {"backend": "opencode", "after": before}
    seal_warning((session.get("metadata") or {}).get("program"))
    with oc_kimi_seats.launch_gate(mdl, agent=agent, variant=variant):
        if variant != prior:
            set_model(a.sid, {"providerID": provider, "id": model_id, **({"variant": variant} if variant else {})})
        message, sender = getattr(a, "message", None), getattr(a, "sender", None)
        mid = new_message_id(time.time() * 1000)        # the input id, chosen before the send (P3 E1.3)
        send(a.sid, follow_up_text(a.sid, a.socket, mid, message, session.get("metadata")),
             stamp=follow_up_stamp(a.sid, a.socket, getattr(a, "row", None), line=getattr(a, "line", None),
                                   **({"sender": sender} if sender is not None else {})), id=mid)
    rec = getattr(a, "_receipt", None)
    if rec is not None:
        rec.update(session=a.sid, socket=a.socket, agent=agent,
                   root=(session.get("metadata") or {}).get("program"), ignited=True)
    level = level_label(variant, agent) if variant else "native default (no variant)"
    print(f"📨 FOLLOW-UP sent to {a.sid} · socket {a.socket} · {level} · clause {FOLLOW_UP_CLAUSE}")
    if a.no_wait:
        return no_doorbell(a.sid)
    return rang(a.sid, do_wait(a.sid, a.timeout, after=before))


# @beacon[
#   id=oc-seat@cmd_resume_claude,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=`oc_seat resume cc-…` retains native guards and its acknowledged follow-up wait with optional in-process message and sender inputs for BACK; a tombstone (trimmed into 📦 History) exits 3 with trimmed_refusal before any context read or send, --check-only included; exports the exact eid and prior input in resume_scope before sending without adding CLI flags. The follow-up goes under an input UUID chosen before the send, whose result boundary the standard text asks for (P3 E1.3, follow_up_text, as Neon's resume does).,
# ]
def cmd_resume_claude(a) -> int:
    """`resume` for a Claude seat. Its target is the launch target or its role profile, so --window and --land-by
    refuse instead of being ignored. --model anthropic/M and/or --variant V switch the same conversation's model and
    thinking level before the follow-up is sent (oc_claude.switch_choice / plan_switch / apply_switch). --check-only
    prints the context (its previous completed model call's input) and exits 0, or 3 at/past the target (--force: 0).
    A session History has trimmed exits 3 on both forms, whatever --force says: it can never be resumed.
    A pre-pass (label `pre_pass`, `dispatch --pre-pass`) is resumed only with --extend, to extend its reading on
    purpose. Optional in-process message and sender inputs affect only the sent text and identity;
    output-only resume_scope exposes the exact eid and prior input before the send."""
    for flag, value in (("--window", a.window), ("--land-by", a.land_by)):
        if value is not None:
            why = "its target is the launch target or its role profile (shown by --check-only); --force sends past it"
            raise SystemExit(f"❌ {flag} does not apply to a Claude seat ({a.sid}): {why}")
    try:
        switch = oc_claude.switch_choice(getattr(a, "model", None), getattr(a, "variant", None))
    except oc_backend.SeatError as e:
        raise SystemExit(str(e)) from None
    with claude_hints():
        try:
            eid, status = claude_parent(a.sid)          # the exact id: the follow-up message names it
        except oc_backend.SeatError:
            if refusal := trimmed_refusal(str(a.sid).strip()):   # the host no longer holds it; History trimmed it
                print(refusal)
                return 3
            raise
        if refusal := trimmed_refusal(eid, status.get("record")):
            print(refusal)
            return 3
        if a.check_only:
            ctx = oc_claude.context_of(eid)
            print(f"🧮 {eid} · {ctx['line']}")
            rec = getattr(a, "_receipt", None)
            if rec is not None:
                rec.update(session=eid, socket=a.socket, agent=(status.get("record") or {}).get("agent"),
                           root=status.get("program") or (status.get("labels") or {}).get("program"))
            if ctx.get("ok") and (ctx.get("target") or {}).get("crossed") and not a.force:
                print("⛔ at or past its target: do NOT resume this seat. Start a fresh seat with the continuation as "
                      "its task.")
                return 3
            return 0
        if (status.get("labels") or {}).get("pre_pass") and not getattr(a, "extend", False):
            raise SystemExit(f"❌ {eid} is a pre-pass: each author job forks it "
                             f"(`{SEAT_HINT} fork --base {eid} --socket \"[ap:JOB]\"`). "
                             "To extend its reading on purpose, pass --extend. Nothing sent.")
        seal_warning(status.get("program") or (status.get("labels") or {}).get("program"))
        a.resume_scope = {"backend": "claude", "sid": eid, "prior_input_uuid": status.get("last_input_uuid")}
        message, sender = getattr(a, "message", None), getattr(a, "sender", None)
        mid = str(uuid.uuid4())                         # the input UUID, chosen before the send (P3 E1.3)
        oc_claude.follow_up(eid, follow_up_text(eid, a.socket, mid, message, status.get("labels")),
                            force=a.force,   # prints its own 📨 line
                            switch=switch if (switch["model"] or switch["effort"]) else None,
                            stamp=follow_up_stamp(eid, a.socket, getattr(a, "row", None),
                                                  line=getattr(a, "line", None),
                                                  **({"sender": sender} if sender is not None else {})),
                            message_uuid=mid)
        rec = getattr(a, "_receipt", None)
        if rec is not None:
            rec.update(session=eid, socket=a.socket, agent=(status.get("record") or {}).get("agent"),
                       root=status.get("program") or (status.get("labels") or {}).get("program"), ignited=True)
        print(f"   socket {a.socket} · clause {FOLLOW_UP_CLAUSE}")
        if a.no_wait:
            return no_doorbell(eid)
        return rang(eid, oc_claude.wait(eid, max_s=a.timeout))


# @beacon[
#   id=oc-seat@cmd_resume_agy,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Resume or follow up an ordinary native seat with explicit and inherited levels kept distinct and exact per-input attribution. Retained standing/background executions refuse before sends or new generations; preserve check-only, idle-only delivery, choice readback, resume_scope and waiting.,
# ]
def cmd_resume_agy(a) -> int:
    """`resume` for an Antigravity (Neon) seat: idle-only follow-up on a live generation or native ACP session/resume
    when the previous owner is gone, preserving explicit versus inherited levels, verified readback and input attribution."""
    for flag, value in (("--window", a.window), ("--land-by", a.land_by)):
        if value is not None:
            why = "its target is the launch target or planning reference (shown by --check-only); --force sends past it"
            raise SystemExit(f"❌ {flag} does not apply to an Antigravity seat ({a.sid}): {why}")
    host = oc_agy.connect()
    eid = oc_agy.resolve_id(a.sid, host)
    record = oc_agy.state(host, eid)
    if record is None:
        raise SystemExit(f"❌ no Antigravity host session {eid}")
    base_model, base_effort = record.get("model"), record.get("effort")
    req_model = getattr(a, "model", None)
    req_variant = getattr(a, "variant", None)
    choice = oc_backend.agy_launch_choice(
        model=req_model or f"antigravity/{base_model}",
        variant=req_variant, inherited_variant=base_effort,
    )
    ctx = oc_agy.context_of(host, eid, record)
    print(f"🧮 {eid} · {oc_agy.context_line(ctx)}", flush=True)
    rec = getattr(a, "_receipt", None)
    advisory = ctx.get("advisory") or {}
    used = advisory.get("fraction_used")
    target = advisory.get("target_fraction") or 0.90
    if ctx.get("ok") and isinstance(used, (int, float)) and used >= target and not a.force:
        print("⛔ at or past its target: do NOT resume this seat. Start a fresh seat with the continuation as its task.",
              flush=True)
        if rec is not None:
            rec.update(session=eid, socket=a.socket, agent=record.get("agent"),
                       root=record.get("program") or (record.get("labels") or {}).get("program"), ignited=False)
        return 3
    if a.check_only:
        if rec is not None:
            rec.update(session=eid, socket=a.socket, agent=record.get("agent"),
                       root=record.get("program") or (record.get("labels") or {}).get("program"))
        return 0
    from background_seat_policy import check_record
    try:
        check_record(record)
    except ValueError as error:
        raise oc_backend.SeatError(f"❌ {error}") from None
    labels = record.get("labels") or {}
    if labels.get("pre_pass") and not getattr(a, "extend", False):
        raise SystemExit(f"❌ {eid} is a pre-pass: each author job forks it "
                         f"(`{SEAT_HINT} fork --base {eid} --socket \"[ap:JOB]\"`). "
                         "To extend its reading on purpose, pass --extend. Nothing sent.")
    seal_warning(record.get("program") or labels.get("program"))
    owner = record.get("owner")
    want_switch = choice["model"] != base_model or choice["effort"] != base_effort
    if owner == "owned":
        if (record.get("phase") in ("starting", "running", "waiting")
                or record.get("own_turn") != "idle" or record.get("pending_inputs")):
            raise SystemExit(f"❌ {eid} is busy ({record.get('phase') or record.get('own_turn')}): "
                             "a follow-up goes only to an idle seat (wait for it first). Nothing sent.")
        if want_switch:
            if not oc_agy.supports_operation(host, "close") or not oc_agy.supports_resume(host):
                raise oc_backend.SeatError(
                    "❌ switching model/effort on a live Antigravity seat requires host close and resume capabilities. "
                    "Nothing sent.", oc_backend.EXIT_NO_HOST)
            closed = oc_agy.close(host, eid, generation=record["generation"], only_if_idle=True)
            if not closed.get("closed"):
                raise oc_backend.SeatError(
                    f"❓ {eid}: could not confirm clean close before reattaching with new choices; Nothing sent.",
                    oc_backend.EXIT_UNKNOWN)
            oc_agy.resume(host, eid, model=choice["model"], effort=choice["effort"])
            ready = oc_agy.wait_ready(host, eid)
            target_gen = ready["generation"]
        else:
            target_gen = record["generation"]
    elif owner == "gone":
        if not oc_agy.supports_resume(host):
            raise oc_backend.SeatError(
                "❌ the running host does not expose native Antigravity resume (antigravity_native_resume). "
                "Nothing sent; activate the updated host first.", oc_backend.EXIT_NO_HOST)
        oc_agy.resume(host, eid, model=choice["model"], effort=choice["effort"])
        ready = oc_agy.wait_ready(host, eid)
        target_gen = ready["generation"]
    else:
        raise SystemExit(f"❌ {eid}: ownership is {owner!r}, not owned or gone; inspect `oc.sh seat info {eid}` "
                         "before resuming. Nothing sent.")
    a.resume_scope = {"backend": "antigravity", "sid": eid, "prior_input_uuid": record.get("last_input_uuid")}
    mid = str(uuid.uuid4())
    no_result = oc_agy._result_not_required(record)
    boundary = oc_landing.result_boundary(eid, a.socket, mid) if (a.socket and not no_result) else None
    message, sender = getattr(a, "message", None), getattr(a, "sender", None)
    if message is None:
        text = follow_up_prompt(eid, a.socket)
        if boundary is not None:
            text += "\n\n" + oc_agy.result_instructions(boundary)
    else:
        text = message
    stamp = follow_up_stamp(eid, a.socket, getattr(a, "row", None), line=getattr(a, "line", None),
                            **({"sender": sender} if sender is not None else {}))
    use_idle = oc_agy.supports_only_if_idle(host)
    receipt = oc_agy.deliver(host, eid, target_gen, text, mid, stamp,
                             only_if_idle=use_idle, result_boundary=boundary)
    if rec is not None:
        rec.update(session=eid, socket=a.socket, agent=record.get("agent"),
                   root=record.get("program") or labels.get("program"), ignited=True)
    print(f"📨 FOLLOW-UP sent to {eid} · generation {target_gen} · socket {a.socket} · "
          f"{oc_agy.receipt_state(receipt)} · clause {FOLLOW_UP_CLAUSE}", flush=True)
    if a.no_wait:
        return no_doorbell(eid)
    return rang(eid, oc_agy.wait(eid, max_s=a.timeout))


# ------------------------------------------------------------------------------------ Claude seats: cancel / resolve

def claude_only(sid: str, verb: str) -> None:
    if not oc_backend.is_claude_handle(sid):
        raise SystemExit(f"❌ `{verb}` applies to Claude seats (cc-…) only; {sid} is not one")


# @beacon[
#   id=oc-seat@cmd_cancel,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=`oc_seat cancel cc-…|ses_… --note TEXT|--note-file PATH`: for a Claude seat, the switch to a fallback: cancel its still-scheduled recovery (which would wake it hours later and race the fallback on the same socket), then close its input; a busy seat is refused. For an OpenCode session, OpenCode's own abort of its turn (oc_client.oc_interrupt), the watch's OpenCode terminal act (P3 Y1I5DT §4.6): never a close or a delete. Any other id is refused.,
# ]
def cmd_cancel(a) -> int:
    if str(a.sid).startswith("ses_"):   # P3 [ap:Y1I5DT] §4.6: OpenCode's own abort of the turn; the session stays (NP6)
        import oc_client
        status, answer = oc_client.oc_interrupt(a.sid)
        if 200 <= int(status or 0) < 300:
            print(f"✅ {a.sid}: OpenCode interrupted its turn (its own abort; the session stays) · {a.note}")
            return 0
        print(f"❌ {a.sid}: OpenCode refused the interrupt ({status}): {answer}")
        return 1
    if not oc_backend.is_claude_handle(a.sid):
        raise SystemExit(f"❌ `cancel` applies to Claude seats (cc-…) and OpenCode sessions (ses_…) only; "
                         f"{a.sid} is neither")
    with claude_hints():
        oc_claude.cancel(a.sid, a.note)
    return 0


def _close_caller(env) -> tuple[str | None, str | None]:
    """The session this process runs in, with its private binding when its runtime gives one (P3 [ap:Y1I5DT] E1.6):
    Antigravity's AGY_CONTEXT_EXECUTION_ID / AGY_CONTEXT_BINDING, OpenCode's OPENCODE_SESSION_ID (no binding), Claude's
    CC_CONTEXT_EXECUTION_ID / CC_CONTEXT_BINDING; the nearest runtime decides where several are set, as
    start_conductor_fork reads them. (None, None): no calling session."""
    cc, agy, oc = env.get("CC_CONTEXT_EXECUTION_ID"), env.get("AGY_CONTEXT_EXECUTION_ID"), env.get("OPENCODE_SESSION_ID")
    nearest = oc_doorbell.nearest_runtime(env) if sum(bool(x) for x in (cc, agy, oc)) > 1 else None
    if agy and (not cc or nearest == "antigravity"):
        return agy, env.get("AGY_CONTEXT_BINDING") or None
    if oc and (not cc or nearest == "opencode"):
        return oc, None
    if cc:
        return cc, env.get("CC_CONTEXT_BINDING") or None
    return None, None


def _caller_kind(caller: str) -> str:
    """The CLI's own derivation, for a caller the host cannot prove (CF-08): a session Program Core reads stamped
    ``manager`` (its lifetime class, never a title) is ``manager``, any other session ``session``."""
    try:
        import oc_meta
        return "manager" if oc_meta.open_meta().session(caller).lifetime_class == "manager" else "session"
    except Exception:  # noqa: BLE001 — unread: a session, never promoted to a Manager by guess
        return "session"


# @beacon[
#   id=oc-seat@cmd_close,
#   slice_labels=opc-seat-lifecycle,opc-program-core,
#   kind=ast,
#   comment=CLI handler for oc.sh seat close ID [--force] [--why REF] [--decider dan|manager] routed through seat_turn.close: passes the calling session's private binding so the host records an attested decider (requiring --decider when invoked outside a session), and returns clean refusals (no_process for OpenCode, not_advertised if a host does not list hold) without closing anything.,
# ]
def cmd_close(a) -> int:
    import seat_turn
    from engine.meta.holds import decider
    caller, binding = _close_caller(os.environ)
    if caller and a.decider:
        print(f"❌ seat close: {caller} calls this, so the close is that session's decision; --decider is only for a "
              "close no session asks for (Dan's or a Manager's from a terminal). Nothing closed.")
        return 2
    if caller:
        told = decider(_caller_kind(caller), caller)
    elif a.decider:
        told = decider(a.decider, a.why or None)
    else:
        print("❌ seat close: no calling session (CC_CONTEXT_EXECUTION_ID, AGY_CONTEXT_EXECUTION_ID or "
              "OPENCODE_SESSION_ID), so say who decided it: --decider dan|manager [--why REF]. Nothing closed.")
        return 2
    answer = seat_turn.close(a.sid, told, force=a.force, binding=binding)
    if not answer["ok"]:
        print(f"❌ seat close {a.sid}: {answer['code']}: {answer['why']}. Nothing closed.")
        return 8 if answer["code"] in ("not_advertised", "no_host") else 1
    proof = " (the host proves it from the caller's binding)" if binding else ""
    print(f"✅ seat close {a.sid}: asked of its owner{' (forced)' if a.force else ''} · decider {told['kind']}"
          f"{' ' + str(told['ref']) if told['ref'] else ''}{proof}")
    return 0


# @beacon[
#   id=oc-seat@cmd_resolve,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=`oc_seat resolve cc-… --note TEXT|--note-file PATH (--incident ID | --recovery ID | --all-escalations | --release-input | --clear-infrastructure)`: the way out of a stuck Claude seat after inspecting it: an escalation, a recovery with the inputs it covered, the inputs no process can answer (host release_input), or a cleared durability failure.,
# ]
def cmd_resolve(a) -> int:
    claude_only(a.sid, "resolve")
    with claude_hints():
        oc_claude.resolve(a.sid, note=a.note, incident=a.incident, recovery=a.recovery,
                          all_escalations=a.all_escalations, release_inputs=a.release_input,
                          clear_infrastructure=a.clear_infrastructure)
    return 0


# ------------------------------------------------------------------------------------ list

def cmd_list(a) -> int:
    with map_lock():
        m = read_map()
    if not m:
        print(f"no seat bases ({MAP} is empty or absent)")
        return 0
    today = datetime.now().date()
    show_all = getattr(a, "all", False)
    live_rows: list[tuple[str, str, dict]] = []
    gone_rows: list[tuple[str, str]] = []
    for bid, sid in sorted(m.items()):
        s = session_of(sid)
        if not s:
            gone_rows.append((bid, sid))
            continue
        md = s.get("metadata") or {}
        if a.program and ap_core(str(md.get("program") or "")) != ap_core(a.program):
            continue
        live_rows.append((bid, sid, s))
    for bid, sid, s in live_rows:
        md = s.get("metadata") or {}
        day = parked_day(s)
        stale = " · STALE: parked on an earlier day, its first fork misses" if day and day.date() != today else ""
        print(f"{bid} · {md.get('role') or '?'} · {md.get('agent')}|{md.get('model')} · {md.get('program')} · "
              f"parked {day:%Y-%m-%d %H:%M} · session {sid}{stale}" if day else f"{bid} · session {sid}")
        print(f"      map: {md.get('maps') or '—'} · SkyView: {md.get('skyview') or '—'}")
    if show_all:
        for bid, sid in gone_rows:
            print(f"{bid} · GONE (parked session {sid} no longer exists)")
        if not live_rows and not gone_rows:
            print(f"no live seat bases for {a.program}" if a.program else "no live seat bases")
    else:
        if not live_rows:
            print(f"no live seat bases for {a.program}" if a.program else "no live seat bases")
        if gone_rows:
            print(cap_line(len(gone_rows), flag="--all", noun="gone"))
    return 0


THEN_START_HELP = "stage-2: arm prompt_for as Switchboard starts"


# @beacon[
#   id=oc-seat@parser,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Build the seat CLI with structured SQLite-first report flags and seat_roles vocabulary choices; retain registry-backed quick kinds prose-file pairs inline self-fork proofs and existing bookkeeping options.,
# ]
def build_parser() -> argparse.ArgumentParser:
    """Construct the seat CLI without starting work or changing a registry.

    Ordinary quick titles use the shared file/stdin reader. A local action remembers only their source spelling
    so cmd_quick can refuse file titles on --fork-self without changing a caller proof or scanning argv.
    """
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--session", help="Manager session stamp (default .oc_config.json)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create", help="park an OpenCode seat base (sb-…)",
                       description="Render a ## Manifest node into a parked OpenCode seat base (sb-…).",
                       epilog="Docs: docs/REFERENCE.md (Seat bases, follow-ups and live model preflight).")
    c.add_argument("--program", required=True, help="program root handle")
    c.add_argument("--agent", required=True, help="OpenCode agent name")
    c.add_argument("--model", help="override agent provider/model")
    c.add_argument("--allow-gpt62", action="store_true", help=gpt62_launch_guard.OVERRIDE_HELP)
    c.add_argument("--role", required=True, choices=("lead", "helper"), help="base role (sets opening wording)")
    c.add_argument("--manifest-ap", required=True, help="seat-base node holding ## Manifest block")
    c.add_argument("--variant", choices=VARIANTS, help="thinking level (default: agent file's)")
    c.add_argument("--label", help="short label for the base")
    c.add_argument("--json", action="store_true", help="emit trailing Contract C JSON receipt")
    c.set_defaults(fn=cmd_create)
    f = sub.add_parser("fork", help="fork a base, Conductor (--self), or action",
                       description="Fork a seat base/pre-pass (--base), self-fork a Conductor (--self), or run --return-action.",
                       epilog="Docs: docs/REFERENCE.md · docs/claude-headless-host.md · docs/conductor-forks.md.")
    which = f.add_mutually_exclusive_group(required=True)
    which.add_argument("--base", help="sb-… base, cc-… seat, or ses_… pre-pass")
    which.add_argument("--return-action", dest="return_action", metavar="ACTION_ID",
                       help="engine armed return-fork action (internal)")
    which.add_argument("--self", dest="fork_self", action="store_true",
                       help="Conductor self-fork (bg; inline --note; waits)")
    f.add_argument("--socket", help="job socket (required with --base)")
    f.add_argument("--return", dest="returns", action="append", metavar="[ap:OUTPUT]",
                   help="with --self: returned handle (repeatable)")
    f.add_argument("--note", help="with --self: inline single-quoted words")
    f.add_argument("--max", type=int, help=f"with --self: wait seconds (default {FORK_WAIT_MAX})")
    f.add_argument("--allow-high-context", action="store_true",
                   help=f"with --self: override {MANAGER_FORK_ROOM * 100:.0f}%% limit")
    f.add_argument("--parent-seat", help="lead session id when forking a helper")
    prose_flag(f, "--title", help="fork title")
    f.add_argument("--no-wait", action="store_true", help="return after start without waiting")
    f.add_argument("--timeout", type=int, help="with --base: wait seconds (default 540)")
    f.add_argument("--force", action="store_true", help="fork even if socket has a busy seat")
    f.add_argument("--variant", choices=VARIANTS, help="override base thinking level (may miss cache)")
    f.add_argument("--target", type=float, help="context target fraction (e.g. 0.40)")
    f.add_argument("--model", help="cc-… base only: anthropic/M[#level] (cold)")
    f.add_argument("--row", help=ROW_HELP)
    prose_flag(f, "--line", help="with --base: " + LINE_HELP)
    f.add_argument("--allow-gpt62", action="store_true", help=gpt62_launch_guard.OVERRIDE_HELP)
    f.add_argument("--then-start", action="store_true", help=THEN_START_HELP)
    f.add_argument("--json", action="store_true", help="emit trailing Contract C JSON receipt")
    f.set_defaults(fn=cmd_fork)
    fo = sub.add_parser("forks", help="list a program's Conductor forks",
                        description="List a program's Conductor forks (live + newest 10 finished by default; --live, --all).",
                        epilog="Docs: docs/claude-headless-host.md · docs/conductor-forks.md.")
    fo.add_argument("root", help="program root handle (\"[ap:ROOT]\")")
    fo.add_argument("--live", action="store_true", help="only forks still running")
    fo.add_argument("--all", action="store_true", help="show every historical fork")
    fo.set_defaults(fn=cmd_forks)
    q = sub.add_parser("quick", help="start a quick worker/helper or --fork-self",
                       description="Start a quick worker/helper (--agent --socket), --fork-from worker, or Manager --fork-self.",
                       epilog="Docs: docs/REFERENCE.md (Manager forks, Quick-run model selection) · docs/claude-headless-host.md.")
    q.add_argument("--agent", help="quick-* agent ([ap:DDXU5A]; helpers pick pool by room)")
    q.add_argument("--socket", help="prompt socket (required unless --fork-self)")
    q.add_argument("--fork-self", action="store_true",
                   help="Manager self-fork in bg (no socket; inline --title)")
    q.add_argument("--forklift", action="store_true",
                   help="with --fork-self: program hint (row FORKLIFT.seed_launch)")
    q.add_argument("--doorbell", choices=("none",) + FORK_DOORBELLS,
                   help="with --fork-self: none|auto|launch|program")
    q.add_argument("--max", type=int, help=f"with --fork-self: wait seconds (default {FORK_WAIT_MAX})")
    q.add_argument("--allow-high-context", action="store_true",
                   help=f"with --fork-self: override {MANAGER_FORK_ROOM * 100:.0f}%% limit")
    q.add_argument("--login", metavar="parent|default|LABEL",
                   help="Claude --fork-self: parent (default), default, or label")
    q.add_argument("--fork-from", help="OpenCode Manager sid to fork ([ap:XUWU84])")
    q.add_argument("--before", help="with --fork-from: message id to cut before")
    maps = q.add_mutually_exclusive_group()
    maps.add_argument("--map", action="extend", nargs="+", metavar="HANDLE",
                      help="Project Map handles (repeatable/comma-separated)")
    maps.add_argument("--no-map", action="store_true", help="omit Project Maps (no default/inference)")
    q.add_argument("--map-levels", type=int, choices=range(1, 5), metavar="N",
                   help="fresh seat map reading levels 1..N (1-4)")
    q.add_argument("--program", help="program root handle (helpers inherit)")
    q.add_argument("--parent-seat", help="parent session id for helper (ses_/cc-)")
    q.add_argument("--helper", action="store_true", help="unfiled quick helper without --parent-seat")
    q.add_argument("--model", help="override provider/model (Claude --fork-self: cold)")
    q.add_argument("--variant", choices=VARIANTS, help="thinking level (default: agent file's)")
    q.add_argument("--target", type=float, help="context target fraction of window")
    class QuickTitle(argparse.Action):
        """Store the shared reader's title and its option spelling, not file provenance."""

        def __call__(self, parser, namespace, values, option_string=None):
            setattr(namespace, self.dest, values)
            namespace.title_from_file = option_string == "--title-file"

    prose_flag(q, "--title", action=QuickTitle,
               help="session title (inline only for --fork-self)")
    q.add_argument("--no-wait", action="store_true", help="return after start without waiting")
    q.add_argument("--timeout", type=int, help="wait timeout in seconds (default 540)")
    q.add_argument("--force", action="store_true", help="start even if socket has a busy session")
    q.add_argument("--row", help=ROW_HELP + " (req on --fork-self/bare)")
    q.add_argument("--kind", default=None, help="Session kind from config/session_kinds.toml")
    q.add_argument("--standing-role", help="standing role (no Neon; refused on --fork-self)")
    prose_flag(q, "--line", help=LINE_HELP + " (no --fork-self)")
    q.add_argument("--allow-gpt62", action="store_true", help=gpt62_launch_guard.OVERRIDE_HELP)
    q.add_argument("--then-start", action="store_true", help=THEN_START_HELP)
    q.add_argument("--json", action="store_true", help="emit trailing Contract C JSON receipt")
    q.set_defaults(fn=cmd_quick)
    r = sub.add_parser("report", help="write Manager fork human child and receipt",
                       description="Write a Manager fork's human child and report to its receipt AP, then print a two-line receipt.",
                       epilog="Docs: docs/REFERENCE.md (Manager forks and forklifts).")
    r.add_argument("--receipt", metavar="AP", help="receipt AP-ID (or receipt_ap in --report-json)")
    prose_flag(r, "--title", required=False, help="fork title (default: route summary or fork session)")
    r.add_argument("--human-file", help="human account file ('-' stdin; backlink added)")
    r.add_argument("--no-human", action="store_true", help="boom-only result: omit human child and link")
    r.add_argument("--report-json", metavar="F", help="ForkReports.record fields in a JSON file ('-' stdin)")
    r.add_argument("--fork-session", metavar="SID", help="runtime fork session id (default: own session)")
    r.add_argument("--manager-session-num", type=int, metavar="N", help="Manager Session ordinal")
    r.add_argument("--manager-session-sub", metavar="LETTER", help="Manager sub-session letter")
    r.add_argument("--manager-session-id", metavar="SID", help="Manager runtime session id")
    r.add_argument("--fork-kind", choices=seat_roles.fork_kinds(), help="fork receipt kind")
    r.add_argument("--route-kind", choices=seat_roles.route_kinds(), help="committed route")
    prose_flag(r, "--route-summary", help="route summary")
    r.add_argument("--ring-mode", choices=("now", "at_end"), help="committed auto doorbell choice")
    prose_flag(r, "--ring-reason", help="reason for the ring mode")
    r.add_argument("--pending-program-ap", metavar="AP", help="pending program AP-ID")
    prose_flag(r, "--pending-reason", help="pending relay reason")
    r.add_argument("--program-json", metavar="JSON", help="program rows as a JSON array/object or UTF-8 JSON file")
    r.add_argument("--program-item", action="append", metavar="ITEM", help="JSON object or DISPOSITION=AP[=NOTE] (repeatable)")
    r.add_argument("--report-file", help="optional route-summary narrative file ('-' stdin); never parsed")
    r.set_defaults(fn=cmd_report)
    fr = sub.add_parser("fork-reads", help="wait for Manager fork packet files",
                        description="Wait inside a Manager fork for its held-back routing/launch packet files.",
                        epilog="Docs: docs/REFERENCE.md (Manager forks and forklifts).")
    fr.add_argument("--group", choices=("routing", "launch", "all"), default="all", help="packet group to wait for")
    fr.add_argument("--fork", help="fork id (default: from environment)")
    fr.add_argument("--max", type=int, default=int(oc_fork_packet.FORK_PACKET_WAIT_S),
                    help="max wait seconds (default 120)")
    fr.set_defaults(fn=cmd_fork_reads)
    d = sub.add_parser("dispatch", help="start a fresh program worker or --lead",
                       description="Start a fresh top-level CAST program worker (or --lead seat) on Claude Code or OpenCode.",
                       epilog="Docs: docs/REFERENCE.md (Read once, independent seat jobs) · docs/claude-headless-host.md.")
    d.add_argument("--agent", required=True, help="CAST agent ([ap:DDXU5A]; anthropic/* -> Claude Max)")
    d.add_argument("--socket", required=True, help="socket holding this worker's dispatch")
    d.add_argument("--program", required=True, help="program root handle")
    d.add_argument("--lead", action="store_true", help="start as a fresh lead seat (no seat base)")
    d.add_argument("--pre-pass", action="store_true", help="with --lead: read-once base to fork for jobs")
    d.add_argument("--model", help="override agent provider/model")
    d.add_argument("--variant", choices=VARIANTS, help="override agent thinking level")
    d.add_argument("--target", type=float, help="context target fraction (e.g. 0.40)")
    prose_flag(d, "--title", help="session title")
    d.add_argument("--no-wait", action="store_true", help="return after start without waiting")
    d.add_argument("--timeout", type=int, default=540, help="wait timeout in seconds (default 540)")
    d.add_argument("--force", action="store_true", help="start even if socket has a busy session")
    d.add_argument("--row", help=ROW_HELP)
    prose_flag(d, "--line", help=LINE_HELP)
    d.add_argument("--allow-gpt62", action="store_true", help=gpt62_launch_guard.OVERRIDE_HELP)
    d.add_argument("--then-start", action="store_true", help=THEN_START_HELP)
    d.add_argument("--json", action="store_true", help="emit trailing Contract C JSON receipt")
    d.set_defaults(fn=cmd_dispatch)
    so = sub.add_parser("socket", help="list sessions started on a socket",
                        description="List every session started on one socket across backends, newest first.")
    so.add_argument("socket", help="socket handle (\"[ap:S]\")")
    so.set_defaults(fn=cmd_socket)
    w = sub.add_parser("wait", help="wait on a session, --socket, or --fork",
                       description="Wait for a session (ses_/cc-/agy-), --socket job, or --fork doorbell. Managers exit 0 for done/running/handed over; others keep 0/2/9 (4 attn, 5 UNKNOWN).",
                       epilog="Docs: docs/REFERENCE.md (The wake line, Manager doorbells) · docs/claude-headless-host.md.")
    w.add_argument("sid", nargs="?", help="session id (omit with --socket)")
    w.add_argument("--socket", help="wait on job at socket (sessions, else note/90s)")
    w.add_argument("--max", type=int, default=540, help="max wait seconds (default 540)")
    w.add_argument("--keep-others", action="store_true", help="Manager: keep earlier Manager doorbells running")
    w.add_argument("--force", action="store_true", help="Manager: arm even under a newer Manager's claim")
    w.add_argument("--fork", "--forklift", dest="forklift", action="store_true",
                   help="re-arm Manager or Conductor fork doorbell")
    w.add_argument("--doorbell", choices=FORK_DOORBELLS, help="with --fork: auto (default), launch, or program")
    w.add_argument("--tail", type=int, default=None, help="final-message chars (default 1500; Manager 20000)")
    w.add_argument("--all", action="store_true", help="show all OpenCode turn lines (default: last 3)")
    w.set_defaults(fn=cmd_wait)
    st = sub.add_parser("state", help="non-blocking lifecycle state for a seat",
                        description="Deterministic, non-blocking lifecycle state for any seat (cc-, ses_, agy-).",
                        epilog="Docs: docs/architecture/opc-seat-lifecycle.md.")
    st.add_argument("sid", help="session id (unique prefix for cc-/agy-; exact for OpenCode)")
    st.add_argument("--json", action="store_true", help="emit one compact seat-state/1 JSON object")
    st.set_defaults(fn=cmd_state)
    i = sub.add_parser("info", help="concise seat status (--tail, --diagnostics)",
                       description="Concise status for any seat (state, socket, model, context, activity, errors).",
                       epilog="Docs: docs/REFERENCE.md · docs/claude-headless-host.md.")
    i.add_argument("sid", help="session id (cc-, ses_, agy-)")
    i.add_argument("--tail", type=int, default=0, help="include last N chars of final message (default 0)")
    i.add_argument("--diagnostics", action="store_true", help="include raw host/delivery/context diagnostics")
    i.add_argument("--relay", action="store_true", help="show exact proxy relay list instead of marker")
    i.set_defaults(fn=cmd_info)
    r = sub.add_parser("resume", help="send a follow-up to an idle seat",
                       description="Send a follow-up socket to an idle seat in its same session (exit 3 if at/past context limit).",
                       epilog="Docs: docs/REFERENCE.md (Seat bases, follow-ups and live model preflight) · docs/claude-headless-host.md.")
    r.add_argument("sid", help="idle session id")
    r.add_argument("--socket", required=True, help="instruction socket for this follow-up")
    r.add_argument("--check-only", action="store_true", help="print context room and exit (0 ok · 3 full)")
    r.add_argument("--no-wait", action="store_true", help="return after send without waiting")
    r.add_argument("--timeout", type=int, default=540, help="wait timeout in seconds (default 540)")
    r.add_argument("--window", type=int, help="OpenCode: override model window in tokens")
    r.add_argument("--land-by", type=float, help="OpenCode: override context limit fraction")
    r.add_argument("--force", action="store_true", help="send even at or past context limit")
    r.add_argument("--variant", choices=VARIANTS, help="thinking level (default: seat's own)")
    r.add_argument("--model", help="Claude (cc-…) only: switch to anthropic/M[#level]")
    r.add_argument("--extend", action="store_true", help="add reading to a --pre-pass base in place")
    r.add_argument("--row", help="send-stamp " + ROW_HELP)
    prose_flag(r, "--line", help="send-stamp " + LINE_HELP)
    r.add_argument("--json", action="store_true", help="emit trailing Contract C JSON receipt")
    r.set_defaults(fn=cmd_resume)
    ls = sub.add_parser("list", help="list live OpenCode seat bases (sb-…)",
                        description="List live OpenCode seat-base handles (gone bases behind --all).",
                        epilog="Docs: docs/REFERENCE.md (Seat bases, follow-ups and live model preflight).")
    ls.add_argument("--program", help="filter by program root handle")
    ls.add_argument("--all", action="store_true", help="also list gone seat bases")
    ls.set_defaults(fn=cmd_list)
    ca = sub.add_parser("cancel", help="cancel Claude recovery or abort OpenCode",
                        description="Claude (cc-…): cancel scheduled recovery and close input; OpenCode (ses_…): abort active turn.",
                        epilog="Docs: docs/claude-headless-host.md.")
    ca.add_argument("sid", help="session id (cc-… or ses_…)")
    prose_flag(ca, "--note", required=True, help="reason for cancel")
    ca.set_defaults(fn=cmd_cancel)
    cl = sub.add_parser("close", help="close a Claude (cc-…) or Neon (agy-…) seat",
                        description="Close a Claude (cc-…) or Neon (agy-…) session through its owner, recording the decider.",
                        epilog="Docs: docs/REFERENCE.md (Program Core and the Switchboard).")
    cl.add_argument("sid", help="session id (cc-… or agy-…)")
    cl.add_argument("--force", action="store_true", help="bypass idle gate (close even if busy)")
    cl.add_argument("--why", help="decider reference when no session calls (e.g. [ap:X])")
    cl.add_argument("--decider", choices=("dan", "manager"),
                    help="decider when no session calls (required then)")
    cl.set_defaults(fn=cmd_close)
    rs = sub.add_parser("resolve", help="Claude: disposition escalation or recovery",
                        description="Claude (cc-…) only: disposition an escalation, recovery, pending input, or durability failure.",
                        epilog="Docs: docs/claude-headless-host.md.")
    rs.add_argument("sid", help="Claude session id (cc-…)")
    prose_flag(rs, "--note", required=True, help="inspection findings and decision")
    rs.add_argument("--incident", help="specific incident id to resolve")
    rs.add_argument("--recovery", help="specific recovery id to resolve")
    rs.add_argument("--all-escalations", action="store_true", help="resolve all open escalations")
    rs.add_argument("--release-input", action="store_true", help="release unanswerable pending inputs")
    rs.add_argument("--clear-infrastructure", action="store_true", help="clear host durability failure")
    rs.set_defaults(fn=cmd_resolve)
    return ap


parser = build_parser  # Preserve the existing parser API without a second CLI definition.


# @beacon[
#   id=oc-seat@main,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Parse the seat CLI through build_parser including structured SQLite-first fork reporting, preserve prose-file twins, inline self-fork proofs, trailing Contract C launch receipts, conditional socket errors, session overrides and backend routing, and report stale breaking-epoch stores with structured stale_build JSON and exit 75 without changing host or pytest exception handling.,
# ]
def main(argv=None) -> int:
    """Run the existing seat command, using the reusable parser and the original owner paths."""
    from engine.store import StaleBuildError
    ap = build_parser()
    a = ap.parse_args(argv)
    commands = ap._subparsers._group_actions[0].choices
    if a.cmd == "quick" and not a.socket and not a.fork_self:
        commands["quick"].error("the following arguments are required: --socket")   # as when argparse required it
    if a.cmd == "fork" and not a.fork_self and not a.socket:
        commands["fork"].error("the following arguments are required: --socket")   # --base's, as when argparse required it
    if a.session:
        global _SESSION_OVERRIDE
        from oc_common import normalize_session_id
        try:
            _SESSION_OVERRIDE = normalize_session_id(a.session)
        except ValueError as e:
            raise SystemExit(str(e))
    want_json = bool(getattr(a, "json", False)) and a.cmd in ("quick", "dispatch", "fork", "create", "resume")
    rec: dict = {}
    if want_json:
        a._receipt = rec
    try:
        with claude_hints():
            if a.cmd == "quick" and a.fork_self:
                rc = oc_doorbell.manager_notice(lambda: a.fn(a), manager=True, target=a.title or "the fork")
            elif a.cmd == "fork" and a.fork_self:   # a Conductor's door: raw exit codes, no Manager notice (§9.2),
                rc = conductor_fork_exit(lambda: a.fn(a))   # and its last line `🍴 fork exit N` (R18)
            elif a.cmd in ("quick", "fork", "dispatch", "resume") and not a.no_wait:
                caller, note = oc_doorbell.identify_caller(f"Manager-Session-{manager_session()}")
                if note:
                    print(note, flush=True)
                rc = oc_doorbell.manager_notice(lambda: a.fn(a), manager=caller is not None,
                                                target=getattr(a, "sid", None) or a.socket)
            else:
                rc = a.fn(a)
        if want_json:
            outcome = "ok" if rc == 0 else ("unknown" if rc == oc_backend.EXIT_UNKNOWN else "failed")
            err = None if rc == 0 else oc_receipt.make_error("operation_failed", f"exit {rc}")
            oc_receipt.emit_receipt(outcome, error=err, **rec)
        return rc
    except StaleBuildError as error:
        if bool(getattr(a, "json", False)):
            print(json.dumps({"ok": False, "error": {"code": "stale_build", "message": str(error)}}))
        else:
            print(str(error), file=sys.stderr)
        return 75
    except oc_backend.SeatError as e:
        rc = oc_backend.report(e)
        if want_json:
            outcome = "unknown" if (e.lost or rc == oc_backend.EXIT_UNKNOWN) else "failed"
            oc_receipt.emit_receipt(outcome, error=oc_receipt.make_error(e), **rec)
        return rc
    except SystemExit as e:
        if not want_json:
            raise
        code = e.code
        if isinstance(code, str):
            print(code, file=sys.stderr, flush=True)
            rc, msg = 1, code
        elif isinstance(code, int):
            rc, msg = code, "" if code == 0 else f"exit {code}"
        else:
            rc, msg = (0, "") if code is None else (1, str(code))
        outcome = "ok" if rc == 0 else ("unknown" if rc == oc_backend.EXIT_UNKNOWN else "failed")
        err = None if rc == 0 else oc_receipt.make_error("operation_failed", msg)
        oc_receipt.emit_receipt(outcome, error=err, **rec)
        return rc


if __name__ == "__main__":
    raise SystemExit(main())
