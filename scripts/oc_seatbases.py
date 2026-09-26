#!/usr/bin/env python3
r"""oc_seatbases.py — a READ-ONLY view of the seat bases in packages/registry.json, for the boom (oc_view.py) and the
managed-sessions snapshot (oc_sessions.py). Added Manager-Session-063 at Dan's request: "show me how big the seat-base
snapshots are when I boom or snapshot, and what inside them takes the space".

Two sizes per base, because they answer different questions:
  snapshot  the rendered package text itself: bytes on disk, and an estimate at ~4 characters per token. What the
            manifest pulled in (RECON's symbols, docs, the SkyView, the three standing items).
  prefix    the MEASURED warm prefix: the cache write of the base's warm-up turn (tokens.cache.write). It also counts
            OpenCode's system prompt and tool definitions, so it is larger than the snapshot estimate. It is what every
            fork of the base actually re-reads, and what a warm-up is billed for.

Per-resource breakdown: the registry keeps each section's bytes (kind + handle). Its tokens are estimated by sharing
the measured prefix, minus a fixed overhead for OpenCode's system prompt and tools, in proportion to bytes; an unwarmed
base uses a bytes-per-token ratio instead. Calibrated Manager-Session-063 from two opus55 bases (53,130 tokens at
75,058 bytes; 277,074 tokens at 701,350 bytes): prefix ≈ 26K + bytes / 2.8. Estimates, labelled as such.

Never writes and never takes the registry lock: a registry caught mid-write simply shows as unreadable.
Its own module (not oc_common) because oc_common imports oc_view, and oc_view needs this too.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

REGISTRY = Path(__file__).resolve().parent.parent / "packages" / "registry.json"
OVERHEAD_TOKENS = 26_000        # OpenCode system prompt + tool definitions in a warm prefix (calibrated, see above)
BYTES_PER_TOKEN = 2.8           # this content (code-heavy Markdown), same calibration
_AP = re.compile(r"\[ap:([A-Za-z0-9]+)\]")


def _core(handle: str | None) -> str | None:
    m = _AP.search(handle or "")
    return m.group(1).upper() if m else None


def load(path: Path | None = None) -> dict | None:
    """The registry as a dict, or None when it is absent or unreadable (never raises)."""
    try:
        return json.loads((path or REGISTRY).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


def rows(program: str | None = None, reg: dict | None = None) -> list[dict[str, Any]]:
    """One dict per seat base (lead and helper bases alike), oldest first; only `program`'s when one is given."""
    reg = reg if reg is not None else load()
    if not reg:
        return []
    want = _core(program) if program else None
    out = []
    for b in (reg.get("seat_bases") or {}).values():
        if want and _core(b.get("program")) != want:
            continue
        pkg = (reg.get("packages") or {}).get(b.get("package")) or {}
        w = (pkg.get("warm") or {}).get(f"{b.get('agent')}|{b.get('model')}") or {}
        out.append({
            "id": b.get("id") or "?",
            "role": b.get("role") or "lead",
            "label": b.get("label") or "",
            "program": b.get("program") or "",
            "agent": b.get("agent") or "?",
            "bytes": pkg.get("bytes"),
            "est_tokens": pkg.get("est_tokens"),
            "sections": len(pkg.get("sections") or []),
            "section_list": list(pkg.get("sections") or []),
            "prefix_tokens": w.get("prefix_tokens"),
            "warm_cost": (w.get("last_warm") or {}).get("cost"),
            "hits": w.get("hits", 0),
            "misses": w.get("misses", 0),
            "created": b.get("created_at") or "",
            "lead_base": b.get("helper_of_base"),
            "lease": bool((b.get("lease") or {}).get("active")),
            "rebuilds": len(b.get("rebuilds") or []),
        })
    return sorted(out, key=lambda r: r["created"])


def _kb(n: Any) -> str:
    return f"{n / 1024:,.1f} KB" if isinstance(n, (int, float)) else "?"


def _k(n: Any) -> str:
    return f"≈{n / 1000:,.1f}K" if isinstance(n, (int, float)) else "?"


def _n(n: Any) -> str:
    return f"{n:,}" if isinstance(n, int) else "?"


def _usd(x: Any) -> str:
    return f"${x:.2f}" if isinstance(x, (int, float)) else "—"


def summary(rs: list[dict]) -> str:
    """One line: how many bases, and the largest measured prefix."""
    lead = sum(1 for r in rs if r["role"] != "helper")
    big = max((r["prefix_tokens"] for r in rs if isinstance(r["prefix_tokens"], int)), default=None)
    return (f"🪑 Seat bases · {len(rs)} ({lead} lead · {len(rs) - lead} helper)"
            + (f" · largest warm prefix {big:,} tokens" if big else ""))


def table(rs: list[dict], show_program: bool = False) -> list[str]:
    """A Markdown table, one row per base ([] when there are none), plus a one-line legend."""
    if not rs:
        return []
    head = ["Base", "Kind", "Label"] + (["Program"] if show_program else []) + [
        "Agent", "Snapshot", "≈ tokens (text)", "Warm prefix (measured)", "Last warm-up", "Hits / misses", "Created"]
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for r in rs:
        kind = "helper" + (f" of {r['lead_base']}" if r["lead_base"] else "") if r["role"] == "helper" else "lead"
        if r["lease"]:
            kind += " · leased"
        if r["rebuilds"]:
            kind += f" · rebuilt ×{r['rebuilds']}"
        cells = [f"`{r['id']}`", kind, r["label"] or "—"] + ([r["program"] or "—"] if show_program else []) + [
            r["agent"], f"{_kb(r['bytes'])} · {r['sections']} sections", _k(r["est_tokens"]),
            _n(r["prefix_tokens"]), _usd(r["warm_cost"]), f"{r['hits']} / {r['misses']}", r["created"][5:16] or "—"]
        lines.append("| " + " | ".join(cells) + " |")
    lines.append("")
    lines.append("*Snapshot = the rendered package text (≈ tokens at 4 characters each). Warm prefix = the measured cache "
                 "write of the warm-up turn, which also counts OpenCode's system prompt and tools: what every fork "
                 "re-reads. Last warm-up = the cost of the most recent (re-)warm.*")
    return lines


def tokens_per_byte(r: dict) -> tuple[float, str]:
    """(tokens per byte, how it was obtained) for sharing a base's size among its sections."""
    if isinstance(r.get("prefix_tokens"), int) and isinstance(r.get("bytes"), int) and r["bytes"] > 0 \
            and r["prefix_tokens"] > OVERHEAD_TOKENS:
        return (r["prefix_tokens"] - OVERHEAD_TOKENS) / r["bytes"], (
            f"the measured prefix {r['prefix_tokens']:,} minus ~{OVERHEAD_TOKENS // 1000}K fixed system prompt + tools, "
            "shared by bytes")
    return 1 / BYTES_PER_TOKEN, f"not warmed yet: bytes ÷ {BYTES_PER_TOKEN}"


def _label(sec: dict) -> str:
    h = str(sec.get("handle") or "")
    if sec.get("kind") == "render":
        m = re.match(r"^(\S+)\s", h)
        n = len(re.findall(r'"[^"]+"', h.split('"symbols"', 1)[1])) if '"symbols"' in h else None
        return (m.group(1) if m else h[:40]) + (f" ({n} symbols)" if n else "")
    return h if len(h) <= 70 else h[:67] + "…"


def breakdown(r: dict, top: int | None = None) -> list[str]:
    """Per-resource table for one base, largest first; `top` limits the rows (the rest summed in one line)."""
    secs = sorted(r.get("section_list") or [], key=lambda s: -(s.get("bytes") or 0))
    if not secs:
        return []
    tpb, how = tokens_per_byte(r)
    total = sum(s.get("bytes") or 0 for s in secs) or 1
    by_kind: dict[str, int] = {}
    for s in secs:
        by_kind[s.get("kind") or "?"] = by_kind.get(s.get("kind") or "?", 0) + (s.get("bytes") or 0)
    kinds = " · ".join(f"{k} {_kb(v)} ({100 * v / total:.0f}%)" for k, v in sorted(by_kind.items(), key=lambda kv: -kv[1]))
    lines = [f"**`{r['id']}` · {r['label'] or '—'} · per resource, largest first** — by kind: {kinds}", "",
             "| # | Kind | Resource | Size | ≈ tokens | % |", "|---|---|---|---|---|---|"]
    shown = secs if top is None else secs[:top]
    for i, s in enumerate(shown, 1):
        b = s.get("bytes") or 0
        lines.append(f"| {i} | {s.get('kind') or '?'} | `{_label(s)}` | {_kb(b)} | {_k(b * tpb)} | {100 * b / total:.1f}% |")
    rest = secs[len(shown):]
    if rest:
        rb = sum(s.get("bytes") or 0 for s in rest)
        lines.append(f"| … | | {len(rest)} more resources | {_kb(rb)} | {_k(rb * tpb)} | {100 * rb / total:.1f}% |")
    lines.append("")
    lines.append(f"*≈ tokens per resource: {how}. The fixed overhead is not a resource and appears in no row.*")
    return lines


def block(program: str | None = None, show_program: bool = False, top: int | None = 12) -> list[str]:
    """Summary line + table + each base's per-resource breakdown, for the console ([] when there are no seat bases)."""
    rs = rows(program)
    if not rs:
        return []
    out = [summary(rs), *table(rs, show_program)]
    for r in rs:
        out += ["", *breakdown(r, top)]
    return out


if __name__ == "__main__":  # python scripts/oc_seatbases.py ["[ap:PROG]"] [--all]  (--all: every resource, not the top 12)
    import sys
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    args = [a for a in sys.argv[1:] if a != "--all"]
    arg = args[0] if args else None
    out = block(arg, show_program=arg is None, top=None if "--all" in sys.argv else 12)
    print("\n".join(out) if out else "(no seat bases" + (f" for {arg}" if arg else "") + ")")
