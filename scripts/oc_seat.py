#!/usr/bin/env python3
r"""oc_seat.py — SEAT BASES and SEATS: forking frontier work off a warm prompt cache ([ap:8X6X8D]).

Vocabulary (Dan, Manager-Sessions 057–058):
  SEAT BASE    one warm OpenCode session that seats fork from, so N parallel seats pay for the shared material
               ONCE. Made by `create` from the material the conductor lists: rendered once into a snapshot, sent
               once (the warm-up), and handed back as a HANDLE `sb-…`.
  LEAD SEAT    a fork of a seat base that fills a conductor's socket instead of a `task` worker. The conductor's
               side: its seats clause (named in StageConfiguration required_conductor_worker_clauses).
  HELPER SEAT  a session a lead seat spawns for legwork, only when the conductor allowed helpers for THAT lead
               seat (`run --helper-agent …`). By default a fork of a HELPER BASE (the lead base's material with the
               helper's own snapshot init clauses), plus the resources the lead selects in `## Resources` and the task in
               `## Task`.

Commands (Windows: python -X utf8 scripts\oc_seat.py …   ·   WSL: bash scripts/oc_seat.sh …):
  create   --program "[ap:PROG]" --agent AGENT --init-clauses H1 H2 …
           (--manifest-ap "[ap:M]" | --manifest FILE | --resource "KIND ARG" …) [--model P/M] [--label L]
                                                          → renders, warms once, prints `SEAT BASE READY · sb-…`
  run      --base sb-… --socket "[ap:S]" (--no-helpers | --helper-agent A [A …] --helper-init-clauses J1 J2 …)
           [--prompt "…"] [--title T] [--no-wait] [--timeout 540]
                                                          → forks a LEAD SEAT from that handle into that socket
  spawn    --parent-seat ses_… --agent AGENT [--model P/M] [--title T]
                                                          → PREPARE: a helper socket in 📁 Working notes holding the
                                                            helper's dispatch (built from the lead's), a prefilled
                                                            ## Resources skeleton and an empty ## Task; prints its handle.
                                                            The lead fills both sections (node.edit), then:
  spawn    --fire --socket "[ap:H]" [--fresh] [--no-wait] [--timeout 540]
                                                          → FIRE: parses ## Resources, forks the helper from its helper
                                                            base (or --fresh: a fresh session), sends the ordinary worker
                                                            prompt + the rendered resources, rewrites the socket
  wait     SID [--max 540]                                → exit 0 done · 2 still running (call again)
  list     [--program "[ap:PROG]"]

HANDLES, NOT LOOKUPS (Dan, Manager-Session-066). The conductor calls `create` when it wants a base, holds the handle,
and passes it to every `run`. Nothing is looked up by a key built from the material, so there is nothing to leave out
of a key. The handle is a hash of the exact snapshot bytes plus agent|model: two creates with byte-identical results
share one entry, anything different is a different base. An unknown handle (the registry is disposable) is refused
with "create a new one"; the conductor makes the same `create` call again and uses the new handle.

NO LEASES, NO KEEPER, NO KEEP-WARM (Dan, Manager-Session-066). A base is warmed exactly once, by `create`. Seats fork
from that session whenever they are run. Forks run close together read the cache; a fork after the cache has expired
(~5 min) simply pays the cache write again on its first turn. Nothing runs in the background and nothing tracks time.

SNAPSHOT INIT CLAUSES. The conductor chooses them for each base (`--init-clauses`, in order): nothing is hard-coded here. They
are rendered first, and the fork prompts name exactly the ones present. The two universal pages the ordinary worker
prompt names (AGENT ESSENTIALS, the Primary Worker Clause) are loaded live when a base does not hold them.

MANIFEST lines (in reading order, the ONE fenced block under `## Manifest`; grammar in oc_pack.parse_manifest and [ap:H7FOFB] §6):
  preface … | preface … end | preface-ap [ap:X]   ·   note … | note … end (introduces the next item)
  ap [ap:X] · file E:\… | /mnt/e/… · dock [ap:X] [descend] · estate ‹simple form | group name | handle›
  symbol NAME · render FAMILY VERB {json} · text LITERAL · clause [ap:X]
"""
from __future__ import annotations

import argparse, asyncio, hashlib, json, os, re, sys, time
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from oc_common import (Workflowy, ap_core, current_conductor, extract_yaml_block, load_config, oc_messages,  # noqa: E402
                       oc_request, split_session_turns)
from oc_registry import missing_notice, warn_missing
from oc_pack import (PKG_DIR, REPO, SEP, _json_or_error, block_under, compose, create_session, do_warm,  # noqa: E402
                     fmt_turn, fork_session, host_path, load_registry, now_iso, package_id, parse_manifest, record_hit,
                     render_items, save_registry, send_parts, tok, warm_key)

# The two UNIVERSAL pages the ordinary worker prompt names for every worker (not method clauses; nothing here names a
# method clause — the conductor selects those per base, Manager-Session-066).
PRIMARY_WORKER_CLAUSE = "[ap:6EKDRI]"
AGENT_ESSENTIALS = "[ap:48KFN1]"
UNIVERSAL_PAGES = (AGENT_ESSENTIALS, PRIMARY_WORKER_CLAUSE)
LOCK = PKG_DIR / "registry.lock"


def seat_base_opening(kind: str, init_clauses: list[str]) -> str:
    """The snapshot's opening instructions, generated from what this base actually holds."""
    who = "LEAD SEATS" if kind == "lead" else "HELPER SEATS"
    pages = ", ".join(init_clauses) if init_clauses else "none"
    return (
        f"SEAT BASE — shared reference material for one or more {who} (forks of this session). "
        "It is complete; treat it as already read. Its sections are in READING ORDER; a PREFACE (if any) frames them, "
        "and a NOTE under a section header says what that section is and why it is here.\n"
        "It is a SNAPSHOT: every section was rendered once, when this seat base was created, and may be somewhat stale "
        "by the time you read it. That is deliberate: a snapshot that never changes is what keeps it cached and cheap.\n"
        f"SNAPSHOT INIT CLAUSES, first, in this order: {pages}. They are the instructions selected for these seats; follow them.\n"
        "Your instructions arrive in the NEXT message. If NOTHING follows this package, reply with exactly one word: "
        "ACK, and call no tools.\n"
    )


def _orientation(init_clauses: list[str]) -> str:
    """What a forked seat already holds, and the universal orientation page loaded live when the base lacks it."""
    parts = []
    if init_clauses:
        parts.append(f"It holds these snapshot init clauses in full: {', '.join(init_clauses)}. Reading them there counts, so do "
                     "not fetch them again, but follow them.")
    if AGENT_ESSENTIALS not in init_clauses:
        parts.append(f"Read {AGENT_ESSENTIALS} first, by itself, and finish it before anything else.")
    return " ".join(parts)


def lead_prompt(*, sid: str, base: str, program: str | None, socket: str, init_clauses: list[str],
                helper_agents: list[str]) -> str:
    helpers = (f"Helpers are allowed for you: agent(s) {', '.join(helper_agents)} "
               f"(`oc_seat spawn --parent-seat {sid} --agent …`)." if helper_agents
               else "You have NO helpers: do not run `oc_seat spawn`.")
    return (f"You are a LEAD SEAT (session {sid}), forked from seat base {base} for program {program}. "
            "Everything above this message is the seat base: shared reference material, rendered as a snapshot when the "
            f"seat base was created, in reading order. {_orientation(init_clauses)} {helpers}\n\n"
            f"Read {PRIMARY_WORKER_CLAUSE}, then read {socket} and follow it exactly.")

# A FRESH helper (no helper base) gets the ordinary worker prompt: the essentials page first, by itself, then the
# Primary Worker Clause, then its socket (oc_sessions finds a socket by the "Read [ap:6EKDRI], then read X" phrase).
HELPER_PROMPT = (
    "You are a HELPER SEAT (session {sid}), spawned by the lead seat {parent} in program {program}. "
    f"Read {AGENT_ESSENTIALS} first, by itself, and finish it before anything else. Then: "
    f"Read {PRIMARY_WORKER_CLAUSE}, then read {{socket}} and follow it exactly."
)

def helper_fork_prompt(*, sid: str, parent: str, program: str | None, socket: str, base: str,
                       init_clauses: list[str]) -> str:
    """The same, for a helper forked from a helper base: its shared material is already above."""
    return (f"You are a HELPER SEAT (session {sid}), spawned by the lead seat {parent} in program {program}, forked "
            f"from helper base {base}. Everything above this message is shared reference material your lead also holds, "
            f"rendered as a snapshot. {_orientation(init_clauses)} Below this message come the resources your lead selected "
            "for this task, each introduced by a note.\n\n"
            f"Read {PRIMARY_WORKER_CLAUSE}, then read {socket} and follow it exactly.")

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
                          model: str, helper_init_clauses: list[str], helper_base: str | None = None) -> dict:
    """The helper's `dispatch:` mapping from its lead's parsed one (pure). lead=None: the lead's dispatch could not
    be parsed — the helper is pointed at the lead's socket instead (the caller warns). helper_init_clauses: the snapshot init
    clauses the conductor chose for this lead seat's helpers (`run --helper-init-clauses`). helper_base: the helper base the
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
    # Clauses: the helpers' chosen snapshot init clauses (the universal two are named by the worker prompt itself), then the
    # lead's clauses the conductor marked for helpers (`for: helpers | both`), each once. Nothing is filtered by handle.
    clauses = [{"handle": canon_handle(h), "load": "before"} for h in helper_init_clauses
               if canon_handle(h) not in UNIVERSAL_PAGES]
    have = {c["handle"] for c in clauses}
    for c in ((lead or {}).get("worker_clauses") or []):
        if _clause_for(c) in ("helpers", "both") and _clause_handle(c) not in have:
            clauses.append(c)
            have.add(_clause_handle(c))
    d["worker_clauses"] = clauses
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


def canon_lines(items: list[tuple]) -> list[tuple[str, str]]:
    """ORDERED canonical lines with their notes: [(canonical spelling, note)]. Order is meaning (060)."""
    return [(canon_item(k, a), (n[0] if n else "") or "") for k, a, *n in items]


def canon_init_clauses(handles: list[str] | None, what: str = "--init-clauses") -> list[str]:
    """The snapshot init clauses as given, in order, one spelling each. Empty or duplicated is refused."""
    out = [canon_handle(h) for h in (handles or []) if str(h).strip()]
    if not out:
        raise SystemExit(f"❌ {what} is required: the snapshot init clauses for these seats, in reading order "
                         "(the conductor chooses them; nothing is defaulted)")
    dup = sorted({h for h in out if out.count(h) > 1})
    if dup:
        raise SystemExit(f"❌ {what} lists {', '.join(dup)} more than once")
    return out


def base_id(text: str, agent: str, model: str) -> str:
    """A seat base's handle: a hash of EXACTLY what the model receives (the rendered snapshot) plus agent|model.
    It is never computed from a list of inputs, so nothing that reaches the model can be missing from it."""
    return "sb-" + hashlib.sha256(f"{text}\n#agent|model {agent}|{model}".encode("utf-8")).hexdigest()[:12]


def unknown_base(bid: str | None) -> SystemExit:
    return SystemExit(
        f"❌ seat base {bid} is not known, or its warm session is gone (the registry is disposable and may have been "
        "cleared). Create a new one: run the same `oc_seat create …` with the material you want, then pass the NEW "
        "handle it prints.")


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


def agent_model(agent: str) -> str:
    """The model pinned in the agent's definition file (agents/agent/<agent>.md) — seats must use exactly it."""
    f = REPO / "agents" / "agent" / f"{agent}.md"
    if not f.exists():
        raise SystemExit(f"❌ no agent file {f} — give --model, or use a registered agent name (CAST [ap:DDXU5A])")
    m = re.search(r"^model:\s*(\S+)\s*$", f.read_text(encoding="utf-8"), re.M)
    if not m:
        raise SystemExit(f"❌ {f} has no `model:` line — give --model")
    return m.group(1)


def base_of(bid: str | None) -> dict:
    """The registry entry for a handle, with its fork source; an unknown or incomplete handle is refused."""
    with reg_lock():
        b = load_registry().get("seat_bases", {}).get(bid or "")
    if not b or not b.get("sid") or not b.get("init_clauses") or any(b.get(k) is None for k in ("agent", "model")):
        raise unknown_base(bid)
    return b


def fork_from(b: dict, title: str, meta: dict) -> str:
    """Fork a seat from the base's warm session. A missing fork source is the same answer as an unknown handle."""
    try:
        return fork_session(b["sid"], title, metadata=meta)
    except SystemExit as e:
        print(f"   fork failed: {str(e)[:160]}")
        raise unknown_base(b.get("id")) from e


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
        return parse_manifest(block_under(text, "Manifest", f"manifest node {a.manifest_ap}"), full=True), a.manifest_ap
    if a.manifest:
        return parse_manifest(host_path(a.manifest).read_text(encoding="utf-8"), full=True), a.manifest
    if a.resource:
        items = [(*split_item(r), "") for r in a.resource]
        return {"purpose": "", "preface": "", "preface_ap": None, "items": items}, None
    raise SystemExit("❌ give --manifest-ap, --manifest or --resource")


def render_snapshot(lines: list[tuple[str, str]], *, kind: str, init_clauses: list[str], preface: str,
                    preface_ap: str | None, purpose: str, label: str | None) -> tuple[str, str]:
    """Render a seat base's snapshot ONCE, in reading order: the chosen snapshot init clauses, then every manifest line with
    its note; the preface (text, or an AP's note) framed at the top. Store it as a package, register it;
    → (package id, text). The snapshot never contains its own handle or the program: identical bytes may be shared."""
    render_list = [("ap", h, "") for h in init_clauses] + [(*split_item(c), n) for c, n in lines]
    if preface_ap:
        render_list.insert(0, ("ap", preface_ap, ""))
    sections = asyncio.run(render_items(render_list))          # any failure aborts: a snapshot is all or nothing
    if preface_ap:
        pre, sections = sections[0], sections[1:]
        preface = pre[2].strip() + ("\n\n" + preface if preface else "")
    name = re.sub(r"[^A-Za-z0-9_-]+", "-", label or "seat-base").strip("-")[:40] or "seat-base"
    text = compose(name, purpose or "", sections, opening=seat_base_opening(kind, init_clauses), preface=preface)
    pid = package_id(text)
    PKG_DIR.mkdir(parents=True, exist_ok=True)
    path = PKG_DIR / f"seatbase-{name}-{pid}.md"
    path.write_text(text, encoding="utf-8", newline="\n")
    with reg_lock():
        reg = load_registry()
        reg["packages"].setdefault(pid, {
            "name": f"seatbase-{name}", "path": str(path), "bytes": len(text.encode("utf-8")),
            "est_tokens": len(text) // 4, "purpose": purpose, "preface": preface, "role": kind,
            "init_clauses": list(init_clauses), "manifest": [c for c, _ in lines],
            "sections": [{"kind": k, "handle": h, "bytes": len(t.encode("utf-8"))} for k, h, t, _ in sections],
            "built_at": now_iso(), "warm": {}})
        save_registry(reg)
    print(f"   snapshot {pid}: {len(text):,} chars (~{len(text)//4:,} tokens), {len(sections)} sections → {path}")
    return pid, text


def create_base(*, program: str | None, agent: str, model: str, kind: str, init_clauses: list[str],
                lines: list[tuple[str, str]], preface: str, preface_ap: str | None, purpose: str, label: str | None,
                manifest: str | None, parent: str | None, extra: dict | None = None) -> tuple[str, dict]:
    """Render, warm ONCE, register; → (handle, registry entry). Byte-identical snapshot + agent|model = the same
    handle, so a repeated create reuses that entry and its warm session instead of paying a second warm-up."""
    pid, text = render_snapshot(lines, kind=kind, init_clauses=init_clauses, preface=preface, preface_ap=preface_ap,
                                purpose=purpose, label=label)
    bid = base_id(text, agent, model)
    with reg_lock():
        reg = load_registry()
        b = reg.get("seat_bases", {}).get(bid)
        if b and b.get("sid"):
            print(f"   byte-identical to existing seat base {bid} (same agent|model) — reusing it, no second warm-up")
            return bid, b
        w = do_warm(reg, pid, agent, model, parent=parent, program=program)
        b = {"id": bid, "label": label or "", "program": program, "agent": agent, "model": model, "role": kind,
             "init_clauses": list(init_clauses), "resources": [c for c, _ in lines], "notes": [n for _, n in lines],
             "preface": preface, "preface_ap": preface_ap, "purpose": purpose, "manifest": manifest, "package": pid,
             "sid": w.get("sid"), "prefix_tokens": w.get("prefix_tokens"), "parent": parent,
             "created_at": now_iso(), "created_by_manager_session": manager_session(), **(extra or {})}
        reg.setdefault("seat_bases", {})[bid] = b
        save_registry(reg)
    return bid, b


def cmd_create(a) -> int:
    mf, manifest = load_resources(a)
    init_clauses = canon_init_clauses(a.init_clauses)
    lines = canon_lines(mf["items"])
    model = a.model or agent_model(a.agent)
    cond = conductor_of(a.program)
    print(f"🪑 creating a seat base · {a.agent}|{model} · init clauses {' '.join(init_clauses)} · {len(lines)} resource(s), "
          "in reading order — rendering the snapshot")
    bid, b = create_base(program=a.program, agent=a.agent, model=model, kind="lead", init_clauses=init_clauses, lines=lines,
                         preface=mf["preface"], preface_ap=mf["preface_ap"], purpose=mf["purpose"], label=a.label,
                         manifest=manifest, parent=cond[0] if cond else None)
    print(f"SEAT BASE READY · {bid} · {a.agent}|{model} · prefix ≈ {b.get('prefix_tokens') or '?'} tokens · "
          f"fork source {str(b.get('sid'))[:14]}")
    print(f"   hold this handle and pass it to each `oc_seat run --base {bid} …`. Seats run close together share the "
          "cache; after ~5 min idle the next seat's first turn pays the cache write again. Nothing is kept warm.")
    return 0


# ------------------------------------------------------------------------------------ helper bases (060)

def _helper_lines(lb: dict, lead_only: set[str], forwarded: set[str]) -> tuple[list[str], list[str]]:
    """The lead base's ordered lines as a helper base carries them. Instructions are forwarded AFFIRMATIVELY: a `clause`
    line survives only if the lead's dispatch marks that clause `for: helpers | both`; a clause the dispatch never
    mentions stays with the lead (a seed or angle clause must never reach a helper hired to run tests). An `ap` line
    naming a lead-only clause is dropped too. Everything else is reference material and is kept."""
    canon, notes = [], []
    for c, n in zip(lb.get("resources") or [], lb.get("notes") or [""] * len(lb.get("resources") or [])):
        kind, _, arg = c.partition(" ")
        handle = canon_handle(arg.split()[0]) if arg.split() else ""
        if kind == "clause" and handle not in forwarded:
            continue
        if kind == "ap" and handle in lead_only:
            continue
        canon.append(c)
        notes.append(n)
    return canon, notes


def helper_base_for(lead_bid: str, agent: str, model: str, init_clauses: list[str], lead_only: set[str],
                    forwarded: set[str]) -> str | None:
    """The HELPER BASE for one helper configuration of a lead base: the lead base's material (only the clauses the lead's
    dispatch forwards) with the helpers' snapshot init clauses, for the helper's agent|model. The lead base HOLDS the handle of
    each helper base it has made (`helper_bases`), keyed by exactly what goes into it, so later helpers of the same
    configuration fork from it. None when the lead base is unknown (the helper then starts fresh, and says why)."""
    with reg_lock():
        lb = load_registry().get("seat_bases", {}).get(lead_bid)
    if not lb:
        warn_missing(f"Lead-base entry {lead_bid} is missing; helper will start fresh without a cached base")
        return None
    canon, notes = _helper_lines(lb, lead_only, forwarded)
    recipe = "\n".join([agent, model, " ".join(init_clauses)] + [f"{c} :: {n}" for c, n in zip(canon, notes)])
    slot = hashlib.sha256(recipe.encode("utf-8")).hexdigest()[:16]
    held = (lb.get("helper_bases") or {}).get(slot)
    with reg_lock():
        if held and (load_registry().get("seat_bases", {}).get(held) or {}).get("sid"):
            return held
    print(f"🔧 creating a helper base · {agent}|{model} · from lead base {lead_bid} · init clauses {' '.join(init_clauses)}")
    bid, _ = create_base(program=lb.get("program"), agent=agent, model=model, kind="helper", init_clauses=init_clauses,
                         lines=list(zip(canon, notes)), preface=lb.get("preface") or "", preface_ap=lb.get("preface_ap"),
                         purpose=lb.get("purpose") or "", label=((lb.get("label") or "seat-base") + "-helpers")[:40],
                         manifest=lb.get("manifest"), parent=lb.get("parent"), extra={"helper_of_base": lead_bid})
    with reg_lock():
        reg = load_registry()
        if lead_bid in reg.get("seat_bases", {}):
            reg["seat_bases"][lead_bid].setdefault("helper_bases", {})[slot] = bid
            save_registry(reg)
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
    if bool(a.no_helpers) == bool(a.helper_agent):
        raise SystemExit("❌ say what THIS seat's helpers are: --no-helpers, or --helper-agent AGENT […] with "
                         "--helper-init-clauses H1 H2 … (the helpers' snapshot init clauses, in order). Nothing is defaulted.")
    helper_init_clauses = canon_init_clauses(a.helper_init_clauses, "--helper-init-clauses") if a.helper_agent else []
    if a.no_helpers and a.helper_init_clauses:
        raise SystemExit("❌ --no-helpers and --helper-init-clauses contradict each other")
    b = base_of(a.base)
    cond = conductor_of(b.get("program"))
    prefix = title_prefix(b.get("program"), cond)
    title = f"{prefix} ▸ seat · {a.title or a.socket}".strip()
    meta = {"kind": "seat", "seat_role": "lead", "seat_base": a.base, "package": b["package"],
            "program": b.get("program"), "socket": a.socket, "manager_session": manager_session(),
            "helpers": "none" if a.no_helpers else "allowed",
            "helper_agents": ",".join(a.helper_agent or []), "helper_init_clauses": " ".join(helper_init_clauses)}
    if cond:
        meta["conductor_sid"], meta["conductor_n"] = cond
    sid = fork_from(b, title, meta)
    prompt = lead_prompt(sid=sid, base=a.base, program=b.get("program"), socket=a.socket, init_clauses=b["init_clauses"],
                         helper_agents=list(a.helper_agent or []))
    if a.prompt:
        prompt += "\n\n" + a.prompt.strip()
    send_parts(sid, [prompt], b["agent"], b["model"])
    print(f"🚀 LEAD SEAT {sid} · forked from {a.base} ({b['agent']}|{b['model']}) · socket {a.socket} · "
          + ("no helpers" if a.no_helpers else f"helpers: {', '.join(a.helper_agent)} · init clauses {' '.join(helper_init_clauses)}"))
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
    if meta.get("helpers") != "allowed":
        raise SystemExit(f"❌ lead seat {a.parent_seat} has no helpers: its conductor started it with --no-helpers "
                         "(or gave no helper choice). Do the work yourself.")
    allowed = [x for x in (meta.get("helper_agents") or "").split(",") if x]
    helper_init_clauses = (meta.get("helper_init_clauses") or "").split()
    if a.agent not in allowed:
        raise SystemExit(f"❌ helper agent {a.agent!r} is not allowed for this lead seat; allowed: {', '.join(allowed)}")
    if not helper_init_clauses:
        raise SystemExit(f"❌ lead seat {a.parent_seat} carries no helper snapshot init clauses — its conductor must fire it "
                         "with --helper-init-clauses")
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
    # The helper base: the lead base's material minus the clauses addressed to the lead only, with the helpers' init_clauses
    # pages. Made now (rendered + warmed once) and held on the lead base, so every later helper of this kind forks from it.
    lead_bid = meta.get("seat_base")
    helper_base = None
    if lead_bid and not getattr(a, "fresh", False):
        clauses = (lead or {}).get("worker_clauses") or []
        lead_only = {_clause_handle(c) for c in clauses if _clause_for(c) == "lead"}
        forwarded = {_clause_handle(c) for c in clauses if _clause_for(c) in ("helpers", "both")}
        helper_base = helper_base_for(lead_bid, a.agent, model, helper_init_clauses, lead_only, forwarded)
    d = build_helper_dispatch(lead, lead_sid=a.parent_seat, lead_socket=lead_socket, program=program,
                              agent=a.agent, model=model, helper_init_clauses=helper_init_clauses, helper_base=helper_base)
    if lead_bid:
        d["lead_base"] = lead_bid
    title = (a.title or "task").strip()[:60]
    socket = asyncio.run(_helper_socket(program, f"🔧 Helper · {title} · for {a.parent_seat[:12]}",
                                        helper_socket_note(d, when=now_iso(), warning=warning)))
    clauses = [c["handle"] if isinstance(c, dict) else str(c) for c in d["worker_clauses"]]
    print(f"🔧 HELPER SOCKET PREPARED · {socket} · agent {a.agent}|{model} · dispatch mirrors {lead_socket}"
          + (f" · will fork from helper base {helper_base}" if helper_base else " · will start FRESH (no lead base known)")
          + (f" · worker clauses: {', '.join(clauses)}" if clauses else " · no worker clauses"))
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
    # `clause` lines the lead added become worker clauses for the helper (each once).
    have = {_clause_handle(c) for c in (d.get("worker_clauses") or [])}
    for kind, arg, _ in items:
        if kind == "clause" and canon_handle(arg) not in have:
            d.setdefault("worker_clauses", []).append({"handle": arg, "load": "before", "for": "helpers"})
            have.add(canon_handle(arg))
    render_list = [it for it in items if it[0] != "clause"] + [("clause", arg, n) for k, arg, n in items if k == "clause"]
    sections = asyncio.run(render_items(render_list)) if render_list else []
    m = re.match(r"^🔧 Helper · (.*?) · for ", name or "")
    short = (m.group(1) if m else "task")[:60]
    cond = conductor_of(program)
    prefix = title_prefix(program, cond)
    helper_base = None if getattr(a, "fresh", False) else d.get("helper_base")
    hb = None
    if helper_base:
        with reg_lock():
            hb = load_registry().get("seat_bases", {}).get(helper_base)
        if not (hb and hb.get("sid") and hb.get("init_clauses")):
            warn_missing(f"Helper base {helper_base} is not known (the registry is disposable); this helper starts fresh")
            helper_base, hb = None, None
    if not helper_base and d.get("helper_base"):
        d.pop("helper_base", None)
        for k in ("estates", "attachments"):
            if isinstance(d.get(k), list):
                d[k] = [_mirror_view_entry(e, None) for e in d[k]]
    meta = {"kind": "helper", "program": program, "parent_seat": lead_sid, "socket": a.socket,
            "agent": agent, "model": model, "manager_session": manager_session()}
    sid = None
    if helper_base:
        meta["helper_base"] = helper_base
        try:
            sid = fork_session(hb["sid"], f"{prefix} ▸ helper · {short}".strip(), metadata=meta)
            prompt = helper_fork_prompt(sid=sid, parent=lead_sid, program=program, socket=a.socket, base=helper_base,
                                        init_clauses=hb["init_clauses"])
        except SystemExit as e:
            print(f"   fork of helper base {helper_base} failed ({str(e)[:120]}); this helper starts fresh")
            meta.pop("helper_base", None)
            d.pop("helper_base", None)
            for k in ("estates", "attachments"):
                if isinstance(d.get(k), list):
                    d[k] = [_mirror_view_entry(e, None) for e in d[k]]
            helper_base, sid = None, None
    if not sid:
        sid = create_session(f"{prefix} ▸ helper · {short}".strip(), parent=lead_sid, metadata=meta)
        prompt = HELPER_PROMPT.format(sid=sid, parent=lead_sid, program=program, socket=a.socket)
    # Rewrite the socket BEFORE the helper reads it: the manifest grammar goes, a plain list of what it received stays.
    received = [f"{k} {arg}" + (f" — {n.strip()}" if n and n.strip() else "") for k, arg, n in items]
    asyncio.run(_write_note(a.socket, helper_socket_note(d, when=now_iso(), task=task_of(note),
                                                         resources_received=received, result=result_of(note))))
    text = prompt + (("\n\n" + compose_resources(sections)) if sections else "")
    send_parts(sid, [text], agent, model)               # ONE part: parts coalesce, and a two-part shape breaks past ~50K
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


def cmd_list(a) -> int:
    reg = load_registry()
    bases = [b for b in reg.get("seat_bases", {}).values() if not a.program or ap_core(b.get("program") or "") == ap_core(a.program)]
    if not bases:
        print(missing_notice("No saved seat-base entries" + (f" for {a.program}" if a.program else "")))
    for b in bases:
        if any(b.get(k) is None for k in ("id", "package", "agent", "model")):
            print(missing_notice(f"Seat-base entry {b.get('id') or '?'} is incomplete"))
            continue
        print(f"{b['id']} · {b.get('role') or 'lead'} · {b.get('label') or '—'} · {b.get('program')} · "
              f"{b['agent']}|{b['model']} · created {b.get('created_at') or '—'} · prefix {b.get('prefix_tokens') or '?'} · "
              f"fork source {str(b.get('sid') or '—')[:14]} · manifest {b.get('manifest') or '—'}")
        print(f"      init clauses: {' '.join(b.get('init_clauses') or []) or '—'}")
        for r in b.get("resources", []):
            print(f"      {r}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create")
    c.add_argument("--program", required=True); c.add_argument("--agent", required=True); c.add_argument("--model")
    c.add_argument("--init-clauses", nargs="+", required=True, help="the snapshot init clauses for these seats, in reading order")
    g = c.add_mutually_exclusive_group(required=True)
    g.add_argument("--manifest-ap"); g.add_argument("--manifest"); g.add_argument("--resource", action="append")
    c.add_argument("--label"); c.set_defaults(fn=cmd_create)
    r = sub.add_parser("run")
    r.add_argument("--base", required=True); r.add_argument("--socket", required=True); r.add_argument("--prompt")
    r.add_argument("--no-helpers", action="store_true", help="this seat may not spawn helpers")
    r.add_argument("--helper-agent", nargs="+", help="the helper agent(s) this seat may spawn")
    r.add_argument("--helper-init-clauses", nargs="+", help="the helpers' snapshot init clauses, in reading order")
    r.add_argument("--title"); r.add_argument("--no-wait", action="store_true"); r.add_argument("--timeout", type=int, default=540)
    r.set_defaults(fn=cmd_run)
    s = sub.add_parser("spawn")
    s.add_argument("--parent-seat"); s.add_argument("--agent"); s.add_argument("--model"); s.add_argument("--title")
    s.add_argument("--fire", action="store_true"); s.add_argument("--socket")
    s.add_argument("--fresh", action="store_true", help="start the helper as a fresh session instead of a fork of a helper base")
    s.add_argument("--no-wait", action="store_true"); s.add_argument("--timeout", type=int, default=540); s.set_defaults(fn=cmd_spawn)
    w = sub.add_parser("wait"); w.add_argument("sid"); w.add_argument("--max", type=int, default=540); w.set_defaults(fn=cmd_wait)
    ls = sub.add_parser("list"); ls.add_argument("--program"); ls.set_defaults(fn=cmd_list)
    a = ap.parse_args()
    return a.fn(a)


if __name__ == "__main__":
    raise SystemExit(main())
