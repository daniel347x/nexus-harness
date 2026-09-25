#!/usr/bin/env python3
r"""oc_seat.py — SEAT BASES and SEATS: forking frontier work off a warm prompt cache ([ap:8X6X8D]).

Vocabulary (Dan, Manager-Sessions 057–058):
  SEAT BASE    the warm session every seat forks from. Defined by a SET of resources (StageConfiguration
               attachments / estates / files …) rendered ONCE into a package — a snapshot.
  LEAD SEAT    a fork of a seat base that fills a conductor's socket instead of a `task` worker (called the
               "primary worker seat" until Manager-Session-058). Clause: [ap:1ZGEO8]. The conductor's side: [ap:H7FOFB].
  HELPER SEAT  a FRESH session (never a fork) a lead seat spawns for legwork: an ordinary worker whose dispatch this
               script writes, a mirror of its lead's (the same resources, rendered fresh). Clause: [ap:FQBBE9].

Commands (Windows: python -X utf8 scripts\oc_seat.py …   ·   WSL: bash scripts/oc_seat.sh …):
  ensure   --program "[ap:PROG]" --agent AGENT (--manifest-ap "[ap:M]" | --manifest FILE | --resource "KIND ARG" …)
           [--model P/M] [--label L] [--rebuild]          → prints `SEAT BASE READY · sb-…`; idempotent; takes a lease
                                                            --rebuild: re-render the SAME base's snapshot (human's say-so)
  run      --base sb-… --socket "[ap:S]" [--prompt "…"] [--title T] [--no-wait] [--timeout 540]
                                                          → forks a LEAD SEAT into that socket
  spawn    --parent-seat ses_… --agent AGENT [--model P/M] [--title T]
                                                          → PREPARE: a helper socket in 📁 Working notes holding the
                                                            helper's dispatch (built from the lead's) + an empty ## Task;
                                                            prints its handle. The lead writes ## Task (node.edit), then:
  spawn    --fire --socket "[ap:H]" [--no-wait] [--timeout 540]
                                                          → FIRE: a fresh helper session reads that socket like any worker
  wait     SID [--max 540]                                → exit 0 done · 2 still running (call again)
  release  --base sb-…                                    → ends the lease (the keeper stops keeping it warm)
  list     [--program "[ap:PROG]"]
  keeper                                                  → background loop; `ensure` starts it when none is alive

IDENTITY. A seat base is identified by the canonical SET of its resource references plus agent|model — never by
rendered content. Each reference gets one spelling (AP-ID cores upper-case, UUIDs lower-case, `E:\…` ≡ `/mnt/e/…`,
JSON simple forms with sorted keys and sorted tag/symbol lists); duplicates drop; the list is sorted and hashed.
So ordering never matters, and content drift (a beacon slice that changes under editing) can never create a second
base: the one base is simply a little stale, which is accepted by design (Dan: cost dominates freshness).

WARMTH. Rendering happens once, at creation. Re-warming (after the ~1 h TTL, or after midnight, when the system
prompt's date changes) re-sends the SAME stored snapshot. While a base is leased the keeper re-warms it every
KEEP_EVERY_S; a lease lapses after IDLE_S without a seat. `release` ends it at once.

MANIFEST / RESOURCE lines (one per line; `purpose …` optional and not part of the identity):
  ap [ap:X] · file E:\… | /mnt/e/… · dock [ap:X] [descend] · estate ‹simple form | group name | handle›
  symbol NAME · render FAMILY VERB {json} · text LITERAL
"""
from __future__ import annotations

import argparse, asyncio, hashlib, json, os, re, subprocess, sys, time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from oc_common import (Workflowy, ap_core, current_conductor, extract_yaml_block, load_config, oc_messages,  # noqa: E402
                       oc_request)
from oc_pack import (PKG_DIR, REPO, SEP, age_s, archive_session, compose, create_session, do_warm, fmt_turn,  # noqa: E402
                     fork_session, host_path, load_registry, now_iso, package_id, parse_manifest, record_hit,
                     render_items, save_registry, send_parts, tok, warm_key)

PRIMARY_WORKER_CLAUSE = "[ap:6EKDRI]"
LEAD_SEAT_CLAUSE = "[ap:1ZGEO8]"
HELPER_SEAT_CLAUSE = "[ap:FQBBE9]"
CONDUCTOR_SEAT_CLAUSE = "[ap:H7FOFB]"
KEEP_EVERY_S = int(os.environ.get("OC_SEAT_KEEP_EVERY_S", "2700"))     # re-warm a leased base every 45 min (1 h TTL)
IDLE_S = int(os.environ.get("OC_SEAT_IDLE_S", "10800"))                # a lease lapses after 3 h without a seat (Dan)
KEEPER_TICK_S = 60
KEEPER_ALIVE_S = 180                                                   # a heartbeat older than this = no keeper
KEEPER_EXIT_IDLE_S = 600                                               # keeper exits after 10 min with no leases
LOCK = PKG_DIR / "registry.lock"
KEEPER_LOG = PKG_DIR / "keeper.log"

SEAT_BASE_STANDING = (
    "SEAT BASE — shared reference material for one or more LEAD SEATS (forks of this session). "
    "It is complete; treat it as already read.\n"
    "It is a SNAPSHOT: every section was rendered once, when this seat base was created, and may be somewhat stale "
    "by the time you read it. That is deliberate: a snapshot that never changes is what keeps it cached and cheap. "
    f"The lead-seat clause {LEAD_SEAT_CLAUSE} (one of the sections below) says what to do about it.\n"
    "Your instructions arrive in the NEXT message. If NOTHING follows this package, reply with exactly one word: "
    "ACK, and call no tools.\n"
)

LEAD_PROMPT = (
    "You are a LEAD SEAT (session {sid}), forked from seat base {base} for program {program}. "
    "Everything above this message is the seat base: shared reference material, rendered as a snapshot when the seat "
    f"base was created. It holds the Primary Worker Clause {PRIMARY_WORKER_CLAUSE} and your lead-seat clause "
    f"{LEAD_SEAT_CLAUSE} in full: reading them there counts, so do not fetch them again, but follow both.\n\n"
    f"Read {PRIMARY_WORKER_CLAUSE}, then read {{socket}} and follow it exactly."
)

# A helper gets the ORDINARY worker prompt (oc_sessions finds a socket by the "Read [ap:6EKDRI], then read X" phrase).
HELPER_PROMPT = (
    "You are a HELPER SEAT (session {sid}), spawned by the lead seat {parent} in program {program}. "
    f"Read {PRIMARY_WORKER_CLAUSE}, then read {{socket}} and follow it exactly."
)

TASK_PLACEHOLDER = "*(empty — your lead seat writes your task here, then fires you with `oc_seat spawn --fire`)*"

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


def _mirror_view_entry(e):
    """An estates/attachments entry: drop a note that is only true for the lead (it is in the lead's seat base); the
    helper has no seat base, so what its lead holds already loaded, the helper reads (optional → required)."""
    if not isinstance(e, dict) or not _lead_only(e.get("note")):
        return e
    e = {k: v for k, v in e.items() if k != "note"}
    if e.get("read") == "optional":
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


def build_helper_dispatch(lead: dict | None, *, lead_sid: str, lead_socket: str, program: str, agent: str,
                          model: str) -> dict:
    """The helper's `dispatch:` mapping from its lead's parsed one (pure). lead=None: the lead's dispatch could not
    be parsed — the helper is pointed at the lead's socket instead (the caller warns)."""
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
    if lead is not None:
        for k in _MIRRORED:
            if k in lead:
                v = lead[k]
                if k in ("estates", "attachments") and isinstance(v, list):
                    v = [_mirror_view_entry(e) for e in v]
                d[k] = v
        for k, v in lead.items():                              # the program's test fields travel as the lead has them
            if k.startswith("tests") and k not in d:
                d[k] = v
    else:
        d["inputs"] = [lead_socket]
        d["lead_dispatch"] = (f"UNPARSED — read the dispatch block at the top of {lead_socket} and take its inputs, "
                              "tabs, estates, attachments and reads_forbidden as yours (render them fresh; ignore any "
                              "note about a seat base, and skip its lead-seat clause)")
    clauses = [c for c in ((lead or {}).get("worker_clauses") or [])
               if _clause_handle(c) not in (LEAD_SEAT_CLAUSE, HELPER_SEAT_CLAUSE)]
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


def helper_socket_note(dispatch: dict, *, when: str, warning: str | None = None) -> str:
    import yaml
    h = dispatch["helper_of"]
    block = yaml.safe_dump({"dispatch": dispatch}, sort_keys=False, allow_unicode=True, width=4096)
    warn = f"\n\n⚠️ {warning}" if warning else ""
    return (f"```yaml\n{block}```\n\n{DISPATCH_REMINDER}\n\n"
            f"*Helper seat, prepared by `oc_seat spawn` · {when} · for lead seat `{h['seat']}` (socket {h['socket']}) · "
            f"agent `{dispatch['agent']}`. Your dispatch mirrors your lead's resources; render them fresh. Your task is "
            f"below.*{warn}\n\n"
            f"## Task\n\n{TASK_PLACEHOLDER}\n\n"
            "## Result\n\n*(pending — write your result here, or as flat children of this node)*\n")


def task_of(note: str) -> str:
    """The text of the socket's ## Task section ('' when absent)."""
    m = re.search(r"^## Task[ \t]*\n(.*?)(?=^## Result\b|\Z)", note or "", re.S | re.M)
    return (m.group(1) if m else "").strip()


def task_ready(note: str) -> bool:
    t = task_of(note)
    return bool(t) and "your lead seat writes your task here" not in t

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


def canon_item(kind: str, arg: str) -> str:
    """One resource reference → its one canonical spelling, `kind arg`. Raises ValueError on an unknown kind."""
    kind, arg = kind.strip().lower(), (arg or "").strip()
    if kind == "ap":
        return f"ap {canon_handle(arg)}"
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


def canon_set(items: list[tuple[str, str]]) -> list[str]:
    return sorted({canon_item(k, a) for k, a in items})


def base_id(canon: list[str], agent: str, model: str) -> str:
    blob = "\n".join(sorted(set(canon))) + f"\n#agent|model {agent}|{model}"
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
    pkg = reg["packages"].get(b["package"]) or {}
    w = (pkg.get("warm") or {}).get(warm_key(b["agent"], b["model"])) or {}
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
        if not b:
            raise SystemExit(f"❌ unknown seat base {bid} — see `oc_seat list`")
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
    meta = _session_meta(sid)
    asst = [m for m in msgs if (m.get("info") or {}).get("role") == "assistant"]
    if meta.get("kind") == "seat" and len(asst) > 1:
        asst = asst[1:]                                          # drop the inherited ACK of the seat base
    total = sum(tok(m["info"])["cost"] for m in asst)
    print(f"✅ {sid} idle · {meta.get('kind', 'session')} · {len(asst)} turn(s) · ${total:.4f}")
    for k, m in enumerate(asst):
        print(fmt_turn(k, m))
    bid = meta.get("seat_base")
    if meta.get("kind") == "seat" and bid and asst:
        with reg_lock():
            reg = load_registry()
            b = reg.get("seat_bases", {}).get(bid)
            if b and b["package"] in reg["packages"]:
                key = warm_key(b["agent"], b["model"])
                expect = ((reg["packages"][b["package"]].get("warm") or {}).get(key) or {}).get("prefix_tokens")
                verdict = record_hit(reg, b["package"], key, asst[0], expect)
                t0t = tok(asst[0]["info"])
                print({"hit": "✅ CACHE HIT", "miss": "🚨 CACHE MISS", "partial": "⚠️ PARTIAL HIT"}[verdict]
                      + f" on the seat's first turn: read={t0t['cache_read']:,} write={t0t['cache_write']:,}"
                      + f" (seat base prefix ≈ {expect or '?'})")
    final = "\n".join(p.get("text", "") for p in (asst[-1].get("parts", []) if asst else []) if p.get("type") == "text").strip()
    if final:
        print("-" * 96)
        print(final[-1500:])
    return 0


# ------------------------------------------------------------------------------------ commands

def load_resources(a) -> tuple[str, list[tuple[str, str]], str | None]:
    """→ (purpose, [(kind, arg)], manifest handle)."""
    if a.manifest_ap:
        async def _read():
            async with Workflowy() as wf:
                _, note = await wf.read_note(a.manifest_ap)
                return note
        text = asyncio.run(_read())
        m = re.search(r"```[a-zA-Z]*\n(.*?)```", text, re.S)
        purpose, items = parse_manifest(m.group(1) if m else text)
        return purpose, items, a.manifest_ap
    if a.manifest:
        purpose, items = parse_manifest(host_path(a.manifest).read_text(encoding="utf-8"))
        return purpose, items, a.manifest
    if a.resource:
        return "", [split_item(r) for r in a.resource], None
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


def _render_snapshot(a, bid: str, canon: list[str], purpose: str, model: str) -> str:
    """Render the seat base's snapshot ONCE (the two standing clauses + every resource), store it as a package,
    register the package; → its package id (a content hash, so an unchanged render returns the same id)."""
    render_list = [("ap", PRIMARY_WORKER_CLAUSE), ("ap", LEAD_SEAT_CLAUSE)] + [split_item(c) for c in canon]
    sections = asyncio.run(render_items(render_list))
    name = re.sub(r"[^A-Za-z0-9_-]+", "-", a.label or bid).strip("-")[:40] or bid
    text = compose(name, purpose or f"seat base {bid} for {a.program}", sections, standing=SEAT_BASE_STANDING)
    pid = package_id(text)
    PKG_DIR.mkdir(parents=True, exist_ok=True)
    path = PKG_DIR / f"seatbase-{name}-{pid}.md"
    path.write_text(text, encoding="utf-8", newline="\n")
    with reg_lock():
        reg = load_registry()
        reg["packages"].setdefault(pid, {
            "name": f"seatbase-{name}", "path": str(path), "bytes": len(text.encode("utf-8")),
            "est_tokens": len(text) // 4, "purpose": purpose, "manifest": canon,
            "sections": [{"kind": k, "handle": h, "bytes": len(t.encode("utf-8"))} for k, h, t in sections],
            "built_at": now_iso(), "warm": {}})
        save_registry(reg)
    print(f"   snapshot {pid}: {len(text):,} chars (~{len(text)//4:,} tokens), {len(sections)} sections → {path}")
    return pid


def cmd_ensure(a) -> int:
    purpose, items, manifest = load_resources(a)
    canon = canon_set(items)
    model = a.model or agent_model(a.agent)
    bid = base_id(canon, a.agent, model)
    with reg_lock():
        reg = load_registry()
        exists = bid in reg.get("seat_bases", {}) and reg["seat_bases"][bid].get("package") in reg["packages"]
    cond = conductor_of(a.program)
    if not exists:
        print(f"🪑 new seat base {bid} · {a.agent}|{model} · {len(canon)} resource(s) — rendering the snapshot")
        pid = _render_snapshot(a, bid, canon, purpose, model)
        with reg_lock():
            reg = load_registry()
            reg.setdefault("seat_bases", {})[bid] = {
                "id": bid, "label": a.label or "", "program": a.program, "agent": a.agent, "model": model,
                "resources": canon, "manifest": manifest, "package": pid, "parent": cond[0] if cond else None,
                "created_at": now_iso(), "created_by_manager_session": manager_session(), "lease": {}}
            save_registry(reg)
    elif getattr(a, "rebuild", False):
        # The SAME identity (the resource set + agent|model), a FRESH snapshot: for when the content of what the base
        # holds has changed and a stale copy would mislead — a seat clause rewritten, above all. Only on the human's
        # say-so ([ap:H7FOFB] §4): staleness is otherwise accepted by design.
        with reg_lock():
            old_pid = load_registry()["seat_bases"][bid]["package"]
        print(f"🪑 seat base {bid} exists — --rebuild: re-rendering its snapshot (was package {old_pid})")
        pid = _render_snapshot(a, bid, canon, purpose, model)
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


def cmd_run(a) -> int:
    with reg_lock():
        b = load_registry().get("seat_bases", {}).get(a.base)
    if not b:
        raise SystemExit(f"❌ unknown seat base {a.base} — `oc_seat ensure` first; `oc_seat list` shows them")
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
    d = build_helper_dispatch(lead, lead_sid=a.parent_seat, lead_socket=lead_socket, program=program,
                              agent=a.agent, model=model)
    title = (a.title or "task").strip()[:60]
    socket = asyncio.run(_helper_socket(program, f"🔧 Helper · {title} · for {a.parent_seat[:12]}",
                                        helper_socket_note(d, when=now_iso(), warning=warning)))
    rewritten = [e for e in ((lead or {}).get("attachments") or []) + ((lead or {}).get("estates") or [])
                 if isinstance(e, dict) and _lead_only(e.get("note"))]
    print(f"🔧 HELPER SOCKET PREPARED · {socket} · agent {a.agent}|{model} · dispatch mirrors {lead_socket}"
          + (f" · {len(rewritten)} seat-base note(s) dropped, read: required" if rewritten else ""))
    print(f"   next: write the task into its `## Task` section (node.edit, replacing the placeholder line), then\n"
          f"         oc_seat spawn --fire --socket \"{socket}\" [--no-wait]")
    return 0


def _spawn_fire(a) -> int:
    """Call 2 of 2: start a fresh helper session on the prepared socket, with the ordinary worker prompt."""
    name, note = asyncio.run(_read_node(a.socket))
    parsed = extract_yaml_block(note or "", "dispatch")
    d = parsed.get("dispatch") if isinstance(parsed, dict) else None
    if not isinstance(d, dict) or d.get("role") != "HELPER" or not isinstance(d.get("helper_of"), dict):
        raise SystemExit(f"❌ {a.socket} is not a prepared helper socket (no HELPER dispatch) — `oc_seat spawn` first")
    if not task_ready(note):
        raise SystemExit(f"❌ {a.socket}: its `## Task` is still empty — write the task there first (node.edit)")
    h = d["helper_of"]
    lead_sid, program, agent, model = h.get("seat"), h.get("program"), d.get("agent"), d.get("model")
    m = re.match(r"^🔧 Helper · (.*?) · for ", name or "")
    short = (m.group(1) if m else "task")[:60]
    cond = conductor_of(program)
    prefix = title_prefix(program, cond)
    meta = {"kind": "helper", "program": program, "parent_seat": lead_sid, "socket": a.socket,
            "agent": agent, "model": model, "manager_session": manager_session()}
    sid = create_session(f"{prefix} ▸ helper · {short}".strip(), parent=lead_sid, metadata=meta)
    send_parts(sid, [HELPER_PROMPT.format(sid=sid, parent=lead_sid, program=program, socket=a.socket)], agent, model)
    print(f"🔧 HELPER SEAT {sid} · {agent}|{model} · socket {a.socket} · lead seat {lead_sid}")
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
            raise SystemExit(f"❌ unknown seat base {a.base}")
        b.setdefault("lease", {}).update({"active": False, "released_at": now_iso(), "released_by": a.why or "release"})
        save_registry(reg)
    print(f"🔓 lease on {a.base} released — the keeper stops keeping it warm; `ensure` takes a new lease")
    return 0


def cmd_list(a) -> int:
    reg = load_registry()
    bases = [b for b in reg.get("seat_bases", {}).values() if not a.program or ap_core(b.get("program") or "") == ap_core(a.program)]
    if not bases:
        print("(no seat bases" + (f" for {a.program}" if a.program else "") + ")")
    for b in bases:
        pkg = reg["packages"].get(b["package"]) or {}
        w = (pkg.get("warm") or {}).get(warm_key(b["agent"], b["model"])) or {}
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
    s.add_argument("--no-wait", action="store_true"); s.add_argument("--timeout", type=int, default=540); s.set_defaults(fn=cmd_spawn)
    w = sub.add_parser("wait"); w.add_argument("sid"); w.add_argument("--max", type=int, default=540); w.set_defaults(fn=cmd_wait)
    rl = sub.add_parser("release"); rl.add_argument("--base", required=True); rl.add_argument("--why"); rl.set_defaults(fn=cmd_release)
    ls = sub.add_parser("list"); ls.add_argument("--program"); ls.set_defaults(fn=cmd_list)
    k = sub.add_parser("keeper"); k.set_defaults(fn=cmd_keeper)
    a = ap.parse_args()
    return a.fn(a)


if __name__ == "__main__":
    raise SystemExit(main())
