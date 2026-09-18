#!/usr/bin/env python3
"""oc_view.py — "one boom": view a conductor program (or any OpenCode sessions) in one call.

Joins the two sources of truth the Manager otherwise stitches by hand:

  * Workflowy (via the single Workflowy MCP daemon, Streamable HTTP):
      - the program root note -> program_interface.sessions registry
      - ConductorState (stage, pending_halt, in_flight, handoff)
      - pushes the program's tagged material (#prog-* family) into the Markdown modal
  * OpenCode (HTTP server, default http://127.0.0.1:4096):
      - session tree (parentID => workers), /session/status (idle|busy)
      - last N bytes of TEXT parts only (no tool payloads) per session

Usage:
    python oc_view.py "[ap:PROG]"                 # a program: registry + state + tails + modal
    python oc_view.py "[ap:PROG]" --no-modal
    python oc_view.py --title "Onboarding"        # any sessions whose title contains this (repeatable)
    python oc_view.py --sid ses_abc123            # explicit native session id (repeatable)
    python oc_view.py --recent 5                  # the 5 most recently updated top-level sessions
    python oc_view.py "[ap:PROG]" --bytes 3000 --tab SCRATCH --tags prog-navigator prog-report

Options:
    --bytes N        tail budget per session, text parts only (default 5000)
    --tab NAME       target tab for the modal push (default SCRATCH)
    --tags T [T...]  tag families for the modal render (default: prog)
    --no-modal       skip the modal push
    --no-workflowy   skip Workflowy entirely (OpenCode-only view)
    --show-tools     include one-line tool-call markers in the tails

Env:
    OPENCODE_BASE                  default http://127.0.0.1:4096
    WORKFLOWY_MCP_URL              default http://<dial-host>:8766/mcp
    WORKFLOWY_MCP_HTTP_DIAL_HOST   default 127.0.0.1 (WSL: the Windows gateway, e.g. 172.18.176.1)
    WORKFLOWY_BROKER_TOKEN         bearer token; else WORKFLOWY_BROKER_TOKEN_FILE; else
                                   %LOCALAPPDATA%/workflowy-mcp/broker_token (~/.local/share on POSIX)

The output is meant to be read by the human AND the agent together. Header facts
(session number, idle/busy, pending_halt, handoff) come from structured state; the
tails are the conversation; the modal carries the Navigator accounts / reports / decisions.
Observation only: this script never sends a message to any session.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from typing import Any

for _stream in (sys.stdout, sys.stderr):  # Windows consoles default to cp1252; the tails are UTF-8 prose
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

OPENCODE_BASE = os.environ.get("OPENCODE_BASE", "http://127.0.0.1:4096").rstrip("/")
AP_RE = re.compile(r"\[ap:([A-Za-z0-9]+)\]")
RULE = "=" * 96
THIN = "-" * 96


# ----------------------------------------------------------------------------- OpenCode


def oc_get(path: str, timeout: int = 60) -> Any:
    req = urllib.request.Request(OPENCODE_BASE + path, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
    return json.loads(raw) if raw else None


def oc_sessions() -> list[dict]:
    d = oc_get("/session")
    return d if isinstance(d, list) else (d or {}).get("sessions", [])


def oc_status() -> tuple[bool, dict[str, str]]:
    """(ok, {session_id: type}). The endpoint lists only NON-idle sessions: absent == idle."""
    try:
        d = oc_get("/session/status", timeout=20) or {}
    except Exception as e:  # noqa: BLE001
        print(f"  (note: /session/status unavailable: {str(e)[:160]})")
        return False, {}
    out: dict[str, str] = {}
    if isinstance(d, dict):
        for sid, v in d.items():
            out[sid] = (v.get("type") if isinstance(v, dict) else str(v)) or "busy"
    return True, out


def ago(ms: int | None) -> str:
    if not ms:
        return "?"
    s = max(0, int(time.time() - ms / 1000))
    if s < 90:
        return f"{s}s ago"
    if s < 5400:
        return f"{s // 60}m ago"
    if s < 172800:
        return f"{s // 3600}h ago"
    return f"{s // 86400}d ago"


def tail_text(sid: str, budget: int, show_tools: bool) -> tuple[list[str], int]:
    """Return (lines, total_messages): the most recent TEXT parts up to `budget` bytes, oldest first."""
    msgs = oc_get(f"/session/{sid}/message") or []
    chunks: list[str] = []
    used = 0
    for m in reversed(msgs):
        info = m.get("info", {}) or {}
        role = info.get("role", "?")
        agent = info.get("agent")
        who = role if role == "user" else f"{role}" + (f" ({agent})" if agent and agent != "?" else "")
        texts = [p.get("text", "") for p in m.get("parts", []) if p.get("type") == "text" and p.get("text")]
        tools = [p for p in m.get("parts", []) if p.get("type") == "tool"] if show_tools else []
        if not texts and not tools:
            continue
        block_lines = [f"[{who}]"]
        for p in tools:
            st = (p.get("state") or {}).get("status", "?")
            block_lines.append(f"  · tool {p.get('tool', '?')} [{st}]")
        for t in texts:
            block_lines.append(t.strip())
        block = "\n".join(block_lines)
        if used + len(block) > budget and chunks:
            break
        if len(block) > budget:
            block = "…" + block[-(budget - 1):]
        chunks.append(block)
        used += len(block) + 2
        if used >= budget:
            break
    chunks.reverse()
    return chunks, len(msgs)


# ----------------------------------------------------------------------------- Workflowy MCP


def _token() -> str | None:
    tok = os.environ.get("WORKFLOWY_BROKER_TOKEN")
    if tok:
        return tok.strip()
    path = os.environ.get("WORKFLOWY_BROKER_TOKEN_FILE")
    if not path:
        base = os.environ.get("LOCALAPPDATA") if sys.platform == "win32" else os.path.expanduser("~/.local/share")
        if base:
            path = os.path.join(base, "workflowy-mcp", "broker_token")
    if path and os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return f.read().strip()
    return None


def _mcp_url() -> str:
    explicit = os.environ.get("WORKFLOWY_MCP_URL")
    if explicit:
        return explicit
    host = os.environ.get("WORKFLOWY_MCP_HTTP_DIAL_HOST", "127.0.0.1")
    port = os.environ.get("WORKFLOWY_MCP_HTTP_PORT", "8766")
    path = os.environ.get("WORKFLOWY_MCP_HTTP_PATH", "/mcp")
    return f"http://{host}:{port}{path}"


def _result_text(res: Any) -> str:
    """Flatten a fastmcp CallToolResult to text (tools here return text or JSON)."""
    data = getattr(res, "data", None)
    if isinstance(data, (dict, list)):
        return json.dumps(data)
    parts = []
    for c in getattr(res, "content", []) or []:
        t = getattr(c, "text", None)
        if t:
            parts.append(t)
    if parts:
        return "\n".join(parts)
    return str(data) if data is not None else ""


class Workflowy:
    def __init__(self) -> None:
        from fastmcp import Client  # local import: keep OpenCode-only mode dependency-free

        tok = _token()
        if not tok:
            raise RuntimeError("no Workflowy MCP bearer token found (WORKFLOWY_BROKER_TOKEN / token file)")
        self._client = Client(_mcp_url(), auth=tok)

    async def __aenter__(self) -> "Workflowy":
        await self._client.__aenter__()
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self._client.__aexit__(*exc)

    async def call(self, family: str, verb: str, params: dict | None = None) -> str:
        res = await self._client.call_tool(family, {"verb": verb, "params": params or {}})
        return _result_text(res)

    async def read_note(self, handle: str) -> tuple[str, str]:
        """(name_line, note_body) of one node."""
        txt = await self.call("node", "read", {"node_handle": handle})
        try:
            j = json.loads(txt)
            if isinstance(j, dict) and j.get("error"):
                raise RuntimeError(json.dumps(j["error"])[:300])
        except json.JSONDecodeError:
            pass
        first, _, rest = txt.partition("\n")
        return first, rest

    async def children(self, handle: str) -> list[dict]:
        """Direct children as [{uuid,name}], whether the node is a Dock or a plain node."""
        txt = await self.call("anchor", "dock.peek", {"dock_handle": handle, "detail": "full"})
        try:
            j = json.loads(txt)
        except json.JSONDecodeError:
            j = {}
        if isinstance(j, dict) and j.get("success") and "rows" in j:
            return [{"uuid": r.get("uuid"), "name": r.get("name", "")} for r in j["rows"]]
        # not a Dock: fall back to a headings-only glimpse and parse "## [uuid] name" lines
        txt = await self.call(
            "glimpse", "run",
            {"root_handle": handle, "headings_only": True, "descend_policy": "stop_at_child_anchors"},
        )
        rows = []
        for line in txt.splitlines():
            m = re.match(r"^##\s+\[([0-9a-f-]{36})\]\s+(.*)$", line)
            if m:
                rows.append({"uuid": m.group(1), "name": m.group(2)})
        return rows


def extract_yaml_block(note: str, key: str) -> dict | None:
    """Find a fenced ```yaml block (or bare block) containing `key:` and parse it."""
    import yaml

    fences = re.findall(r"```(?:yaml|yml)?\s*\n(.*?)```", note, flags=re.S)
    candidates = [f for f in fences if re.search(rf"^\s*{re.escape(key)}\s*:", f, flags=re.M)]
    if not candidates:
        # bare: take from the key line to the end of the contiguous indented block
        m = re.search(rf"^{re.escape(key)}\s*:\s*\n((?:[ \t]+.*\n?)+)", note, flags=re.M)
        if m:
            candidates = [key + ":\n" + m.group(1)]
    for c in candidates:
        try:
            d = yaml.safe_load(c)
            if isinstance(d, dict) and key in d:
                return d
        except Exception:  # noqa: BLE001
            continue
    return None


def summarize_state(note: str) -> list[str]:
    """Compact ConductorState header lines from whatever YAML/Markdown is in the note."""
    lines: list[str] = []
    for k in ("version", "stage", "pending_halt", "next_step", "stage_configuration"):
        m = re.search(rf"^\s*{k}\s*:\s*(.+?)\s*$", note, flags=re.M)
        if m:
            bare = m.group(1).split("#", 1)[0].strip().strip('"')
            if bare not in ("", "null", "~", "[]"):
                lines.append(f"{k}: {m.group(1)[:160]}")
    inflight = re.search(r"^\s*in_flight\s*:\s*\n((?:[ \t]+.*\n?)+)", note, flags=re.M)
    if inflight:
        items = [l.strip() for l in inflight.group(1).splitlines() if l.strip()]
        if items and items != ["[]"]:
            lines.append(f"in_flight ({len(items)} lines): " + " | ".join(i[:80] for i in items[:4]))
    if re.search(r"^\s*in_flight\s*:\s*\[\]\s*$", note, flags=re.M):
        lines.append("in_flight: []")
    if re.search(r"^\s*handoff\s*:\s*(?!null)\S", note, flags=re.M) or re.search(r"^\s*handoff\s*:\s*\n\s+\S", note, flags=re.M):
        rs = re.search(r"^\s*resume_sentence\s*:\s*(.+?)\s*$", note, flags=re.M)
        lines.append("handoff: PRESENT" + (f" → {rs.group(1)[:140]}" if rs else ""))
    return lines


# ----------------------------------------------------------------------------- main


async def run(args: argparse.Namespace) -> int:
    program = args.program
    ap_core = None
    if program:
        m = AP_RE.search(program)
        ap_core = m.group(1) if m else None

    registry: list[dict] = []
    root_name = ""
    state_lines: list[str] = []
    modal_note = ""
    workflowy_err = ""

    if program and not args.no_workflowy:
        try:
            async with Workflowy() as wf:
                root_name, root_note = await wf.read_note(program)
                pi = extract_yaml_block(root_note, "program_interface")
                if pi:
                    registry = (pi.get("program_interface") or {}).get("sessions") or []
                    seed = (pi.get("program_interface") or {}).get("seed")
                    seal = (pi.get("program_interface") or {}).get("seal")
                    state_lines.append(
                        f"interface: seeded_by={(pi.get('program_interface') or {}).get('seeded_by')!s} "
                        f"seed={'none' if not seed else seed.get('state', '?') if isinstance(seed, dict) else seed} "
                        f"seal={'none' if not seal else seal}"
                    )
                else:
                    state_lines.append("interface: (no program_interface block in root note — legacy program or not seeded)")
                # ConductorState: a direct child whose name contains 'ConductorState'
                try:
                    kids = await wf.children(program)
                    cs = next((k for k in kids if "conductorstate" in (k.get("name") or "").lower()), None)
                    if cs:
                        _, cs_note = await wf.read_note(cs["uuid"])
                        state_lines.append(f"ConductorState: {cs['name'][:100]}")
                        state_lines.extend("  " + l for l in summarize_state(cs_note))
                    else:
                        state_lines.append("ConductorState: not found among direct children")
                except Exception as e:  # noqa: BLE001
                    state_lines.append(f"ConductorState: lookup failed ({str(e)[:120]})")
                if not args.no_modal:
                    try:
                        await wf.call(
                            "lightning_rod", "render_tags",
                            {
                                "root_handle": program, "tags": args.tags, "postfix_policy": "slice",
                                "sort_by": "created", "sort_direction": "asc",
                                "push_to_modal": True, "target_tab": args.tab,
                            },
                        )
                        modal_note = f"modal ← tags {args.tags} under {program} → tab '{args.tab}'"
                    except Exception as e:  # noqa: BLE001
                        modal_note = f"modal push FAILED: {str(e)[:200]}"
        except Exception as e:  # noqa: BLE001
            workflowy_err = f"Workflowy unavailable: {str(e)[:200]}"

    # ---- OpenCode side
    try:
        sessions = oc_sessions()
    except Exception as e:  # noqa: BLE001
        print(f"OpenCode unavailable at {OPENCODE_BASE}: {e}")
        return 2
    status_ok, status = oc_status()

    def st_of(sid: str, t: dict) -> str:
        if status_ok:
            return status.get(sid, "idle")
        return "active?" if (time.time() - (t.get("updated") or 0) / 1000) < 240 else "idle?"
    by_id = {s.get("id"): s for s in sessions}
    kids_of: dict[str, list[dict]] = {}
    for s in sessions:
        p = s.get("parentID")
        if p:
            kids_of.setdefault(p, []).append(s)

    # ---- select top-level sessions
    selected: dict[str, dict] = {}
    reasons: dict[str, str] = {}

    def pick(s: dict, why: str) -> None:
        if s and not s.get("parentID") and s.get("id") not in selected:
            selected[s["id"]] = s
            reasons[s["id"]] = why

    for row in registry:
        sid = row.get("opencode_session_id")
        if sid and sid in by_id:
            pick(by_id[sid], f"registry #{row.get('number')}")
    if ap_core:
        for s in sessions:
            if (s.get("title") or "").startswith(f"[ap:{ap_core}]"):
                pick(s, "title matches program AP-ID")
    for sub in args.title or []:
        for s in sessions:
            if sub.lower() in (s.get("title") or "").lower():
                pick(s, f"title contains '{sub}'")
    for sid in args.sid or []:
        if sid in by_id:
            pick(by_id[sid], "explicit --sid")
        else:
            print(f"  (note: --sid {sid} not found on server)")
    if args.recent:
        tops = sorted((s for s in sessions if not s.get("parentID")),
                      key=lambda s: (s.get("time") or {}).get("updated", 0), reverse=True)
        for s in tops[: args.recent]:
            pick(s, "recent")

    # ---- header
    print(RULE)
    title = f"ONE BOOM · {program or ''}".rstrip(" ·")
    print(title)
    if root_name:
        print(root_name[:140])
    print(f"OpenCode {OPENCODE_BASE}: {len(sessions)} sessions total, {len([s for s in sessions if not s.get('parentID')])} top-level"
          + ("" if status_ok else "  (status endpoint unavailable — using recency)"))
    if workflowy_err:
        print(workflowy_err)
    for l in state_lines:
        print(l)
    if registry:
        print(f"registry ({len(registry)} native sessions):")
        for row in registry:
            sid = row.get("opencode_session_id")
            live = "live" if sid in by_id else ("deleted/absent" if sid else "unbound")
            print(f"  -{int(row.get('number', 0)):03d} {row.get('entry_action', '?'):7} state={row.get('state', '?'):10} "
                  f"human_present={row.get('human_present')!s:5} sid={sid or 'null'} [{live}] report={row.get('report') or 'null'}")
    if modal_note:
        print(modal_note)
    print(RULE)

    if not selected:
        print("No sessions selected. Give a program handle with a registry/title match, or --title / --sid / --recent.")
        return 0

    # ---- per-session sections
    for sid, s in selected.items():
        t = s.get("time") or {}
        st = st_of(sid, t)
        workers = kids_of.get(sid, [])
        live_workers = [w for w in workers if st_of(w["id"], w.get("time") or {}) not in ("idle", "idle?")]
        print()
        print(f"▶ {s.get('title') or '(untitled)'}")
        print(f"  sid={sid}  status={st}  updated={ago(t.get('updated'))}  created={ago(t.get('created'))}  [{reasons.get(sid, '')}]")
        if workers:
            print(f"  workers: {len(workers)} total, {len(live_workers)} live")
            for w in sorted(workers, key=lambda w: (w.get("time") or {}).get("updated", 0), reverse=True)[:6]:
                wt = w.get("time") or {}
                print(f"    · {st_of(w['id'], wt):6} {ago(wt.get('updated')):>8}  {(w.get('title') or '')[:70]}")
        if live_workers:
            print("  ⇒ busy beneath a worker: the conductor is not waiting on you right now.")
        elif st == "idle":
            print("  ⇒ idle; read the tail — a question means it's waiting on you, a resume sentence means open the next session.")
        print(THIN)
        try:
            chunks, total = tail_text(sid, args.bytes, args.show_tools)
            print(f"  tail: last ≤{args.bytes} bytes of text parts (of {total} messages)")
            print()
            for c in chunks:
                print(c)
                print()
        except Exception as e:  # noqa: BLE001
            print(f"  tail unavailable: {e}")
        print(RULE)
    return 0


def main() -> None:
    ap = argparse.ArgumentParser(description="one boom: program state + session tails + modal push")
    ap.add_argument("program", nargs="?", help="program root handle, e.g. [ap:K7M2QF] or a UUID")
    ap.add_argument("--title", action="append", help="select sessions whose title contains this (repeatable)")
    ap.add_argument("--sid", action="append", help="select an explicit native session id (repeatable)")
    ap.add_argument("--recent", type=int, default=0, help="also select the N most recently updated top-level sessions")
    ap.add_argument("--bytes", type=int, default=5000, help="tail budget per session (default 5000)")
    ap.add_argument("--tab", default="SCRATCH", help="target tab for the modal push (default SCRATCH)")
    ap.add_argument("--tags", nargs="+", default=["prog"], help="tag families for the modal render (default: prog)")
    ap.add_argument("--no-modal", action="store_true")
    ap.add_argument("--no-workflowy", action="store_true")
    ap.add_argument("--show-tools", action="store_true")
    args = ap.parse_args()
    if not (args.program or args.title or args.sid or args.recent):
        ap.error("give a program handle, or --title / --sid / --recent")
    sys.exit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
