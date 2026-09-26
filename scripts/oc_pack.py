#!/usr/bin/env python3
"""oc_pack.py — the shared PLUMBING under oc_seat (and oc_measure): a library, not a command.

Since Manager-Session-066 it has no commands of its own: the old package-manager commands and oc_ask were removed
with the seat-warming machinery. What stays is what seat bases are
made of:

  manifest → text   parse_manifest, render_items (every section rendered in order; any failure aborts),
                    compose (one deterministic text: no timestamps, LF-normalized), package_id (a content hash)
  OpenCode          create_session, fork_session, send_parts, wait_idle, archive_session, tok, fmt_turn
  warm-up           do_warm: send the snapshot ONCE as the only block of a fresh session's first message (the
                    model replies ACK); every seat is a FORK of that session, so its prefix is byte-identical by
                    construction and the provider's prefix cache serves it as a cache READ
  bookkeeping       load_registry / save_registry (packages/registry.json: disposable), record_hit (first-turn
                    HIT / MISS feedback from the seat's own counters)

(A two-part [package][delta] message coalesces above ~50K chars — forks replaced it.)
"""
from __future__ import annotations

import asyncio, hashlib, json, os, re, sys, time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from oc_common import Workflowy, oc_request, oc_messages, parse_model  # noqa: E402
from oc_registry import missing_notice, read_registry, warn_missing

REPO = Path(__file__).resolve().parents[1]
PKG_DIR = REPO / "packages"
REGISTRY = PKG_DIR / "registry.json"


def proxy_cache_ttl() -> str:
    """The payload proxy's prompt-cache TTL for Anthropic ('5m' | '1h' | 'off'), read from proxy/features.json the way
    the proxy reads it (legacy `cache_ttl_1h` honoured); the proxy's default '5m' when the file is absent or unreadable.
    Used only to price cache writes (oc_measure). Dan returned the TTL to 5 minutes in Manager-Session-064 ([ap:NN279Q])."""
    try:
        f = json.loads((REPO / "proxy" / "features.json").read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return "5m"
    if f.get("cache_ttl") in ("5m", "1h", "off"):
        return f["cache_ttl"]
    if "cache_ttl_1h" in f:
        return "1h" if f["cache_ttl_1h"] else "5m"
    return "5m"


PROXY_TTL = proxy_cache_ttl()
SEP = "═" * 8

OPENING = (
    "BASE PACKAGE — shared reference material for one or more seats. It is complete; treat it as already read.\n"
    "If a TASK block follows this package in the same message, do that task. "
    "If NOTHING follows this package, reply with exactly one word: ACK, and call no tools.\n"
)

# ------------------------------------------------------------------------------------ registry

def load_registry() -> dict:
    reg, notices = read_registry(REGISTRY)
    for notice in notices:
        print(notice, file=sys.stderr)
    return reg if reg is not None else {"packages": {}, "seat_bases": {}}


def require_package(reg: dict, pid: str) -> dict:
    """A missing runtime package is a clear rebuild request, never a KeyError or invented cost."""
    entry = (reg.get("packages") or {}).get(pid)
    if not isinstance(entry, dict) or any(entry.get(k) is None for k in ("name", "path", "bytes", "est_tokens")):
        raise SystemExit(missing_notice(f"Package entry {pid} is missing or incomplete")
                         + " Rebuild the package before using it.")
    return entry

def save_registry(reg: dict) -> None:
    PKG_DIR.mkdir(parents=True, exist_ok=True)
    tmp = REGISTRY.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(reg, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, REGISTRY)

def warm_key(agent: str | None, model: str) -> str:
    return f"{agent or 'default'}|{model}"

def now_iso() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

# ------------------------------------------------------------------------------------ manifest → text

def host_path(p: str) -> Path:
    """Translate a path into this host's spelling: '/mnt/x/…' ↔ 'X:\…' (the registry stores whatever host built it)."""
    m = re.match(r"^/mnt/([a-zA-Z])/(.*)$", p)
    if m and os.name == "nt":
        return Path(f"{m.group(1).upper()}:/{m.group(2)}")
    m = re.match(r"^([a-zA-Z]):[\\/](.*)$", p)
    if m and os.name != "nt":
        return Path(f"/mnt/{m.group(1).lower()}/{m.group(2).replace(chr(92), '/')}")
    return Path(p)


def block_under(note: str, heading: str, where: str = "the note") -> str:
    """The ONE fenced block under the exact heading `## ‹heading›` in a note, e.g. `## Manifest` (the conductor's seat-base
    node) or `## Proposed lines` (a RECON socket). NO FALLBACK, by rule (Dan, Manager-Session-067): a missing heading,
    no fenced block under it, or more than one is a loud error naming the fix. Never "the first block in the note" (in a
    socket that is the dispatch YAML) and never "the whole note"."""
    m = re.search(r"^##[ \t]+" + re.escape(heading) + r"[ \t]*$", note or "", re.M)
    if not m:
        raise SystemExit(f"❌ {where} has no `## {heading}` heading. Put the lines in ONE fenced block directly under a "
                         f"`## {heading}` heading; nothing else is read.")
    blocks, cur, in_fence = [], [], False
    for line in note[m.end():].split("\n")[1:]:
        if line.startswith("```"):
            if in_fence:
                blocks.append("\n".join(cur) + "\n")
                cur = []
            in_fence = not in_fence
            continue
        if in_fence:
            cur.append(line)
        elif re.match(r"^#{1,2}[ \t]", line):          # the next heading, outside any fence, ends the section
            break
    if in_fence:
        raise SystemExit(f"❌ {where}: the fenced block under `## {heading}` is never closed with ```.")
    if len(blocks) != 1:
        raise SystemExit(f"❌ {where}: `## {heading}` must hold exactly ONE fenced block; found {len(blocks)}.")
    return blocks[0]


# @beacon[
#   id=auto-beacon@parse_manifest-koae,
#   role=parse_manifest,
#   slice_labels=opc-basic,
#   kind=ast,
# ]
ITEM_KINDS = ("ap", "file", "symbol", "render", "text", "estate", "dock", "clause")


def parse_manifest(text: str, full: bool = False):
    """The manifest grammar (Manager-Session-060, [ap:37O657]; conductor side [ap:H7FOFB] §5). ORDER IS MEANING: items
    render in the order written. Lines:
        purpose ‹one line›                 short framing (kept for old manifests)
        preface ‹one line›  |  preface … end   framing paragraphs, rendered FIRST; part of the base's identity
        preface-ap [ap:X]                  the same, taken from an Anchor Point's note at build time
        note ‹one line›  |  note … end       introduces the NEXT item (what it is, why it is here)
        ap · file · dock · estate · symbol · render · text · clause   one resource each (`clause` = a worker clause AP)
    Returns (purpose, items) with items = [(kind, arg, note)], or with full=True the dict
    {purpose, preface, preface_ap, items}. `#` lines are comments; blank lines are skipped."""
    purpose, preface, preface_ap, items = "", "", None, []
    pending_note: list[str] = []
    block: str | None = None            # 'preface' | 'note' while inside a block
    buf: list[str] = []
    for raw in text.splitlines():
        line = raw.rstrip()
        if block:
            if line.strip().lower() == "end":
                if block == "preface":
                    preface = (preface + "\n\n" if preface else "") + "\n".join(buf).strip()
                else:
                    pending_note.append("\n".join(buf).strip())
                block, buf = None, []
            else:
                buf.append(line)
            continue
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        kind, _, rest = line.partition(" ")
        kind, rest = kind.lower(), rest.strip()
        if kind == "purpose":
            purpose = rest
        elif kind == "preface":
            if rest:
                preface = (preface + "\n\n" if preface else "") + rest
            else:
                block, buf = "preface", []
        elif kind == "preface-ap":
            preface_ap = rest
        elif kind == "note":
            if rest:
                pending_note.append(rest)
            else:
                block, buf = "note", []
        elif kind in ITEM_KINDS:
            items.append((kind, rest, "\n\n".join(n for n in pending_note if n)))
            pending_note = []
        else:
            raise SystemExit(f"❌ manifest: unknown item kind {kind!r} in line: {raw!r}")
    if block:
        raise SystemExit(f"❌ manifest: a `{block}` block was never closed with `end`")
    if pending_note:
        raise SystemExit("❌ manifest: a `note` has no resource line after it")
    if not items:
        raise SystemExit("❌ manifest has no items")
    if full:
        return {"purpose": purpose, "preface": preface, "preface_ap": preface_ap, "items": items}
    return purpose, items

def _json_or_error(txt: str, what: str) -> None:
    try:
        j = json.loads(txt)
    except json.JSONDecodeError:
        return
    if isinstance(j, dict) and (j.get("error") or j.get("success") is False):
        raise SystemExit(f"❌ {what}: {json.dumps(j.get('error') or j)[:300]}")

async def render_items(items: list[tuple], wf=None) -> list[tuple[str, str, str, str]]:
    """[(kind, handle, text, note)] — every section rendered IN ORDER; any failure aborts the build (a package is all or
    nothing). Items are (kind, arg) or (kind, arg, note); a `clause` item renders exactly like an `ap`.
    `wf`: an already-open Workflowy connection to reuse (oc_measure renders item by item on one connection); the
    caller keeps ownership and it is not closed here. Default: open and close one for this call."""
    out: list[tuple[str, str, str, str]] = []
    items = [(it[0], it[1], (it[2] if len(it) > 2 else "")) for it in items]
    need_wf = any(k in ("ap", "clause", "symbol", "render", "estate", "dock") for k, _, _ in items)
    owned = wf is None and need_wf
    if owned:
        wf = Workflowy()
        await wf.__aenter__()
    try:
        for kind, rest, note in items:
            if kind == "text":
                out.append((kind, "", rest, note))
            elif kind == "file":
                p = host_path(rest)
                if not p.exists():
                    raise SystemExit(f"❌ file not found: {rest}")
                out.append((kind, rest, p.read_text(encoding="utf-8", errors="replace"), note))
            elif kind in ("ap", "clause"):
                txt = await wf.call("node", "read", {"node_handle": rest})
                _json_or_error(txt, f"{kind} {rest}")
                out.append((kind, rest, txt, note))
            elif kind == "symbol":
                txt = await wf.call("beacon", "snippet", {"source_handle": rest})
                _json_or_error(txt, f"symbol {rest}")
                out.append((kind, rest, txt, note))
            elif kind == "render":
                m = re.match(r"^(\S+)\s+(\S+)\s+(\{.*\})\s*$", rest)
                if not m:
                    raise SystemExit(f"❌ render item needs: <family> <verb> <json params> — got {rest!r}")
                fam, verb, params = m.group(1), m.group(2), json.loads(m.group(3))
                txt = await wf.call(fam, verb, params)
                _json_or_error(txt, f"render {fam}.{verb}")
                out.append((kind, f"{fam}.{verb} {json.dumps(params, sort_keys=True)}", txt, note))
            elif kind == "estate":
                # `estate <view as written>` — a StageConfiguration estates entry copied verbatim: a simple form
                # (JSON object), a slice-group name, or a handle. Rendered by the same call a worker makes.
                view = json.loads(rest) if rest.startswith("{") else rest
                txt = await wf.call("glimpse", "estate", {"handle": view})
                _json_or_error(txt, f"estate {rest}")
                out.append((kind, rest, txt, note))
            elif kind == "dock":
                # `dock <handle> [descend]` — an Anchor Dock view, stopping at child Docks unless `descend`.
                parts = rest.split()
                view: dict = {"dock": parts[0]}
                if any(p.lower() == "descend" for p in parts[1:]):
                    view["descend"] = True
                txt = await wf.call("glimpse", "estate", {"handle": view})
                _json_or_error(txt, f"dock {rest}")
                out.append((kind, rest, txt, note))
    finally:
        if owned:
            await wf.__aexit__(None, None, None)
    return out

# @beacon[
#   id=auto-beacon@compose-t4il,
#   role=compose,
#   slice_labels=opc-basic,
#   kind=ast,
# ]
def compose(name: str, purpose: str, sections: list[tuple], opening: str | None = None, preface: str = "") -> str:
    """The package text, in manifest order. `opening` replaces the default opening instructions (oc_seat's seat bases use
    their own); `preface` (the manifest's framing paragraphs) comes right after them, before any section; a section's
    note (4th tuple element) is printed as its road sign, just under the section header."""
    sections = [(s[0], s[1], s[2], (s[3] if len(s) > 3 else "")) for s in sections]
    n = len(sections)
    parts = [f"{SEP} BASE PACKAGE · {name} {SEP}", opening or OPENING]
    if purpose:
        parts.append(f"PURPOSE: {purpose}\n")
    if preface:
        parts.append(f"\n{SEP} PREFACE — read this first: what follows and why {SEP}\n{preface.strip()}\n")
    parts.append(f"CONTENTS: {n} section(s) — " + " · ".join(f"{i+1}:{k}{(' ' + h) if h else ''}" for i, (k, h, _, _) in enumerate(sections)) + "\n")
    for i, (kind, handle, text, note) in enumerate(sections, 1):
        body = text.replace("\r\n", "\n").replace("\r", "\n").strip("\n")
        sign = f"NOTE: {note.strip()}\n\n" if note and note.strip() else ""
        parts.append(f"\n{SEP} SECTION {i}/{n} · {kind}{(' · ' + handle) if handle else ''} {SEP}\n{sign}{body}\n")
    parts.append(f"\n{SEP} END OF BASE PACKAGE · {name} {SEP}\n")
    return "\n".join(parts)

def package_id(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]

# ------------------------------------------------------------------------------------ OpenCode seat plumbing

def create_session(title: str, parent: str | None = None, metadata: dict | None = None) -> str:
    body: dict = {"title": title}
    if parent:
        body["parentID"] = parent
    if metadata:
        body["metadata"] = metadata
    code, s = oc_request("POST", "/session", body)
    if code != 200 or not isinstance(s, dict) or not s.get("id"):
        raise SystemExit(f"❌ POST /session → {code}: {str(s)[:300]}")
    return s["id"]

def patch_session(sid: str, **fields) -> None:
    oc_request("PATCH", f"/session/{sid}", fields)

def archive_session(sid: str) -> None:
    """Mark a finished seat archived (stays queryable by GET/oc_peek; hidden from lists that honour the flag)."""
    patch_session(sid, time={"archived": int(time.time() * 1000)})

# @beacon[
#   id=auto-beacon@fork_session-i7go,
#   role=fork_session,
#   slice_labels=opc-basic,
#   kind=ast,
# ]
def fork_session(source_sid: str, title: str, metadata: dict | None = None) -> str:
    """Fork the warm session: the new session carries [package] + the warm's ACK verbatim, so its prefix is
    byte-identical to the cached one by construction (proven 2026-09-25 05:1x: two forks of a 121K-char base,
    read 71,677 / wrote 56 each). This replaced the two-part [package][delta] shape, which coalesces above ~50K chars.
    A fork is TOP-LEVEL (parentID is not inherited; PATCH cannot set it) but inherits the warm's metadata; we
    re-tag it kind=seat."""
    code, f = oc_request("POST", f"/session/{source_sid}/fork", {})
    if code != 200 or not isinstance(f, dict) or not f.get("id"):
        raise SystemExit(f"❌ POST /session/{source_sid[:12]}/fork → {code}: {str(f)[:300]} — the warm session may be gone; create a new seat base")
    sid = f["id"]
    fields: dict = {"title": title}
    if metadata:
        fields["metadata"] = {**(f.get("metadata") or {}), **metadata}
    patch_session(sid, **fields)
    return sid

# @beacon[
#   id=auto-beacon@send_parts-f16k,
#   role=send_parts,
#   slice_labels=opc-basic,
#   kind=ast,
# ]
def send_parts(sid: str, parts: list[str], agent: str | None, model: str, variant: str | None = None) -> None:
    provider, model_id = parse_model(model)
    body = {"model": {"providerID": provider, "modelID": model_id}, "parts": [{"type": "text", "text": p} for p in parts]}
    if agent:
        body["agent"] = agent
    if variant:
        body["variant"] = variant
    code, resp = oc_request("POST", f"/session/{sid}/prompt_async", body)
    if code != 204:
        raise SystemExit(f"❌ prompt_async → {code}: {str(resp)[:300]}")

# @beacon[
#   id=auto-beacon@wait_idle-958i,
#   role=wait_idle,
#   slice_labels=opc-basic,
#   kind=ast,
# ]
def wait_idle(sid: str, timeout_s: int) -> list[dict]:
    """Poll until the session is idle and its last assistant message is completed; return assistant messages."""
    t0 = time.time()
    while time.time() - t0 < timeout_s:
        time.sleep(2)
        code, status = oc_request("GET", "/session/status")
        busy = isinstance(status, dict) and sid in status
        msgs = oc_messages(sid)
        asst = [m for m in msgs if (m.get("info") or {}).get("role") == "assistant"]
        if asst and (asst[-1]["info"].get("time") or {}).get("completed") and not busy:
            return asst
    raise SystemExit(f"⏱️ session {sid} still busy after {timeout_s}s — inspect with oc_peek --sid {sid[:12]}")

def tok(info: dict) -> dict:
    t = info.get("tokens") or {}
    c = t.get("cache") or {}
    return {"input": t.get("input", 0) or 0, "output": t.get("output", 0) or 0, "reasoning": t.get("reasoning", 0) or 0,
            "cache_read": c.get("read", 0) or 0, "cache_write": c.get("write", 0) or 0, "cost": info.get("cost", 0) or 0}

def fmt_turn(k: int, m: dict) -> str:
    t = tok(m["info"])
    tools = [p.get("tool") for p in m.get("parts", []) if p.get("type") == "tool"]
    return (f"    turn {k:>2}: read={t['cache_read']:>8,}  write={t['cache_write']:>7,}  out={t['output']:>6,}"
            f"  ${t['cost']:.4f}" + (f"  tools={tools}" if tools else ""))

# @beacon[
#   id=auto-beacon@record_hit-mdie,
#   role=record_hit,
#   slice_labels=opc-basic,
#   kind=ast,
# ]
def record_hit(reg: dict, pid: str, key: str, first_turn: dict, expect_prefix: int | None) -> str:
    """Classify the first turn when bookkeeping exists; never recreate a deleted registry from a stale copy."""
    reg = load_registry()
    entry = (reg.get("packages") or {}).get(pid)
    if not entry:
        warn_missing(f"Package entry {pid} is missing; cache feedback unavailable")
        return "unavailable"
    w = (entry.get("warm") or {}).get(key)
    if not isinstance(w, dict):
        warn_missing(f"Warm entry {pid}/{key} is missing; cache feedback unavailable")
        return "unavailable"
    ref = expect_prefix or w.get("prefix_tokens") or entry.get("est_tokens")
    if not ref:
        warn_missing(f"Prefix measurement for {pid}/{key} is missing; cache feedback unavailable")
        return "unavailable"
    t = tok(first_turn["info"])
    if t["cache_read"] >= 0.9 * ref:
        verdict = "hit"; w["hits"] = w.get("hits", 0) + 1
        if not w.get("prefix_tokens"):
            w["prefix_tokens"] = t["cache_read"]
    elif t["cache_read"] > 0 and t["cache_write"] >= 0.5 * int(entry.get("est_tokens") or ref):
        verdict = "miss"; w["misses"] = w.get("misses", 0) + 1
    else:
        verdict = "partial"; w["misses"] = w.get("misses", 0) + 1
    save_registry(reg)
    return verdict

# @beacon[
#   id=auto-beacon@do_warm-kttq,
#   role=do_warm,
#   slice_labels=opc-basic,
#   kind=ast,
# ]
def do_warm(reg: dict, pid: str, agent: str | None, model: str, timeout_s: int = 300,
            parent: str | None = None, program: str | None = None) -> dict:
    entry = require_package(reg, pid)
    try:
        text = host_path(entry["path"]).read_text(encoding="utf-8")
    except OSError as exc:
        raise SystemExit(missing_notice(f"Rendered package {pid} is unavailable")
                         + " Rebuild it before warming.") from exc
    key = warm_key(agent, model)
    meta = {"kind": "warm", "package": pid, "package_name": entry["name"], "agent": agent or "default", "model": model}
    if program:
        meta["program"] = program
    sid = create_session(f"pkg-warm · {entry['name']} · {pid}", parent=parent, metadata=meta)
    send_parts(sid, [text], agent, model)
    asst = wait_idle(sid, timeout_s)
    t = tok(asst[0]["info"])
    w = entry.setdefault("warm", {}).setdefault(key, {"prefix_tokens": None, "hits": 0, "misses": 0})
    prefix = t["cache_read"] + t["cache_write"]          # a warm on an already-warm base reads instead of writes
    w["prefix_tokens"] = prefix
    w["warmed_at"] = now_iso()
    w["sid"] = sid                                        # the FORK SOURCE for every seat on this base
    w["last_warm"] = {"sid": sid, "cache_write": t["cache_write"], "cache_read": t["cache_read"], "cost": t["cost"]}
    save_registry(reg)
    how = "WROTE (was cold)" if t["cache_write"] > t["cache_read"] else "READ (already warm)"
    print(f"  warm {pid} [{key}] sid={sid[:12]}  prefix={prefix:,} tokens  {how}: write={t['cache_write']:,} read={t['cache_read']:,}  ${t['cost']:.4f}")
    return w
