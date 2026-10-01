#!/usr/bin/env python3
"""oc_pack.py — the shared PLUMBING under oc_seat (and oc_measure): a library, not a command.

  manifest → text   parse_manifest, block_under, render_items (every section rendered in order; any failure aborts),
                    compose (one deterministic text: no timestamps, LF-normalized)
  OpenCode          create_session, fork_session, send_parts, wait_idle, tok, fmt_turn
  park              warm: send the snapshot ONCE as the only message of a fresh session (the model replies ACK); every
                    seat is a FORK of that session, so its prefix is byte-identical by construction and the provider's
                    prefix cache serves it as a cache READ

It keeps no state. (Until Manager-Session-068 it kept packages/registry.json; removed on Dan's ruling.)
(A two-part [package][delta] message coalesces above ~50K chars — forks replaced it.)
"""
from __future__ import annotations

import json, os, re, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from oc_common import Workflowy, oc_request, oc_messages, parse_model  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
PKG_DIR = REPO / "packages"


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

# ------------------------------------------------------------------------------------ manifest → text

def host_path(p: str) -> Path:
    """Translate a path into this host's spelling: '/mnt/x/…' ↔ 'X:\…' (manifests may be written on either host)."""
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
ITEM_KINDS = ("ap", "file", "symbol", "render", "text", "estate", "dock")


RETIRED_KINDS = ("purpose", "preface", "preface-ap")   # Manager-Session-069: the snapshot map is the framing


def parse_manifest(text: str, full: bool = False):
    """The manifest grammar (Manager-Session-069; the snapshot map: Schema · SNAPSHOT MAP [ap:QBMHEQ]). Lines:
        map [ap:X]                         the SNAPSHOT MAP note(s), one or more, in order: rendered FIRST.
                                           `oc_seat create` requires at least one (a RECON's proposed lines need none)
        skyview [ap:Y]                     the program's SkyView, at most one: rendered right after the map(s)
        note ‹one line›  |  note … end       introduces the NEXT item or the skyview (what it is, why it is here)
        ap · file · dock · estate · symbol · render · text   the material, one resource each, in reading order
    The rendered order is fixed: map(s) → SkyView → the material in the order written. Worker clauses do not go in a
    manifest (each seat's dispatch lists them). `purpose` / `preface` / `preface-ap` are retired: a loud error.
    Returns ("", items) with items = [(kind, arg, note)], or with full=True the dict
    {maps, skyview, skyview_note, items}. `#` lines are comments; blank lines are skipped."""
    maps: list[str] = []
    skyview: str | None = None
    skyview_note = ""
    items: list[tuple[str, str, str]] = []
    pending_note: list[str] = []
    in_note = False
    buf: list[str] = []
    for raw in text.splitlines():
        line = raw.rstrip()
        if in_note:
            if line.strip().lower() == "end":
                pending_note.append("\n".join(buf).strip())
                in_note, buf = False, []
            else:
                buf.append(line)
            continue
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        kind, _, rest = line.partition(" ")
        kind, rest = kind.lower(), rest.strip()
        if kind in RETIRED_KINDS:
            raise SystemExit(f"❌ manifest: `{kind}` lines are retired (Manager-Session-069). The framing is the snapshot "
                             "map: write it as its own Anchor Point and name it on a `map [ap:…]` line "
                             f"(Schema · SNAPSHOT MAP [ap:QBMHEQ]). Line: {raw!r}")
        if kind == "map":
            if pending_note:
                raise SystemExit("❌ manifest: a `note` cannot introduce a `map` line (the map is itself the framing)")
            if not rest:
                raise SystemExit("❌ manifest: `map` needs a handle")
            maps.append(rest)
        elif kind == "skyview":
            if skyview is not None:
                raise SystemExit("❌ manifest: more than one `skyview` line")
            if not rest:
                raise SystemExit("❌ manifest: `skyview` needs a handle")
            skyview, skyview_note = rest, "\n\n".join(n for n in pending_note if n)
            pending_note = []
        elif kind == "note":
            if rest:
                pending_note.append(rest)
            else:
                in_note, buf = True, []
        elif kind in ITEM_KINDS:
            items.append((kind, rest, "\n\n".join(n for n in pending_note if n)))
            pending_note = []
        else:
            raise SystemExit(f"❌ manifest: unknown item kind {kind!r} in line: {raw!r}")
    if in_note:
        raise SystemExit("❌ manifest: a `note` block was never closed with `end`")
    if pending_note:
        raise SystemExit("❌ manifest: a `note` has no resource line after it")
    if skyview and any(k == "ap" and _same_handle(a, skyview) for k, a, _ in items):
        raise SystemExit(f"❌ manifest: the SkyView {skyview} also appears as an `ap` line; it goes on the `skyview` line only")
    if not (maps or skyview or items):
        raise SystemExit("❌ manifest has no lines")
    if full:
        return {"maps": maps, "skyview": skyview, "skyview_note": skyview_note, "items": items}
    return "", items


SYMBOL_DEFAULTS = {"numbering": "none", "max_lines": 0, "context": 20}   # whole body, raw, 20 lines around
SYMBOL_FLAGS = {"file_path": str, "symbol_kind": str, "numbering": str, "coordinates": str, "context": int,
                "start_line": int, "end_line": int, "limit": int, "max_lines": int}


def symbol_params(rest: str) -> dict:
    """`symbol ‹name› [key=value …]` → beacon.snippet params (Manager-Session-076). Flags are beacon.snippet's own
    parameters, passed through verbatim over SYMBOL_DEFAULTS (whole body, no guard, raw, context 20), so a bare
    `symbol foo` renders exactly as before. Unknown keys and bad integers are loud errors."""
    parts = rest.split()
    if not parts:
        raise SystemExit("❌ manifest: `symbol` needs a name")
    params: dict = {"source_handle": parts[0], **SYMBOL_DEFAULTS}
    for p in parts[1:]:
        k, eq, v = p.partition("=")
        if not eq or k not in SYMBOL_FLAGS:
            raise SystemExit(f"❌ manifest: symbol flag {p!r} — allowed: {', '.join(SYMBOL_FLAGS)} (as key=value)")
        try:
            params[k] = SYMBOL_FLAGS[k](v)
        except ValueError:
            raise SystemExit(f"❌ manifest: symbol flag {k} needs an integer, got {v!r}")
    return params


def _same_handle(a: str, b: str) -> bool:
    norm = lambda h: re.sub(r"^\[ap:([A-Za-z0-9]{6})\]$", lambda m: m.group(1).upper(), h.strip().strip('"').strip("'"))
    return norm(a) == norm(b)

def _json_or_error(txt: str, what: str) -> None:
    try:
        j = json.loads(txt)
    except json.JSONDecodeError:
        return
    if isinstance(j, dict) and (j.get("error") or j.get("success") is False):
        raise SystemExit(f"❌ {what}: {json.dumps(j.get('error') or j)[:300]}")

async def render_items(items: list[tuple], wf=None) -> list[tuple[str, str, str, str]]:
    """[(kind, handle, text, note)] — every section rendered IN ORDER; any failure aborts the build (a package is all or
    nothing). Items are (kind, arg) or (kind, arg, note).
    `wf`: an already-open Workflowy connection to reuse (oc_measure renders item by item on one connection); the
    caller keeps ownership and it is not closed here. Default: open and close one for this call."""
    out: list[tuple[str, str, str, str]] = []
    items = [(it[0], it[1], (it[2] if len(it) > 2 else "")) for it in items]
    need_wf = any(k in ("ap", "symbol", "render", "estate", "dock") for k, _, _ in items)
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
            elif kind == "ap":
                # `ap ‹handle›` = that one node's note · `ap ‹handle› subtree [headings]` = the node AND everything
                # beneath it (a plain subtree, child Docks included), optionally headings only (Manager-Session-076)
                parts = rest.split()
                flags = {p.lower() for p in parts[1:]}
                if not parts or flags - {"subtree", "headings"}:
                    raise SystemExit(f"❌ manifest: `ap ‹handle› [subtree] [headings]` — got {rest!r}")
                if "headings" in flags and "subtree" not in flags:
                    raise SystemExit(f"❌ manifest: `headings` needs `subtree` (a single node has no headings to keep): {rest!r}")
                if "subtree" in flags:
                    txt = await wf.call("glimpse", "run", {"root_handle": parts[0], "allow_anchor_dock": True,
                                                           "descend_policy": "all", "headings_only": "headings" in flags})
                else:
                    txt = await wf.call("node", "read", {"node_handle": parts[0]})
                _json_or_error(txt, f"{kind} {rest}")
                out.append((kind, rest, txt, note))
            elif kind == "symbol":
                txt = await wf.call("beacon", "snippet", symbol_params(rest))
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
                # `estate <view as written> [headings]` — a StageConfiguration/dispatch estates entry copied verbatim (the
                # view only: a simple form (JSON object), a slice-group name, or a handle — never its roles/load/read keys).
                # Rendered by the same call a worker makes. A trailing `headings` renders it headings-only (076).
                view_txt, headings = rest, False
                if re.search(r"\s+headings$", view_txt):
                    view_txt, headings = re.sub(r"\s+headings$", "", view_txt), True
                view = json.loads(view_txt) if view_txt.startswith("{") else view_txt
                params = {"handle": view}
                if headings:
                    params["headings_only"] = True
                txt = await wf.call("glimpse", "estate", params)
                _json_or_error(txt, f"estate {rest}")
                out.append((kind, rest, txt, note))
            elif kind == "dock":
                # `dock <handle> [descend] [headings]` — an Anchor Dock view, stopping at child Docks unless `descend`;
                # `headings` = titles only (Manager-Session-076).
                parts = rest.split()
                flags = {p.lower() for p in parts[1:]}
                if not parts or flags - {"descend", "headings"}:
                    raise SystemExit(f"❌ manifest: `dock ‹handle› [descend] [headings]` — got {rest!r}")
                view: dict = {"dock": parts[0]}
                if "descend" in flags:
                    view["descend"] = True
                params = {"handle": view}
                if "headings" in flags:
                    params["headings_only"] = True
                txt = await wf.call("glimpse", "estate", params)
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
def compose(name: str, sections: list[tuple], opening: str) -> str:
    """The package text, in the order given (oc_seat renders the map note(s) first, then the SkyView, then the
    material). `opening`: one short line from oc_seat.seat_base_opening; a section's note (4th tuple element) is
    printed as its road sign, just under the section header."""
    sections = [(s[0], s[1], s[2], (s[3] if len(s) > 3 else "")) for s in sections]
    n = len(sections)
    parts = [f"{SEP} BASE PACKAGE · {name} {SEP}", opening]
    parts.append(f"CONTENTS: {n} section(s) — " + " · ".join(f"{i+1}:{k}{(' ' + h) if h else ''}" for i, (k, h, _, _) in enumerate(sections)) + "\n")
    for i, (kind, handle, text, note) in enumerate(sections, 1):
        body = text.replace("\r\n", "\n").replace("\r", "\n").strip("\n")
        sign = f"NOTE: {note.strip()}\n\n" if note and note.strip() else ""
        parts.append(f"\n{SEP} SECTION {i}/{n} · {kind}{(' · ' + handle) if handle else ''} {SEP}\n{sign}{body}\n")
    parts.append(f"\n{SEP} END OF BASE PACKAGE · {name} {SEP}\n")
    return "\n".join(parts)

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
#   id=auto-beacon@do_warm-kttq,
#   role=warm,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Park a snapshot: a fresh session whose ONLY message is the snapshot; the model replies ACK; every seat forks from it.,
# ]
def warm(text: str, agent: str | None, model: str, *, title: str, parent: str | None = None,
         metadata: dict | None = None, timeout_s: int = 600, variant: str | None = None) -> tuple[str, dict]:
    """PARK a snapshot: a fresh session whose only message is `text`; the model replies ACK and the session stays as it
    is. Every seat forks from it, so a fork's prefix is byte-identical by construction and served as a cache READ.
    `variant` (thinking level) is sent explicitly when given, so the warm-up matches the forks that will follow.
    → (session id, token counts of the ACK turn). Keeps no state: the caller records the id."""
    sid = create_session(title, parent=parent, metadata=metadata)
    send_parts(sid, [text], agent, model, variant)
    asst = wait_idle(sid, timeout_s)
    t = tok(asst[0]["info"])
    how = "WROTE (was cold)" if t["cache_write"] > t["cache_read"] else "READ (already warm)"
    print(f"   parked {sid} · prefix {t['cache_read'] + t['cache_write']:,} tokens · {how}: "
          f"write={t['cache_write']:,} read={t['cache_read']:,} · ${t['cost']:.4f}")
    return sid, t
