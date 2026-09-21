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

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

for _stream in (sys.stdout, sys.stderr):  # Windows consoles default to cp1252 (Manager-Session-021 lesson)
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

sys.path.insert(0, str(Path(__file__).resolve().parent))
from oc_view import (  # noqa: E402  — the boom is the reference plumbing
    AP_RE,
    OPENCODE_BASE,
    Workflowy,
    ago,
    extract_yaml_block,
    oc_get,
    oc_sessions,
    oc_status,
)

__all__ = [
    "AP_RE", "OPENCODE_BASE", "Workflowy", "ago", "extract_yaml_block", "oc_get", "oc_sessions", "oc_status",
    "oc_request", "oc_messages", "sessions_by_id", "children_of", "resolve_sid_prefix",
    "ap_core", "registry_rows", "registry_from_note", "newest_live_row", "pick_workers",
    "program_short_name", "today", "hms", "read_text_source", "parse_model",
    "CONFIG_PATH", "IGNITION_ROOT", "load_config", "save_config", "note_json", "find_yaml_key",
]

CONFIG_PATH = Path(__file__).resolve().parent / ".oc_config.json"   # decision 3: home of `manager_session`
IGNITION_ROOT = "[ap:QE4RXD]"


# ----------------------------------------------------------------------------- OpenCode (send side)


def oc_request(method: str, path: str, body: dict | None = None, timeout: int = 60) -> tuple[int, Any]:
    """(status, parsed_json_or_text). Never raises on HTTP errors: the daemon's/server's own text is returned."""
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(OPENCODE_BASE + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            if not raw:
                return resp.status, None
            try:
                return resp.status, json.loads(raw)
            except json.JSONDecodeError:
                return resp.status, raw.decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")[:800]


def oc_messages(sid: str) -> list[dict]:
    """The WHOLE message history of one session, oldest first. The list index is the stable pin
    (append-only) that oc_peek prints as `#idx`."""
    msgs = oc_get(f"/session/{sid}/message", timeout=120) or []
    return msgs if isinstance(msgs, list) else []


def sessions_by_id(sessions: list[dict] | None = None) -> dict[str, dict]:
    return {s.get("id"): s for s in (sessions if sessions is not None else oc_sessions())}


def children_of(parent_sid: str, sessions: list[dict]) -> list[dict]:
    """Direct children (workers) of a session, most recently updated first."""
    kids = [s for s in sessions if s.get("parentID") == parent_sid]
    return sorted(kids, key=lambda s: (s.get("time") or {}).get("updated", 0), reverse=True)


def resolve_sid_prefix(prefix: str, sessions: list[dict]) -> dict:
    """Accept a full session id or a unique prefix (the boom prints `sid8`). Raises on 0 or >1 matches."""
    exact = [s for s in sessions if s.get("id") == prefix]
    if exact:
        return exact[0]
    hits = [s for s in sessions if (s.get("id") or "").startswith(prefix)]
    if len(hits) == 1:
        return hits[0]
    if not hits:
        raise SystemExit(f"no session on the server matches sid '{prefix}'")
    listing = "\n".join(f"  {s['id']}  {(s.get('title') or '')[:70]}" for s in hits[:12])
    raise SystemExit(f"sid prefix '{prefix}' is ambiguous ({len(hits)} matches):\n{listing}")


# ----------------------------------------------------------------------------- program registry


def ap_core(handle: str) -> str | None:
    m = AP_RE.search(handle or "")
    return m.group(1) if m else None


def registry_from_note(root_note: str) -> tuple[dict | None, list[dict]]:
    """(program_interface dict or None, sessions rows)."""
    pi = extract_yaml_block(root_note, "program_interface")
    if not pi:
        return None, []
    iface = pi.get("program_interface") or {}
    rows = iface.get("sessions") or []
    return iface, [r for r in rows if isinstance(r, dict)]


def registry_rows(root_note: str) -> list[dict]:
    return registry_from_note(root_note)[1]


def newest_live_row(rows: list[dict], by_id: dict[str, dict]) -> dict | None:
    """The newest registry row (highest number) whose opencode_session_id is live on the server."""
    for row in sorted(rows, key=lambda r: int(r.get("number") or 0), reverse=True):
        sid = row.get("opencode_session_id")
        if sid and sid in by_id:
            return row
    return None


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


def program_short_name(root_name_line: str, handle: str) -> str:
    """A short human label from the root's title line, e.g.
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
    return s[:60] or (ap_core(handle) or handle)


def today() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def hms(ms: int | None, seconds: bool = False) -> str:
    if not ms:
        return "--:--" + (":--" if seconds else "")
    return datetime.fromtimestamp(ms / 1000).strftime("%H:%M:%S" if seconds else "%H:%M")


# ----------------------------------------------------------------------------- arguments


def read_text_source(path: str | None) -> str:
    """`--file PATH` (UTF-8) or `--file -` for stdin. No JSON on the command line, ever."""
    if not path:
        raise SystemExit("give the text with --file PATH (or --file - for stdin)")
    if path == "-":
        data = sys.stdin.buffer.read().decode("utf-8", "replace")
    else:
        p = Path(path)
        if not p.exists():
            raise SystemExit(f"--file {path}: not found")
        data = p.read_text(encoding="utf-8-sig")
    text = data.strip()
    if not text:
        raise SystemExit(f"--file {path}: empty")
    return text


def parse_model(spec: str) -> tuple[str, str]:
    """'openrouter/deepseek/deepseek-v4.1-flash' → ('openrouter', 'deepseek/deepseek-v4.1-flash');
    'anthropic/claude-fable-5-1' → ('anthropic', 'claude-fable-5-1'). Split at the FIRST slash."""
    if "/" not in spec:
        raise SystemExit(f"--model must be providerID/modelID (got '{spec}')")
    provider, model = spec.split("/", 1)
    if not provider or not model:
        raise SystemExit(f"--model must be providerID/modelID (got '{spec}')")
    return provider, model


# ----------------------------------------------------------------------------- config


def load_config() -> dict:
    if CONFIG_PATH.exists():
        try:
            d = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            return d if isinstance(d, dict) else {}
        except Exception as e:  # noqa: BLE001
            print(f"(note: {CONFIG_PATH} unreadable: {e})", file=sys.stderr)
    return {}


def save_config(d: dict) -> None:
    CONFIG_PATH.write_text(json.dumps(d, indent=2) + "\n", encoding="utf-8")


# ----------------------------------------------------------------------------- Workflowy helpers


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
