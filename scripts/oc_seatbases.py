#!/usr/bin/env python3
r"""oc_seatbases.py — a READ-ONLY view of the seat bases in packages/registry.json, for the boom (oc_view.py) and the
managed-sessions snapshot (oc_sessions.py). Added Manager-Session-063 at Dan's request: "show me how big the seat-base
snapshots are when I boom or snapshot".

Two sizes per base, because they answer different questions:
  snapshot  the rendered package text itself: bytes on disk, and an estimate at ~4 characters per token. What the
            manifest pulled in (RECON's symbols, docs, the SkyView, the three standing items).
  prefix    the MEASURED warm prefix: the cache write of the base's warm-up turn (tokens.cache.write). It also counts
            OpenCode's system prompt and tool definitions, so it is larger than the snapshot estimate. It is what every
            fork of the base actually re-reads, and what a warm-up is billed for.

Never writes and never takes the registry lock: a registry caught mid-write simply shows as unreadable.
Its own module (not oc_common) because oc_common imports oc_view, and oc_view needs this too.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

REGISTRY = Path(__file__).resolve().parent.parent / "packages" / "registry.json"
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


def block(program: str | None = None, show_program: bool = False) -> list[str]:
    """Summary line + table for the console ([] when there are no seat bases)."""
    rs = rows(program)
    return [summary(rs), *table(rs, show_program)] if rs else []


if __name__ == "__main__":  # python scripts/oc_seatbases.py ["[ap:PROG]"]
    import sys
    for _s in (sys.stdout,):
        try:
            _s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    arg = sys.argv[1] if len(sys.argv) > 1 else None
    out = block(arg, show_program=arg is None)
    print("\n".join(out) if out else "(no seat bases" + (f" for {arg}" if arg else "") + ")")
