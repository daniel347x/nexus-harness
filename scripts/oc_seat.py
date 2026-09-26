#!/usr/bin/env python3
r"""oc_seat.py — SEAT BASES and SEATS: forking frontier work off a warm prompt cache ([ap:8X6X8D]).

Vocabulary (Dan, Manager-Sessions 057–058):
  SEAT BASE    one warm OpenCode session that seats fork from, so N parallel seats pay for the shared material
               ONCE. Made by `create` from the material the conductor lists: rendered once into a snapshot, sent
               once (the warm-up), and handed back as a HANDLE `sb-…`.
  LEAD SEAT    a fork of a seat base that fills a conductor's socket instead of a `task` worker. The conductor's
               side: its seats clause (named in StageConfiguration required_conductor_worker_clauses).
  (Helpers: being rebuilt, Manager-Session-068. A helper will be one more fork of a seat base the conductor made for
  helpers, its handle in the lead's dispatch. The old spawn machinery is removed.)

Commands (Windows: python -X utf8 scripts\oc_seat.py …   ·   WSL: bash scripts/oc_seat.sh …):
  create   --program "[ap:PROG]" --agent AGENT --init-clauses H1 H2 …
           (--manifest-ap "[ap:M]" | --manifest FILE | --resource "KIND ARG" …) [--model P/M] [--label L]
                                                          → renders, warms once, prints `SEAT BASE READY · sb-…`
  run      --base sb-… --socket "[ap:S]" [--prompt "…"] [--title T] [--no-wait] [--timeout 540]
                                                          → forks a LEAD SEAT from that handle into that socket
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
  symbol NAME · render FAMILY VERB {json} · text LITERAL      (a worker clause in the manifest is an `ap` line)
"""
from __future__ import annotations

import argparse, asyncio, hashlib, json, os, re, sys, time
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from oc_common import (Workflowy, ap_core, current_conductor, load_config, oc_messages,  # noqa: E402
                       oc_request, split_session_turns)
from oc_registry import missing_notice
from oc_pack import (PKG_DIR, REPO, block_under, compose, do_warm,  # noqa: E402
                     fmt_turn, fork_session, host_path, load_registry, now_iso, package_id, parse_manifest, record_hit,
                     render_items, save_registry, send_parts, tok, warm_key)

# The two UNIVERSAL pages the ordinary worker prompt names for every worker (not method clauses; nothing here names a
# method clause — the conductor selects those per base, Manager-Session-066).
PRIMARY_WORKER_CLAUSE = "[ap:6EKDRI]"
AGENT_ESSENTIALS = "[ap:48KFN1]"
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


def lead_prompt(*, sid: str, base: str, program: str | None, socket: str, init_clauses: list[str]) -> str:
    return (f"You are a LEAD SEAT (session {sid}), forked from seat base {base} for program {program}. "
            "Everything above this message is the seat base: shared reference material, rendered as a snapshot when the "
            f"seat base was created, in reading order. {_orientation(init_clauses)}\n\n"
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


def cmd_run(a) -> int:
    b = base_of(a.base)
    cond = conductor_of(b.get("program"))
    prefix = title_prefix(b.get("program"), cond)
    title = f"{prefix} ▸ seat · {a.title or a.socket}".strip()
    meta = {"kind": "seat", "seat_role": "lead", "seat_base": a.base, "package": b["package"],
            "program": b.get("program"), "socket": a.socket, "manager_session": manager_session()}
    if cond:
        meta["conductor_sid"], meta["conductor_n"] = cond
    sid = fork_from(b, title, meta)
    prompt = lead_prompt(sid=sid, base=a.base, program=b.get("program"), socket=a.socket, init_clauses=b["init_clauses"])
    if a.prompt:
        prompt += "\n\n" + a.prompt.strip()
    send_parts(sid, [prompt], b["agent"], b["model"])
    print(f"🚀 LEAD SEAT {sid} · forked from {a.base} ({b['agent']}|{b['model']}) · socket {a.socket}")
    if a.no_wait:
        print(f"   --no-wait: `oc_seat wait {sid} --max 540` until it exits 0")
        return 0
    return do_wait(sid, a.timeout)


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
    r.add_argument("--title"); r.add_argument("--no-wait", action="store_true"); r.add_argument("--timeout", type=int, default=540)
    r.set_defaults(fn=cmd_run)
    w = sub.add_parser("wait"); w.add_argument("sid"); w.add_argument("--max", type=int, default=540); w.set_defaults(fn=cmd_wait)
    ls = sub.add_parser("list"); ls.add_argument("--program"); ls.set_defaults(fn=cmd_list)
    a = ap.parse_args()
    return a.fn(a)


if __name__ == "__main__":
    raise SystemExit(main())
