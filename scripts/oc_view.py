#!/usr/bin/env python3
"""oc_view.py — "one boom": view a conductor program (or any OpenCode sessions) in one call.

Joins the two sources of truth the Manager otherwise stitches by hand:

  * Workflowy (via the single Workflowy MCP daemon, Streamable HTTP):
      - the program root note -> program_interface.sessions registry
      - ConductorState (stage, pending_halt, in_flight, handoff)
      - pushes a view of the program into the Markdown modal (--modal navigator | human | all | tags):
          navigator (DEFAULT) = only the NAVIGATOR's human accounts (#prog-navigator ∩ #prog-human — the
                            Navigator's `🗣️ For the human` child, or an older socket carrying both tags);
                            if a program has no Navigator account yet, it says so and shows every human
                            account for that program instead — never an empty modal
          human           = every `🗣️ For the human` account (#prog-human) with its ancestry as context
          all             = a raw GLIMPSE of the whole program root (Anchor Dock allowed, descend all)
          tags            = the #prog-* family slice (or whatever --tags names) — the pre-2026-09-21 view
        navigator / human / tags render CHRONOLOGICALLY (created, ascending — the order the program ran;
        Dan's ruling, Manager-Session-035); `all` stays in document order (a raw outline dump).
  * OpenCode (the background service, default http://127.0.0.1:4096; client: oc_client.py):
      - session tree (parentID => workers), /api/session/active (idle|busy)
      - last N bytes of message TEXT only (no tool payloads) per session

Usage:
    oc.sh view                                  # server-wide running sessions, one line each; no histories or modal
    oc.sh view --running                        # same; --verify-programs optionally verifies small program roots
    python oc_view.py "[ap:PROG]"                 # COMPACT (default, ~5-15 KB): state + pointers + recent message lines + modal
    python oc_view.py "[ap:PROG]" --full          # the old large boom: a 5000-byte tail for EVERY session, seats included
    python oc_view.py "[ap:PROG]" --lines 20      # compact, with the first line of each conductor's last 20 messages
    python oc_view.py "[ap:A]" "[ap:B]" "[ap:C]"   # several programs: section break each; one chronological modal
    python oc_view.py "[ap:PROG]" --modal human      # every human account, not just the Navigator's
    python oc_view.py "[ap:PROG]" --no-modal
    python oc_view.py --title "Onboarding"        # any sessions whose title contains this (repeatable)
    python oc_view.py --sid ses_abc123            # explicit OpenCode session id (repeatable)
    python oc_view.py --recent 5                  # the 5 most recently updated top-level sessions
    python oc_view.py "[ap:PROG]" --modal all         # everything under the program root, raw
    python oc_view.py "[ap:PROG]" --tags prog-navigator prog-report   # a tag subset (implies --modal tags)
    python oc_view.py "[ap:PROG]" --bytes 3000 --tab BOOM
    python oc_view.py "[ap:PROG]" --workers current   # + one lean line for the Conductor's current worker (sid8 for oc_peek)
    python oc_view.py "[ap:PROG]" --workers all       # … for every worker · --workers 3 = the 3 most recent

Compact mode for explicit selectors (default since Manager-Session-133; Dan: the boom must be usable, not 100 KB+):
    ConductorState's key fields in full (stage, pending_halt, next_step, last_decision, cost_so_far), the
    registry, the Ledger's item count and how many are still open, POINTERS (handle + title, and the parent
    that says who wrote it) to the newest Conductor Report and the 6 newest-created 'For the human' accounts,
    the FIRST LINE of each conductor's last --lines messages (user messages too, so a steer shows), and the
    program's seats/helpers as one line each for the busy ones and the 3 most recent (the rest counted).
    Read what the pointers name with node.read; read a session with oc_peek.py.

Options:
    --running        server-wide active sessions (also the bare-command default); no histories or modal
    --verify-programs  running only: optional bounded small-root registry/name verification
    --full           the old output: a --bytes tail per session, every seat and helper included
    --lines N        compact: messages per conductor, first line each (default 10)
    --bytes N        --full: tail budget per session, message text only (default 5000)
    --tab NAME       target tab for the modal push (default BOOM, the dedicated boom tab)
    --modal MODE     navigator (default) | human | all | tags — what the modal shows (see above)
    --tags T [T...]  tag families for --modal tags (default: prog); giving --tags implies --modal tags
    --workers W      current | all | N — beneath each session block, one line per selected worker (child session):
                     `sid8 (ses_ + 8 hex) · agent · title · busy|idle · last activity`. Lean by design: full turn bodies are oc_peek.py's job
    --no-modal       skip the modal push
    --no-workflowy   skip Workflowy entirely (OpenCode-only view)
    --show-tools     include one-line tool-call markers in the tails

Env:
    OPENCODE_BASE                  default http://127.0.0.1:4096
    OPENCODE_PASSWORD              the service password; else read from WSL ~/.config/opencode/service.json
    WORKFLOWY_MCP_URL              default http://<dial-host>:8766/mcp
    WORKFLOWY_MCP_HTTP_DIAL_HOST   default 127.0.0.1 on Windows; from WSL, the host in
                                   ~/.config/opencode/opencode.json (the Windows gateway)
    WORKFLOWY_BROKER_TOKEN         bearer token; else WORKFLOWY_BROKER_TOKEN_FILE; else
                                   %LOCALAPPDATA%/workflowy-mcp/broker_token (from WSL through /mnt/c)

The output is meant to be read by the human AND the agent together. Header facts
(session number, idle/busy, pending_halt, handoff) come from structured state; the
tails are the conversation; the modal carries the Navigator accounts / reports / decisions.
Observation only: this script never sends a message to any session.
"""
from __future__ import annotations

import argparse
import asyncio
import glob
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

for _stream in (sys.stdout, sys.stderr):  # Windows consoles default to cp1252; the tails are UTF-8 prose
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from oc_client import (  # noqa: E402  — the one OpenCode client
    OPENCODE_BASE,
    msg_text,
    msg_tools,
    msg_type,
    oc_get,
    oc_messages,
    oc_sessions,
    oc_status,
    who,
)

AP_RE = re.compile(r"\[ap:([A-Za-z0-9]+)\]")
RULE = "=" * 96
THIN = "-" * 96


# ----------------------------------------------------------------------------- OpenCode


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


# @beacon[
#   id=auto-beacon@tail_text-4hb1,
#   role=tail_text,
#   slice_labels=opc-basic,
#   kind=ast,
# ]
def tail_text(sid: str, budget: int, show_tools: bool) -> tuple[list[str], int]:
    """Return (lines, total_messages): the most recent message TEXT up to `budget` bytes, oldest first."""
    msgs = oc_messages(sid)
    chunks: list[str] = []
    used = 0
    for m in reversed(msgs):
        if msg_type(m) not in ("user", "assistant", "synthetic", "shell", "compaction"):
            continue
        text = msg_text(m).strip()
        tools = msg_tools(m) if show_tools else []
        if not text and not tools:
            continue
        block_lines = [f"[{who(m)}]"]
        for t in tools:
            block_lines.append(f"  · tool {t['name']} [{t['status']}]")
        if text:
            block_lines.append(text)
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


def _token_candidates() -> list[str]:
    """Where the daemon's broker_token may be, in order. The daemon runs on Windows; from WSL its
    %LOCALAPPDATA% is reached through /mnt/c (the same lookup as _oc_wsl_env.sh)."""
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA")
        return [os.path.join(base, "workflowy-mcp", "broker_token")] if base else []
    found = [os.path.expanduser("~/.local/share/workflowy-mcp/broker_token")]
    found += sorted(glob.glob("/mnt/c/Users/*/AppData/Local/workflowy-mcp/broker_token"))
    return found


def _token() -> str | None:
    tok = os.environ.get("WORKFLOWY_BROKER_TOKEN")
    if tok:
        return tok.strip()
    explicit = os.environ.get("WORKFLOWY_BROKER_TOKEN_FILE")
    for path in [explicit] if explicit else _token_candidates():
        if path and os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                return f.read().strip()
    return None


def _dial_host() -> str:
    """The Workflowy daemon's host. On Windows it is local. From WSL, 127.0.0.1 is WSL itself, so the host
    comes from OpenCode's own MCP config, the address every agent's Workflowy tools already use."""
    host = os.environ.get("WORKFLOWY_MCP_HTTP_DIAL_HOST")
    if host:
        return host
    if sys.platform != "win32":
        try:
            with open(os.path.expanduser("~/.config/opencode/opencode.json"), encoding="utf-8") as f:
                cfg = json.load(f)
            url = cfg.get("mcp", {}).get("servers", {}).get("workflowy", {}).get("url", "")
            parsed = urllib.parse.urlparse(url).hostname
            if parsed:
                return parsed
        except (OSError, ValueError, AttributeError):
            pass
    return "127.0.0.1"


def _mcp_url() -> str:
    explicit = os.environ.get("WORKFLOWY_MCP_URL")
    if explicit:
        return explicit
    host = _dial_host()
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


def _is_forbidden_parameter(txt: str) -> bool:
    """True when a tool-result text is the registry's forbidden_parameter envelope.

    The read-guard opt-out (``max_lines: 0``) trips this on a daemon that
    predates the parameter; callers retry the read without it.
    """
    try:
        j = json.loads(txt)
    except (TypeError, ValueError):
        return False
    err = j.get("error") if isinstance(j, dict) else None
    return isinstance(err, dict) and err.get("code") == "forbidden_parameter"


# @beacon[
#   id=auto-beacon@Workflowy-f9wv,
#   role=Workflowy,
#   slice_labels=opc-basic,
#   kind=ast,
# ]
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

    async def read_note_text(self, handle: str) -> str:
        """One exact whole-note node.read.

        Passes the server's read-guard opt-out (``max_lines: 0``, the guarded
        read's whole-note escape) so the note comes back byte-exact even when
        the daemon clamps long notes; on a daemon that predates the flag the
        opt-out is rejected with ``forbidden_parameter`` and the read is
        retried without it, so this is safe on both sides of the rollout.
        """
        plain: dict = {"node_handle": handle}
        txt = await self.call("node", "read", {**plain, "max_lines": 0})
        if _is_forbidden_parameter(txt):
            txt = await self.call("node", "read", plain)
        return txt

    async def read_note(self, handle: str) -> tuple[str, str]:
        """(name_line, note_body) of one node."""
        txt = await self.read_note_text(handle)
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
            # Heading ids are SHORT by default ([ap:0M6VP8]): 8-hex, lengthened
            # just enough to be unique; full_uuids renders print the full 36.
            # Accept 8-36 hex (never 8-only literals), pass back as a handle.
            m = re.match(r"^##\s+\[([0-9a-f-]{8,36})\]\s+(.*)$", line)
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


def summarize_state(note: str, width: int = 160) -> list[str]:
    """Compact ConductorState header lines from whatever YAML/Markdown is in the note."""
    lines: list[str] = []
    for k in ("version", "stage", "pending_halt", "next_step", "last_decision", "cost_so_far", "stage_configuration"):
        m = re.search(rf"^\s*{k}\s*:\s*(.+?)\s*$", note, flags=re.M)
        if m:
            bare = m.group(1).split("#", 1)[0].strip().strip('"')
            if bare not in ("", "null", "~", "[]"):
                lines.append(f"{k}: {m.group(1)[:width]}")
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


_HEAD_RE = re.compile(r"^(#+)\s+\[([0-9a-f-]{8,36})\]\s+(.*)$")


def _clean_title(t: str, width: int = 110) -> str:
    """A heading's title without its trailing metrics and #tags, cropped."""
    t = re.split(r"\s+▸", t, maxsplit=1)[0]
    t = re.sub(r"(\s+#[^\s#]+)+\s*$", "", t).strip()
    return t if len(t) <= width else t[: width - 1] + "…"


def _handle_of(short: str, title: str) -> str:
    m = AP_RE.search(title)
    return f"[ap:{m.group(1)}]" if m and title.startswith("[ap:") else short


async def newest_tagged(wf: Workflowy, program: str, tag: str, n: int, want: str, exclude: str = "") -> list[str]:
    """The n newest-created nodes tagged `tag` under the program root, newest first, as pointer lines:
    handle · title  ← parent title (which says who wrote it: a DECISION is the conductor's, a RESULT a worker's).
    `want` filters the heading titles (e.g. 'For the human'); ancestors in the render are context only."""
    txt = await wf.call("lightning_rod", "render_tags", {
        "root_handle": program, "tags": [tag], "postfix_policy": "slice", "match_scope": "name",
        "descend_policy": "all", "headings_only": True, "recent": f"last {n}", "recent_by": "created",
        "sort_by": "created", "sort_direction": "desc",
    })
    out: list[str] = []
    stack: dict[int, str] = {}
    for line in txt.splitlines():
        m = _HEAD_RE.match(line)
        if not m:
            continue
        level, short, title = len(m.group(1)), m.group(2), m.group(3)
        stack[level] = title
        if want.lower() in title.lower() and not (exclude and exclude.lower() in title.lower()):
            parent = _clean_title(stack.get(level - 1, ""), 70) if level > 2 else ""   # level 1 is the program root itself
            bare = re.sub(r"^\[ap:[A-Z0-9]+\]\s*", "", title)
            out.append(f"{_handle_of(short, title)} · {_clean_title(bare)}" + (f"  ← {parent}" if parent else ""))
    return [html.unescape(o) for o in out]


def ledger_open_count(note: str) -> tuple[int, int]:
    """(items, still-open items): table rows `| L-n |` (or CF-n) with no line of their own in `## Curation`,
    the held ones counted as open (a hold is a written fate, but still waiting)."""
    ids = re.findall(r"^\|\s*((?:L|CF)-\d+)\s*\|", note, flags=re.M)
    cur = note.split("## Curation", 1)[1] if "## Curation" in note else ""
    fated: dict[str, str] = {}
    for m in re.finditer(r"^-\s*((?:L|CF)-\d+.*)$", cur, flags=re.M):
        head, _, rest = m.group(1).partition("·")
        rest = rest.lower()
        # any written fate counts (older Ledgers say 'closed at curation', 'resolved'); one line may name several items
        # ('CF-01, CF-03 · curated · …'); the LAST line for an item wins
        fate = "hold" if re.search(r"·\s*hold\b", "·" + rest) else ("re-opened" if "re-opened" in rest else "fated")
        for item in re.findall(r"(?:L|CF)-\d+", head):
            fated[item] = fate
    still = [i for i in dict.fromkeys(ids) if fated.get(i) in (None, "hold", "re-opened")]
    return len(dict.fromkeys(ids)), len(still)


def recent_lines(sid: str, n: int, width: int) -> tuple[list[str], int]:
    """The first line of each of the n most recent text messages (assistant AND user, so a steer shows), oldest first."""
    msgs = oc_messages(sid)
    out: list[str] = []
    for m in reversed(msgs):
        if msg_type(m) not in ("user", "assistant"):
            continue
        text = msg_text(m)
        first = next((l.strip() for l in text.splitlines() if l.strip()), "")
        if not first:
            continue
        tag = "user" if msg_type(m) == "user" else "asst"
        first = first if len(first) <= width else first[: width - 1] + "…"
        out.append(f"[{tag}] {first}")
        if len(out) >= n:
            break
    out.reverse()
    return out, len(msgs)


# ----------------------------------------------------------------------------- main


# @beacon[
#   id=auto-beacon@load_program-f5h2,
#   role=load_program,
#   slice_labels=opc-basic,
#   kind=ast,
# ]
async def load_program(wf: Workflowy, program: str, compact: bool = False) -> dict[str, Any]:
    """Registry + ConductorState for one program root (+ in compact mode the pointers). Never pushes the modal."""
    info: dict[str, Any] = {
        "handle": program,
        "ap_core": (AP_RE.search(program).group(1) if AP_RE.search(program) else None),
        "root_name": "",
        "registry": [],
        "state_lines": [],
        "pointers": [],
        "error": "",
    }
    try:
        root_name, root_note = await wf.read_note(program)
        info["root_name"] = root_name
        pi = extract_yaml_block(root_note, "program_interface")
        if pi:
            iface = pi.get("program_interface") or {}
            info["registry"] = iface.get("sessions") or []
            seed = iface.get("seed")
            seal = iface.get("seal")
            info["state_lines"].append(
                f"interface: seeded_by={iface.get('seeded_by')!s} "
                f"seed={'none' if not seed else seed.get('state', '?') if isinstance(seed, dict) else seed} "
                f"seal={'none' if not seal else seal}"
            )
        else:
            info["state_lines"].append(
                "interface: (no program_interface block in root note — legacy program or not seeded)"
            )
        # A QUICK PROGRAM ([ap:XUWU84]) keeps its configuration and its one state in the root note: no ConductorState,
        # no Ledger. Its policy and quick_state are the header.
        qb = extract_yaml_block(root_note, "policy") or {}
        qpol = qb.get("policy") if isinstance(qb.get("policy"), dict) else None
        quick = bool(qpol) and str(qpol.get("profile") or "").strip() == "quick"
        if quick:
            qs = qb.get("quick_state") if isinstance(qb.get("quick_state"), dict) else {}
            info["state_lines"].append(
                f"QUICK PROGRAM: route={qpol.get('route')} · job={qpol.get('job')} · worker={qpol.get('worker')} · "
                f"map={qpol.get('map')} · continuations={qpol.get('continuations')}"
                + (f" · fork_from={qpol.get('fork_from')}" if qpol.get("fork_from") else ""))
            width = 400 if compact else 200
            for k in ("state", "worker_sessions", "result", "question", "record", "updated"):
                v = qs.get(k)
                if v not in (None, "", [], "null"):
                    info["state_lines"].append(f"  {k}: {str(v)[:width]}")
        try:
            kids = [] if quick else await wf.children(program)
            cs = next((k for k in kids if "conductorstate" in (k.get("name") or "").lower()), None)
            if cs:
                _, cs_note = await wf.read_note(cs["uuid"])
                info["state_lines"].append(f"ConductorState: {cs['name'][:100]}")
                info["state_lines"].extend("  " + l for l in summarize_state(cs_note, 400 if compact else 160))
            elif not quick:
                info["state_lines"].append("ConductorState: not found among direct children")
            if compact:
                led = next((k for k in kids if "ledger" in (k.get("name") or "").lower()), None)
                if led:
                    _, led_note = await wf.read_note(led["uuid"])
                    total, still = ledger_open_count(led_note)
                    info["pointers"].append(f"Ledger {_handle_of(led['uuid'][:8], led.get('name') or '')}: "
                                            f"{total} items, {still} still open (no fate yet, or on hold)")
        except Exception as e:  # noqa: BLE001
            info["state_lines"].append(f"ConductorState: lookup failed ({str(e)[:120]})")
        if compact:
            for tag, want, excl, n, label in (("prog-report", "Conductor Report", "For the human", 1, "newest Conductor Report"),
                                              ("prog-human", "For the human", "", 6, "newest 'For the human' accounts (newest first)")):
                try:
                    rows = await newest_tagged(wf, program, tag, n, want, excl)
                    info["pointers"].append(f"{label}:" + ("" if rows else " none"))
                    info["pointers"].extend("  " + r for r in rows)
                except Exception as e:  # noqa: BLE001
                    info["pointers"].append(f"{label}: lookup failed ({str(e)[:120]})")
    except Exception as e:  # noqa: BLE001
        info["error"] = str(e)[:200]
    return info


CHRONO = {"sort_by": "created", "sort_direction": "asc"}   # Dan, Manager-Session-035: the order the program ran


def _nav_lens(handle: str) -> dict:
    """The Navigator's human accounts under one program root: #prog-navigator ∩ #prog-human.

    Catches both forms: the Navigator's `🗣️ For the human` CHILD (pulled into the prog-navigator side by the
    socket's `--expand`, verified 2026-09-22 on the DECISION → 🗣️ child shape) and an older Navigator socket
    that carries both tags itself."""
    return {
        "kind": "merge", "operation": "intersection",
        "inputs": [
            {"kind": "tags", "root_handle": handle, "tags": ["prog-navigator"]},
            {"kind": "tags", "root_handle": handle, "tags": ["prog-human"]},
        ],
    }


def _human_lens(handle: str) -> dict:
    return {"kind": "tags", "root_handle": handle, "tags": ["prog-human"]}


async def _lens(wf: Workflowy, lens: dict, *, push: bool, tab: str) -> dict:
    """slice_group.render one lens, chronologically. push=False = a headings-only probe (nothing pushed)."""
    params: dict[str, Any] = {"lens": lens, "as_markdown": False, **CHRONO}
    if push:
        params.update({"push_to_modal": True, "target_tab": tab})
    else:
        params["headings_only"] = True
    txt = await wf.call("slice_group", "render", params)
    try:
        j = json.loads(txt)
    except json.JSONDecodeError:
        return {"raw": txt}
    if isinstance(j, dict) and j.get("success") is False:
        raise RuntimeError(json.dumps(j.get("error") or j)[:300])
    return j if isinstance(j, dict) else {"raw": txt}


# @beacon[
#   id=auto-beacon@push_modal-sozh,
#   role=push_modal,
#   slice_labels=opc-basic,
#   kind=ast,
# ]
async def push_modal(wf: Workflowy, handles: list[str], tags: list[str], tab: str, mode: str = "navigator") -> str:
    """One modal push. navigator / human / tags render CHRONOLOGICALLY (created, ascending); `all` stays in
    document order.

    mode='navigator' (default): only the Navigator's human accounts ([ap:SO7YTU]; #prog-navigator ∩ #prog-human).
        Each program is probed first (headings-only, nothing pushed); a program with NO Navigator account yet
        falls back to all its human accounts, and the returned note says so — the modal is never empty.
    mode='human': the program's human view — every `🗣️ For the human` node (#prog-human,
        [ap:ZLKE2H] §Where it lives) rendered as a slice at the program root, so each account arrives
        with its full ancestry (unit → implementation → RESULT → 🗣️) as context.
    mode='all': a raw GLIMPSE of the whole program root — the root is an Anchor Dock, so allow_anchor_dock,
        and descend_policy='all' so nested local Docks (Working notes, Implementation, Audit) are entered.
    mode='tags': the tag-family slice (default family `prog`) — the pre-2026-09-21 view.
    """
    if mode == "navigator":
        with_nav: list[str] = []
        without: list[str] = []
        for h in handles:
            probe = await _lens(wf, _nav_lens(h), push=False, tab=tab)
            (without if probe.get("empty_selection") else with_nav).append(h)
        inputs = [_nav_lens(h) for h in with_nav] + [_human_lens(h) for h in without]
        lens = inputs[0] if len(inputs) == 1 else {"kind": "merge", "operation": "union", "inputs": inputs}
        await _lens(wf, lens, push=True, tab=tab)
        if not with_nav:
            who = handles[0] if len(handles) == 1 else f"any of {len(handles)} programs"
            return (f"modal ← ⚠️ NO NAVIGATOR ACCOUNT YET under {who} — showing EVERY human account instead "
                    f"(#prog-human, chronological) → tab '{tab}'")
        note = f"modal ← NAVIGATOR accounts under {', '.join(with_nav)} (chronological) → tab '{tab}'"
        if without:
            note += (f"\n        ⚠️ no Navigator account yet under {', '.join(without)} — "
                     f"its human accounts are shown instead")
        return note
    if mode == "human":
        tags = ["prog-human"]
    if mode == "all":
        if len(handles) == 1:
            await wf.call(
                "glimpse", "run",
                {
                    "root_handle": handles[0], "allow_anchor_dock": True, "descend_policy": "all",
                    "sort_by": "none", "push_to_modal": True, "target_tab": tab,
                },
            )
            return f"modal ← EVERYTHING under {handles[0]} (raw GLIMPSE, Docks descended, document order) → tab '{tab}'"
        lens = {
            "kind": "merge",
            "operation": "union",
            "inputs": [{"kind": "subtree", "root_handle": h} for h in handles],
        }
        await wf.call(
            "slice_group", "render",
            {"lens": lens, "sort_by": "none", "push_to_modal": True, "target_tab": tab},
        )
        shown = ", ".join(handles)
        return f"modal ← EVERYTHING under {len(handles)} programs (subtree union, document order) → tab '{tab}' [{shown}]"
    label = "HUMAN VIEW" if mode == "human" else "tags"
    if len(handles) == 1:
        await wf.call(
            "lightning_rod", "render_tags",
            {
                "root_handle": handles[0], "tags": tags, "postfix_policy": "slice",
                **CHRONO,
                "push_to_modal": True, "target_tab": tab,
            },
        )
        return f"modal ← {label} {tags} under {handles[0]} (chronological) → tab '{tab}'"
    lens = {
        "kind": "merge",
        "operation": "union",
        "inputs": [{"kind": "tags", "root_handle": h, "tags": tags} for h in handles],
    }
    await _lens(wf, lens, push=True, tab=tab)
    shown = ", ".join(handles)
    return f"modal ← {label} union {tags} under {len(handles)} programs (chronological) → tab '{tab}' [{shown}]"


# @beacon[
#   id=auto-beacon@run-sa68,
#   role=run,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The boom: bare/--running routes to a lean server-wide inventory; explicit selectors retain program state, message lines and modal.,
# ]
async def run(args: argparse.Namespace) -> int:
    if getattr(args, "running", False):
        from oc_running import run_running
        return await run_running(no_workflowy=args.no_workflowy, verify_programs=getattr(args, "verify_programs", False))
    programs: list[str] = list(args.program or [])
    modal_note = ""
    workflowy_err = ""
    program_infos: list[dict[str, Any]] = []

    if programs and not args.no_workflowy:
        try:
            async with Workflowy() as wf:
                for handle in programs:
                    program_infos.append(await load_program(wf, handle, compact=not args.full))
                if not args.no_modal:
                    ok_handles = [p["handle"] for p in program_infos if not p.get("error")]
                    if ok_handles:
                        try:
                            modal_note = await push_modal(wf, ok_handles, args.tags or ["prog"], args.tab, args.modal)
                        except Exception as e:  # noqa: BLE001
                            modal_note = f"modal push FAILED: {str(e)[:200]}"
                    else:
                        modal_note = "modal skipped: no program root readable"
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

    def emit_seats_compact(rows: list[tuple[str, dict]]) -> None:
        """Compact mode: the program's lead seats and helpers (top-level sessions titled with its AP-ID). Busy ones and
        the 3 most recent get one line plus the first line of their last message; the rest are only counted."""
        if not rows:
            return
        rows = sorted(rows, key=lambda r: (r[1].get("time") or {}).get("updated", 0), reverse=True)
        busy = [r for r in rows if st_of(r[0], r[1].get("time") or {}) not in ("idle", "idle?")]
        shown = busy + [r for r in rows if r not in busy][: max(0, 3 - len(busy)) if busy else 3]
        print()
        print(f"▶ seats and helpers: {len(rows)} sessions, {len(busy)} busy (showing busy + the most recent)")
        for sid, s in shown:
            t = s.get("time") or {}
            title = (s.get("title") or "").split("▸", 1)[-1].strip()[:60]
            print(f"  · {sid[:16]} · {st_of(sid, t):6} · {ago(t.get('updated')):>8} · {title}")
            try:
                last, _ = recent_lines(sid, 1, 300)
                if last:
                    print(f"      {last[-1]}")
            except Exception:  # noqa: BLE001
                pass
        rest = len(rows) - len(shown)
        if rest > 0:
            print(f"  … {rest} older, all idle (--full for every tail; oc.sh peek --sid ‹sid› to read one)")

    def emit_session(sid: str, s: dict, why: str, n_lines: int | None = None) -> None:
        t = s.get("time") or {}
        st = st_of(sid, t)
        workers = kids_of.get(sid, [])
        live_workers = [w for w in workers if st_of(w["id"], w.get("time") or {}) not in ("idle", "idle?")]
        print()
        print(f"▶ {s.get('title') or '(untitled)'}")
        print(f"  sid={sid}  status={st}  updated={ago(t.get('updated'))}  created={ago(t.get('created'))}  [{why}]")
        if workers:
            print(f"  workers: {len(workers)} total, {len(live_workers)} live")
            newest_first = sorted(workers, key=lambda w: (w.get("time") or {}).get("updated", 0), reverse=True)
            if args.workers:
                # --workers current|all|N: one lean line per selected worker — sid8 · agent · title · busy|idle · last activity
                if args.workers == "all":
                    chosen = newest_first
                elif args.workers == "current":
                    live_sorted = [w for w in newest_first if w in live_workers]
                    chosen = [live_sorted[0] if live_sorted else newest_first[0]]
                else:
                    try:
                        chosen = newest_first[: max(0, int(args.workers))]
                    except ValueError:
                        chosen = newest_first
                        print(f"    (note: --workers expects current | all | N, got '{args.workers}'; showing all)")
                for w in chosen:
                    wt = w.get("time") or {}
                    print(f"    · {w['id'][:12]} · {w.get('agent') or '?'} · {(w.get('title') or '')[:60]} · "
                          f"{st_of(w['id'], wt)} · {ago(wt.get('updated'))}")
                print(f"    (peek one: oc.sh peek --sid {chosen[0]['id'][:12]} --turns 3)" if chosen else "")
            else:
                for w in newest_first[:6]:
                    wt = w.get("time") or {}
                    print(f"    · {st_of(w['id'], wt):6} {ago(wt.get('updated')):>8}  {(w.get('title') or '')[:70]}")
        if live_workers:
            print("  ⇒ busy beneath a worker: the conductor is not waiting on you right now.")
        elif st == "idle":
            print("  ⇒ idle; read the tail — a question means it's waiting on you, a resume sentence means open the next session.")
        print(THIN)
        if not args.full:
            try:
                lines, total = recent_lines(sid, n_lines or args.lines, 220)
                print(f"  first line of the last {len(lines)} messages (of {total}; --full for the {args.bytes}-byte tail):")
                for l in lines:
                    print(f"    {l}")
            except Exception as e:  # noqa: BLE001
                print(f"  messages unavailable: {e}")
            return
        try:
            chunks, total = tail_text(sid, args.bytes, args.show_tools)
            print(f"  tail: last ≤{args.bytes} bytes of text parts (of {total} messages)")
            print()
            for c in chunks:
                print(c)
                print()
        except Exception as e:  # noqa: BLE001
            print(f"  tail unavailable: {e}")

    def emit_registry(registry: list[dict]) -> None:
        if not registry:
            return
        print(f"registry ({len(registry)} sessions):")
        for row in registry:
            sid = row.get("opencode_session_id")
            live = "live" if sid in by_id else ("deleted/absent" if sid else "unbound")
            print(f"  -{int(row.get('number', 0)):03d} {row.get('entry_action', '?'):7} state={row.get('state', '?'):10} "
                  f"human_present={row.get('human_present')!s:5} sid={sid or 'null'} [{live}] report={row.get('report') or 'null'}")

    extra_sids: dict[str, str] = {}

    def claim_extra(s: dict, why: str, allow_child: bool = False) -> None:
        if s and (allow_child or not s.get("parentID")) and s.get("id") not in extra_sids:
            extra_sids[s["id"]] = why

    for sub in args.title or []:
        for s in sessions:
            if sub.lower() in (s.get("title") or "").lower():
                claim_extra(s, f"title contains '{sub}'")
    for sid in args.sid or []:
        # an explicit --sid selects ANY session, a worker (child) included; resolved by the shared, typo-tolerant
        # resolver (exact · unique prefix · a near miss corrected; Manager-Session-110)
        from oc_common import resolve_session_id
        try:
            claim_extra(resolve_session_id(sid, sessions), "explicit --sid", allow_child=True)
        except SystemExit as e:
            print(f"  (note: --sid {sid}: {str(e).strip()})")
    if args.recent:
        tops = sorted((s for s in sessions if not s.get("parentID")),
                      key=lambda s: (s.get("time") or {}).get("updated", 0), reverse=True)
        for s in tops[: args.recent]:
            claim_extra(s, "recent")

    claimed_by_program: set[str] = set()
    for info in program_infos:
        for row in info.get("registry") or []:
            sid = row.get("opencode_session_id")
            if sid:
                claimed_by_program.add(sid)
        core = info.get("ap_core")
        if core:
            for s in sessions:
                if (s.get("title") or "").startswith(f"[ap:{core}]"):
                    claimed_by_program.add(s["id"])

    n_top = len([s for s in sessions if not s.get("parentID")])
    banner = "ONE BOOM" if len(programs) <= 1 else f"ONE BOOM × {len(programs)} PROGRAMS"
    if programs:
        banner += " · " + " · ".join(programs)
    print(RULE)
    print(banner)
    print(f"OpenCode {OPENCODE_BASE}: {len(sessions)} sessions total, {n_top} top-level"
          + ("" if status_ok else "  (status endpoint unavailable — using recency)"))
    if workflowy_err:
        print(workflowy_err)
    if modal_note:
        print(modal_note)
    print(RULE)

    any_session = False
    for i, info in enumerate(program_infos):
        if i:
            print()
            print(RULE)
        print(f"PROGRAM {info['handle']}")
        if info.get("root_name"):
            print(info["root_name"][:140])
        if info.get("error"):
            print(f"Workflowy: {info['error']}")
        for l in info.get("state_lines") or []:
            print(l)
        emit_registry(info.get("registry") or [])
        if info.get("pointers"):
            print(THIN)
            for l in info["pointers"]:
                print(l)
        print(THIN)

        seen: set[str] = set()
        reg_live = [r for r in (info.get("registry") or []) if r.get("opencode_session_id") in by_id]
        newest_reg = reg_live[-1].get("opencode_session_id") if reg_live else None
        for row in info.get("registry") or []:
            sid = row.get("opencode_session_id")
            if sid and sid in by_id and sid not in seen:
                seen.add(sid)
                any_session = True
                # compact: the newest conductor session gets --lines; earlier (handed-off) ones only their last 2
                emit_session(sid, by_id[sid], f"registry #{row.get('number')}",
                             None if (args.full or sid == newest_reg) else 2)
        core = info.get("ap_core")
        seats: list[tuple[str, dict]] = []
        if core:
            for s in sessions:
                sid = s.get("id")
                if sid and sid not in seen and not s.get("parentID") and (s.get("title") or "").startswith(f"[ap:{core}]"):
                    seen.add(sid)
                    any_session = True
                    if args.full:
                        emit_session(sid, s, "title matches program AP-ID")
                    else:
                        seats.append((sid, s))
        emit_seats_compact(seats)
        if not seen and not info.get("error"):
            print("No OpenCode sessions matched this program's registry or title.")
        print(RULE)

    extras = [(sid, why) for sid, why in extra_sids.items() if sid not in claimed_by_program]
    if extras:
        if program_infos:
            print()
            print(RULE)
        print("OTHER SESSIONS (--title / --sid / --recent)")
        print(THIN)
        for sid, why in extras:
            any_session = True
            emit_session(sid, by_id[sid], why)
        print(RULE)

    if not program_infos and not extras:
        print("No sessions selected. Give a program handle, or --title / --sid / --recent.")
        return 0
    if program_infos and not any_session and not extras:
        return 0
    return 0


def main(argv: list[str] | None = None) -> None:
    argv = list(sys.argv[1:] if argv is None else argv)
    ap = argparse.ArgumentParser(description="one boom: running sessions, or selected program state + session tails + modal push")
    ap.add_argument("--running", action="store_true", help="server-wide one-line active-session inventory (also the bare-command default); no histories or modal")
    ap.add_argument("--verify-programs", action="store_true", help="running mode only: optional size/count/time-bounded Workflowy registry/name verification")
    ap.add_argument("program", nargs="*", help="program root handle(s), e.g. [ap:K7M2QF] — several = sectioned boom, one chronological modal")
    ap.add_argument("--title", action="append", help="select sessions whose title contains this (repeatable)")
    ap.add_argument("--sid", action="append", help="select an explicit OpenCode session id (repeatable)")
    # --r was the unambiguous abbreviation for --recent before --running existed.
    ap.add_argument("--recent", "--r", type=int, default=0, help="also select the N most recently updated top-level sessions")
    ap.add_argument("--bytes", type=int, default=5000, help="--full only: tail budget per session (default 5000)")
    ap.add_argument("--full", action="store_true",
                    help="the old, large boom: a --bytes tail for EVERY session, every seat and helper included (often 100 KB+). "
                         "Default is compact (~5-15 KB): ConductorState, Ledger count, pointers to the newest Conductor Report and "
                         "'For the human' accounts, the first line of each conductor's last --lines messages, busy + recent seats")
    ap.add_argument("--lines", type=int, default=10, help="compact mode: how many recent messages per conductor (first line each; default 10)")
    ap.add_argument("--tab", default="BOOM", help="target tab for the modal push (default BOOM, the dedicated boom tab)")
    ap.add_argument("--modal", choices=["navigator", "human", "all", "tags"], default="navigator",
                    help="what the modal shows: navigator (default; only the Navigator's human accounts — falls back to every human account, with a notice, when there is none yet) | human (every 🗣️ For the human node, #prog-human) | all (raw GLIMPSE of the program root, Docks descended) | tags (the --tags family slice). All but `all` are chronological (created, ascending)")
    ap.add_argument("--tags", nargs="+", default=None, help="tag families for --modal tags (default: prog); giving --tags implies --modal tags")
    ap.add_argument("--workers", metavar="current|all|N", default=None,
                    help="one lean line per selected worker (child session) beneath each session block: sid8 · agent · title · busy|idle · last activity")
    ap.add_argument("--no-modal", action="store_true")
    ap.add_argument("--no-workflowy", action="store_true")
    ap.add_argument("--show-tools", action="store_true")
    args = ap.parse_args(argv)
    if args.tags and args.modal in ("navigator", "human"):
        args.modal = "tags"
    selected = bool(args.program or args.title or args.sid or args.recent)
    if args.running and selected:
        ap.error("--running cannot be combined with program / --title / --sid / --recent selectors")
    args.running = args.running or not selected
    if args.verify_programs and (not args.running or args.no_workflowy):
        ap.error("--verify-programs requires running mode and cannot be combined with --no-workflowy")
    if args.running:
        allowed_flags = {"--running", "--verify-programs", "--no-workflowy", "--no-modal"}
        if any(arg not in allowed_flags for arg in argv):
            ap.error("running mode has no detail/modal options; give an explicit program/title/sid/recent selector for those")
    sys.exit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
