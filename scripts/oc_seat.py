#!/usr/bin/env python3
r"""oc_seat.py — SEAT BASES and SEATS: forking frontier work off a warm prompt cache ([ap:8X6X8D]).

Vocabulary (Dan, Manager-Sessions 057–058):
  SEAT BASE    the warm session every seat forks from. Defined by a SET of resources (StageConfiguration
               attachments / estates / files …) rendered ONCE into a package — a snapshot.
  LEAD SEAT    a fork of a seat base that fills a conductor's socket instead of a `task` worker (called the
               "primary worker seat" until Manager-Session-058). Clause: [ap:1ZGEO8]. The conductor's side: [ap:H7FOFB].
  HELPER SEAT  a session a lead seat spawns for legwork: an ordinary worker whose dispatch this script writes. Since
               Manager-Session-060 it is by default a FORK of a HELPER BASE (the lead's manifest re-rendered with the
               helper standing items, warmed once per helper agent|model), plus the resources the lead selects for it
               in its socket's `## Resources` and the task in `## Task`. Clause: [ap:FQBBE9].

Commands (Windows: python -X utf8 scripts\oc_seat.py …   ·   WSL: bash scripts/oc_seat.sh …):
  ensure   --program "[ap:PROG]" --agent AGENT (--manifest-ap "[ap:M]" | --manifest FILE | --resource "KIND ARG" …)
           [--model P/M] [--label L] [--rebuild]          → prints `SEAT BASE READY · sb-…`; idempotent; takes a lease
                                                            --rebuild: re-render the SAME base's snapshot (human's say-so)
  run      --base sb-… --socket "[ap:S]" [--prompt "…"] [--title T] [--no-wait] [--timeout 540]
                                                          → forks a LEAD SEAT into that socket
  spawn    --parent-seat ses_… --agent AGENT [--model P/M] [--title T]
                                                          → PREPARE: a helper socket in 📁 Working notes holding the
                                                            helper's dispatch (built from the lead's), a prefilled
                                                            ## Resources skeleton and an empty ## Task; prints its handle.
                                                            The lead fills both sections (node.edit), then:
  spawn    --fire --socket "[ap:H]" [--fresh] [--no-wait] [--timeout 540]
                                                          → FIRE: parses ## Resources, forks the helper from a helper
                                                            base (or --fresh: a fresh session), sends the ordinary worker
                                                            prompt + the rendered resources, rewrites the socket
  wait     SID [--max 540]                                → exit 0 done · 2 still running (call again)
  release  --base sb-…                                    → ends the lease (the keeper stops keeping it warm)
  list     [--program "[ap:PROG]"]
  keeper                                                  → background loop; `ensure` starts it when none is alive

IDENTITY (Manager-Session-060, [ap:37O657]). A seat base is identified by the ORDERED list of its canonical resource
references, their notes, its preface, the standing set (lead | helper) and agent|model — never by rendered content.
Each reference gets one spelling (AP-ID cores upper-case, UUIDs lower-case, `E:\…` ≡ `/mnt/e/…`, JSON simple forms
with sorted keys and sorted tag/symbol lists). ORDER IS MEANING: the seats read the sections in manifest order, so a
different order, a different note or a different preface is a different base. Content drift (a beacon slice that
changes under editing) still never creates a second base: the one base is a little stale, accepted by design.

STANDING ITEMS. Every base opens with three sections the scripts add themselves, before the manifest's: the
orientation page [ap:48KFN1], the Primary Worker Clause [ap:6EKDRI], and the seat clause for its kind ([ap:1ZGEO8]
for a lead base, [ap:FQBBE9] for a helper base).

WARMTH. Rendering happens once, at creation. Re-warming (after the ~1 h TTL, or after midnight, when the system
prompt's date changes) re-sends the SAME stored snapshot. While a base is leased the keeper re-warms it every
KEEP_EVERY_S; a lease lapses after IDLE_S without a seat. `release` ends it at once.

MANIFEST lines (in reading order; grammar in oc_pack.parse_manifest and [ap:H7FOFB] §5):
  preface … | preface … end | preface-ap [ap:X]   ·   note … | note … end (introduces the next item)
  ap [ap:X] · file E:\… | /mnt/e/… · dock [ap:X] [descend] · estate ‹simple form | group name | handle›
  symbol NAME · render FAMILY VERB {json} · text LITERAL · clause [ap:X]
"""
from __future__ import annotations

import argparse, asyncio, hashlib, json, os, re, subprocess, sys, time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from oc_common import (Workflowy, ap_core, current_conductor, extract_yaml_block, load_config, oc_messages,  # noqa: E402
                       oc_request, split_session_turns)
from oc_registry import missing_notice, warn_missing
from oc_pack import (PKG_DIR, PROXY_TTL, REPO, SEP, _json_or_error, age_s, archive_session, compose, create_session, do_warm,  # noqa: E402
                     fmt_turn, fork_session, host_path, load_registry, now_iso, package_id, parse_manifest, record_hit,
                     render_items, save_registry, send_parts, tok, warm_key)

PRIMARY_WORKER_CLAUSE = "[ap:6EKDRI]"
LEAD_SEAT_CLAUSE = "[ap:1ZGEO8]"
HELPER_SEAT_CLAUSE = "[ap:FQBBE9]"
CONDUCTOR_SEAT_CLAUSE = "[ap:H7FOFB]"
AGENT_ESSENTIALS = "[ap:48KFN1]"          # the orientation page every base opens with (replaces Load GLIMPSE for workers)
STANDING_ITEMS = {"lead": (AGENT_ESSENTIALS, PRIMARY_WORKER_CLAUSE, LEAD_SEAT_CLAUSE),
                  "helper": (AGENT_ESSENTIALS, PRIMARY_WORKER_CLAUSE, HELPER_SEAT_CLAUSE)}
# Re-warm a leased base every 45 min under the proxy's 1 h TTL, every 4 min under 5 m (the default since Manager-Session-064;
# a keep-warm ping of a warm base is a cache READ, ~2¢ per 100K tokens on Opus). OC_SEAT_KEEP_EVERY_S overrides.
KEEP_EVERY_S = int(os.environ.get("OC_SEAT_KEEP_EVERY_S", "2700" if PROXY_TTL == "1h" else "240"))
IDLE_S = int(os.environ.get("OC_SEAT_IDLE_S", "10800"))                # a lease lapses after 3 h without a seat (Dan)
KEEPER_TICK_S = 60
KEEPER_ALIVE_S = 180                                                   # a heartbeat older than this = no keeper
KEEPER_EXIT_IDLE_S = 600                                               # keeper exits after 10 min with no leases
LOCK = PKG_DIR / "registry.lock"
KEEPER_LOG = PKG_DIR / "keeper.log"

def seat_base_standing(role: str = "lead") -> str:
    who = "LEAD SEATS" if role == "lead" else "HELPER SEATS"
    clause = LEAD_SEAT_CLAUSE if role == "lead" else HELPER_SEAT_CLAUSE
    return (
        f"SEAT BASE — shared reference material for one or more {who} (forks of this session). "
        "It is complete; treat it as already read. Its sections are in READING ORDER; a PREFACE (if any) frames them, "
        "and a NOTE under a section header says what that section is and why it is here.\n"
        "It is a SNAPSHOT: every section was rendered once, when this seat base was created, and may be somewhat stale "
        "by the time you read it. That is deliberate: a snapshot that never changes is what keeps it cached and cheap. "
        f"The seat clause {clause} (one of the sections below) says what to do about it. The first section, "
        f"{AGENT_ESSENTIALS}, is the orientation every worker needs about the tools and vocabulary.\n"
        "Your instructions arrive in the NEXT message. If NOTHING follows this package, reply with exactly one word: "
        "ACK, and call no tools.\n"
    )


SEAT_BASE_STANDING = seat_base_standing("lead")

LEAD_PROMPT = (
    "You are a LEAD SEAT (session {sid}), forked from seat base {base} for program {program}. "
    "Everything above this message is the seat base: shared reference material, rendered as a snapshot when the seat "
    f"base was created, in reading order. It holds the orientation page {AGENT_ESSENTIALS}, the Primary Worker Clause "
    f"{PRIMARY_WORKER_CLAUSE} and your lead-seat clause {LEAD_SEAT_CLAUSE} in full: reading them there counts, so do "
    "not fetch them again, but follow them.\n\n"
    f"Read {PRIMARY_WORKER_CLAUSE}, then read {{socket}} and follow it exactly."
)

# A FRESH helper (no helper base) gets the ordinary worker prompt: the essentials page first, by itself, then the
# Primary Worker Clause, then its socket (oc_sessions finds a socket by the "Read [ap:6EKDRI], then read X" phrase).
HELPER_PROMPT = (
    "You are a HELPER SEAT (session {sid}), spawned by the lead seat {parent} in program {program}. "
    f"Read {AGENT_ESSENTIALS} first, by itself, and finish it before anything else. Then: "
    f"Read {PRIMARY_WORKER_CLAUSE}, then read {{socket}} and follow it exactly."
)

# The same, for a helper forked from a helper base: its shared material is already above.
HELPER_FORK_PROMPT = (
    "You are a HELPER SEAT (session {sid}), spawned by the lead seat {parent} in program {program}, forked from helper "
    "base {base}. Everything above this message is shared reference material your lead also holds, rendered as a "
    f"snapshot: it includes {AGENT_ESSENTIALS}, the Primary Worker Clause {PRIMARY_WORKER_CLAUSE} and your helper clause "
    f"{HELPER_SEAT_CLAUSE}; reading them there counts. Below this message come the resources your lead selected for this "
    "task, each introduced by a note.\n\n"
    f"Read {PRIMARY_WORKER_CLAUSE}, then read {{socket}} and follow it exactly."
)

TASK_PLACEHOLDER = "*(empty — your lead seat writes your task here, then fires you with `oc_seat spawn --fire`)*"

RESOURCES_SKELETON = (
    "```\n"
    "# What THIS helper should read, one line per resource, in reading order (the manifest grammar).\n"
    "# Your shared seat-base material is already in the helper's context; list only what this task adds.\n"
    "# A `note` line introduces the resource below it: what it is, why the helper has it. Delete unused examples.\n"
    "# note What this is and why the helper needs it\n"
    "# ap [ap:XXXXXX]                  one Anchor Point / node (its note)\n"
    "# dock [ap:XXXXXX] descend        a whole Anchor Dock subtree (descend = enter child Docks)\n"
    '# estate {"tags": ["x"], "root": "[ap:R]"}   a saved view: this form, a slice-group name, or an estate handle\n'
    "# file /mnt/e/path/to/file        a file on disk\n"
    "# symbol function_name            a mapped source symbol's body\n"
    "# clause [ap:XXXXXX]              ONLY a worker clause the conductor said this kind of helper needs\n"
    "```"
)

DISPATCH_REMINDER = (
    f"Reminder: follow the Primary Worker Clause {PRIMARY_WORKER_CLAUSE} — load what the dispatch above marks "
    "load: before (worker clauses, then tabs, then estates, then attachments), then continue reading what follows; "
    "load in_prose items where the text below says, and after items once you reach its end."
)

# ------------------------------------------------------------------------------------ the helper's dispatch (pure)
# Plan [ap:OS5834] §3. A helper is a MIRROR of its lead: the same reading material (rendered fresh), the same
# blindness, a different clause, a cheap model, and a task its lead writes. "Copied" never means pasted: two lead
# entries carry text true only for the lead and are rewritten (seat-base notes; "this socket" in writes).

_MIRRORED = ("inputs", "inherits", "ledger_items", "doctrine", "tabs", "estates", "attachments", "reads_forbidden",
             "context", "blindness", "working_directory", "baseline_version")


def helper_context_regime(model: str) -> dict:
    """The helper's true window and land_by, from its model (mirrors CONTEXT_PROFILES in plugins/context-status.ts
    and the CAST [ap:DDXU5A]). The context_status tool reads the real window itself; this fills the dispatch field."""
    m = (model or "").lower()
    if "grok-4" in m:
        window, land_by = 500_000, 0.90
    elif any(k in m for k in ("deepseek", "gemini", "kimi")):
        window, land_by = 1_048_576, 0.65
    elif "gpt-6" in m or "astra" in m:
        window, land_by = 1_050_000, 0.65
    else:
        window, land_by = 1_000_000, 0.65
    return {"window": window, "land_by": land_by,
            "measure": "context_status plugin tool (it reads your model and true window itself)",
            "full_reads_preauthorized": True}


def _lead_only(text) -> bool:
    return isinstance(text, str) and bool(re.search(r"seat base|sb-[0-9a-f]{6,}", text, re.I))


def _mirror_view_entry(e, helper_base: str | None = None):
    """An estates/attachments entry: a note that is only true for the lead (it is in the lead's seat base) is rewritten.
    Forked helper (helper_base set): the same material is in the helper's own base, so the note says so and the entry
    stays optional. Fresh helper: the note is dropped and the entry becomes required (the helper must render it)."""
    if not isinstance(e, dict) or not _lead_only(e.get("note")):
        return e
    e = {k: v for k, v in e.items() if k != "note"}
    if helper_base:
        e["note"] = f"in your helper base {helper_base}: the snapshot counts as reading it"
    elif e.get("read") == "optional":
        e["read"] = "required"
    return e


def _lead_socket_ref(value, lead_socket: str):
    if isinstance(value, str):
        return re.sub(r"this socket", f"{lead_socket} (your lead's socket)", value, flags=re.I)
    if isinstance(value, dict):
        return {k: _lead_socket_ref(v, lead_socket) for k, v in value.items()}
    if isinstance(value, list):
        return [_lead_socket_ref(v, lead_socket) for v in value]
    return value


def _clause_handle(c) -> str:
    return canon_handle(c.get("handle", "") if isinstance(c, dict) else str(c))


def _clause_for(c) -> str:
    """A worker_clauses entry's audience: `for: lead | helpers | both` (Manager-Session-060, [ap:37O657]); default lead."""
    v = (c.get("for") if isinstance(c, dict) else None) or "lead"
    return str(v).strip().lower()


def build_helper_dispatch(lead: dict | None, *, lead_sid: str, lead_socket: str, program: str, agent: str,
                          model: str, helper_base: str | None = None) -> dict:
    """The helper's `dispatch:` mapping from its lead's parsed one (pure). lead=None: the lead's dispatch could not
    be parsed — the helper is pointed at the lead's socket instead (the caller warns). helper_base: the helper base the
    helper will be forked from (its shared material is then already in context), or None for a fresh session."""
    lead = lead if isinstance(lead, dict) else None
    d: dict = {
        "role": "HELPER",
        "agent": agent,
        "model": model,
        "helper_of": {"seat": lead_sid, "socket": lead_socket, "role": (lead or {}).get("role"), "program": program},
        "role_manual": None,
        "recipe": None,
        "mode": None,
        "target": None,
        "contract": "the ## Task section of this socket",
    }
    if helper_base:
        d["helper_base"] = helper_base
    if lead is not None:
        for k in _MIRRORED:
            if k in lead:
                v = lead[k]
                if k in ("estates", "attachments") and isinstance(v, list):
                    v = [_mirror_view_entry(e, helper_base) for e in v]
                d[k] = v
        for k, v in lead.items():                              # the program's test fields travel as the lead has them
            if k.startswith("tests") and k not in d:
                d[k] = v
    else:
        d["inputs"] = [lead_socket]
        d["lead_dispatch"] = (f"UNPARSED — read the dispatch block at the top of {lead_socket} and take its inputs, "
                              "tabs, estates, attachments and reads_forbidden as yours (render them fresh; ignore any "
                              "note about a seat base, and skip its lead-seat clause)")
    # Clauses: only those the conductor marked for helpers (`for: helpers | both`); never the seat clauses themselves.
    clauses = [c for c in ((lead or {}).get("worker_clauses") or [])
               if _clause_handle(c) not in (LEAD_SEAT_CLAUSE, HELPER_SEAT_CLAUSE) and _clause_for(c) in ("helpers", "both")]
    d["worker_clauses"] = [{"handle": HELPER_SEAT_CLAUSE, "load": "before"}] + clauses
    d["result"] = "this socket"
    d["placement"] = "this socket"
    d["writes"] = [
        {"where": "this socket", "how": "fill"},
        {"where": "this socket", "how": "capture_child"},
        {"where": "whatever your ## Task explicitly grants", "how": "as the task says, never beyond writes_ceiling"},
    ]
    lead_writes = (lead or {}).get("writes")
    d["writes_ceiling"] = (_lead_socket_ref(lead_writes, lead_socket) if lead_writes
                           else "your lead stated no writes: this socket only")
    d["context_regime"] = helper_context_regime(model)
    d["authority"] = f"helper of lead seat {lead_sid} (socket {lead_socket})"
    return d


def helper_socket_note(dispatch: dict, *, when: str, warning: str | None = None, task: str | None = None,
                       resources_received: list[str] | None = None, result: str | None = None) -> str:
    """The helper socket's note. Before firing: dispatch + the ## Resources skeleton + an empty ## Task. After firing
    (resources_received given): the skeleton is replaced by a plain list of what the helper received."""
    import yaml
    h = dispatch["helper_of"]
    block = yaml.safe_dump({"dispatch": dispatch}, sort_keys=False, allow_unicode=True, width=4096)
    warn = f"\n\n⚠️ {warning}" if warning else ""
    base = dispatch.get("helper_base")
    how = (f"forked from helper base `{base}` (your shared material is already in your context)" if base
           else "a fresh session (render what your dispatch lists)")
    if resources_received is None:
        res = f"## Resources\n\n{RESOURCES_SKELETON}\n"
    else:
        res = ("## Resources (as received)\n\n" + ("\n".join(f"- {r}" for r in resources_received) if resources_received
               else "*(none beyond the shared material)*") + "\n")
    return (f"```yaml\n{block}```\n\n{DISPATCH_REMINDER}\n\n"
            f"*Helper seat, prepared by `oc_seat spawn` · {when} · for lead seat `{h['seat']}` (socket {h['socket']}) · "
            f"agent `{dispatch['agent']}` · {how}. Your lead's selected resources for this task are listed below and "
            f"arrive rendered in your first message, each with its note. Your task is below.*{warn}\n\n"
            f"{res}\n"
            f"## Task\n\n{task if task is not None else TASK_PLACEHOLDER}\n\n"
            f"## Result\n\n{result if result is not None else '*(pending — write your result here, or as flat children of this node)*'}\n")


def _section_of(note: str, heading: str, exact: bool = False) -> str:
    tail = r"[ \t]*\n" if exact else r"[^\n]*\n"
    m = re.search(r"^## " + re.escape(heading) + tail + r"(.*?)(?=^## |\Z)", note or "", re.S | re.M)
    return (m.group(1) if m else "").strip()


def task_of(note: str) -> str:
    """The text of the socket's ## Task section ('' when absent)."""
    return _section_of(note, "Task")


def result_of(note: str) -> str:
    return _section_of(note, "Result")


def resources_of(note: str) -> list[tuple[str, str, str]]:
    """The lead's `## Resources` manifest lines as items [(kind, arg, note)] — [] when the section is empty or only
    the skeleton's comments are left. Loud on a bad line (the lead fixes the socket and fires again)."""
    text = _section_of(note, "Resources", exact=True)      # `## Resources (as received)` is a record, not a manifest
    m = re.search(r"```[a-zA-Z]*\n(.*?)```", text, re.S)
    body = m.group(1) if m else text
    live = [ln for ln in body.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    if not live:
        return []
    return parse_manifest(body, full=True)["items"]


def task_ready(note: str) -> bool:
    t = task_of(note)
    return bool(t) and "your lead seat writes your task here" not in t

# ------------------------------------------------------------------------------------ identity (pure)

_UUID_RE = re.compile(r"^(?:[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}|[0-9a-fA-F]{8})$")
KINDS = ("ap", "file", "symbol", "render", "text", "estate", "dock", "clause")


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


def canon_item(kind: str, arg: str) -> str:
    """One resource reference → its one canonical spelling, `kind arg`. Raises ValueError on an unknown kind."""
    kind, arg = kind.strip().lower(), (arg or "").strip()
    if kind == "ap":
        return f"ap {canon_handle(arg)}"
    if kind == "clause":
        return f"clause {canon_handle(arg)}"
    if kind == "file":
        return f"file {canon_path(arg)}"
    if kind == "dock":
        parts = arg.split()
        if not parts:
            raise ValueError("dock needs a handle")
        return f"dock {canon_handle(parts[0])}" + (" descend" if any(p.lower() == "descend" for p in parts[1:]) else "")
    if kind == "estate":
        if arg.startswith("{"):
            return "estate " + json.dumps(_canon_view(json.loads(arg)), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return f"estate {canon_handle(arg)}"
    if kind == "render":
        m = re.match(r"^(\S+)\s+(\S+)\s+(\{.*\})\s*$", arg)
        if not m:
            raise ValueError(f"render needs: FAMILY VERB {{json}} — got {arg!r}")
        params = json.dumps(json.loads(m.group(3)), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return f"render {m.group(1)} {m.group(2)} {params}"
    if kind in ("symbol", "text"):
        return f"{kind} {arg}"
    raise ValueError(f"unknown resource kind {kind!r} (one of {', '.join(KINDS)})")


def canon_set(items: list[tuple]) -> list[str]:
    """Pre-060 identity helper (sorted, de-duplicated). Kept for callers and tests; `ensure` uses canon_lines."""
    return sorted({canon_item(k, a) for k, a, *_ in items})


def canon_lines(items: list[tuple]) -> list[tuple[str, str]]:
    """ORDERED canonical lines with their notes: [(canonical spelling, note)]. Order is meaning (060)."""
    return [(canon_item(k, a), (n[0] if n else "") or "") for k, a, *n in items]


def base_id(canon, agent: str, model: str, preface: str = "", role: str = "lead", notes: list[str] | None = None) -> str:
    """The seat base id. `canon` is the ORDERED list of canonical lines (or the pre-060 sorted set: same call shape).
    The preface, the per-line notes and the standing set (lead | helper) are part of the identity."""
    lines = list(canon)
    notes = list(notes or [""] * len(lines))
    blob = "\n".join(f"{ln} :: {nt.strip()}" if nt and nt.strip() else ln for ln, nt in zip(lines, notes))
    blob += f"\n#preface {preface.strip()}" if preface and preface.strip() else ""
    blob += f"\n#standing {role}" if role != "lead" else ""
    blob += f"\n#agent|model {agent}|{model}"
    return "sb-" + hashlib.sha256(blob.encode("utf-8")).hexdigest()[:12]


def split_item(line: str) -> tuple[str, str]:
    kind, _, rest = line.strip().partition(" ")
    return kind.lower(), rest.strip()


# ------------------------------------------------------------------------------------ registry lock + helpers

@contextmanager
def reg_lock(timeout: float = 600):
    """A cross-process lock on packages/registry.json (O_EXCL lockfile; a lock older than 15 min is broken)."""
    PKG_DIR.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    while True:
        try:
            fd = os.open(str(LOCK), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, f"{os.getpid()} {time.time():.0f}".encode())
            os.close(fd)
            break
        except FileExistsError:
            try:
                if time.time() - LOCK.stat().st_mtime > 900:
                    LOCK.unlink()
                    continue
            except FileNotFoundError:
                continue
            if time.time() - t0 > timeout:
                raise SystemExit(f"❌ registry lock busy for {timeout:.0f}s ({LOCK}) — is another oc_seat stuck?")
            time.sleep(0.5)
    try:
        yield
    finally:
        try:
            LOCK.unlink()
        except FileNotFoundError:
            pass


def today_str() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def agent_model(agent: str) -> str:
    """The model pinned in the agent's definition file (agents/agent/<agent>.md) — seats must use exactly it."""
    f = REPO / "agents" / "agent" / f"{agent}.md"
    if not f.exists():
        raise SystemExit(f"❌ no agent file {f} — give --model, or use a registered agent name (CAST [ap:DDXU5A])")
    m = re.search(r"^model:\s*(\S+)\s*$", f.read_text(encoding="utf-8"), re.M)
    if not m:
        raise SystemExit(f"❌ {f} has no `model:` line — give --model")
    return m.group(1)


def base_warm(reg: dict, b: dict, max_age_s: float | None = None) -> bool:
    """True when the base's fork source exists, was warmed/hit within the TTL belief (or max_age_s), and TODAY
    (the system prompt carries the date, so every base goes cold at midnight)."""
    from oc_pack import TTL_BELIEF_S
    pkg = (reg.get("packages") or {}).get(b.get("package")) or {}
    if not pkg:
        warn_missing(f"Package entry for seat base {b.get('id') or '?'} is missing")
        return False
    w = (pkg.get("warm") or {}).get(warm_key(b.get("agent"), b.get("model") or "")) or {}
    if not w.get("sid"):
        return False
    if (w.get("warmed_at") or "")[:10] != today_str():
        return False
    a = age_s(w.get("last_hit_at") or w.get("warmed_at"))
    limit = TTL_BELIEF_S if max_age_s is None else min(TTL_BELIEF_S, max_age_s)
    return a is not None and a < limit


def ensure_warm(bid: str, max_age_s: float | None = None, force: bool = False) -> dict:
    """Warm the base from its STORED snapshot if it is not warm (or `force`). Archives the previous fork source."""
    with reg_lock():
        reg = load_registry()
        b = reg.get("seat_bases", {}).get(bid)
        if not b or any(b.get(k) is None for k in ("package", "agent", "model")):
            raise SystemExit(missing_notice(f"Seat-base entry {bid} is missing or incomplete") + " Run `oc_seat ensure` to rebuild.")
        if b["package"] not in reg["packages"]:
            raise SystemExit(missing_notice(f"Package entry {b['package']} for {bid} is missing") + " Run `oc_seat ensure` to rebuild.")
        key = warm_key(b["agent"], b["model"])
        if not force and base_warm(reg, b, max_age_s):
            return reg["packages"][b["package"]]["warm"][key]
        old = ((reg["packages"][b["package"]].get("warm") or {}).get(key) or {}).get("sid")
        w = do_warm(reg, b["package"], b["agent"], b["model"], parent=b.get("parent"), program=b.get("program"))
    if old and old != w.get("sid"):
        try:
            archive_session(old)
        except Exception:  # noqa: BLE001
            pass
    return w


def touch_lease(bid: str) -> None:
    with reg_lock():
        reg = load_registry()
        b = reg.get("seat_bases", {}).get(bid)
        if b:
            lease = b.setdefault("lease", {})
            if not lease.get("active"):
                lease["since"] = now_iso()
            lease.update({"active": True, "last_used_at": now_iso()})
            save_registry(reg)
        else:
            warn_missing(f"Seat-base entry {bid} is missing; lease not updated")


def manager_session() -> str:
    return str(load_config().get("manager_session") or "?")


def conductor_of(program: str | None) -> tuple[str, int] | None:
    if not program:
        return None
    try:
        return asyncio.run(current_conductor(program))
    except Exception as e:  # noqa: BLE001
        print(f"   (note: conductor lookup for {program} failed: {str(e)[:120]})")
        return None


def title_prefix(program: str | None, cond: tuple[str, int] | None) -> str:
    core = ap_core(program or "")
    if core and cond:
        return f"[ap:{core}]-{cond[1]:03d}"
    return f"[ap:{core}]" if core else ""


# ------------------------------------------------------------------------------------ waiting

def _session_meta(sid: str) -> dict:
    code, s = oc_request("GET", f"/session/{sid}")
    return (s.get("metadata") or {}) if code == 200 and isinstance(s, dict) else {}


def poll_done(sid: str) -> tuple[bool, list[dict]]:
    """Done = the newest message is a COMPLETED assistant message and the server does not list the session busy.
    (Checking only 'last assistant completed' would return at once on a fork, whose inherited ACK is complete.)"""
    msgs = oc_messages(sid)
    if not msgs:
        return False, msgs
    info = msgs[-1].get("info") or {}
    code, st = oc_request("GET", "/session/status")
    busy = isinstance(st, dict) and sid in st
    return (info.get("role") == "assistant" and bool((info.get("time") or {}).get("completed")) and not busy), msgs


def do_wait(sid: str, max_s: int) -> int:
    t0 = time.time()
    time.sleep(3)
    while True:
        done, msgs = poll_done(sid)
        if done:
            break
        if time.time() - t0 > max_s:
            print(f"⏳ {sid} still running after {max_s}s — call `oc_seat wait {sid} --max {max_s}` again")
            return 2
        time.sleep(5)
    code, session = oc_request("GET", f"/session/{sid}")
    if code != 200 or not isinstance(session, dict):
        raise SystemExit(f"❌ {sid} idle, but session accounting is unavailable (GET → {code}); no cost claimed")
    meta = session.get("metadata") or {}
    try:
        asst, inherited = split_session_turns(session, msgs)
    except ValueError as e:
        raise SystemExit(f"❌ {sid} idle, but {e}; no cost claimed") from e
    total = sum(tok(m["info"])["cost"] for m in asst)
    print(f"✅ {sid} idle · {meta.get('kind', 'session')} · {len(asst)} turn(s) · ${total:.4f}")
    if inherited:
        copied_cost = sum(tok(m["info"])["cost"] for m in inherited)
        print(f"   excludes ${copied_cost:.4f} copied history ({len(inherited)} turn(s)); charged in the source session(s)")
    for k, m in enumerate(asst):
        print(fmt_turn(k, m))
    bid = meta.get("helper_base") if meta.get("kind") == "helper" else meta.get("seat_base")
    if meta.get("kind") in ("seat", "helper") and bid and asst:
        with reg_lock():
            reg = load_registry()
            b = reg.get("seat_bases", {}).get(bid)
            pid = meta.get("package") or (b or {}).get("package")
            if b and pid in reg["packages"]:
                key = warm_key(b["agent"], b["model"])
                expect = ((reg["packages"][pid].get("warm") or {}).get(key) or {}).get("prefix_tokens")
                if expect is None:
                    print(missing_notice(f"Warm-prefix entry for {bid} is missing; cache feedback unavailable"))
                else:
                    verdict = record_hit(reg, pid, key, asst[0], expect)
                    t0t = tok(asst[0]["info"])
                    print({"hit": "✅ CACHE HIT", "miss": "🚨 CACHE MISS", "partial": "⚠️ PARTIAL HIT",
                           "unavailable": missing_notice("Cache feedback unavailable")}[verdict]
                          + f" on the seat's first turn: read={t0t['cache_read']:,} write={t0t['cache_write']:,}"
                          + f" (seat base prefix ≈ {expect})")
            else:
                print(missing_notice(f"Registry entry for {bid} is missing; session cost above is still available"))
    final = "\n".join(p.get("text", "") for p in (asst[-1].get("parts", []) if asst else []) if p.get("type") == "text").strip()
    if final:
        print("-" * 96)
        print(final[-1500:])
    return 0


# ------------------------------------------------------------------------------------ commands

def load_resources(a) -> tuple[dict, str | None]:
    """→ (manifest dict {purpose, preface, preface_ap, items=[(kind, arg, note)]}, manifest handle)."""
    if a.manifest_ap:
        async def _read():
            async with Workflowy() as wf:
                _, note = await wf.read_note(a.manifest_ap)
                return note
        text = asyncio.run(_read())
        m = re.search(r"```[a-zA-Z]*\n(.*?)```", text, re.S)
        return parse_manifest(m.group(1) if m else text, full=True), a.manifest_ap
    if a.manifest:
        return parse_manifest(host_path(a.manifest).read_text(encoding="utf-8"), full=True), a.manifest
    if a.resource:
        items = [(*split_item(r), "") for r in a.resource]
        return {"purpose": "", "preface": "", "preface_ap": None, "items": items}, None
    raise SystemExit("❌ give --manifest-ap, --manifest or --resource")


def start_keeper_if_needed() -> None:
    reg = load_registry()
    k = reg.get("keeper") or {}
    if k.get("heartbeat_at") and (age_s(k["heartbeat_at"]) or 1e9) < KEEPER_ALIVE_S:
        return
    PKG_DIR.mkdir(parents=True, exist_ok=True)
    log = open(KEEPER_LOG, "a", encoding="utf-8")
    cmd = [sys.executable, "-X", "utf8", str(Path(__file__).resolve()), "keeper"]
    kw: dict = {"stdout": log, "stderr": log, "stdin": subprocess.DEVNULL, "cwd": str(REPO), "close_fds": True}
    if os.name == "nt":
        kw["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True
    p = subprocess.Popen(cmd, **kw)
    print(f"   keeper started (pid {p.pid}; log {KEEPER_LOG})")


def render_snapshot(bid: str, lines: list[tuple[str, str]], *, preface: str, preface_ap: str | None, purpose: str,
                    label: str | None, program: str | None, model: str, role: str = "lead") -> str:
    """Render a seat base's snapshot ONCE, in reading order: the three standing items for `role`, then every manifest
    line with its note; the preface (text, or an AP's note) framed at the top. Store it as a package, register it;
    → its package id (a content hash, so an unchanged render returns the same id)."""
    render_list = [("ap", h, "") for h in STANDING_ITEMS[role]] + [(*split_item(c), n) for c, n in lines]
    if preface_ap:
        render_list.insert(0, ("ap", preface_ap, ""))
    sections = asyncio.run(render_items(render_list))
    if preface_ap:
        pre, sections = sections[0], sections[1:]
        preface = pre[2].strip() + ("\n\n" + preface if preface else "")
    name = re.sub(r"[^A-Za-z0-9_-]+", "-", label or bid).strip("-")[:40] or bid
    text = compose(name, purpose or ("" if preface else f"seat base {bid} for {program}"), sections,
                   standing=seat_base_standing(role), preface=preface)
    pid = package_id(text)
    PKG_DIR.mkdir(parents=True, exist_ok=True)
    path = PKG_DIR / f"seatbase-{name}-{pid}.md"
    path.write_text(text, encoding="utf-8", newline="\n")
    with reg_lock():
        reg = load_registry()
        reg["packages"].setdefault(pid, {
            "name": f"seatbase-{name}", "path": str(path), "bytes": len(text.encode("utf-8")),
            "est_tokens": len(text) // 4, "purpose": purpose, "preface": preface, "role": role,
            "manifest": [c for c, _ in lines],
            "sections": [{"kind": k, "handle": h, "bytes": len(t.encode("utf-8"))} for k, h, t, _ in sections],
            "built_at": now_iso(), "warm": {}})
        save_registry(reg)
    print(f"   snapshot {pid}: {len(text):,} chars (~{len(text)//4:,} tokens), {len(sections)} sections → {path}")
    return pid


def _render_snapshot(a, bid: str, canon: list[str], purpose: str, model: str) -> str:
    """Pre-060 shape, kept for old callers: canonical lines without notes, lead standing set."""
    return render_snapshot(bid, [(c, "") for c in canon], preface="", preface_ap=None, purpose=purpose,
                           label=getattr(a, "label", None), program=getattr(a, "program", None), model=model)


def _preface_key(preface: str | None, preface_ap: str | None) -> str:
    return (preface or "") + (f"\n#preface-ap {canon_handle(preface_ap)}" if preface_ap else "")


def cmd_ensure(a) -> int:
    mf, manifest = load_resources(a)
    lines = canon_lines(mf["items"])
    canon, notes = [c for c, _ in lines], [n for _, n in lines]
    model = a.model or agent_model(a.agent)
    bid = base_id(canon, a.agent, model, preface=_preface_key(mf["preface"], mf["preface_ap"]), notes=notes)
    with reg_lock():
        reg = load_registry()
        exists = bid in reg.get("seat_bases", {}) and reg["seat_bases"][bid].get("package") in reg["packages"]
    cond = conductor_of(a.program)
    kw = dict(preface=mf["preface"], preface_ap=mf["preface_ap"], purpose=mf["purpose"], label=a.label,
              program=a.program, model=model)
    if not exists:
        print(f"🪑 new seat base {bid} · {a.agent}|{model} · {len(canon)} resource(s), in reading order — rendering the snapshot")
        pid = render_snapshot(bid, lines, **kw)
        with reg_lock():
            reg = load_registry()
            reg.setdefault("seat_bases", {})[bid] = {
                "id": bid, "label": a.label or "", "program": a.program, "agent": a.agent, "model": model, "role": "lead",
                "resources": canon, "notes": notes, "preface": mf["preface"], "preface_ap": mf["preface_ap"],
                "purpose": mf["purpose"], "manifest": manifest, "package": pid, "parent": cond[0] if cond else None,
                "created_at": now_iso(), "created_by_manager_session": manager_session(), "lease": {}}
            save_registry(reg)
    elif getattr(a, "rebuild", False):
        # The SAME identity (the ordered manifest + agent|model), a FRESH snapshot: for when the content of what the base
        # holds has changed and a stale copy would mislead — a seat clause rewritten, above all. Only on the human's
        # say-so ([ap:H7FOFB] §4): staleness is otherwise accepted by design.
        with reg_lock():
            old_pid = load_registry()["seat_bases"][bid]["package"]
        print(f"🪑 seat base {bid} exists — --rebuild: re-rendering its snapshot (was package {old_pid})")
        pid = render_snapshot(bid, lines, **kw)
        if pid == old_pid:
            print("   the fresh render is byte-identical to the stored snapshot — nothing changed, keeping it")
        else:
            with reg_lock():
                reg = load_registry()
                b = reg["seat_bases"][bid]
                old_warm = ((reg["packages"].get(old_pid) or {}).get("warm") or {}).get(warm_key(b["agent"], b["model"])) or {}
                b["package"] = pid
                b.setdefault("rebuilds", []).append({"at": now_iso(), "from_package": old_pid, "to_package": pid,
                                                     "by_manager_session": manager_session()})
                if cond:
                    b["parent"] = cond[0]
                save_registry(reg)
            if old_warm.get("sid"):
                try:
                    archive_session(old_warm["sid"])
                except Exception:  # noqa: BLE001
                    pass
            print(f"   seat base {bid} now points at package {pid}; the old fork source is archived")
    else:
        print(f"🪑 seat base {bid} already exists for this resource set and agent — reusing it (no new render)")
    touch_lease(bid)
    w = ensure_warm(bid)
    start_keeper_if_needed()
    print(f"SEAT BASE READY · {bid} · {a.agent}|{model} · prefix ≈ {w.get('prefix_tokens') or '?'} tokens · "
          f"fork source {str(w.get('sid'))[:14]} · lease active (kept warm; lapses after {IDLE_S // 3600} h idle)")
    return 0


# ------------------------------------------------------------------------------------ helper bases (060)

def _helper_lines(lb: dict, exclude: set[str]) -> tuple[list[str], list[str]]:
    """The lead base's ordered lines minus lead-only clauses (any `clause`/`ap` line whose handle is in `exclude`)."""
    canon, notes = [], []
    for c, n in zip(lb.get("resources") or [], lb.get("notes") or [""] * len(lb.get("resources") or [])):
        kind, _, arg = c.partition(" ")
        if kind in ("clause", "ap") and canon_handle(arg.split()[0]) in exclude:
            continue
        canon.append(c)
        notes.append(n)
    return canon, notes


def helper_base_id(lb: dict, agent: str, model: str, exclude: set[str]) -> str:
    canon, notes = _helper_lines(lb, exclude)
    return base_id(canon, agent, model, preface=_preface_key(lb.get("preface"), lb.get("preface_ap")), role="helper",
                   notes=notes)


def ensure_helper_base(lead_bid: str, agent: str, model: str, exclude: set[str]) -> str | None:
    """A HELPER BASE for a lead base: the lead's ordered manifest (minus its lead-only clauses), the helper standing
    items, rendered once and warmed for the helper's agent|model. Idempotent; leased like any base. None when the
    lead base is unknown to the registry (the helper is then started fresh)."""
    with reg_lock():
        lb = load_registry().get("seat_bases", {}).get(lead_bid)
    if not lb:
        warn_missing(f"Lead-base entry {lead_bid} is missing; helper will start fresh without its cached base")
        return None
    canon, notes = _helper_lines(lb, exclude)
    bid = base_id(canon, agent, model, preface=_preface_key(lb.get("preface"), lb.get("preface_ap")), role="helper",
                  notes=notes)
    with reg_lock():
        reg = load_registry()
        exists = bid in reg.get("seat_bases", {}) and reg["seat_bases"][bid].get("package") in reg["packages"]
    if not exists:
        print(f"🔧 new helper base {bid} · {agent}|{model} · from lead base {lead_bid} — rendering the snapshot")
        label = ((lb.get("label") or lead_bid) + "-helpers")[:40]
        pid = render_snapshot(bid, list(zip(canon, notes)), preface=lb.get("preface") or "", preface_ap=lb.get("preface_ap"),
                              purpose=lb.get("purpose") or "", label=label, program=lb.get("program"), model=model,
                              role="helper")
        with reg_lock():
            reg = load_registry()
            reg.setdefault("seat_bases", {})[bid] = {
                "id": bid, "label": label, "program": lb.get("program"), "agent": agent, "model": model, "role": "helper",
                "helper_of_base": lead_bid, "resources": canon, "notes": notes, "preface": lb.get("preface") or "",
                "preface_ap": lb.get("preface_ap"), "purpose": lb.get("purpose") or "", "manifest": lb.get("manifest"),
                "package": pid, "parent": lb.get("parent"), "created_at": now_iso(),
                "created_by_manager_session": manager_session(), "lease": {}}
            save_registry(reg)
    touch_lease(bid)
    ensure_warm(bid)
    start_keeper_if_needed()
    return bid


def compose_resources(sections: list[tuple]) -> str:
    """The lead's selected resources as the text that follows a helper's prompt: in order, each with its note."""
    n = len(sections)
    parts = [f"{SEP} RESOURCES FROM YOUR LEAD · {n} item(s), in reading order {SEP}"]
    for i, (kind, handle, text, note) in enumerate(sections, 1):
        body = text.replace("\r\n", "\n").replace("\r", "\n").strip("\n")
        sign = f"NOTE: {note.strip()}\n\n" if note and note.strip() else ""
        parts.append(f"\n{SEP} RESOURCE {i}/{n} · {kind}{(' · ' + handle) if handle else ''} {SEP}\n{sign}{body}\n")
    parts.append(f"\n{SEP} END OF RESOURCES {SEP}\n")
    return "\n".join(parts)


def cmd_run(a) -> int:
    with reg_lock():
        b = load_registry().get("seat_bases", {}).get(a.base)
    if not b:
        raise SystemExit(missing_notice(f"Seat-base entry {a.base} is missing") + " Run `oc_seat ensure` to rebuild.")
    w = ensure_warm(a.base)
    cond = conductor_of(b.get("program"))
    prefix = title_prefix(b.get("program"), cond)
    title = f"{prefix} ▸ seat · {a.title or a.socket}".strip()
    meta = {"kind": "seat", "seat_role": "lead", "seat_base": a.base, "package": b["package"],
            "program": b.get("program"), "socket": a.socket, "manager_session": manager_session()}
    if cond:
        meta["conductor_sid"], meta["conductor_n"] = cond
    try:
        sid = fork_session(w["sid"], title, metadata=meta)
    except SystemExit as e:                                   # fork source gone (deleted/pruned): re-warm once, retry
        print(f"   fork failed ({str(e)[:120]}) — re-warming the seat base from its snapshot and retrying once")
        w = ensure_warm(a.base, force=True)
        sid = fork_session(w["sid"], title, metadata=meta)
    prompt = LEAD_PROMPT.format(sid=sid, base=a.base, program=b.get("program"), socket=a.socket)
    if a.prompt:
        prompt += "\n\n" + a.prompt.strip()
    send_parts(sid, [prompt], b["agent"], b["model"])
    touch_lease(a.base)
    print(f"🚀 LEAD SEAT {sid} · forked from {a.base} ({b['agent']}|{b['model']}) · socket {a.socket}")
    if a.no_wait:
        print(f"   --no-wait: `oc_seat wait {sid} --max 540` until it exits 0")
        return 0
    return do_wait(sid, a.timeout)


async def _helper_socket(program: str, title: str, note: str) -> str:
    async with Workflowy() as wf:
        txt = await wf.call("anchor", "dock.peek", {"dock_handle": program, "detail": "full"})
        j = json.loads(txt) if txt.strip().startswith("{") else {}
        rows = j.get("rows") or []
        wn = next((r for r in rows if "working notes" in (r.get("title") or r.get("name") or "").lower()), None)
        if not wn:
            raise SystemExit(f"❌ program {program} has no `📁 Working notes` child — cannot place a helper socket")
        res = await wf.call("anchor", "point.capture", {"parent_handle": wn["uuid"], "name": title, "content": note,
                                                        "ap_id": "auto"})
        r = json.loads(res) if res.strip().startswith("{") else {}
        d = r.get("detail") or {}
        handle = d.get("ap_id") or d.get("uuid") or (d.get("root_node_ids") or [None])[0]
        if not handle:
            raise SystemExit(f"❌ helper socket capture failed: {res[:300]}")
        return handle


async def _read_node(handle: str) -> tuple[str, str]:
    async with Workflowy() as wf:
        return await wf.read_note(handle)


async def _write_note(handle: str, note: str) -> None:
    async with Workflowy() as wf:
        txt = await wf.call("node", "edit", {"node_handle": handle, "note": note})
        _json_or_error(txt, f"node.edit {handle}")


def _spawn_prepare(a) -> int:
    """Call 1 of 2: build the helper's socket (dispatch from the lead's, empty ## Task) and print its handle."""
    meta = _session_meta(a.parent_seat)
    if meta.get("kind") != "seat":
        raise SystemExit(f"❌ {a.parent_seat} is not a lead seat (metadata kind={meta.get('kind')!r}) — pass your own "
                         "session id, the one your first message named")
    lead_socket, program = meta.get("socket"), meta.get("program")
    if not lead_socket or not program:
        raise SystemExit(f"❌ lead seat {a.parent_seat} carries no socket/program in its metadata — was it fired by "
                         "`oc_seat run`?")
    model = a.model or agent_model(a.agent)
    _, lead_note = asyncio.run(_read_node(lead_socket))
    parsed = extract_yaml_block(lead_note or "", "dispatch")
    lead = parsed.get("dispatch") if isinstance(parsed, dict) else None
    warning = None
    if not isinstance(lead, dict):
        warning = (f"Your lead's dispatch in {lead_socket} could not be parsed, so this dispatch points you at it: "
                   "see `lead_dispatch` above.")
        print(f"⚠️  could not parse the `dispatch:` block in the lead's socket {lead_socket} — the helper is pointed at "
              "that socket instead (see lead_dispatch in its dispatch)")
        lead = None
    # The helper base this helper will be forked from: the lead's base re-rendered for the helper's agent, minus the
    # clauses addressed to the lead only. Computed now (cheap); rendered and warmed at --fire.
    lead_bid = meta.get("seat_base")
    helper_base = None
    with reg_lock():
        lb = load_registry().get("seat_bases", {}).get(lead_bid) if lead_bid else None
    if lead_bid and not lb:
        warn_missing(f"Lead-base entry {lead_bid} is missing; cached helper context is unavailable")
    if lb and not getattr(a, "fresh", False):
        exclude = {_clause_handle(c) for c in ((lead or {}).get("worker_clauses") or []) if _clause_for(c) == "lead"}
        helper_base = helper_base_id(lb, a.agent, model, exclude)
    d = build_helper_dispatch(lead, lead_sid=a.parent_seat, lead_socket=lead_socket, program=program,
                              agent=a.agent, model=model, helper_base=helper_base)
    if lead_bid:
        d["lead_base"] = lead_bid
    title = (a.title or "task").strip()[:60]
    socket = asyncio.run(_helper_socket(program, f"🔧 Helper · {title} · for {a.parent_seat[:12]}",
                                        helper_socket_note(d, when=now_iso(), warning=warning)))
    fwd = [c["handle"] if isinstance(c, dict) else str(c) for c in d["worker_clauses"][1:]]
    print(f"🔧 HELPER SOCKET PREPARED · {socket} · agent {a.agent}|{model} · dispatch mirrors {lead_socket}"
          + (f" · will fork from helper base {helper_base}" if helper_base else " · will start FRESH (no lead base known)")
          + (f" · clauses forwarded: {', '.join(fwd)}" if fwd else " · no clauses forwarded (none marked for helpers)"))
    print(f"   next: node.edit {socket} — fill `## Resources` (what this helper reads, with notes; delete unused example\n"
          f"         lines) and `## Task` (the job, in prose), then\n"
          f"         oc_seat spawn --fire --socket \"{socket}\" [--no-wait]")
    return 0


def _spawn_fire(a) -> int:
    """Call 2 of 2: parse the lead's ## Resources, start the helper (a fork of its helper base, or --fresh), send the
    ordinary worker prompt plus the rendered resources, and rewrite the socket with what the helper received."""
    name, note = asyncio.run(_read_node(a.socket))
    parsed = extract_yaml_block(note or "", "dispatch")
    d = parsed.get("dispatch") if isinstance(parsed, dict) else None
    if not isinstance(d, dict) or d.get("role") != "HELPER" or not isinstance(d.get("helper_of"), dict):
        raise SystemExit(f"❌ {a.socket} is not a prepared helper socket (no HELPER dispatch) — `oc_seat spawn` first")
    if not task_ready(note):
        raise SystemExit(f"❌ {a.socket}: its `## Task` is still empty — write the task there first (node.edit)")
    items = resources_of(note)                                 # loud on a bad line
    h = d["helper_of"]
    lead_sid, program, agent, model = h.get("seat"), h.get("program"), d.get("agent"), d.get("model")
    # `clause` lines the lead added become worker clauses for the helper (never the seat clauses themselves).
    have = {_clause_handle(c) for c in (d.get("worker_clauses") or [])}
    for kind, arg, _ in items:
        if kind == "clause" and canon_handle(arg) not in have | {LEAD_SEAT_CLAUSE, HELPER_SEAT_CLAUSE}:
            d.setdefault("worker_clauses", []).append({"handle": arg, "load": "before", "for": "helpers"})
            have.add(canon_handle(arg))
    render_list = [it for it in items if it[0] != "clause"] + [("clause", arg, n) for k, arg, n in items if k == "clause"]
    sections = asyncio.run(render_items(render_list)) if render_list else []
    m = re.match(r"^🔧 Helper · (.*?) · for ", name or "")
    short = (m.group(1) if m else "task")[:60]
    cond = conductor_of(program)
    prefix = title_prefix(program, cond)
    helper_base = None if getattr(a, "fresh", False) else d.get("helper_base")
    if helper_base and d.get("lead_base"):
        # The lead-only clauses are excluded from the helper base; derive them from the lead's dispatch (one read).
        _, lead_note = asyncio.run(_read_node(h.get("socket")))
        lp = extract_yaml_block(lead_note or "", "dispatch")
        lead = lp.get("dispatch") if isinstance(lp, dict) else {}
        exclude = {_clause_handle(c) for c in ((lead or {}).get("worker_clauses") or []) if _clause_for(c) == "lead"}
        got = ensure_helper_base(d["lead_base"], agent, model, exclude)
        if got != helper_base:
            print(f"⚠️  helper base id changed since prepare ({helper_base} → {got}); using {got}")
            helper_base = got
            if helper_base:
                d["helper_base"] = helper_base
    elif helper_base:
        helper_base = None
    if not helper_base and d.get("helper_base"):
        d.pop("helper_base", None)
        for k in ("estates", "attachments"):
            if isinstance(d.get(k), list):
                d[k] = [_mirror_view_entry(e, None) for e in d[k]]
    meta = {"kind": "helper", "program": program, "parent_seat": lead_sid, "socket": a.socket,
            "agent": agent, "model": model, "manager_session": manager_session()}
    if helper_base:
        meta["helper_base"] = helper_base
        w = ensure_warm(helper_base)
        try:
            sid = fork_session(w["sid"], f"{prefix} ▸ helper · {short}".strip(), metadata=meta)
        except SystemExit as e:
            print(f"   fork failed ({str(e)[:120]}) — re-warming the helper base and retrying once")
            w = ensure_warm(helper_base, force=True)
            sid = fork_session(w["sid"], f"{prefix} ▸ helper · {short}".strip(), metadata=meta)
        prompt = HELPER_FORK_PROMPT.format(sid=sid, parent=lead_sid, program=program, socket=a.socket, base=helper_base)
    else:
        sid = create_session(f"{prefix} ▸ helper · {short}".strip(), parent=lead_sid, metadata=meta)
        prompt = HELPER_PROMPT.format(sid=sid, parent=lead_sid, program=program, socket=a.socket)
    # Rewrite the socket BEFORE the helper reads it: the manifest grammar goes, a plain list of what it received stays.
    received = [f"{k} {arg}" + (f" — {n.strip()}" if n and n.strip() else "") for k, arg, n in items]
    asyncio.run(_write_note(a.socket, helper_socket_note(d, when=now_iso(), task=task_of(note),
                                                         resources_received=received, result=result_of(note))))
    text = prompt + (("\n\n" + compose_resources(sections)) if sections else "")
    send_parts(sid, [text], agent, model)               # ONE part: parts coalesce, and a two-part shape breaks past ~50K
    if helper_base:
        touch_lease(helper_base)
    print(f"🔧 HELPER SEAT {sid} · {agent}|{model} · socket {a.socket} · lead seat {lead_sid} · "
          + (f"forked from helper base {helper_base}" if helper_base else "fresh session")
          + f" · {len(sections)} resource(s) sent")
    if a.no_wait:
        print(f"   --no-wait: `oc_seat wait {sid} --max 540`, then node.read {a.socket}")
        return 0
    rc = do_wait(sid, a.timeout)
    print(f"   result is in the helper socket: {a.socket}")
    return rc


def cmd_spawn(a) -> int:
    if a.fire:
        if not a.socket:
            raise SystemExit("❌ spawn --fire needs --socket (the handle `spawn` printed)")
        return _spawn_fire(a)
    if not (a.parent_seat and a.agent):
        raise SystemExit("❌ spawn needs --parent-seat (your session id) and --agent (the helper agent); "
                         "then write ## Task and run `spawn --fire --socket …`")
    return _spawn_prepare(a)


def cmd_wait(a) -> int:
    return do_wait(a.sid, a.max)


def cmd_release(a) -> int:
    with reg_lock():
        reg = load_registry()
        b = reg.get("seat_bases", {}).get(a.base)
        if not b:
            print(missing_notice(f"Seat-base entry {a.base} is already absent; no lease to release"))
            return 0
        b.setdefault("lease", {}).update({"active": False, "released_at": now_iso(), "released_by": a.why or "release"})
        save_registry(reg)
    print(f"🔓 lease on {a.base} released — the keeper stops keeping it warm; `ensure` takes a new lease")
    return 0


def cmd_list(a) -> int:
    reg = load_registry()
    bases = [b for b in reg.get("seat_bases", {}).values() if not a.program or ap_core(b.get("program") or "") == ap_core(a.program)]
    if not bases:
        print(missing_notice("No saved seat-base entries" + (f" for {a.program}" if a.program else "")))
    for b in bases:
        if any(b.get(k) is None for k in ("id", "package", "agent", "model")):
            print(missing_notice(f"Seat-base entry {b.get('id') or '?'} is incomplete"))
            continue
        pkg = reg["packages"].get(b["package"]) or {}
        w = (pkg.get("warm") or {}).get(warm_key(b["agent"], b["model"])) or {}
        if not w:
            print(missing_notice(f"Saved warm-up entry for {b['id']} is unavailable"))
        lease = b.get("lease") or {}
        warm = "warm" if base_warm(reg, b) else "cold"
        print(f"{b['id']} · {b.get('label') or '—'} · {b.get('program')} · {b['agent']}|{b['model']} · {warm} · "
              f"lease {'ACTIVE' if lease.get('active') else 'off'} (last used {lease.get('last_used_at') or '—'}) · "
              f"prefix {w.get('prefix_tokens') or '?'} · hits {w.get('hits', 0)} misses {w.get('misses', 0)} · "
              f"manifest {b.get('manifest') or '—'}")
        for r in b.get("resources", []):
            print(f"      {r}")
    k = reg.get("keeper") or {}
    print(f"keeper: pid {k.get('pid') or '—'} · heartbeat {k.get('heartbeat_at') or '—'}")
    return 0


def cmd_keeper(a) -> int:
    me = os.getpid()
    with reg_lock():
        reg = load_registry()
        if not reg.get("seat_bases"):
            print(missing_notice("No seat-base entries; keeper exiting without recreating registry state"))
            return 0
        k = reg.get("keeper") or {}
        if k.get("pid") and k.get("pid") != me and (age_s(k.get("heartbeat_at")) or 1e9) < KEEPER_ALIVE_S:
            print(f"[{now_iso()}] another keeper (pid {k['pid']}) is alive — exiting")
            return 0
        reg["keeper"] = {"pid": me, "started_at": now_iso(), "heartbeat_at": now_iso(), "host": os.name}
        save_registry(reg)
    print(f"[{now_iso()}] keeper {me} started · re-warm every {KEEP_EVERY_S}s · lease idle {IDLE_S}s", flush=True)
    no_leases_since = None
    while True:
        with reg_lock():
            reg = load_registry()
            if not reg.get("seat_bases"):
                print(missing_notice("Seat-base entries disappeared; keeper stopping"), flush=True)
                return 0
            if (reg.get("keeper") or {}).get("pid") not in (None, me):
                print(f"[{now_iso()}] superseded by keeper {reg['keeper']['pid']} — exiting", flush=True)
                return 0
            reg.setdefault("keeper", {}).update({"pid": me, "heartbeat_at": now_iso()})
            active = []
            for bid, b in reg.get("seat_bases", {}).items():
                lease = b.get("lease") or {}
                if not lease.get("active"):
                    continue
                if (age_s(lease.get("last_used_at")) or 0) > IDLE_S:
                    lease.update({"active": False, "released_at": now_iso(), "released_by": f"idle {IDLE_S // 3600} h (keeper)"})
                    print(f"[{now_iso()}] {bid}: lease lapsed (idle)", flush=True)
                    continue
                active.append(bid)
            save_registry(reg)
        for bid in active:
            try:
                ensure_warm(bid, max_age_s=KEEP_EVERY_S)
            except BaseException as e:  # noqa: BLE001 — a keeper never dies of one base
                print(f"[{now_iso()}] {bid}: re-warm failed: {str(e)[:200]}", flush=True)
        if active:
            no_leases_since = None
        else:
            no_leases_since = no_leases_since or time.time()
            if time.time() - no_leases_since > KEEPER_EXIT_IDLE_S:
                with reg_lock():
                    reg = load_registry()
                    if (reg.get("keeper") or {}).get("pid") == me:
                        reg["keeper"] = {}
                        save_registry(reg)
                print(f"[{now_iso()}] no leased seat bases for {KEEPER_EXIT_IDLE_S}s — keeper exiting", flush=True)
                return 0
        time.sleep(KEEPER_TICK_S)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("ensure")
    e.add_argument("--program", required=True); e.add_argument("--agent", required=True); e.add_argument("--model")
    g = e.add_mutually_exclusive_group(required=True)
    g.add_argument("--manifest-ap"); g.add_argument("--manifest"); g.add_argument("--resource", action="append")
    e.add_argument("--label"); e.add_argument("--rebuild", action="store_true"); e.set_defaults(fn=cmd_ensure)
    r = sub.add_parser("run")
    r.add_argument("--base", required=True); r.add_argument("--socket", required=True); r.add_argument("--prompt")
    r.add_argument("--title"); r.add_argument("--no-wait", action="store_true"); r.add_argument("--timeout", type=int, default=540)
    r.set_defaults(fn=cmd_run)
    s = sub.add_parser("spawn")
    s.add_argument("--parent-seat"); s.add_argument("--agent"); s.add_argument("--model"); s.add_argument("--title")
    s.add_argument("--program", help="ignored (the lead seat's metadata names its program); kept for old callers")
    s.add_argument("--fire", action="store_true"); s.add_argument("--socket")
    s.add_argument("--fresh", action="store_true", help="start the helper as a fresh session instead of a fork of a helper base")
    s.add_argument("--no-wait", action="store_true"); s.add_argument("--timeout", type=int, default=540); s.set_defaults(fn=cmd_spawn)
    w = sub.add_parser("wait"); w.add_argument("sid"); w.add_argument("--max", type=int, default=540); w.set_defaults(fn=cmd_wait)
    rl = sub.add_parser("release"); rl.add_argument("--base", required=True); rl.add_argument("--why"); rl.set_defaults(fn=cmd_release)
    ls = sub.add_parser("list"); ls.add_argument("--program"); ls.set_defaults(fn=cmd_list)
    k = sub.add_parser("keeper"); k.set_defaults(fn=cmd_keeper)
    a = ap.parse_args()
    return a.fn(a)


if __name__ == "__main__":
    raise SystemExit(main())
