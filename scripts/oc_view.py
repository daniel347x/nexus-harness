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
  * Claude Code (the local headless host on Dan's Max subscription; oc_claude_view.py), in the same shapes:
      - every host record as a session (`cc-…`; program/socket/conductor links from its launch labels), its live
        status from the host (busy · bg-wait = waiting on background tasks · starting · recovering · unknown)
      - message histories from each session's native Claude Code transcript

Usage:
    oc.sh view                                  # NOW: every program and Manager job active in the last 48 h, one line
                                                #   each: running, then halted/stuck (needs you), then the newest finished
    oc.sh view --since 6h                       # NOW over another window (90m, 6h, 2d)
    oc.sh view --usage --since 6h               # recorded burn by program and provider, no model or agent
    oc.sh view -v                               # NOW, rich: per running/needs-you program the 📇 card, the current
                                                #   Conductor's newest five messages (its newest round whole) + latest
                                                #   tool call, the previous Conductor's closing turn, busy sessions and
                                                #   the standing account (oc_view_now, oc_view_summary; --summary-model
                                                #   MODEL[:EFFORT], --research-agent AGENT, --all)
    oc.sh view -v --since 1h --no-summary       # the check-in: the same blocks for every program active in the last
                                                #   hour without the account: no model call, no agent, nothing written
    oc.sh view "[ap:PROG]" -v                   # the same rich block for one program, whatever its age: its
                                                #   standing account (one verbose boom: under ~300K tokens the writer
                                                #   reads the whole program; over it a gatherer selects; deltas keep
                                                #   big programs cheap; no writer prompt ever exceeds 700K)
    oc.sh view "[ap:PROG]" -v --hint-file - --wait 3000 <<'EOF'  # a question about one program, on stdin (quoted
    Why did unit 3 change its approach, and what does the code do now?  #   heredoc): every question is answered in
    EOF                                         #   tool mode by agents with tools, about 15 minutes (more with
                                                #   asks): a gatherer (--research-agent, else the boom_gatherers ladder
                                                #   on [ap:UM3CSW]) always first, then one answering agent
                                                #   (--answer-agent, else the boom_answerers ladder on [ap:UM3CSW]) that
                                                #   may look things up and ask the program's
                                                #   own agents; a pending answer prints one --wait-on line to re-arm,
                                                #   exit 0 for proven Manager text, 2 for others/JSON; never resend. A Manager
                                                #   runs every -v, question, --find or --wait boom in the background
                                                #   (its own foreground wait stops at 30 s); a fork boom may wait in its
                                                #   own foreground (--wait 540); the question selector attaches, with
                                                #   their answers, the earlier question it repeats or nearly repeats
                                                #   (answered as a delta on that answer) and those whose answers looked
                                                #   into what it asks, whoever asked them
    oc.sh view "[ap:PROG]" -v --tools medium --hint-file - --wait 3000 <<'EOF'  # --tools SIZE (implies -v) sets the
    What does the code do now?                  #   question's size: small 60K, medium 150K, large 250K (the
    EOF                                         #   default) or 30K-300K; one program, a question; --helper-agent,
                                                #   --combiner-model, --check-model; asked again past its hour, a
                                                #   stored answer is checked and brought up to date (--refresh: afresh)
    oc.sh view "[ap:PROG]" -v --keep-under "[ap:S]" --hint-file - --wait 540   # the answer also kept as one node
                                                #   `🧾 Answer · ‹run› · ‹first words›` under S (repeatable), verified;
                                                #   without it, under the run's own 🧰 Boom answer socket.
                                                #   --standalone is accepted and ignored: every question joins the
                                                #   program's shared history
    oc.sh view "[ap:PROG]" --asked [--since 7d] [--limit N] [--json]   # every stored question, newest first, one
                                                #   row each; free: no build, no model, no write
    oc.sh view --answer RUN [--keep-under "[ap:S]"] [--json]   # one stored question and its answer, word for word
    oc.sh view --json -v "[ap:PROG]" --prompt-author --hint-file -   # the program's prompt author asks: an
                                                #   ordinary question in its history, marked as the author's; its own
                                                #   session is named to the boom's agents, who never ask or pause it
    oc.sh view --wait-on RUN --wait 540         # keep waiting on that build, then show its account
    oc.sh view --wait-on RUN --no-summary --wait 3000   # only wait on it: exit 0 done, 4 failed, 2 still building
    oc.sh view "[ap:PROG]" -v --refresh           # deliberate detached full-source rebuild; old account now
                                                 #   gatherer over the budget: --research-agent AGENT, else OC_VIEW_RESEARCH_AGENT,
                                                 #   else the boom_gatherers ladder on [ap:UM3CSW]; an unknown name warns and uses the ladder
                                                 #   (a ladder config/claude-crunch.json names is used in the page's place: Dan's Claude-less days)
    oc.sh view "[ap:PROG]" -v --no-chinese         # no Chinese-provider model anywhere in the build (OC_VIEW_NO_CHINESE=1):
                                                 #   uses each ladder's company_facing order and allow-listed providers
                                                 #   (anthropic, openai, xai, antigravity); automatic for company-facing
                                                 #   programs (e.g. programs carrying rule:no_chinese)
    oc.sh view --find-file F                    # F holds the question: find a program, live, trimmed or archived
                                                 #   matches with the commands to look closer (oc_view_find; '-' reads
                                                 #   the question from stdin; --find-agent AGENT, else the helpers ladder;
                                                 #   --since narrows; waits --wait, default 540 s)
    oc.sh view --json                            # structured NOW list, same selection and no model call
    oc.sh view --json -v "[ap:PROG]"             # structured detail and truthful summary/cache provenance
    oc.sh view --records                        # NOW + one cache-only records pointer line under each program
    oc.sh view --running                        # server-wide running sessions, one line each; no histories or modal
                                                #   (--verify-programs optionally verifies small program roots)
    oc.sh view --running --json                 # the allocator's envelope: every active session with its pool
                                                #   (claude:‹login›, chatgpt:‹active› marked follows_active, kimi/zai/
                                                #   grok/go/openrouter), seat_role/agent/started_at/last_call_at/
                                                #   context_tokens where the usage database has them, a top-level
                                                #   accounts block by seat role, Manager conversations included and
                                                #   counted; no model call
    oc.sh view --running --records              # + one cache-only records line under each program header
    oc.sh view --recent 30 --records            # same, under each recent program header
    oc.sh view "[ap:PROG]"                      # state + last three conductors/reports + newest finished/live workers + modal
    oc.sh view "[ap:PROG]" --conductors 2 --finished 3
    oc.sh view --recent 5 --detail               # restore detailed compact blocks/rosters/messages
    oc.sh view "[ap:PROG]" --full                # a 5000-byte tail for EVERY owned session, workers included
    oc.sh view "[ap:PROG]" --lines 20            # current conductor's last 20 first-line messages
    oc.sh view "[ap:A]" "[ap:B]" "[ap:C]"         # several programs: section break each; one chronological modal
    oc.sh view "[ap:PROG]" --modal human         # every human account, not just the Navigator's
    oc.sh view "[ap:PROG]" --no-modal
    oc.sh view --title "Onboarding"             # any sessions whose title contains this (repeatable)
    oc.sh view --sid ses_abc123                  # explicit session id, OpenCode ses_… or Claude cc-… (repeatable)
    oc.sh view --recent 5 --no-workflowy          # 5 logical jobs/groups, by observed update/activity (not creation)
    oc.sh view "[ap:PROG]" --modal all            # everything under the program root, raw
    oc.sh view "[ap:PROG]" --tags prog-navigator prog-report   # a tag subset (implies --modal tags)
    oc.sh view "[ap:PROG]" --full --bytes 3000 --tab BOOM
    oc.sh view "[ap:PROG]" --workers current      # all live workers plus the newest finished/idle worker
    oc.sh view "[ap:PROG]" --workers all          # every worker · --workers 3 = live + 3 newest finished/idle

Running/recent share lean headers and session rows; recent shows active sessions or the newest
    conductor/lead and up to two newest workers. Named programs retain ConductorState, registry and Ledger
    counts, then the last --conductors registry rows: older conductors' handoff-turn final text and human
    reports, current conductor's recent first-line messages (no ignition). Post-handoff wake-ups collapse
    into one line. Program-wide --finished workers plus every live worker show human accounts or last
    assistant text. Excerpts preserve both ends; account lookups are guarded and deadline/count/byte bounded.
    --detail restores compact blocks, rosters and pointers. --full retains exhaustive session tails.
    --records (with --running or --recent N) adds a pointer line under each program header: SkyView · the newest
    session's Briefs · StageConfiguration · a quick program's job/state · seal, all from the program root note.
    It reads each program root once, cache-only (node.scry, depth 0: no live read, no metrics, no Dock vocabulary,
    no browser), bounded in roots, bytes and wall clock, and never blocks the list: an unreadable root says
    `records: unknown`, a root with no program_interface says so. In recent mode that one cached read replaces the
    small live root verification; without --records recent is unchanged. With --running, --verify-programs is not
    entered either when --records is given (records replaces its live enrichment); alone it is unchanged.
    Default running makes no Workflowy call.

NOW summaries display the known account (program x question; the empty question is the standing account, the
fallback for everything) and native last-hour messages immediately; a due build runs in one detached owner. One
boom, look or ask: with no question, -v shows the standing account, written by the sealed writer from the program's
records alone and kept current; a question goes to tool mode (below). The standing account's build measures the whole
program packet (characters / 2.2 = Opus tokens): at or under 300K the sealed writer reads all of it; over it a gatherer
(from the boom_gatherers ladder) selects the evidence (about 450K tokens, the consolidators' FINALs first). Its due update over 300K is a
delta (its previous account plus what the gatherer selects from the deterministic changes since it); a full rebuild
follows a cold key, three deltas, 24 hours, a purpose or policy change, --refresh, or changes over the budget. No
writer prompt exceeds 700K. Failed/quota-refused keys wait an hour before automatic retry, including cold keys;
--refresh deliberately regathers and retries immediately. --no-summary disables all requested work.

Every question (--hint, --hint-file; tool mode, specification [ap:GMOCN3]; --tools [SIZE] sets its size) asks one
named program, with agents that use tools: the gatherer always runs (the whole packet goes to the answering agent at
or under the size's budget D, and the gatherer brings what lies outside it; over D it also selects), then one fresh
answering agent reads that material, may look further and ask the program's own agents, and answers. Every
gatherer, in both modes, reads the packet file (the program's own records, its earlier-record Docks included) with the
frame inline, then the references block (what the StageConfiguration and the DECISIONs name; never the standing
writer's) and the packet's table of contents (whole in packet-toc.md); at or under D a packet of at most 264,000
characters is inline too. A question with several programs, or none, is refused; with no question, -v shows every program's standing account. A question
first passes one small sealed call that picks, from the program's last 10 stored questions (and Dan's own newest
three, should agents' questions have pushed them out of those ten), the one it repeats and those whose answers looked
into what it asks, reading their whole answers (past 80K tokens across them no call is made: the gatherer picks from
all of them); they are attached
verbatim with their answers and join its cache key; up to 40 older questions are offered to the gatherer one line
each. --standalone is accepted and ignored: every question joins the program's shared history. Every answer is kept
for good as a slim record (`--asked` lists them, `--answer RUN` reads one) and as a 🧾 Answer node (--keep-under S, else
the run's 🧰 Boom answer socket); the heavy cache entry beside it still ages out.
A --prompt-author question is an ordinary one, kept in the same history and marked as the author's: the selector
sees who asked each question, so Dan's own "following up on that" attaches his own question, and the gatherer and
the answering agent are told the asking session is waiting (never ask it, never have it paused). Its answer has its own key (the question plus the "tools"
marker), is shown at once when stored; asked again past its hour, the boom checks the records without a model call
and shows it unchanged or brings it up to date (a delta: one answering agent, no gatherer), and a near-repeat is a
delta on the answer it repeats; --refresh builds it afresh. A question's cache entry
unused for 7 days is swept (its slim record stays), so the selector sees only that week's; the gatherer's older lines
reach the rest. The agents and models: --research-agent, --answer-agent,
--helper-agent, --combiner-model, --check-model, each beating its OC_VIEW_* twin. A boom seat itself (the answering
agent, the gatherer) only looks: any summary build it asks for is refused.

Options:
    --running        server-wide active sessions (also the bare-command default); no histories or modal
    --verify-programs  running only: optional bounded small-root registry/name verification
    --records        running / --recent N: one cache-only records pointer line under each program header
    --full           the old output: a --bytes tail per session, every seat and helper included
    --detail         detailed compact blocks/rosters/messages for recent or named programs
    --conductors N   named program: last N registry conductors (default 3)
    --finished K     named program: K newest finished/idle workers, plus every live one (default 5)
    --lines N        current conductor's recent first-line messages (default 10); --detail: each block
    --bytes N        --full: tail budget per session, message text only (default 5000)
    --tab NAME       target tab for the modal push (default BOOM, the dedicated boom tab)
    --modal MODE     navigator (default) | human | all | tags — what the modal shows (see above)
    --tags T [T...]  tag families for --modal tags (default: prog); giving --tags implies --modal tags
    --workers W      current | all | N — recent worker selection (live always included), or --detail roster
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
import contextlib
import glob
import html
import io
import json
import os
import re
import subprocess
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
    msg_created,
    msg_text,
    msg_tools,
    msg_type,
    oc_get,
    oc_messages,
    oc_sessions,
    oc_status,
    who,
)
from oc_binding import row_session_id  # noqa: E402  — a registry row's binding, OpenCode or Claude (D4)
from oc_claude_view import agy_messages, is_agy_id, is_claude_id, phase_note  # noqa: E402  — Claude/Neon sessions in OpenCode's shapes
from oc_claude_view import messages as claude_messages  # noqa: E402
from engine.store import ProgNotMigrated  # noqa: E402  — the prog cutover gate the card probe fails closed on
from oc_ledger import counts as ledger_counts, has_ledger_tag  # noqa: E402  — the one Ledger reader, shared with `session ledgers`
from workflowy_invocation import (  # noqa: E402
    REPLY_TOO_LARGE,
    TransportFailure,
    call_with_recovery,
    capable,
    connect_with_retry,
    current_pass_deadline,
    finish,
    reply_too_large_message,
    result_text,
)

AP_RE = re.compile(r"\[ap:([A-Za-z0-9]+)\]")
OPERATION_ID = re.compile(r"^[A-Za-z0-9._-]{8,128}$")
CLOSE_GRACE = 12.0   # seconds a keeper pass's client may take to close its session (FastMCP bounds its own at about 5 s
                     # and then cancels; a clean SDK close takes well under one); past it the close is cancelled
RULE = "=" * 96
THIN = "-" * 96
RECENT_DEFAULT = 15


# ----------------------------------------------------------------------------- OpenCode


def history(sid: str) -> list[dict]:
    """One session's whole history, oldest first, across all three backends: OpenCode's API for ses_…,
    native Claude Code transcript for cc-…, and stored Antigravity events v2 for agy-…."""
    if is_agy_id(sid):
        return agy_messages(sid, include_tool_bodies=False)
    return claude_messages(sid) if is_claude_id(sid) else oc_messages(sid)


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
    msgs = history(sid)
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
    unreadable: OSError | None = None
    for path in [explicit] if explicit else _token_candidates():
        if not path:
            continue
        try:
            with open(path, encoding="utf-8") as f:
                return f.read().strip()
        except FileNotFoundError:
            continue
        except OSError as exc:  # an unreadable mount is not a missing token
            unreadable = unreadable or exc
    if unreadable is not None:
        raise RuntimeError(
            f"Workflowy MCP bearer token file unreadable ({unreadable}); "
            "after a /mnt/c remount, restart the keeper: oc.sh engine restart"
        ) from unreadable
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
    """Flatten an MCP CallToolResult to text (tools here return text or JSON)."""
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


# Per-event limit for the SDK clients' SSE replies; httpx2's own default is 1 MiB.
SSE_EVENT_LIMIT = 16 * 1024 * 1024


# @beacon[
#   id=oc-view@_lift_sse_limit,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Rebinds the SDK transport's EventSource (no venv edit): replies up to SSE_EVENT_LIMIT read, and one past it becomes a reply_too_large JSON-RPC error that call_with_recovery raises at once, instead of the SDK's lost reply that retried forever.,
# ]
def _lift_sse_limit() -> None:
    """Give the SDK's Streamable-HTTP reply parser SSE_EVENT_LIMIT and a definite over-limit error.

    mcp.client.streamable_http parses each POST reply with httpx2.EventSource(response) at the 1 MiB default and
    reports an event past it as "SSE stream ended without a response", a lost reply to call_with_recovery. Both SDK
    adapters (FastMCP's and the lightweight one) use that module, so rebinding its EventSource covers both. An SDK
    without this seam keeps its parser; call_with_recovery's stream-ended cap still stops the retries.
    """
    try:
        import importlib
        import httpx2
        transport = importlib.import_module("mcp.client.streamable_http")
    except ImportError:
        return
    if getattr(transport, "EventSource", None) is not httpx2.EventSource:
        return  # already lifted, or an SDK without this seam

    class EventSource(httpx2.EventSource):
        def __init__(self, response, max_event_size=None):
            super().__init__(response, max_event_size=max_event_size or SSE_EVENT_LIMIT)

        async def __aiter__(self):
            # httpx2._sse raises SSEError in exactly two places: _check_content_type() before
            # streaming and _SSEEventDecoder._check_size() when an event exceeds _max_event_size.
            # Run the content-type check outside the catch so only an over-limit SSEError converts.
            if hasattr(self, "_check_content_type"):
                self._check_content_type()
            try:
                async for event in super().__aiter__():
                    yield event
            except httpx2.SSEError:
                if self._max_event_size is None:
                    raise
                # The SDK gives a reply its request's id, so this ends the call as an MCP error, not a lost reply.
                message = reply_too_large_message(self._max_event_size)
                failure = {"code": -32603, "message": message, "data": {"code": REPLY_TOO_LARGE, "message": message}}
                yield httpx2.ServerSentEvent(data=json.dumps({"jsonrpc": "2.0", "id": 0, "error": failure}))

    transport.EventSource = EventSource


# @beacon[
#   id=auto-beacon@Workflowy-f9wv,
#   role=Workflowy,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Shared SDK Workflowy client; invocation keys recover lost answers without repeating writes and whole-note reads share archive and elision banner splitting. Replies up to SSE_EVENT_LIMIT (16 MiB) read and larger replies raise ReplyTooLarge. A keeper pass client carries its PassDeadline with bounded calls and abandoned sessions closed without waiting on the daemon.,
# ]
class Workflowy:
    def __init__(self, lightweight: bool = False) -> None:
        tok = _token()
        if not tok:
            raise RuntimeError("no Workflowy MCP bearer token found (WORKFLOWY_BROKER_TOKEN / token file)")
        self._auth_headers = {"Authorization": f"Bearer {tok}"}
        self._lightweight = lightweight
        self._client = None
        self._session_task = None
        self._invocation_capable = False
        self._call_lock = asyncio.Lock()
        self._reconnect_lock = asyncio.Lock()
        self._session_generation = 0
        self.calls = 0
        # A keeper pass's bound on every call this client makes (workflowy_invocation.PassDeadline), when one is
        # open as it is made; None everywhere else, where calls stay unbounded.
        self._deadline = current_pass_deadline()
        self._abandoned = False

    async def __aenter__(self) -> "Workflowy":
        await connect_with_retry(self._open_once, client=self)
        return self

    async def _open_once(self) -> None:
        # The SDK's read-only client avoids importing FastMCP's server/tool machinery on every boom.
        # Keep dependencies lazy: running and --no-workflowy still need only the standard library.
        _lift_sse_limit()
        if not self._lightweight:
            import inspect
            from fastmcp import Client
            # Invocation capability is advertised by initialize. Newer SDKs
            # offer a handshake-free mode; request initialize when supported,
            # while retaining compatibility with older Windows adapters.
            handshake = {"mode": "legacy"} if "mode" in inspect.signature(Client).parameters else {}
            self._client = Client(_mcp_url(), auth=self._auth_headers["Authorization"][7:], **handshake)
            try:
                await self._client.__aenter__()
                self._invocation_capable = capable(self._client.initialize_result)
                self._session_generation += 1
            except BaseException:
                await self._close_session()
                raise
            return
        try:
            from contextlib import AsyncExitStack
            from mcp import ClientSession
            from mcp.client.streamable_http import streamable_http_client
            from mcp.shared._httpx_utils import create_mcp_http_client
        except ImportError:
            # Older SDKs on Windows may expose only FastMCP's established adapter.
            self._lightweight = False
            await self._open_once()
            return

        # The SDK's transport task group cancels its owning task on a broken
        # POST. Own it in a runner, not in the script's task: that lets call()
        # observe the failure and recover instead of cancelling the whole job.
        ready = asyncio.get_running_loop().create_future()
        self._session_stop = asyncio.Event()

        async def runner():
            try:
                async with AsyncExitStack() as stack:
                    http = await stack.enter_async_context(create_mcp_http_client(headers=self._auth_headers))
                    streams = await stack.enter_async_context(streamable_http_client(_mcp_url(), http_client=http))
                    self._client = await stack.enter_async_context(ClientSession(streams[0], streams[1]))
                    self._invocation_capable = capable(await self._client.initialize())
                    ready.set_result(None)
                    await self._session_stop.wait()
            except BaseException as error:
                if not ready.done():
                    ready.set_exception(error)
                raise

        self._session_task = asyncio.create_task(runner())
        try:
            await ready
            self._session_generation += 1
        except BaseException:
            await self._close_session()
            raise

    async def _close_session(self) -> None:
        try:
            if self._lightweight and self._session_task:
                self._session_stop.set()
                if self._deadline is None:
                    await self._session_task
                else:   # a keeper pass's client: an abandoned session is cancelled at once, a clean one in a moment
                    await finish(self._session_task, 0 if self._abandoned else CLOSE_GRACE)
            elif self._client:
                if self._deadline is None:
                    await self._client.__aexit__(None, None, None)
                else:   # FastMCP bounds its own disconnect (about 5 s, then it cancels): given that long, no more
                    await finish(asyncio.ensure_future(self._client.__aexit__(None, None, None)), CLOSE_GRACE)
        except Exception:
            pass  # transport teardown must not hide a retained reply or prevent reopening
        finally:
            self._client, self._session_task = None, None
            self._invocation_capable = False

    async def _abandon(self) -> None:
        """A keeper pass's deadline gave up on this client's in-flight work: its session ends without waiting on the
        daemon (its own cancellation cannot hang on a daemon that no longer answers)."""
        self._abandoned = True

    async def _wait_connected(self):
        async with self._reconnect_lock:
            pass

    async def _reopen(self, generation=None, *, until=None) -> None:
        async with self._reconnect_lock:
            if generation is not None and generation != self._session_generation:
                return  # another failed call already reopened this generation
            await self._close_session()
            await connect_with_retry(self._open_once, client=self, until=until)

    async def __aexit__(self, *exc: Any) -> None:
        await self._close_session()

    async def _send_tool(self, family, arguments):
        # FastMCP's convenience call_tool raises on isError and loses the typed
        # restarting envelope; the raw method keeps it and the receipt metadata.
        client, session_task = self._client, self._session_task
        if not self._lightweight:
            return await client.call_tool_mcp(family, arguments)
        call = asyncio.create_task(client.call_tool(family, arguments))
        try:
            done, _ = await asyncio.wait({call, session_task}, return_when=asyncio.FIRST_COMPLETED)
            if call in done:
                return call.result()
            error = session_task.exception()
            if error:
                raise error
            raise TransportFailure("Workflowy SDK session closed before its reply")
        finally:
            if not call.done():
                call.cancel()
            await asyncio.gather(call, return_exceptions=True)

    async def call(self, family: str, verb: str, params: dict | None = None, *, invocation_id=None) -> str:
        self.calls += 1
        return result_text(await call_with_recovery(self, family, verb, params, invocation_id=invocation_id))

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
        """(name_line, note_body), with only recognized leading daemon banners removed."""
        from workflowy_invocation import WorkflowyToolError, tool_error
        from workflowy_read import split_node_read

        txt = await self.read_note_text(handle)
        try:
            j = json.loads(txt)
            if isinstance(j, dict) and j.get("error"):
                raise WorkflowyToolError(json.dumps(j["error"])[:300], error=tool_error(j))
        except json.JSONDecodeError:
            pass
        _, first, rest = split_node_read(txt)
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


def extract_yaml_block_status(note: str, key: str) -> tuple[str, dict | None]:
    """Find a fenced ```yaml block (or bare block) containing ``key:`` and parse it.

    Returns ``('ok', parsed_dict)``, ``('unparseable', None)`` when a block declares ``key:`` but cannot be parsed
    as a mapping containing ``key``, or ``('absent', None)`` when the note carries no such block.
    """
    import yaml

    text = note or ""
    key_rx = re.compile(rf"^\s*{re.escape(key)}\s*:", flags=re.M)
    fences = re.findall(r"```(?:yaml|yml)?\s*\n(.*?)```", text, flags=re.S)
    candidates = [f for f in fences if key_rx.search(f)]
    saw_key = bool(candidates)
    if not candidates:
        # bare: take from the key line to the end of the contiguous indented block
        m = re.search(rf"^{re.escape(key)}\s*:\s*\n((?:[ \t]+.*\n?)+)", text, flags=re.M)
        if m:
            candidates = [key + ":\n" + m.group(1)]
            saw_key = True
        elif key_rx.search(text):
            saw_key = True
    for c in candidates:
        try:
            d = yaml.safe_load(c)
            if isinstance(d, dict) and key in d:
                return "ok", d
        except Exception:  # noqa: BLE001
            continue
    return ("unparseable", None) if saw_key else ("absent", None)


def extract_yaml_block(note: str, key: str) -> dict | None:
    """Find a fenced ```yaml block (or bare block) containing `key:` and parse it."""
    _status, parsed = extract_yaml_block_status(note, key)
    return parsed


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


# ----------------------------------------------------------------------------- program records (--records)
#
# The opt-in pointer line under a program header: where its SkyView, current Brief(s), StageConfiguration,
# quick job/state and seal live, so a fork can decide what to read next without hunting. Everything comes from
# the program ROOT NOTE that the daemon already holds in memory: one `node.scry` per root, depth 0 (the note and
# nothing else), never a live node.read, subtree render, Dock-vocabulary read, size computation or browser tab.

RECORDS_LIMIT = 32                 # program roots read per invocation: a dozen running jobs, and every
                                   # program in --recent 30; the display order wins
RECORDS_SECONDS = 12.0             # soft wall clock inside the probe: the daemon's own MCP handshake costs
                                   # seconds when it is busy, and each cached scry then ~0.3 s
RECORDS_PROCESS_SECONDS = 15.0     # hard deadline on the throwaway probe process
RECORDS_NOTE_BYTES = 64 * 1024     # one root note larger than this is not parsed
RECORDS_TOTAL_BYTES = 384 * 1024   # all root notes of one invocation together (≈12 KB per root at the limit)
RECORDS_BRIEFS = 3                 # Brief handles shown before "+N more"
RECORDS_UNKNOWN = "records: unknown"
RECORDS_NO_INTERFACE = "records: no program_interface"
PROGRAM_HEADER_RE = re.compile(r"^(?:Program|Group) (\S+) · ")


def _record_handle(value) -> str:
    """One handle from a seed/quick field — `{handle: …}`, a bare string, or an unquoted YAML flow list.

    Handles are rendered in the house style (`[ap:XXXXXX]`, else a UUID's first 8 hex). Anything else, and any
    absent value, is '' — the field is simply none, never guessed."""
    if isinstance(value, dict):
        value = value.get("handle")
    if isinstance(value, list) and len(value) == 1 and isinstance(value[0], str):
        value = value[0]                      # YAML reads a hand-written [ap:XXXX] as a one-item flow list
    if not isinstance(value, str):
        return ""
    text = value.strip()
    ap = AP_RE.search(text)
    if ap:
        return f"[ap:{ap.group(1).upper()}]"
    bare = re.fullmatch(r"ap:([A-Za-z0-9]+)", text, re.I)
    if bare:
        return f"[ap:{bare.group(1).upper()}]"
    uuid = re.match(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$", text, re.I)
    return uuid.group(0)[:8] if uuid else ""


def _record_number(row) -> int:
    try:
        return int(row.get("number"))
    except (TypeError, ValueError, AttributeError):
        return -1


def _record_briefs(row) -> list[str]:
    """The Brief handles a registry row names: a list, one string (a single handle is accepted), or nothing."""
    raw = row.get("briefs") if isinstance(row, dict) else None
    values = [raw] if isinstance(raw, str) else (raw if isinstance(raw, list) else [])
    return [handle for handle in (_record_handle(v) for v in values) if handle]


def registry_pointer(interface) -> str:
    """The Conductor sessions archive handle a root's program_interface names — always '' after W4-A.

    Live tenure history is ``seats_tenures`` and the root keeps only the bounded human mirror; pre-cutover archive
    parts stay frozen history that only ``oc_archive_daily`` owns. Kept as a symbol for story readers that asked it."""
    return ""


# @beacon[
#   id=oc-view@program_records,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The one records pointer line from a program root note (Program Interface §3): SkyView · newest registry row's Briefs (Room's complete tenure history when the caller passes the already-resolved interface) · the live StageConfiguration from Room's stage_config_handle (the historical seed kept distinct) · a quick root's job and quick_state from Room policy · seal, then the additive migrated-bookkeeping projections `history ‹dock›` and `report ‹ap›` when supplied; any structural surprise is records: unknown, never a guess.,
# ]
def program_records(note: str, interface: dict | None = None, *, program: str | None = None,
                    policy_data: dict | None = None,
                    history_dock: str | None = None, latest_report: str | None = None) -> str:
    """The pointer line from a program root note, from its two YAML blocks only.

    `seed.skyview.handle`, `seed.stage_configuration.handle` and `seal` are the Program Interface's own fields; the
    Briefs are the NEWEST registry row's (`sessions[].briefs` — an older row's brief is history, [ap:O2QNOF] §6b);
    a quick root ([ap:XUWU84]) adds `policy.job` and `quick_state.state`. A root with no `program_interface` block
    is said to be one; a block that will not parse, or any other surprise, is `records: unknown`.

    ``interface`` is an already-resolved program_interface whose `sessions` come from Room's complete tenure
    history (live and archived rows merged by the caller): the async records probe passes it so a root whose newest
    row has closed still names that row's Briefs, and this pure function never starts a read of its own. Without it
    the line is the root's own rows, as before. ``policy_data`` is Room.policy's data envelope; when it is absent and
    ``program`` is given, Room is asked once. The live StageConfiguration comes from its stage_config_handle; only a
    note-only call with neither program nor policy_data shows the root seed's pointer, and a differing historical
    seed stays named as seed_sc. ``history_dock`` and ``latest_report`` are the migrated bookkeeping projections
    (the bounded `📁 Conductor history` Dock and the newest tenure's Report); omitting both keeps the line
    byte-identical to the pre-cutover output, and each supplied value adds its own part after `seal`."""
    try:
        if interface is None:
            status, block = extract_yaml_block_status(note or "", "program_interface")
            if status == "absent":
                return RECORDS_NO_INTERFACE
            interface = (block or {}).get("program_interface")
            if status != "ok" or not isinstance(interface, dict):
                return RECORDS_UNKNOWN
        seed = interface.get("seed") if isinstance(interface.get("seed"), dict) else {}
        rows = interface.get("sessions") if isinstance(interface.get("sessions"), list) else []
        newest = max((row for row in rows if isinstance(row, dict)), key=_record_number, default={})
        briefs = _record_briefs(newest)
        if policy_data is None and program:
            try:
                from engine.room import Room
                room = Room.open()
                try:
                    policy_data = room.policy(program).get("data") or {}
                finally:
                    room.store.close()
            except Exception:  # noqa: BLE001 — a display line degrades, never a note heuristic
                policy_data = None
        seed_sc = _record_handle(seed.get("stage_configuration"))
        live_sc = _record_handle((policy_data or {}).get("stage_config_handle"))
        live_authority = policy_data is not None or bool(program)
        parts = [
            "SkyView " + (_record_handle(seed.get("skyview")) or "none"),
            "Briefs " + (" ".join(briefs[:RECORDS_BRIEFS]) or "none")
            + (f" +{len(briefs) - RECORDS_BRIEFS} more" if len(briefs) > RECORDS_BRIEFS else ""),
            "StageConfiguration " + ((live_sc or "none") if live_authority else (seed_sc or "none")),
        ]
        if live_authority and seed_sc and seed_sc != live_sc:
            parts.append("seed_sc " + seed_sc)
        if (policy_data or {}).get("kind") == "quick":
            from oc_running import brief
            policy = (policy_data or {}).get("policy")
            policy = policy if isinstance(policy, dict) else {}
            state = ((extract_yaml_block(note, "quick_state") or {}).get("quick_state")
                     or (extract_yaml_block(note, "policy") or {}).get("quick_state") or {})
            state = state if isinstance(state, dict) else {}
            parts.append("job " + (_record_handle(policy.get("job")) or "none"))
            parts.append("quick " + brief(state.get("state") or "unknown", 40))
        parts.append("seal " + (_record_handle(interface.get("seal")) or "none"))
        if history_dock:
            parts.append(f"history {history_dock}")
        if latest_report:
            parts.append(f"report {latest_report}")
        return "records: " + " · ".join(parts)
    except Exception:  # noqa: BLE001 — a surprising root must never break the list
        return RECORDS_UNKNOWN


def record_handles(handles) -> list[str]:
    """Distinct program roots in first-seen order: AP-IDs uppercased, UUIDs lowercase (one read per root)."""
    from oc_running import program_handle
    out: list[str] = []
    for handle in handles or []:
        if not isinstance(handle, str) or not handle.strip():
            continue
        key = program_handle(handle) or handle.strip()
        if key not in out:
            out.append(key)
    return out


def record_for(records: dict[str, str], handle: str) -> str:
    """The records line this run holds for one program handle ('' when it holds none)."""
    return records.get(record_handles([handle])[0], "") if handle else ""


# @beacon[
#   id=oc-view@all_room_tenures,
#   slice_labels=opc-basic,opc-room-api,
#   kind=ast,
#   comment=Read every seats_tenures row of one program's Conductor line from Room, following next_cursor past Room's default 20-row page, and project each tenure into the registry-row shape the records line and view renderers read; Room's newest-first pages come back oldest number first, and an unbound reservation keeps no execution binding.,
# ]
def _all_room_tenures(program: str) -> list[dict]:
    """Every seats_tenures row of one program's Conductor line, oldest number first.

    Room pages newest-first at its own default limit (20), so only the drain reaches a 24-tenure
    program's older Briefs: the loop follows `next_cursor` to the end. `index_only` keeps the read to
    Meta's stored state, and the projection below is the registry-row shape the records line and the
    renderers already read (`report` is the row's `report_ap`; `execution` is set only for a bound
    session, so an unbound reservation stays a reservation)."""
    from engine.room import Room
    room = Room.open()
    try:
        rows: list[dict] = []
        cursor, seen = None, set()
        while True:
            ans = room.tenures(program, cursor=cursor, index_only=True)
            if not ans.get("ok") or ans.get("error"):
                error = ans.get("error")
                message = error.get("message") if isinstance(error, dict) else str(error or "")
                raise RuntimeError(message or "Room.tenures unreadable")
            rows.extend(ans.get("items") or [])
            if not ans.get("has_more"):
                break
            cursor = ans.get("next_cursor")
            if not cursor or cursor in seen:
                break
            seen.add(cursor)
    finally:
        room.store.close()
    ordered = sorted(rows, key=lambda row: (int(row.get("number") or 0), str(row.get("sub_ordinal") or "")))
    out: list[dict] = []
    for tenure in ordered:
        session = tenure.get("session")
        bound = isinstance(session, str) and bool(session)
        out.append({
            "number": int(tenure.get("number") or 0),
            "session": session,
            "report": tenure.get("report_ap"),
            "briefs": list(tenure.get("briefs") or []),
            "authority": tenure.get("authority"),
            "entry_action": tenure.get("entry_action"),
            "human_present": tenure.get("human_present"),
            "state": "running" if tenure.get("tenure_state") == "open" else "stopped",
            "execution": ({"backend": tenure.get("backend"), "id": session,
                           "model": tenure.get("model"), "variant": tenure.get("variant")}
                          if bound else None),
        })
    return out


# @beacon[
#   id=oc-view@read_program_records,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Cache-only records pointers for program roots: oc_common.cached_note (node.scry depth 0) once per distinct root with no live read/render/metrics/browser; the program_interface block supplies the seed and Room.tenures supplies every Conductor row, so the newest Brief survives a closed newest row; an unreadable Room is a visible no-rows line, never a silent gap; bounded in roots, note bytes, total bytes and wall clock; every requested root comes back, unknown when unread. One read-only Room (silently skipped with no store or before cutover) also adds the migrated history-Dock and newest-tenure Report projections to each line.,
# ]
async def read_program_records(handles) -> tuple[dict[str, str], list[str]]:
    """{root: records line} for cache-only root notes, plus honest notes; every requested root is present.

    The read is one `node.scry` per root (`oc_common.cached_note`, depth 0, allow_anchor_dock), so the only
    payload is a note the daemon already holds: no `node.read`, no subtree render, no Dock vocabulary, no size
    computation, no browser round trip. A root missing from the cache, a note over RECORDS_NOTE_BYTES, the total
    over RECORDS_TOTAL_BYTES, or the deadline leaves that root `records: unknown`; an unreadable Room is said out
    loud and that root's line shows no Conductor rows, never a silent gap, so a closed newest row's Briefs are
    never silently dropped.

    The migrated bookkeeping projections are one read-only `Room` over SQLite — the program's bounded
    `📁 Conductor history` Dock and the newest tenure's Report — never a Workflowy call; no store or no cutover
    simply leaves them out, so the line is the pre-cutover one."""
    wanted = record_handles(handles)[:RECORDS_LIMIT]
    result = {handle: RECORDS_UNKNOWN for handle in wanted}
    notes: list[str] = []
    docks: dict[str, str] = {}
    reports: dict[str, str] = {}
    try:  # one read-only Room: the baton/tenure projections are absent, never an error, before cutover or without a store
        from engine.room import Room
        room = Room.open()
        try:
            for handle in wanted:
                answer = room.program(handle, index_only=True)
                data = answer.get("data") if isinstance(answer, dict) and answer.get("ok") else None
                dock = data.get("conductor_history_dock") if isinstance(data, dict) else None
                if dock:
                    docks[handle] = str(dock)
                page = room.tenures(handle, index_only=True)
                items = page.get("items") if isinstance(page, dict) and page.get("ok") else None
                report = next((str(item["report_ap"]) for item in items or ()
                               if isinstance(item, dict) and item.get("report_ap")), None)
                if report:
                    reports[handle] = report
        finally:
            room.store.close()
    except Exception:  # noqa: BLE001 — no store or no cutover is the normal pre-cutover state, never a failed probe
        docks, reports = {}, {}
    from oc_common import cached_note

    async def read() -> None:
        nonlocal total
        async with Workflowy(lightweight=True) as wf:
            for handle in wanted:
                try:
                    _, note = await cached_note(wf, handle)
                except Exception:  # noqa: BLE001 — absent from cache/error is unknown, never fatal
                    notes.append("some program roots are not in the daemon cache; they show records: unknown")
                    continue
                size = len(note.encode("utf-8"))
                if size > RECORDS_NOTE_BYTES or total + size > RECORDS_TOTAL_BYTES:
                    notes.append("program root notes over the records byte budget show records: unknown")
                    continue
                total += size
                interface = None
                parsed = (extract_yaml_block(note, "program_interface") or {}).get("program_interface")
                if isinstance(parsed, dict):
                    interface = dict(parsed)
                    try:
                        interface["sessions"] = _all_room_tenures(handle)
                    except Exception as error:  # noqa: BLE001 — Room unavailable: keep the non-session fields
                        interface = {key: interface[key] for key in ("state", "seed", "seal") if key in interface}
                        interface["sessions"] = []
                        notes.append("a program's Room tenures are unreadable "
                                     f"({str(error)[:120]}); its records line shows no Conductor rows")
                result[handle] = program_records(note, interface=interface, program=handle,
                                                 history_dock=docks.get(handle),
                                                 latest_report=reports.get(handle))

    total = 0
    if wanted:
        try:
            await asyncio.wait_for(read(), timeout=RECORDS_SECONDS)
        except Exception:  # noqa: BLE001 — timeout/setup failure is unknown, never a failed boom
            notes.append("program records unavailable/timed out; unread roots show records: unknown")
    return result, list(dict.fromkeys(notes))


# @beacon[
#   id=oc-view@read_program_records_bounded,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The --records probe: distinct roots, one throwaway subprocess (MCP cleanup can outlive cancellation) with a hard deadline, capped by RECORDS_LIMIT; every requested root returns a line, unknown when unread, and it never falls back to the live verification read.,
# ]
async def read_program_records_bounded(handles) -> tuple[dict[str, str], list[str]]:
    """The boom's records probe: distinct roots, one throwaway subprocess, a hard deadline.

    Isolation mirrors `oc_running.verify_running_roots`: the Workflowy client's cleanup can outlive asyncio
    cancellation, so a stalled probe must not hold the list. Roots past RECORDS_LIMIT are counted, not read.
    Every requested root returns a line, so each program header still gets one (unknown when unread). The probe
    is the ONLY Workflowy read a `--records` path makes: it never falls back to the live verification read."""
    wanted = record_handles(handles)
    result = {handle: RECORDS_UNKNOWN for handle in wanted}
    notes: list[str] = []
    if len(wanted) > RECORDS_LIMIT:
        notes.append(f"records read for the first {RECORDS_LIMIT} of {len(wanted)} program roots (--records cap)")
        wanted = wanted[:RECORDS_LIMIT]
    if not wanted:
        return result, notes
    code = ("import asyncio,json,sys; from oc_view import read_program_records; "
            "print(json.dumps(asyncio.run(read_program_records(json.loads(sys.argv[1])))))")
    try:
        probe = await asyncio.to_thread(
            subprocess.run, [sys.executable, "-c", code, json.dumps(wanted)],
            cwd=os.path.dirname(os.path.abspath(__file__)), capture_output=True,
            text=True, encoding="utf-8", timeout=RECORDS_PROCESS_SECONDS, check=True)
        found, extra = json.loads(probe.stdout)
        if isinstance(found, dict):
            result.update({handle: line for handle, line in found.items()
                           if handle in result and isinstance(line, str)})
        if isinstance(extra, list):
            notes.extend(str(note) for note in extra)
    except Exception:  # noqa: BLE001 — unavailable records never fail the boom
        notes.append("program records unavailable/deadline exceeded; every root shows records: unknown")
    return result, list(dict.fromkeys(notes))


def insert_records(lines: list[str], records: dict[str, str]) -> list[str]:
    """`lines` with one indented records line under each program header that has one; all else unchanged."""
    out: list[str] = []
    for line in lines:
        out.append(line)
        header = PROGRAM_HEADER_RE.match(line)
        record = record_for(records, header.group(1)) if header else ""
        if record:
            out.append("  " + record)
    return out


# @beacon[
#   id=oc-view@run_running_records,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=--running --records: the unchanged running list, rendered by oc_running.run_running and then given one cache-only records line under each program header; the legacy live --verify-programs enrichment is replaced (never entered), and status, notes and the default Workflowy-free path are untouched.,
# ]
async def run_running_records(args: argparse.Namespace) -> int:
    """--running --records: the running renderer's own output, plus one records line per program header.

    `oc_running.run_running` owns the inventory, the headers and the notes, so it runs first into a buffer and the
    records lines are inserted beneath its own program headers ('Program'/'Group'); everything else is byte-exact.
    Records come from one bounded cache-only probe (read_program_records_bounded); its notes join the top.

    `--verify-programs` is NOT forwarded: that optional enrichment is the legacy LIVE read (`node.read size_only`
    + `node.read`), and the records bound is one plain cached root read per program with no live read even when
    both flags are given. The probe replaces it, and a note says so; --verify-programs alone is unchanged."""
    from oc_running import brief, run_running
    verify_requested = bool(getattr(args, "verify_programs", False))
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        code = await run_running(no_workflowy=args.no_workflowy, verify_programs=False)
    lines = buffer.getvalue().splitlines()
    handles = []
    for line in lines:
        header = PROGRAM_HEADER_RE.match(line)
        if header:
            handles.append(header.group(1))
    records, notes = await read_program_records_bounded(handles)
    if verify_requested:
        notes.insert(0, "--verify-programs not entered: --records reads each root once from the daemon cache "
                        "(no live verification read)")
    lines = insert_records(lines, records)
    if notes:
        # Join the renderer's own banner block: after the RUNNING line and the omitted-Managers line (if any).
        index = 1
        while index < len(lines) and (lines[index].startswith("note: ")
                                      or lines[index].endswith("their jobs remain eligible.")):
            index += 1
        lines[index:index] = [f"note: {brief(note, 200)}" for note in notes]
    print("\n".join(lines))
    return code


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


def recent_lines(sid: str, n: int, width: int, purpose: bool = False) -> tuple[list[str], int]:
    """Recent text-message first lines, oldest first; optional first purpose line stays within n, never duplicated."""
    msgs = history(sid)
    out: list[str] = []
    for m in msgs:
        if msg_type(m) not in ("user", "assistant"):
            continue
        text = msg_text(m)
        first = next((l.strip() for l in text.splitlines() if l.strip()), "")
        if not first:
            continue
        tag = "user" if msg_type(m) == "user" else "asst"
        first = first if len(first) <= width else first[: width - 1] + "…"
        out.append(f"[{tag}] {first}")
    chosen = out[-n:] if n > 0 else []
    if purpose and n > 0 and out and out[0] not in chosen:
        chosen = [out[0], *chosen[-max(0, n - 1):]] if n > 1 else [out[0]]
    return chosen, len(msgs)


# ----------------------------------------------------------------------------- main


# @beacon[
#   id=auto-beacon@load_program-f5h2,
#   role=load_program,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Read one program's registry and state/pointers without a modal push: Room.tenures supplies the complete Conductor registry (every cursor page), and an unreadable Room is a visible no-rows line, never a silent gap; the seal shows its state (oc_seal_status.sealed_now: index, else the pointer's note), never the pointer's presence; quick roots show every policy.maps entry with legacy scalar policy.map fallback; a cut-over program shows the SQLite baton (version, history Dock, next step, open in-flight count, newest tenure Report) instead of the ⚙️ ConductorState mirror, degrading to the mirror when unmigrated or without a store.,
# ]
async def load_program(wf: Workflowy, program: str, compact: bool = False, pointers: bool = True) -> dict[str, Any]:
    """Registry + state for one root, including all quick Project Maps (+ compact pointers). Never pushes the modal."""
    from oc_common import policy_maps
    from oc_registry import state_node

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
        root_ap = AP_RE.search(root_name)
        if root_ap:
            info["ap_core"] = root_ap[1]
        pi = extract_yaml_block(root_note, "program_interface")
        if pi:
            parsed = pi.get("program_interface") if isinstance(pi.get("program_interface"), dict) else {}
            iface = parsed
            try:
                registry = _all_room_tenures(program)
            except Exception as e:  # noqa: BLE001 — Room unavailable: say it, keep the parsed fields readable
                registry = []
                iface = {key: parsed[key] for key in ("state", "seed", "seal") if key in parsed}
                info["state_lines"].append(
                    f"Room: tenures unreadable ({str(e)[:120]}) — no Conductor rows")
            info["registry"] = registry
            seed = iface.get("seed")
            seal = iface.get("seal")
            # The seal's STATE (oc_seal_status.sealed_now): the index, else the pointer's note (one read, only when a
            # pointer is set and the index has no line). Dock-sealed shows sealed; a reopened pointer shows none.
            try:
                import oc_seal_ledger
                from oc_seal_status import sealed_now
                core = str(info["ap_core"] or "").upper()
                seal_state, seal_why = await sealed_now(core, root_note, wf.read_note)
                entry = oc_seal_ledger.read().get(core) or {}
            except Exception as e:  # noqa: BLE001
                seal_state, seal_why, entry = "unknown", str(e)[:120], {}
            if seal_state == "sealed":
                seal_text = entry.get("seal") or seal or "sealed"
            elif seal_state == "unknown":
                seal_text = f"unknown ({seal_why})"
            else:
                seal_text = "none" if not seal else f"none (unsealed; pointer {seal})"
            info["state_lines"].append(
                f"interface: seeded_by={iface.get('seeded_by')!s} "
                f"seed={'none' if not seed else seed.get('state', '?') if isinstance(seed, dict) else seed} "
                f"seal={seal_text}"
            )
        else:
            info["state_lines"].append(
                "interface: (no program_interface block in root note — legacy program or not seeded)"
            )
        # A QUICK PROGRAM ([ap:XUWU84]) keeps its configuration and its one state in the root note: no ConductorState,
        # no Ledger. Its policy and quick_state are the header. Quick or full is Room's kind (spec [ap:VXED27] §5).
        prog_data, pol_data = {}, {}
        try:
            from engine.room import Room

            def read_room():
                room = Room.open()
                try:
                    return (room.program(program).get("data") or {},
                            room.policy(program).get("data") or {})
                finally:
                    room.store.close()
            prog_data, pol_data = await asyncio.to_thread(read_room)
        except Exception:  # noqa: BLE001 — a display read degrades with no kind, never a note heuristic
            prog_data, pol_data = {}, {}
        quick = (pol_data.get("kind") == "quick") or (prog_data.get("kind") == "quick")
        info["quick"] = quick
        if quick:
            qpol = pol_data.get("policy") if isinstance(pol_data.get("policy"), dict) else {}
            qs = ((extract_yaml_block(root_note, "quick_state") or {}).get("quick_state")
                  or (extract_yaml_block(root_note, "policy") or {}).get("quick_state") or {})
            if not isinstance(qs, dict):
                qs = {}
            info["state_lines"].append(
                f"QUICK PROGRAM: route={qpol.get('route')} · job={qpol.get('job')} · worker={qpol.get('worker')} · "
                f"maps={policy_maps(qpol)}"
                + (f" · fork_from={qpol.get('fork_from')}" if qpol.get("fork_from") else ""))
            width = 400 if compact else 200
            for k in ("state", "worker_sessions", "result", "question", "record", "updated"):
                v = qs.get(k)
                if v not in (None, "", [], "null"):
                    info["state_lines"].append(f"  {k}: {str(v)[:width]}")
        try:
            kids = [] if quick else await wf.children(program)
            baton, tenure_items = None, []
            if not quick:
                try:  # the cut-over SQLite baton is the authority; without it (or without a store) the mirror below is shown
                    from engine.room import Room
                    room = Room.open()
                    try:
                        answer = room.program(program, baton=True, index_only=True)
                        data = answer.get("data") if isinstance(answer, dict) and answer.get("ok") else None
                        baton = data.get("baton") if isinstance(data, dict) else None
                        if baton is not None:
                            page = room.tenures(program, index_only=True)
                            tenure_items = (page.get("items") or []) if isinstance(page, dict) and page.get("ok") else []
                    finally:
                        room.store.close()
                except Exception:  # noqa: BLE001 — no store, no cutover: degrade cleanly to the read-only mirror
                    baton, tenure_items = None, []
            # MasterSpec §9.2: the root's state pointer, else the one child titled ⚙️ ConductorState ·
            cs, _, _, cs_error = (None, None, None, None) if quick or baton is not None else state_node(
                {"id": program, "note": root_note}, [{**k, "id": k.get("uuid"), "parent_id": program} for k in kids])
            cs_note = ""
            if baton is not None:
                dock = baton.get("history_dock_ap")
                info["state_lines"].append(f"ConductorState (SQLite baton v{baton.get('version')})"
                                           + (f" · history {dock}" if dock else ""))
                if baton.get("next_step"):
                    info["state_lines"].append(f"  next step: {str(baton['next_step'])[:400]}")
                open_in_flight = len((baton.get("items") or {}).get("in_flight") or ())
                info["state_lines"].append(f"  in_flight: {open_in_flight} open")
                latest = next((item.get("report_ap") for item in tenure_items
                               if isinstance(item, dict) and item.get("report_ap")), None)
                if latest:
                    info["state_lines"].append(f"  report: {latest}")
            elif cs_error:
                info["state_lines"].append(f"ConductorState: {cs_error}")
            elif cs:
                _, cs_note = await wf.read_note(cs["uuid"])
                info["state_lines"].append(f"ConductorState: {cs['name'][:100]}")
                info["state_lines"].extend("  " + l for l in summarize_state(cs_note, 400 if compact else 160))
            elif not quick:
                info["state_lines"].append("ConductorState: not found among direct children")
            if compact:
                led_handle, led_name = None, ""
                m_led = re.search(r"^\s*ledger\s*:\s*(.+?)\s*$", cs_note, flags=re.M)
                if m_led:
                    raw_ptr = m_led.group(1).split("#", 1)[0].strip().strip("\"'`")
                    if raw_ptr and raw_ptr.lower() not in ("null", "none", "~", "[]"):
                        ap_m = AP_RE.search(raw_ptr)
                        led_handle = ap_m.group(0) if ap_m else raw_ptr
                        for k in kids:
                            k_uuid = k.get("uuid") or ""
                            k_name = k.get("name") or ""
                            if (led_handle.startswith("[ap:") and led_handle in k_name) or (
                                    k_uuid and k_uuid.startswith(led_handle)):
                                led_handle, led_name = k_uuid, k_name
                                break
                if not led_handle:
                    led = next((k for k in kids if has_ledger_tag(k.get("name"))), None)
                    if led:
                        led_handle, led_name = led["uuid"], led.get("name") or ""
                if led_handle:
                    read_name, led_note = await wf.read_note(led_handle)
                    total, held, need = ledger_counts(led_note)
                    shown = _handle_of(led_handle[:8], led_name or read_name or "")
                    info["pointers"].append(f"Ledger {shown}: "
                                            f"{total} items, {held} held, {need} need a fate")
        except Exception as e:  # noqa: BLE001
            info["state_lines"].append(f"ConductorState: lookup failed ({str(e)[:120]})")
        if compact and pointers:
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


async def _lens(wf: Workflowy, lens: dict, *, push: bool, tab: str | None, sort_by: str = "created") -> dict:
    """Render one lens oldest first; push=False probes headings only, without pushing."""
    params: dict[str, Any] = {"lens": lens, "as_markdown": False, **CHRONO, "sort_by": sort_by}
    if push:
        params.update({"push_to_modal": True, **({"target_tab": tab} if tab else {})})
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
#   comment=Push the existing Navigator/human/tag slice oldest first (created by default, modified for oc_human), or the whole program in document order; an omitted tab uses the daemon default. Navigator fallback and multi-program unions share the same renderer; single-tag pushes report daemon failures.,
# ]
async def push_modal(wf: Workflowy, handles: list[str], tags: list[str], tab: str | None, mode: str = "navigator", *, sort_by: str = "created") -> str:
    """One modal push. navigator / human / tags render oldest first (created by default;
    oc_human requests modified to match PROGRAMS); `all` stays in document order.
    An omitted tab uses the daemon's connected/default tab; a supplied alias/id stays explicit.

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
    destination = f"tab '{tab}'" if tab else "connected/default tab"
    if mode == "navigator":
        with_nav: list[str] = []
        without: list[str] = []
        for h in handles:
            probe = await _lens(wf, _nav_lens(h), push=False, tab=tab, sort_by=sort_by)
            (without if probe.get("empty_selection") else with_nav).append(h)
        inputs = [_nav_lens(h) for h in with_nav] + [_human_lens(h) for h in without]
        lens = inputs[0] if len(inputs) == 1 else {"kind": "merge", "operation": "union", "inputs": inputs}
        await _lens(wf, lens, push=True, tab=tab, sort_by=sort_by)
        if not with_nav:
            who = handles[0] if len(handles) == 1 else f"any of {len(handles)} programs"
            return (f"modal ← ⚠️ NO NAVIGATOR ACCOUNT YET under {who} — showing EVERY human account instead "
                    f"(#prog-human, chronological) → {destination}")
        note = f"modal ← NAVIGATOR accounts under {', '.join(with_nav)} (chronological) → {destination}"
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
                    "sort_by": "none", "push_to_modal": True, **({"target_tab": tab} if tab else {}),
                },
            )
            return f"modal ← EVERYTHING under {handles[0]} (raw GLIMPSE, Docks descended, document order) → {destination}"
        lens = {
            "kind": "merge",
            "operation": "union",
            "inputs": [{"kind": "subtree", "root_handle": h} for h in handles],
        }
        await wf.call(
            "slice_group", "render",
            {"lens": lens, "sort_by": "none", "push_to_modal": True, **({"target_tab": tab} if tab else {})},
        )
        shown = ", ".join(handles)
        return f"modal ← EVERYTHING under {len(handles)} programs (subtree union, document order) → {destination} [{shown}]"
    label = "HUMAN VIEW" if mode == "human" else "tags"
    if len(handles) == 1:
        reply = await wf.call(
            "lightning_rod", "render_tags",
            {
                "root_handle": handles[0], "tags": tags, "postfix_policy": "slice",
                **CHRONO, "sort_by": sort_by,
                "push_to_modal": True, **({"target_tab": tab} if tab else {}),
            },
        )
        try:
            result = json.loads(reply)
        except json.JSONDecodeError:
            result = {}
        if isinstance(result, dict) and (result.get("success") is False or result.get("error")):
            raise RuntimeError(json.dumps(result.get("error") or result))
        return f"modal ← {label} {tags} under {handles[0]} (chronological) → {destination}"
    lens = {
        "kind": "merge",
        "operation": "union",
        "inputs": [{"kind": "tags", "root_handle": h, "tags": tags} for h in handles],
    }
    await _lens(wf, lens, push=True, tab=tab, sort_by=sort_by)
    shown = ", ".join(handles)
    return f"modal ← {label} union {tags} under {len(handles)} programs (chronological) → {destination} [{shown}]"


# @beacon[
#   id=auto-beacon@run-sa68,
#   role=run,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Lean running/recent jobs and named-program conductors/reports; detail restores nested blocks and full retains exhaustive histories; modal unchanged. Running with --records keeps the same renderer and adds one cache-only records line per program header.,
# ]
async def result_view_targets(handles: list[str], *, no_workflowy: bool = False) -> list[str]:
    """The named handles that are Manager forks' result pages, known by title: --find's cached result pages say so
    at once, its cached root titles or a 📇 card say program; a handle neither knows gets one name read (any read
    failure leaves it to the program path)."""
    from oc_view_find import cached_results, cached_roots, page_title
    from program_cards import ProgramCards
    pages, roots, cards = cached_results(), cached_roots(), ProgramCards()
    found, unknown = [], []
    for handle in handles:
        core = (re.fullmatch(r"\[ap:([A-Za-z0-9]{6})\]", handle.strip()) or [None, ""])[1].upper()
        if core and core in pages:
            found.append(handle)
        elif not (core and (core in roots or cards.load(core))):
            unknown.append(handle)
    if unknown and not no_workflowy:
        try:
            async with Workflowy(lightweight=True) as wf:
                for handle in unknown:
                    with contextlib.suppress(Exception):
                        name, _ = await wf.read_note(handle)
                        if page_title(re.sub(r"^\[name:[^\]]*\]\s*", "", name)):
                            found.append(handle)
        except Exception:  # noqa: BLE001 — no Workflowy: the program path says what it can
            pass
    return [handle for handle in handles if handle in found]


def _indent(text: str, prefix: str = "   ") -> list[str]:
    return [prefix + line if line.strip() else "" for line in str(text or "").splitlines()]


def last_words(sid: str | None, budget: int = 1500) -> tuple[str | None, int | None]:
    """A fork's own final assistant text and its time, from its conversation on either backend (read-only, no
    model); (None, None) when the conversation is trimmed, gone or unreadable."""
    if not sid:
        return None, None
    try:
        for message in reversed(history(sid)):
            if msg_type(message) == "assistant" and msg_text(message).strip():
                text = msg_text(message).strip()
                return (text if len(text) <= budget else text[:budget].rstrip() + " …"), msg_created(message) or None
    except Exception:  # noqa: BLE001
        pass
    return None, None


# @beacon[
#   id=oc-view@run_result_pages,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The named view of a Manager fork's result page (🍴 Result / 🚜 Forklift), routed by title before the program path: its title, the fork's id and Manager session, History's dates, ROUTE, its Programs lines (the page's own: no host scan), its 🗣️ For the human child whole and the fork's last words from its own conversation. Read-only, no model; a question about it says to ask the fork itself (oc.sh ask via published_source.stable_entry), which still holds its context.,
# ]
async def run_result_pages(args: argparse.Namespace, handles: list[str]) -> int:
    """Print each named result page's view (or, with --json, one object per page) → 0; 2 when no page reads."""
    from datetime import datetime
    from oc_view_cache import effective_hint
    from oc_view_find import EASTERN, page_facts, page_title, human_text, read_fork_dates
    from oc_view_now import activity_text
    views = []
    async with Workflowy(lightweight=True) as wf:
        for handle in handles:
            try:
                name, note = await wf.read_note(handle)
            except Exception as error:  # noqa: BLE001
                views.append({"handle": handle, "error": str(error)[:200]})
                continue
            name = re.sub(r"^\[name:[^\]]*\]\s*", "", name)
            note = re.sub(r"^\s*\[note:[^\]\n]*\]\n", "", note.lstrip("\n"))
            _, kind, title, archived = page_title(name) or ("", "fork", _clean_title(name), "📦" in name)
            ap = re.match(r"\[ap:([A-Za-z0-9]{6})\]", name)
            view = {"handle": f"[ap:{ap.group(1).upper()}]" if ap else handle, "kind": kind, "title": title,
                    "archived": archived, **page_facts(note), "human": None}
            if view["humanHandle"]:
                with contextlib.suppress(Exception):
                    view["human"] = human_text((await wf.read_note(view["humanHandle"]))[1])
            views.append(view)
    dates = await asyncio.to_thread(read_fork_dates, [v.get("fork") for v in views])
    question = effective_hint(getattr(args, "hint", None)) is not None
    if getattr(args, "json", False):
        for view in views:
            view["first"], view["last"] = dates.get(view.get("fork") or "", (None, None))
        print(json.dumps({"resultPages": views}, ensure_ascii=False))
        return 0 if any("error" not in v for v in views) else 2
    lines = []
    for view in views:
        if view.get("error"):
            lines.append(f"{view['handle']} · unreadable: {view['error']}")
            continue
        fork, handle = view.get("fork"), view["handle"]
        first, last = dates.get(fork or "", (None, None))
        lines.append(f"{'🚜 Forklift' if view['kind'] == 'forklift' else '🍴 Fork'} result {handle} · {view['title']}")
        lines.append("   " + " · ".join(part for part in (
            f"fork {fork}" if fork else "fork id unknown",
            f"Manager-Session-{view['ms']}" if view.get("ms") else None,
            activity_text(first, last, compact=True) if first or last else "dates unknown (not in History yet)",
            "page 📦 archived" if view["archived"] else "page live") if part))
        if view.get("route"):
            lines.append(f"   ROUTE: {view['route']}")
        if not view.get("reported"):
            lines.append("   No report: the page holds only its stub, so the fork ended before writing one.")
        lines.append("   Programs:" + ("" if view["programs"] else " none listed (a page from before the Programs "
                                                                         "block, or no report)"))
        lines += [f"   - {line}" for line in view["programs"]]
        if view.get("human"):
            lines.append(f"🗣️ For the human {view['humanHandle']}:")
            lines += _indent(view["human"])
        else:
            lines.append("🗣️ For the human: none written (a boom-only result, an older page, or no report)")
        words, at = last_words(fork)
        if words:
            when = datetime.fromtimestamp(at / 1000, EASTERN).strftime("%Y-%m-%d %H:%M ET") if at else None
            lines.append(f"Its last words ({fork}" + (f", {when}" if when else "") + "):")
            lines += _indent(words)
        else:
            lines.append("Its last words: its conversation is not readable here (trimmed or gone); the page is the record.")
        looks = [f"oc.sh human \"{handle}\""]
        if fork:
            looks.append(f"oc.sh ask {fork} (the fork still holds its context)")
        looks.append(f"node read \"{handle}\" for the whole report")
        lines.append("Look closer: " + " · ".join(looks))
        if question and fork:
            from published_source import stable_entry
            lines.append(f"A question about a fork's result goes to the fork itself, not the boom (it answers about "
                         f"programs): bash {stable_entry('scripts/oc.sh', origin=__file__)} ask {fork} --max 540 "
                         f"--when-idle 300 <<'EOF' … EOF")
    print("\n".join(lines))
    return 0 if any("error" not in v for v in views) else 2


async def run(args: argparse.Namespace) -> int:
    if getattr(args, "running", False):
        from oc_running import run_running
        if getattr(args, "json", False):
            from oc_running import run_running_json
            return await run_running_json(no_workflowy=args.no_workflowy, verify_programs=getattr(args, "verify_programs", False))
        if not getattr(args, "records", False):
            return await run_running(no_workflowy=args.no_workflowy, verify_programs=getattr(args, "verify_programs", False))
        return await run_running_records(args)
    from contextlib import AsyncExitStack
    async with AsyncExitStack() as stack:
        wf, error = None, ""
        if args.program and not args.no_workflowy:
            try:
                wf = await stack.enter_async_context(Workflowy(lightweight=True))
            except Exception:  # noqa: BLE001
                error = "Workflowy unavailable; program state/accounts UNKNOWN"
        return await run_selected(args, wf, error)


# @beacon[
#   id=oc-view@classic_claude_selection,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=The Claude sessions the classic view shows, asked not read off every record (contract rev 1 §4): named programs' sessions at any age, their registry sessions and each --sid (exact id, or a cc- prefix's candidates), with every helper beneath them (families, by parent). --title and --recent search every session (Conductor ruling 47: no question answers a substring or the newest entries), so they keep the whole inventory.,
# ]
def classic_claude_selection(args, program_infos) -> dict:
    """oc_claude_view.inventory's selectors for run_selected: {} (the whole inventory) under --title or --recent;
    otherwise the named programs, the registry rows' and the exact --sid sessions by id, a cc- prefix's candidates, and
    `families` seeded with every --sid, so each roster finds its helpers by parent."""
    from oc_claude_view import claude_handle
    if getattr(args, "title", None) or getattr(args, "recent", None):
        return {}
    ids = [row_session_id(r) for info in program_infos for r in info.get("registry") or [] if isinstance(r, dict)]
    prefixes, seeds = [], []
    for handle in getattr(args, "sid", None) or []:
        exact, prefix = claude_handle(handle)
        ids += [exact] if exact else []
        prefixes += [prefix] if prefix else []
        seeds.append(exact or str(handle or "").strip())
    return {"programs": list(getattr(args, "program", None) or []), "ids": [i for i in ids if i],
            "prefixes": prefixes, "families": seeds or True}


# @beacon[
#   id=oc-view@run_selected,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=One 3-backend inventory and selector pass (OpenCode, Claude via classic_claude_selection, and bounded Antigravity/Neon via oc_view_now.agy_inventory / oc_agy.resolve_id + select; explicit --sid agy- skips OpenCode/Claude walks and exits non-zero on unresolved or unavailable handles). Named programs show active + last 3 registry rows (cap line --all, with Antigravity host UNKNOWN when Neon is unreadable) and reports without server totals, telemetry or 96-char bars; lean recent rows (default 15, cap line --recent N) retain one relay batch and no histories; exact SID, detail, full, modal and cache-only records semantics stay intact.,
# ]
async def run_selected(args: argparse.Namespace, wf=None, workflowy_err="") -> int:
    """Project selected entries; worker/helper roster titles keep the header's 180-character task-name budget.

    Explicit programs get kind and Eastern activity beside the existing registry and report sections.
    Lean recent reads one shared proxy batch for its rows' relay markers (one footer line explains them), never
    conversation histories.

    `--records` (recent only here; running has its own entry point) reads each candidate program root once,
    cache-only, and puts its `records:` line directly under that program's header. On that path it REPLACES
    recent's small live verification read (`verify_running_roots`, node.read size_only + node.read), so the
    records path makes no live Workflowy read at all; without the flag nothing about recent changes."""
    programs: list[str] = list(args.program or [])
    modal_note = ""
    program_infos: list[dict[str, Any]] = []
    header_calls = 0

    if programs and wf is not None:
        try:
            for handle in programs:
                if getattr(args, "detail", False) or args.full:
                    program_infos.append(await load_program(wf, handle, compact=not args.full))
                else:
                    program_infos.append(await load_program(wf, handle, compact=True, pointers=False))
            if not args.no_modal:
                ok_handles = [p["handle"] for p in program_infos if not p.get("error")]
                if ok_handles:
                    try:
                        modal_note = await push_modal(wf, ok_handles, args.tags or ["prog"], args.tab, args.modal)
                    except Exception as e:  # noqa: BLE001
                        modal_note = f"modal push FAILED: {str(e)[:200]}"
                else:
                    modal_note = "modal skipped: no program root readable"
            header_calls = getattr(wf, "calls", 0)
        except Exception as e:  # noqa: BLE001
            workflowy_err = f"Workflowy unavailable: {str(e)[:200]}"

    # ---- OpenCode side, then the Claude and Antigravity/Neon hosts in the same shapes (status: busy · bg-wait · …)
    from oc_backend import SeatError, is_agy_handle, is_claude_handle
    raw_sids = list(getattr(args, "sid", None) or [])
    norm_sids = [s.split(":", 1)[1] if isinstance(s, str) and s.startswith(("claude:", "opencode:", "antigravity:")) else s
                 for s in raw_sids]
    agy_only = (bool(norm_sids) and not programs and not getattr(args, "title", None)
                and not getattr(args, "recent", None) and all(is_agy_handle(s) for s in norm_sids))
    if agy_only:
        sessions = []
        status_ok, status = True, {}
        claude = {"ok": True, "sessions": [], "status": {}, "note": ""}
    else:
        try:
            sessions = oc_sessions()
        except Exception as e:  # noqa: BLE001
            print(f"OpenCode unavailable at {OPENCODE_BASE}: {e}")
            return 2
        status_ok, status = oc_status()
        from oc_claude_view import inventory as claude_inventory
        claude = claude_inventory(**classic_claude_selection(args, program_infos))

    agy_state = {"ok": True, "sessions": [], "status": {}, "note": ""}
    agy_by_id: dict[str, dict] = {}
    agy_sid_errors: dict[str, tuple[int, str]] = {}
    need_agy_broad = bool(getattr(args, "title", None) or getattr(args, "recent", None))
    reg_agy_ids = [row_session_id(r) for info in program_infos for r in info.get("registry") or []
                   if isinstance(r, dict) and is_agy_id(row_session_id(r))]
    explicit_agy_handles = [(raw, norm) for raw, norm in zip(raw_sids, norm_sids) if is_agy_handle(norm)]
    if need_agy_broad or programs:
        from oc_view_now import agy_inventory
        agy = agy_inventory() if need_agy_broad else agy_inventory(programs=programs)
        for s in agy.get("sessions") or ():
            agy_by_id[s["id"]] = s
        agy_state["status"].update(agy.get("status_map") or {})
        if agy.get("status") == "unavailable":
            agy_state["ok"] = False
            agy_state["note"] = agy.get("note") or "Antigravity host unavailable; Neon sessions UNKNOWN"
    missing_agy_ids = [rid for rid in dict.fromkeys(reg_agy_ids) if rid not in agy_by_id]
    if explicit_agy_handles or missing_agy_ids:
        import oc_agy
        from claude_headless.agy_reads import PREFIX_AMBIGUOUS, PREFIX_NOT_FOUND
        from oc_view_now import _agy_card_status, _agy_session_from_card
        try:
            conn = oc_agy.connect(wait=False)
        except (SeatError, OSError) as error:
            msg = str(error).splitlines()[0][:180]
            agy_state["ok"] = False
            if not agy_state["note"]:
                agy_state["note"] = f"Antigravity host unavailable ({msg}); Neon sessions UNKNOWN"
            for raw, _norm in explicit_agy_handles:
                agy_sid_errors[raw] = (2, f"Antigravity host unavailable ({msg})")
        else:
            for raw, norm in explicit_agy_handles:
                try:
                    eid = oc_agy.resolve_id(norm, conn)
                    cards = oc_agy.select(conn, "execution_id", eid)
                    if not cards:
                        agy_sid_errors[raw] = (1, f"❌ no Antigravity session on the host matches {raw!r}")
                    for card in cards:
                        s = _agy_session_from_card(card)
                        agy_by_id[s["id"]] = s
                        tok = _agy_card_status(card)
                        if tok:
                            agy_state["status"][s["id"]] = tok
                except SeatError as error:
                    first = str(error).splitlines()[0][:180]
                    if error.code in (PREFIX_NOT_FOUND, PREFIX_AMBIGUOUS, "invalid_handle"):
                        agy_sid_errors[raw] = (1, first)
                    else:
                        agy_state["ok"] = False
                        agy_sid_errors[raw] = (2, first)
                except OSError as error:
                    first = str(error).splitlines()[0][:180]
                    agy_state["ok"] = False
                    agy_sid_errors[raw] = (2, f"Antigravity host unavailable ({first})")
            for rid in missing_agy_ids:
                if rid in agy_by_id:
                    continue
                try:
                    for card in oc_agy.select(conn, "execution_id", rid):
                        s = _agy_session_from_card(card)
                        agy_by_id[s["id"]] = s
                        tok = _agy_card_status(card)
                        if tok:
                            agy_state["status"][s["id"]] = tok
                except (SeatError, OSError) as error:
                    agy_state["ok"] = False
                    if not agy_state["note"]:
                        agy_state["note"] = f"Antigravity host unavailable ({str(error).splitlines()[0][:180]}); Neon sessions UNKNOWN"
                    break
    agy_state["sessions"] = list(agy_by_id.values())
    sessions = sessions + claude["sessions"] + agy_state["sessions"]
    status = {**status, **claude["status"], **agy_state["status"]}

    from oc_running import Owner, brief, metadata, program_handle, verify_running_roots
    from engine.meta.rules import ViewEntries, activity, links
    if programs:
        from oc_view_now import activity_text, first_activity, history_sources, program_kind
        from program_cards import ProgramCards
        history, _, _ = history_sources()
        cards = ProgramCards()
    roots = {}
    for info in program_infos:
        h = program_handle(info.get("ap_core")) or program_handle(info["handle"]) or info["handle"]
        roots[info["handle"]] = {"canonical": h, "validated": bool(info.get("registry")) and not info.get("error"),
                                 "quick": info.get("quick", False),
                                 "name": _clean_title(re.sub(r"^\[name:[^\]]*\]\s*(?:\[ap:[^\]]*\]\s*)?", "", info.get("root_name") or "")),
                                 "registry_rows": info.get("registry") or [],
                                 "registry": [row_session_id(r) for r in info.get("registry") or [] if isinstance(r, dict) and row_session_id(r)]}
    inventory = ViewEntries(sessions, roots)
    verification_notes = []
    records: dict[str, str] = {}
    record_notes: list[str] = []
    if args.recent and not args.no_workflowy:
        # Only small identity/registry reads for recent candidates, never a global snapshot.
        candidates = [e.key[1] for e in inventory.job_recent[:args.recent] if e.key[0] == "program" and e.key[1] not in roots]
        if getattr(args, "records", False):
            # One cache-only plain note read per candidate root serves the records lines; the old live
            # --verify-programs read (node.read size_only + node.read) is not entered on this path.
            records, record_notes = await read_program_records_bounded(candidates)
        else:
            facts, verification_notes = await verify_running_roots(candidates)
            roots.update(facts)
            inventory = ViewEntries(sessions, roots)
    sessions = list(inventory.by_id.values())

    def st_of(sid: str, t: dict) -> str:
        if is_agy_id(sid):
            return status.get(sid, "idle") if agy_state["ok"] else "UNKNOWN"
        if is_claude_id(sid):
            return status.get(sid, "idle") if claude.get("ok", True) else "UNKNOWN"
        if status_ok:
            return status.get(sid, "idle")
        return "UNKNOWN"
    by_id = {s.get("id"): s for s in sessions}
    kids_of: dict[str, list[dict]] = {}
    for s in sessions:
        p = s.get("parentID")
        if p:
            kids_of.setdefault(p, []).append(s)

    emitted_histories = set()

    def emit_workers(workers, indent=""):
        if not workers:
            return
        def emit(text):
            print(indent + text)
        workers = sorted(workers, key=lambda w: (-activity(w), w["id"]))
        live = [w for w in workers if status_ok and st_of(w["id"], {}) != "idle"]
        emit(f"  workers/helpers: {len(workers)} total, {len(live) if status_ok else 'UNKNOWN'} live")
        if args.workers == "all" or args.full:
            chosen = workers
        elif args.workers == "current":
            chosen = (live or workers)[:1]
        elif args.workers:
            try:
                chosen = workers[:max(0, int(args.workers))]
            except ValueError:
                chosen = workers[:6]
                emit("    note: --workers expects current | all | N; showing up to 6")
        else:
            chosen = live + [w for w in workers if w not in live][:max(0, 6 - len(live))]
        for w in chosen:
            owner = inventory.owners.owner(w["id"])
            md = metadata(w)
            parent = next(iter(links(w)), None)
            emit(f"    · {w['id']} · {st_of(w['id'], {}):7} · {ago((w.get('time') or {}).get('updated')):>8} · "
                  f"{brief(md.get('kind') or 'worker', 20)}/{brief(w.get('agent') or md.get('agent') or '?', 35)} · {brief(w.get('title'), 180)}"
                  + (f" ← {brief(parent, 36)}" if parent else "")
                  + (f" · {brief(phase_note(w), 80)}" if phase_note(w) else "")
                  + (f" · ! {brief(owner.problem, 100)}" if owner.problem else ""))
        if len(chosen) < len(workers):
            from oc_common import cap_line
            emit("    " + cap_line(len(workers) - len(chosen), flag="--workers all", noun="older workers"))

    def emit_session(sid: str, s: dict, why: str, n_lines: int | None = None, workers=None, purpose=False,
                     indent="", gap=True) -> None:
        def emit(text=""):
            for line in text.split("\n"):
                print(indent + line if line else "")
        t = s.get("time") or {}
        st = st_of(sid, t)
        if workers is None:
            entry = inventory.groups.get(inventory.keys.get(sid))
            workers = inventory.workers(entry, sid) if entry else kids_of.get(sid, [])
        live_workers = [w for w in workers if st_of(w["id"], w.get("time") or {}) not in ("idle", "idle?")]
        if gap:
            emit()
        emit(f"▶ {brief(s.get('title') or '(untitled)', 180)}")
        emit(f"  sid={sid}  status={st}  updated={ago(t.get('updated'))}  created={ago(t.get('created'))}  [{why}]")
        if phase_note(s):
            emit(f"  {brief(phase_note(s), 180)}")
        owner = inventory.owners.owner(sid)
        if owner.kind == "unknown":
            emit("  ownership: UNKNOWN/unclassified")
        if owner.problem:
            emit(f"  ownership: ! {brief(owner.problem, 180)}")
        if inventory.problems.get(sid):
            emit(f"  ownership: ! {inventory.problems[sid]}")
        emit_workers(workers, indent)
        if status_ok and live_workers:
            emit("  ⇒ active child/helper observed; this does not establish the parent's exact wait state.")
        elif st == "idle":
            emit("  ⇒ idle; read the tail — a question means it's waiting on you, a resume sentence means open the next session.")
        emit(THIN)
        if not args.full:
            try:
                emitted_histories.add(sid)
                lines, total = recent_lines(sid, args.lines if n_lines is None else n_lines, 220, purpose=purpose)
                emit(f"  first-line message summary: up to {len(lines)} messages (of {total}" + ("; includes first purpose/ignition line" if purpose else "") + f"; --full for the {args.bytes}-byte tail):")
                for l in lines:
                    emit(f"    {l}")
            except Exception as e:  # noqa: BLE001
                emit(f"  messages unavailable: {e}")
            return
        try:
            emitted_histories.add(sid)
            chunks, total = tail_text(sid, args.bytes, args.show_tools)
            emit(f"  tail: last ≤{args.bytes} bytes of text parts (of {total} messages)")
            emit()
            for c in chunks:
                emit(c)
                emit()
        except Exception as e:  # noqa: BLE001
            emit(f"  tail unavailable: {e}")

    def emit_registry(registry: list[dict]) -> None:
        if not registry:
            return
        from oc_common import cap_line
        ordered = sorted(registry, key=lambda r: int(r.get("number") or 0))
        if getattr(args, "all", False) or args.full:
            shown = ordered
        else:
            keep = max(3, getattr(args, "conductors", 3))
            tail_ids = {id(r) for r in ordered[-keep:]}
            shown = [r for r in ordered if id(r) in tail_ids
                     or str(r.get("state") or "").strip().lower() not in ("", "stopped", "closed", "done")]
        omitted = len(ordered) - len(shown)
        print(f"registry ({len(ordered)} sessions):")
        if omitted:
            print("  " + cap_line(omitted, flag="--all", noun="earlier registry rows"))
        for row in shown:
            sid = row_session_id(row)
            claude_unknown = (sid or "").startswith("cc-") and not claude["ok"]
            agy_unknown = (sid or "").startswith("agy-") and not agy_state["ok"]
            live = ("live" if sid in by_id
                    else "Claude host UNKNOWN" if claude_unknown
                    else "Antigravity host UNKNOWN" if agy_unknown
                    else "deleted/absent" if sid
                    else "unbound")
            human = " human" if row.get("human_present") else ""
            report = f" report={row['report']}" if row.get("report") else ""
            print(f"  -{int(row.get('number', 0)):03d} {row.get('entry_action', '?'):7} state={row.get('state', '?')}{human} "
                  f"sid={sid or 'null'} [{live}]{report}")

    selected = {}
    info_by_key = {}
    for info in program_infos:
        h = inventory.owners.aliases.get(info["handle"], program_handle(info["handle"]) or info["handle"])
        info_by_key[("program", h)] = info
    for handle in programs:
        h = inventory.owners.aliases.get(handle, program_handle(handle) or handle)
        selected[("program", h)] = "explicit program"
    for sub in args.title or []:
        for e in inventory.recent:
            # Include Manager-direct native jobs; helpers don't turn title matching into independent programs.
            if any(sub.lower() in (s.get("title") or "").lower() for s in e.members
                   if not s.get("parentID") or s in e.leads):
                selected.setdefault(e.key, f"title contains '{sub}'")
    explicit_sids = []
    sid_failure_rc = 0
    for raw_sid, sid in zip(raw_sids, norm_sids):
        # an explicit --sid selects ANY session, a worker (child) included; resolved per backend without silent fall-through
        from oc_claude_view import resolve_agy_session, resolve_claude_session
        from oc_common import resolve_session_id
        if is_agy_handle(sid):
            if raw_sid in agy_sid_errors:
                err_rc, err_msg = agy_sid_errors[raw_sid]
                print(f"  (note: --sid {raw_sid}: {err_msg})")
                sid_failure_rc = max(sid_failure_rc, err_rc)
                continue
            try:
                explicit_sids.append(resolve_agy_session(sid, sessions)["id"])
            except SystemExit as e:
                print(f"  (note: --sid {raw_sid}: {str(e).strip()})")
                sid_failure_rc = max(sid_failure_rc, 2 if not agy_state["ok"] else 1)
            continue
        try:
            resolve = resolve_claude_session if is_claude_handle(sid) else resolve_session_id
            explicit_sids.append(resolve(sid, sessions)["id"])
        except SystemExit as e:
            print(f"  (note: --sid {raw_sid}: {str(e).strip()})")
            backend_down = ((is_claude_handle(sid) and not claude.get("ok", True))
                            or (not is_claude_handle(sid) and not status_ok))
            sid_failure_rc = max(sid_failure_rc, 2 if backend_down else 1)
    if args.recent:
        for e in inventory.job_recent[:args.recent]:
            selected.setdefault(e.key, "recent activity")

    banner = "ONE BOOM" if len(programs) <= 1 else f"ONE BOOM × {len(programs)} PROGRAMS"
    if programs:
        banner += " · " + " · ".join(programs)
    if args.recent and not programs and not args.title and not args.sid:
        print(f"RECENT · {min(args.recent, len(inventory.job_recent))} of {len(inventory.job_recent)} logical entries"
              + ("" if status_ok else " (status UNKNOWN — endpoint unavailable; timestamps are not liveness)"))
    else:
        print(banner)
        if not status_ok:
            print("note: OpenCode status UNKNOWN — endpoint unavailable; timestamps are not liveness")
        if args.recent:
            print(f"Recent: {min(args.recent, len(inventory.job_recent))} of {len(inventory.job_recent)} logical entries")
    if claude.get("note"):
        print(claude["note"])
    if agy_state.get("note"):
        print(agy_state["note"])
    for note in verification_notes:
        print(f"note: {note}")
    for note in record_notes:
        print(f"note: {note}")
    if workflowy_err:
        print(workflowy_err)
    if modal_note:
        print(modal_note)

    proxy = None
    lean_lines: list[str] = []
    if any(why == "recent activity" for why in selected.values()) and not args.full and not getattr(args, "detail", False):
        from oc_running import proxy_states
        proxy = proxy_states()
    for idx, (key, why) in enumerate(selected.items()):
        e = inventory.groups.get(key)
        info = info_by_key.get(key)
        lean_recent = bool(e and why == "recent activity" and not args.full and not getattr(args, "detail", False))
        if idx > 0 and not lean_recent:
            print()
        if lean_recent:
            from oc_running import render_lean_entry
            lines = render_lean_entry(inventory, e, status_ok, status, proxy=proxy)
            lean_lines.extend(lines)
            print(lines[0])
            record = record_for(records, key[1]) if key[0] == "program" else ""
            if record:
                print("  " + record)
            for line in lines[1:]:
                print(line)
            continue
        print(e.label if e else inventory.owners.label(Owner("program", key[-1], "selector")))
        if key[0] == "program":
            record = record_for(records, key[1])
            if record:
                print("  " + record)
        if e:
            print(f"  {len(e.members)} observed sessions · latest activity {ago(e.updated)} · [{why}]")
        if why == "explicit program":
            ap = AP_RE.fullmatch(key[-1])
            core = ap[1].upper() if ap else None
            prior = history.get(core) or {}
            if info and "quick" in info:      # Room.policy(P)'s typed kind, read by the inventory above
                kind = "quick" if info["quick"] else "full"
            else:                             # its card's recorded kind, else Meta's, else unknown (never a title)
                import oc_meta
                kind = program_kind(cards.load(core) if core else None) or (
                    program_kind(held=oc_meta.kinds([f"[ap:{core}]"]).get(f"[ap:{core}]")) if core else None)
            first = first_activity(e.members if e else (), prior.get("first"))
            last = (e.updated if e else None) or prior.get("last")
            print(f"  {kind + ' program' if kind else 'program kind unknown'} · {activity_text(first, last)}")
        if info:
            if info.get("error"):
                print(f"Workflowy: {info['error']}")
            for l in info.get("state_lines") or []:
                print(l)
            emit_registry(info.get("registry") or [])
            for l in info.get("pointers") or []:
                print(l)
        if not e:
            print("  No matching observed sessions.")
            continue
        if key in info_by_key or why == "explicit program":
            if not args.full and not getattr(args, "detail", False):
                from oc_view_reports import program_reports, report_messages
                lines, emitted = await program_reports(inventory, e, info, args, status_ok, status, report_messages, ago, wf=wf)
                emitted_histories.update(emitted)
                for line in lines:
                    print(line)
                continue
        if e.conductors:
            rows = e.conductors
            # Keep ignition/current context and make all omissions explicit; --full is exhaustive.
            shown = rows if args.full else [s for s in rows if s in rows[:1] + rows[-5:] or (status_ok and st_of(s["id"], {}) != "idle")]
            omitted = [s for s in rows if s not in shown]
            print(f"  conductors: {len(rows)} observed, {len(shown)} message summaries; ascending registry/metadata/title number")
            if omitted:
                print(f"  … {len(omitted)} older conductor summaries omitted (--full for every tail):")
                for s in omitted[:6]:
                    print(f"    -{e.numbers[s['id']] or '?'} · {s['id']} · {st_of(s['id'], {})} · updated={ago(activity(s))} · {len(inventory.workers(e, s['id']))} workers/helpers")
                if len(omitted) > 6:
                    print(f"    … {len(omitted) - 6} additional older conductors counted, not listed")
            assigned = set()
            for index, s in enumerate(shown):
                workers = inventory.workers(e, s["id"])
                assigned.update(w["id"] for w in workers)
                n = args.lines if getattr(args, "lines_explicit", False) or s == rows[-1] else (5 if len(rows) == 2 else 3)
                number = e.numbers[s["id"]]
                emit_session(s["id"], s, f"conductor #{number:03d}" if number is not None else "conductor; registry number unknown",
                             n, workers=workers, purpose=s != rows[-1] and not getattr(args, "lines_explicit", False),
                             indent="  ", gap=index > 0)
            remaining = [w for w in inventory.workers(e) if w["id"] not in assigned]
            if remaining:
                print("  Other program workers/helpers (including those beneath omitted conductors):")
                emit_workers(remaining, indent="  ")
        elif e.key[0] == "program":
            print("  No conductor session observed; ownership group retained. No worker histories requested in compact mode.")
            emit_workers(inventory.workers(e), indent="  ")
        else:
            lead = (e.leads or e.members)[0]
            emit_session(lead["id"], lead, why, workers=[s for s in e.members if s != lead and metadata(s).get("kind") != "warm"],
                         indent="  ", gap=False)
        if args.full:
            for s in e.members:
                if s["id"] not in emitted_histories and metadata(s).get("kind") != "warm":
                    emit_session(s["id"], s, "owned worker/helper history", workers=[], indent="  ")

    for sid in dict.fromkeys(explicit_sids):
        if sid not in emitted_histories:
            emit_session(sid, by_id[sid], "explicit --sid")
        else:
            print(f"explicit --sid {sid}: already shown above")
    if args.recent and len(inventory.job_recent) > args.recent:
        from oc_common import cap_line
        print(cap_line(len(inventory.job_recent) - args.recent, flag="--recent N", noun="older entries"))
    if proxy is not None:
        from oc_relay_marker import relay_footer
        for line in relay_footer(lean_lines, proxy):
            print(line)
    if not selected and not explicit_sids:
        if sid_failure_rc:
            return sid_failure_rc
        print("No sessions selected. Give a program handle, or --title / --sid / --recent.")
        return 0 if status_ok else 2
    return 0 if (status_ok and (not agy_only or agy_state["ok"])) else 2


FIND_FLAGS = {"--find", "--find-file", "--find-agent", "--since", "--wait", "--wait-on", "--refresh", "--no-chinese"}


def route_find(ap: argparse.ArgumentParser, args: argparse.Namespace, argv: list[str], finds: list[str]) -> None:
    """--find QUESTION, or --wait-on find-…: the program search (oc_view_find.run_find), beside its own flags only."""
    if finds and len(finds) != len(args.wait_on or []):
        ap.error("--wait-on mixes program searches (find-…) and boom builds: wait on each separately")
    if finds and args.find is not None:
        ap.error("--wait-on resumes an earlier search's wait: give no new --find question")
    stray = [arg.split("=", 1)[0] for arg in argv if arg.startswith("-") and arg != "-" and arg != args.find
             and arg.split("=", 1)[0] not in FIND_FLAGS]
    if stray:
        ap.error(f"{stray[0]} does not combine with --find; it takes only " + ", ".join(sorted(FIND_FLAGS - {'--find'})))
    if args.program:
        ap.error("--find takes one question: use --find-file PATH, or --find-file - with a quoted heredoc")
    if args.wait is not None and args.wait < 0:
        ap.error("--wait expects a nonnegative number of seconds")
    if args.since:
        from oc_view_now import window_seconds
        try:
            window_seconds(args.since)
        except ValueError as error:
            ap.error(str(error))
    if args.find is not None:
        from oc_view_cache import normalize_hint
        from oc_common import read_text_source
        question = read_text_source("-", strip=False) if args.find == "-" else args.find
        args.find = normalize_hint(question)
        if not (args.find or "").strip():
            ap.error("--find needs a question: what Dan remembers about the program")
    from oc_view_find import run_find
    sys.exit(run_find(args))


HISTORY_FLAGS = {"--asked": {"--since", "--limit", "--all", "--json"}, "--answer": {"--json", "--keep-under"}}
KEEP_UNDER = re.compile(r"\[ap:[A-Za-z0-9]+\]|[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}|[0-9a-fA-F]{8,32}")


def route_history(ap: argparse.ArgumentParser, args: argparse.Namespace, argv: list[str]) -> None:
    """--asked and --answer RUN: the boom's history, read from the slim records alone (oc_view_run.show_asked,
    show_answer): no build, no model, no Workflowy write (but --answer's own --keep-under node)."""
    if args.asked and args.answer is not None:
        ap.error("--asked lists a program's questions and --answer RUN reads one: give one of them")
    verb = "--asked" if args.asked else "--answer"
    allowed = HISTORY_FLAGS[verb] | {verb, "--standalone", "-v", "--verbose"}  # the last three change nothing here
    stray = [arg.split("=", 1)[0] for arg in argv if arg.startswith("-") and arg.split("=", 1)[0] not in allowed
             and arg not in (args.answer, args.since)]
    if stray:
        ap.error(f"{stray[0]} does not combine with {verb}, which only looks; it takes "
                 + ", ".join(sorted(HISTORY_FLAGS[verb])))
    from oc_view_run import show_answer, show_asked
    if args.answer is not None:
        if len(args.program) > 1:
            ap.error("--answer RUN reads one stored answer: name at most its program")
        for handle in args.keep_under or []:
            if not KEEP_UNDER.fullmatch(handle.strip()):
                ap.error(f"--keep-under {handle!r}: give a Workflowy handle, [ap:CORE], a UUID or its 8-hex segment")
        sys.exit(show_answer(args.answer.strip(), program=(args.program or [None])[0], keep_under=args.keep_under,
                             json_mode=args.json))
    if len(args.program) != 1:
        ap.error('--asked lists one program\'s questions: name it, e.g. oc.sh view "[ap:PROG]" --asked')
    if args.limit is not None and args.limit < 0:
        ap.error("--limit expects 0 (every question) or a positive number")
    since = None
    if args.since:
        from oc_view_cache import since_epoch
        try:
            since = since_epoch(args.since)
        except ValueError as error:
            ap.error(str(error))
    limit = 0 if args.all else args.limit
    sys.exit(show_asked(args.program[0], since=since, limit=limit, json_mode=args.json))


BOOM_SEAT_LAUNCHERS = ("oc_view.answer", "oc_view.research")   # the boom's own seats: the answering agent, the gatherer


def boom_seat_caller(env=None, *, read=None, runtime=None) -> str | None:
    """The boom launcher (oc_view.answer, the answering agent; oc_view.research, the gatherer) that the calling
    conversation's own launch stamp names, or None: no session id (a terminal), another launcher, an unstamped or
    unreadable record. One read of the caller's own host record or OpenCode session (oc_managers.read_own), never a
    guess, so a boom seat's slip into a summary build cannot recurse ([ap:GMOCN3] §7.3). `runtime` (claude,
    opencode) replaces the nearest-ancestor reading."""
    env = os.environ if env is None else env
    try:
        import oc_doorbell
        import oc_managers
        import oc_stamp
        caller = oc_managers.caller_of({}, {}, env, runtime or oc_doorbell.nearest_runtime(env))
        if not caller["conversation"]:
            return None
        record = (read or oc_managers.read_own)(caller["backend"], caller["conversation"])
        launcher = (oc_stamp.read_launch_stamp(record) or {}).get("launcher")
    except Exception:  # noqa: BLE001 — an unreadable identity never stops a look
        return None
    return launcher if launcher in BOOM_SEAT_LAUNCHERS else None


def _tool_size(value):
    """--tools SIZE → oc_view_cache.tool_numbers' dict; its ValueError is the flag's argparse error, so a handle
    written after --tools is refused as an invalid size, never swallowed."""
    from oc_view_cache import tool_numbers
    try:
        return tool_numbers(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from None


def _combiner_model(value):
    """--combiner-model MODEL[:EFFORT] → "model:effort" by the sealed writer's common grammar, xhigh
    when unsuffixed); anything else is the flag's argparse error."""
    from oc_view_summary import combiner_choice
    try:
        if not str(value or "").strip():
            raise ValueError("a Claude model id is required, e.g. claude-opus-5-5:xhigh")
        return ":".join(combiner_choice(value))
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from None


def _check_model(value):
    """--check-model MODEL[:EFFORT] → "model:effort" by oc_ask.check_choice, the rule the agents' own oc.sh ask calls
    apply (a Claude id or enabled OpenCode reference, xhigh when unsuffixed); anything else is the flag's argparse error."""
    import oc_ask
    if not str(value or "").strip():
        raise argparse.ArgumentTypeError(f"a Claude model id is required, e.g. {oc_ask.CHECK_MODEL}")
    try:
        return ":".join(oc_ask.check_choice(value))
    except oc_ask.Refused as error:
        raise argparse.ArgumentTypeError(str(error)) from None


def _sealed_model(ap, value, twin, parse, default):
    """A tool-mode sealed call's model: the flag's value (already parsed), else its environment twin (`twin`, parsed
    the same way: a bad value refuses), else `default`; returned as the "model:effort" the run records."""
    if value is not None:
        return value
    raw = (os.environ.get(twin) or "").strip()
    try:
        return parse(raw or default)
    except argparse.ArgumentTypeError as error:
        ap.error(f"{twin}={raw!r}: {error}")


def _boom_not_migrated(error) -> bool:
    """Whether error is a typed pre-cutover refusal: Boom, or the program records' own gate (both exit 75)."""
    try:
        from engine.prog.boom import BoomNotMigrated
        from engine.store import ProgNotMigrated
    except ImportError:
        return False
    return isinstance(error, (BoomNotMigrated, ProgNotMigrated))


def _boom_migration_exit(error, *, json_mode: bool) -> None:
    """Fail closed before migration: a typed machine envelope under --json, plain words otherwise, exit 75."""
    if json_mode:
        print(json.dumps({"schemaVersion": 1, "status": "error", "code": "boom_migration_pending",
                          "error": str(error)}, ensure_ascii=False))
    else:
        print(f"boom_migration_pending: {error}", file=sys.stderr)
    sys.exit(75)


# @beacon[
#   id=oc-view@main,
#   slice_labels=opc-basic,opc-boom,
#   kind=ast,
#   comment=Route usage before summary options and otherwise retain history selectors standing accounts and tool questions; explicit sealed-model flags and environment values precede reversible crunch choices. Keep question normalization and wait-on receipt restoration without resending; a durable --operation-id is validated before any run, and a pre-cutover BoomNotMigrated refusal exits 75 with boom_migration_pending across --asked/--answer (route_history), --wait-on (find_run) and every dispatch path.,
# ]
def main(argv: list[str] | None = None) -> None:
    """Route usage, selectors and accounts; load literal prose through the shared funnel."""
    argv = list(sys.argv[1:] if argv is None else argv)
    flags = argv[:argv.index("--")] if "--" in argv else argv
    if "--usage" in flags:
        from oc_view_usage import run_usage
        sys.exit(run_usage(argv))

    from oc_view_cache import TOOL_DEFAULT_SIZE, TOOL_MAX_TOKENS, TOOL_MIN_TOKENS, TOOL_SIZES, tool_numbers
    from oc_view_summary import DEFAULT_MODEL, TOOL_COMBINER_MODEL
    from oc_common import prose_flag
    ap = argparse.ArgumentParser(
        usage="oc.sh view [program ...] [-v] [--running | --recent [N] | --find Q | --asked | --answer RUN | --usage] [options]",
        description="One boom: NOW (48h), -v rich/accounts, --running, --recent [N], named, --usage.",
        epilog="Docs: docs/REFERENCE.md (The boom).",
    )
    ap.add_argument("--since", metavar="SPAN", help="NOW/--asked/--find window (default 48h)")
    ap.add_argument("--json", action="store_true", help="JSON (NOW, --running, --asked/--answer, named -v)")
    ap.add_argument("-v", "--verbose", action="store_true",
                    help="rich view: card, messages and standing account")
    ap.add_argument("--all", action="store_true", help="include all capped rows (NOW, named registry, --asked)")
    ap.add_argument("--no-summary", dest="summary", action="store_false",
                    help="omit account; no model/agent (beats --tools/--hint)")
    ap.add_argument("--refresh", action="store_true",
                    help="force full rebuild (bypass cache and 1h retry wait)")
    sizes = ", ".join(f"{name} ({tokens // 1000}K{', default' if name == TOOL_DEFAULT_SIZE else ''})"
                      for name, tokens in TOOL_SIZES.items())
    ap.add_argument("--tools", metavar="SIZE", nargs="?", type=_tool_size, const=tool_numbers(None), default=None,
                    help=f"tool budget (-v): {sizes}; {TOOL_MIN_TOKENS // 1000}K-{TOOL_MAX_TOKENS // 1000}K")
    ap.add_argument("--answer-agent", metavar="AGENT", default=None,
                    help="answering agent (default: the boom_answerers ladder on [ap:UM3CSW], as config/claude-crunch.json "
                         "may replace it; quick-opus55-xhigh when neither reads)")
    ap.add_argument("--research-agent", metavar="AGENT", default=None,
                    help="gatherer (default: the boom_gatherers ladder on [ap:UM3CSW], as config/claude-crunch.json may "
                         "replace it; quick-grok47sub-xhigh when neither reads)")
    ap.add_argument("--helper-agent", metavar="AGENT", default=None,
                    help="gatherer helper (default quick-ds41go-flash)")
    ap.add_argument("--combiner-model", metavar="MODEL[:EFFORT]", type=_combiner_model, default=None,
                    help=f"question selector (default {TOOL_COMBINER_MODEL})")
    ap.add_argument("--check-model", metavar="MODEL[:EFFORT]", type=_check_model, default=None,
                    help="ask checker (default claude-haiku-5-5:xhigh)")
    ap.add_argument("--no-chinese", action="store_true",
                    help="forbid Chinese providers (OC_VIEW_NO_CHINESE=1)")
    ap.add_argument("--wait", metavar="SECONDS", type=int, default=None,
                    help="wait for build (pending: 0 Manager, 2 others/JSON)")
    ap.add_argument("--wait-on", metavar="RUN", action="append", default=None,
                    help="resume waiting on RUN and show account (default 540s)")
    ap.add_argument("--operation-id", metavar="ID", default=None,
                    help="stable operation id for Boom rebuild/ask dedup")
    ap.add_argument("--summary-model", metavar="MODEL", default=None,
                    help=f"-v standing writer (default {DEFAULT_MODEL})")
    prose_flag(ap, "--find", metavar="QUESTION", default=None, strip=False,
               help="find programs (pending: 0 Manager, 2 others)")
    ap.add_argument("--find-agent", metavar="AGENT", default=None,
                    help="--find seat agent (default helpers ladder)")
    prose_flag(ap, "--hint", metavar="TEXT", default=None, strip=False, allow_empty=True,
               help="question for one program (tool mode, cached)")
    ap.add_argument("--standalone", action="store_true",
                    help="accepted and ignored (all questions share history)")
    ap.add_argument("--asked", action="store_true", help="list stored questions for one program (free)")
    ap.add_argument("--answer", metavar="RUN", default=None,
                    help="print stored question and answer verbatim (free)")
    ap.add_argument("--limit", metavar="N", type=int, default=None, help="--asked row limit (default 10; 0 or --all)")
    ap.add_argument("--keep-under", metavar="HANDLE", action="append", default=None,
                    help="save 🧾 Answer node under HANDLE (repeatable)")
    ap.add_argument("--prompt-author", action="store_true",
                    help="mark question as prompt author's (never asked)")
    ap.add_argument("--running", action="store_true",
                    help="active sessions server-wide (no histories/modal)")
    ap.add_argument("--verify-programs", action="store_true",
                    help="--running: bounded Workflowy check (not --records)")
    ap.add_argument("--records", action="store_true",
                    help="NOW/--running/--recent: cache-only records line")
    ap.add_argument("program", nargs="*", help="program handle(s), e.g. [ap:K7M2QF]")
    prose_flag(ap, "--title", action="append", help="select sessions matching title (repeatable)")
    ap.add_argument("--sid", action="append", help="select explicit session ses_… or cc-… (repeatable)")
    # --r was the unambiguous abbreviation for --recent before --running existed.
    ap.add_argument("--recent", "--r", metavar="N", nargs="?", const=RECENT_DEFAULT, type=int, default=0,
                    help=f"lean N logical entries by recent activity (def {RECENT_DEFAULT})")
    ap.add_argument("--bytes", metavar="N", type=int, default=5000,
                    help="--full: tail budget per session (default 5000)")
    ap.add_argument("--full", action="store_true", help="exhaustive --bytes tail for every owned session")
    ap.add_argument("--detail", action="store_true",
                    help="detailed blocks/rosters for recent or named views")
    ap.add_argument("--conductors", metavar="N", type=int, default=3,
                    help="named: last N registry conductors (default 3)")
    ap.add_argument("--finished", metavar="N", type=int, default=5,
                    help="named: N newest finished + all live workers (def 5)")
    ap.add_argument("--lines", metavar="N", type=int, default=10,
                    help="current conductor recent first-line msgs (def 10)")
    ap.add_argument("--tab", metavar="NAME", default="BOOM",
                    help="target Workflowy tab for modal (default BOOM)")
    ap.add_argument("--modal", metavar="MODE", choices=["navigator", "human", "all", "tags"], default="navigator",
                    help="modal: navigator (default) | human | all | tags")
    ap.add_argument("--tags", metavar="TAG", nargs="+", default=None,
                    help="tag families for --modal tags (default prog)")
    ap.add_argument("--workers", metavar="W", default=None,
                    help="named/--detail workers: current | all | N")
    ap.add_argument("--no-modal", action="store_true", help="skip Workflowy modal push")
    ap.add_argument("--no-workflowy", action="store_true", help="skip Workflowy entirely")
    ap.add_argument("--show-tools", action="store_true", help="include one-line tool-call markers in tails")
    for act in ap._actions:
        flag = act.option_strings[0] if act.option_strings else ""
        if flag.endswith("-file") and act.help and "quoted heredoc" in act.help:
            act.help = f"UTF-8 file or - (stdin) for {flag[:-5]}"
    # --research is gone ([ap:GMOCN3] §12), an ordinary argparse error: argparse would otherwise read it as an
    # abbreviation of --research-agent and take the next argument (often the program) as an agent name.
    if any(arg == "--research" for arg in argv):
        ap.error("unrecognized arguments: --research")
    args = ap.parse_args(argv)
    if args.operation_id is not None and not OPERATION_ID.fullmatch(args.operation_id):
        ap.error(f"--operation-id {args.operation_id!r}: expected 8..128 of [A-Za-z0-9._-]")
    if args.standalone:
        # Dan: "no standalone mode". Accepted and ignored, never refused (a legacy receipt's mark, on --wait-on, below).
        print("--standalone is ignored: every question joins the program's shared history.", file=sys.stderr)
        args.standalone = False
    if args.asked or args.answer is not None:
        try:
            route_history(ap, args, argv)
        except Exception as error:
            if not _boom_not_migrated(error):
                raise
            _boom_migration_exit(error, json_mode=args.json)
    if args.limit is not None:
        ap.error("--limit belongs to --asked")
    for handle in args.keep_under or []:
        if not KEEP_UNDER.fullmatch(handle.strip()):
            ap.error(f"--keep-under {handle!r}: give a Workflowy handle, [ap:CORE], a UUID or its 8-hex segment")
    finds = [run_id for run_id in args.wait_on or [] if str(run_id).startswith("find-")]
    if args.find is not None or finds:
        route_find(ap, args, argv, finds)
    if args.find_agent is not None:
        ap.error("--find-agent belongs to --find")
    if args.tools is not None:
        args.verbose = True
    from oc_view_cache import normalize_hint
    args.hint = normalize_hint(args.hint)
    if args.wait is not None and args.wait < 0:
        ap.error("--wait expects a nonnegative number of seconds")
    args.wait_on_runs = []
    if args.wait_on:
        if args.program or args.hint is not None or args.refresh:
            ap.error("--wait-on resumes an earlier build's wait: give no program, question or --refresh")
        from oc_view_run import find_run
        try:
            runs = [find_run(run_id) for run_id in args.wait_on]
        except Exception as error:
            if not _boom_not_migrated(error):
                raise
            _boom_migration_exit(error, json_mode=args.json)
        missing = [run_id for run_id, run in zip(args.wait_on, runs) if not run]
        if missing:
            ap.error(f"--wait-on {missing[0]}: no such boom build receipt")
        if len({(run.get("hint"), bool(run.get("standalone")), isinstance(run.get("tools"), dict)) for run in runs}) > 1:
            ap.error("--wait-on builds for different questions: wait on each separately")
        args.program = list(dict.fromkeys(run["target"] for run in runs))
        args.hint, args.verbose = runs[0].get("hint"), True
        args.standalone = bool(runs[0].get("standalone"))  # the receipt's, so the second look keeps its key
        args.prompt_author = bool(runs[0].get("promptAuthor"))  # and its asker, so the second look claims nothing
        args.no_chinese = args.no_chinese or any(run.get("noChinese") for run in runs)  # and its rule
        # A tool build's receipt keeps its size and every override, so the second look keeps its key and choices.
        args.tools = runs[0]["tools"] if isinstance(runs[0].get("tools"), dict) else None
        if args.tools:
            args.research_agent = runs[0].get("researchAgent")
            args.answer_agent, args.helper_agent = runs[0].get("answerAgent"), runs[0].get("helperAgent")
            args.check_model, args.combiner_model = runs[0].get("checkModel"), runs[0].get("combinerModel")
        args.wait = 540 if args.wait is None else args.wait
        args.wait_on_runs = [(run["program"], run["runId"]) for run in runs]
    from oc_view_cache import effective_hint
    question = effective_hint(args.hint) is not None
    if args.keep_under and not question:
        ap.error("--keep-under keeps a question's answer: ask one (-v with --hint or --hint-file), or name a stored "
                 "one with --answer RUN")
    if question and args.verbose and args.summary and not args.wait_on and args.tools is None:
        # One boom, look or ask ([ap:UZA2ED] §4): a question is a tool question, at the default size unless --tools
        # sets one (the receipt decides on --wait-on).
        args.tools = tool_numbers(None)
    overrides = [flag for flag, given in (("--answer-agent", args.answer_agent), ("--helper-agent", args.helper_agent),
                                          ("--combiner-model", args.combiner_model),
                                          ("--check-model", args.check_model)) if given is not None]
    if overrides and args.tools is None:
        ap.error(f"{overrides[0]} belongs to a question (tool mode)")
    if args.tools is not None and args.summary and not args.wait_on:
        # [ap:GMOCN3] §2.1: one named program and a question; the standing account's writer has no place here.
        if not question:
            ap.error("--tools answers a question: the standing account needs no tools")
        if len(args.program) != 1:
            ap.error("a question goes to one program: name it; with no question, -v shows every program's standing account")
        if args.summary_model is not None:
            ap.error("--summary-model names the standing account's writer, which a question never calls: the combiner "
                     "has --combiner-model")
        from oc_ask import CHECK_MODEL
        # Each sealed call's model: the flag, else its OC_VIEW_* twin, else the default; the run records what was used.
        from claude_crunch import sealed_model
        args.combiner_model = _sealed_model(ap, args.combiner_model, "OC_VIEW_COMBINER_MODEL", _combiner_model,
                                            sealed_model("selector", TOOL_COMBINER_MODEL))
        args.check_model = _sealed_model(ap, args.check_model, "OC_VIEW_CHECK_MODEL", _check_model,
                                        sealed_model("checker", CHECK_MODEL))
    args.lines_explicit = any(a == "--lines" or a.startswith("--lines=") for a in argv)
    if args.recent < 0 or args.lines < 1 or args.conductors < 1 or args.finished < 0:
        ap.error("--recent/--finished must be nonnegative and --lines/--conductors must be positive")
    if args.workers not in (None, "current", "all") and not (args.workers.isdigit()):
        ap.error("--workers expects current | all | nonnegative N")
    if args.tags and args.modal in ("navigator", "human"):
        args.modal = "tags"
    now_flags = [flag for flag, given in (("--since", args.since), ("--tools", args.tools is not None),
                                          ("-v", args.verbose),
                                          ("--all", args.all and not args.program),
                                          ("--no-summary", not args.summary), ("--summary-model", args.summary_model),
                                          ("--research-agent", args.research_agent), ("--no-chinese", args.no_chinese),
                                          ("--hint", args.hint),
                                          ("--keep-under", args.keep_under),
                                          ("--prompt-author", args.prompt_author), ("--refresh", args.refresh),
                                          ("--wait", args.wait is not None), ("--wait-on", args.wait_on)) if given]
    now = not args.running and not (args.title or args.sid or args.recent) and (not args.program or args.verbose) \
        and not args.verify_programs
    if args.program and not (args.wait_on or args.title or args.sid or args.recent or args.running):
        # A Manager fork's result page has its own view, found by title before the program path.
        try:
            pages = asyncio.run(result_view_targets(args.program, no_workflowy=args.no_workflowy))
        except ProgNotMigrated:
            # The card probe reads prog_records, which fails closed before the cutover: no page is named here, and
            # the program path below answers the same gate with its own exit 75.
            pages = []
        if pages:
            if len(pages) != len(args.program):
                ap.error("a fork's result page is viewed on its own: name it without programs beside it")
            try:
                code = asyncio.run(run_result_pages(args, pages))
            except Exception as error:
                if not _boom_not_migrated(error):
                    raise
                _boom_migration_exit(error, json_mode=args.json)
            sys.exit(code)
    if args.json:
        if args.program and not args.verbose:
            ap.error("--json with a named program requires -v")
        if not args.running:
            selectors = {"--running", "--recent", "--r", "--title", "--sid", "--verify-programs"}
            if not now or any(arg.split("=", 1)[0] in selectors for arg in argv):
                ap.error("--json is NOW-only unless --running; it cannot be combined with "
                         "recent/title/sid/verify-programs selectors")
        from oc_view_now import WINDOW, window_seconds
        try:
            window_seconds(args.since or WINDOW)
        except ValueError as error:
            ap.error(str(error))
    if now:
        classic = [arg for arg in argv if arg.split("=", 1)[0] in (
            "--full", "--detail", "--bytes", "--conductors", "--finished", "--lines", "--tab", "--modal", "--tags",
            "--workers", "--show-tools")]
        if classic:
            ap.error(f"{classic[0]} belongs to the named-program/--recent views; the NOW view takes --since, -v, --all, "
                     "--json, --records, --no-summary, --summary-model, --tools, --answer-agent, --research-agent, "
                     "--helper-agent, --combiner-model, --check-model, --no-chinese, --hint, --hint-file, --keep-under, "
                     "--prompt-author, --refresh, --wait, --wait-on and --no-workflowy (and, for one program's "
                     "history, --asked or --answer RUN)")
        if args.records and args.no_workflowy:
            ap.error("--records reads the program root notes; it cannot be combined with --no-workflowy")
        if args.verbose and args.summary:
            # [ap:GMOCN3] §7.3: the boom's own seats only look (-v --no-summary); a summary build of theirs would recurse.
            seat = boom_seat_caller()
            if seat:
                ap.error(f"this session is the boom's own seat ({seat}): it never starts a summary build (-v without "
                         "--no-summary, --hint, --tools, --refresh); look with -v --no-summary")
        from oc_view_now import run_now
        try:
            code = asyncio.run(run_now(args))
        except Exception as error:
            if not _boom_not_migrated(error):
                raise
            _boom_migration_exit(error, json_mode=args.json)
        sys.exit(code)
    if now_flags:
        ap.error(f"{now_flags[0]} belongs to the NOW view (bare oc.sh view, or a named program with -v)")
    selected = bool(args.program or args.title or args.sid or args.recent)
    if args.running and selected:
        ap.error("--running cannot be combined with program / --title / --sid / --recent selectors")
    args.running = args.running or not selected
    if args.verify_programs and (not args.running or args.no_workflowy):
        ap.error("--verify-programs requires running mode and cannot be combined with --no-workflowy")
    if args.records:
        if args.no_workflowy:
            ap.error("--records reads the program root notes; it cannot be combined with --no-workflowy")
        if not (args.running or args.recent):
            ap.error("--records applies to --running or --recent N")
        if args.json and args.running:
            ap.error("--records is a text-view decoration; the running JSON has no records block")
    if args.running:
        allowed_flags = {"--running", "--verify-programs", "--no-workflowy", "--no-modal", "--records", "--json"}
        if any(arg not in allowed_flags for arg in argv):
            ap.error("running mode has no detail/modal options; give an explicit program/title/sid/recent selector for those")
    try:
        code = asyncio.run(run(args))
    except Exception as error:
        if not _boom_not_migrated(error):
            raise
        _boom_migration_exit(error, json_mode=args.json)
    sys.exit(code)


if __name__ == "__main__":
    main()
