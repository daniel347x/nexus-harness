"""System prompts for Claude Code seats started by the ``oc_*`` scripts (overnight build U1b, plan [ap:0OP1FK]).

A Claude seat is a top-level Claude Code session on Dan's Max subscription that a script launches
through the local host (``oc_claude.start``). It gets the same doctrine an OpenCode session of the same
kind gets, as an appendix to Claude Code's own coding prompt (role policy ``append``), with the
OpenCode-only mechanics replaced by native ones:

- **quick worker / quick helper** (:func:`compose_quick_worker_prompt`): a short top-level preamble,
  the quick agent file's body, the quick-worker folder's ``AGENTS.md`` (the quick workers' whole
  doctrine), the shared native seat runtime and the native context binding;
- **cast worker** (:func:`compose_cast_worker_prompt`, for the fresh-seats unit): the cast agent
  file's body, ``agents/AGENTS.md`` (the worker instructions OpenCode reads from ``~/AGENTS.md``),
  the same runtime and binding.

Composition is deterministic and fail-closed, as in :mod:`claude_headless.manager`: every override
anchor must match its source exactly once, so doctrine drift stops the launch (a loud refusal naming
the anchor) instead of composing a stale prompt; a short residual watchlist reports OpenCode-only text
that a new doctrine edit brought in (``strict`` refuses it). The seat's own ``cc-…`` id is NOT in the
system prompt: it arrives in the first message, so every seat of one kind and agent shares one
system prompt (and its prompt cache). A Conductor composer (U2a) builds on :func:`adapt`,
:func:`agent_body` and :func:`assemble` with its own runtime. Nothing here talks to the host.
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

from .context import RUNTIME
from .quick_agent import SOURCE as QUICK_SOURCE

REPO = Path(__file__).resolve().parents[2]
AGENT_DIR = REPO / 'agents' / 'agent'
CAST_SOURCE = REPO / 'agents' / 'AGENTS.md'
OC_SEAT = '/mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc_seat.sh'
"""The command a seat runs for helpers and waits (the doctrine's own path: the merged main checkout)."""

_FRONTMATTER = re.compile(r'\A---\r?\n.*?\r?\n---\r?\n', re.DOTALL)
SEPARATOR = '\n\n---\n\n'

QUICK_PREAMBLE = """\
# You are a top-level Claude Code session started by `oc_seat.sh quick`

You are a **QUICK WORKER**, or a **QUICK HELPER** when your first message says so, running in the
official Claude Code CLI on Dan's Max subscription: a session of your own, not an OpenCode session
and not anyone's subagent. Your session id is the `cc-…` id in your first message. The quick-worker
instructions below were written for OpenCode; the runtime section at the end of this prompt adapts
them, and where the two differ, the runtime section wins.
"""

NATIVE_SEAT_RUNTIME = f"""\
# RUNTIME: TOP-LEVEL CLAUDE CODE SEAT (overrides the OpenCode assumptions above)

You run in the official Claude Code CLI on WSL/Linux as a top-level session that Dan's local
Claude host launched for an `oc_*` script, on Dan's Max subscription. Everything above about your
role, Workflowy and the work applies unchanged; this section adapts the harness.

- **Your session id is the `cc-…` id your first message names.** Wherever your instructions say
  "your session id" (a helper's `--parent-seat`, for example), pass exactly that id, copied, never
  retyped. `bash {OC_SEAT}` routes `cc-` ids to the Claude host (`quick --parent-seat`, `wait`,
  `info`, `socket`, `resume`); never give one to any other OpenCode tool, API or resolver.
- **Helpers, when your instructions let you start them:** quick agents run on OpenCode
  (`quick-ds41-flash`, `quick-sol61-…`) or on Claude Code (`quick-opus55-‹level›`); the start command
  prints the new session's id, `ses_…` or `cc-…`: copy it. You have no Agent tool: never try to
  start a native subagent.
- **Tools:** Bash, Read, Edit, Write, Grep, Glob and TaskStop, plus MCP tools. The Workflowy tools
  your instructions write as `node(…)`, `anchor(…)`, `glimpse(…)`, `beacon(…)`, `tag(…)`,
  `slice_group(…)`, `lightning_rod(…)` and `system(…)` are `mcp__workflowy__node`,
  `mcp__workflowy__anchor`, `mcp__workflowy__glimpse` and so on (the same prefix for each), with
  the same `{{verb, params}}` form; use each family's `describe` before guessing a nested payload.
  There is no web tool and no OpenCode `subagent`, `shell`, `read`, `grep` or `glob` tool. If the
  Workflowy or context tools are missing, say so in one line and stop; never substitute another
  tool's result.
- **Bash:** paths are WSL paths (`/mnt/e/…`). There is no working-directory parameter: put
  `cd /absolute/path && …` in the same command. Give every command that may run long an explicit
  `timeout`.
- **Waiting on a script:** one `oc_seat.sh wait … --max 540` fits a foreground Bash call with
  `timeout: 600000`. To wait on several sessions at once, run each `wait` with Bash
  `run_in_background: true`; its completion notification wakes you, with the path of its output.
  There is no Monitor tool and no sleep loop: `oc_seat.sh wait` is the way to wait.
  **Never `cmd &`, `nohup`, `setsid` or any other detached process:** the host cannot see it, and
  your session may be closed while it runs.
"""

QUICK_OVERRIDES = (
    (
        'native-workdir',
        "Give every shell command, file read and edit the absolute path of the repository your "
        "prompt names (the shell tool's `workdir`).",
        "Give every shell command, file read and edit the absolute path of the repository your "
        "prompt names (Claude Code's Bash has no working-directory parameter: start the command "
        "with `cd /absolute/path && …`).",
    ),
    (
        'native-workflowy-tools',
        "Read it first, in full: `node(verb='read', params={'node_handle': '[ap:SOCKET]'})`. If the "
        "Workflowy tools (`node`, `anchor`, `glimpse`, `beacon` …) are not in your tool list, reply "
        "in one line that they are unavailable and stop.",
        "Read it first, in full: `mcp__workflowy__node(verb='read', params={'node_handle': "
        "'[ap:SOCKET]'})`. If the native Workflowy tools (`mcp__workflowy__node`, "
        "`mcp__workflowy__anchor`, `mcp__workflowy__glimpse`, `mcp__workflowy__beacon` …) are not in "
        "your tool list, reply in one line that they are unavailable and stop.",
    ),
    (
        'native-grep-glob',
        "Search a named folder inside the repository, under a timeout, with the `grep` and `glob` "
        "tools (`rg --column` in the shell for a hit far into a very long line).",
        "Search a named folder inside the repository, under a timeout, with Claude Code's Grep and "
        "Glob tools (`rg --column` in Bash for a hit far into a very long line).",
    ),
    (
        'native-helper-wait',
        "3. **Collect it:** `bash …/oc_seat.sh wait ‹helper session id› --max 540` (exit 2 = still "
        "running: call it again), then read its socket's `## Result`.",
        "3. **Collect it:** `bash …/oc_seat.sh wait ‹helper session id› --max 540` in Bash with "
        "`timeout: 600000` (exit 2 = still running: call it again; for a `cc-…` helper, 4 = needs "
        "attention and 5 = UNKNOWN: read what it printed, and never treat either as done), then read "
        "its socket's `## Result`. Several helpers at once: start each `wait` with Bash "
        "`run_in_background: true` and collect each when its completion notification arrives.",
    ),
    (
        'native-context',
        "`context_status` (no arguments) gives your own window and target, measured.",
        "`mcp__context__context_status` (no arguments) gives your own window and target, measured "
        "(*Native context binding*, at the end of this prompt, says exactly what it measures).",
    ),
    (
        'native-oversized-output',
        "- **Oversized tool output** arrives as a stub naming the `outputPath` of the full output and "
        "the line to continue from: read that file from there; don't re-run the command. `read` "
        "returns at most 2,000 lines per call.",
        "- **Oversized tool output:** when a result says it was truncated or saved to a file, read the "
        "rest from that file instead of re-running the command. Claude Code's Read returns at most "
        "2,000 lines per call; continue a longer file with an offset window.",
    ),
)
"""The exact OpenCode-only passages of the quick-worker doctrine replaced for Claude Code:
(name, anchor, replacement). Each anchor must match the source exactly once."""

CAST_OVERRIDES = (
    (
        'native-workflowy-tools',
        "1. **Check that the Workflowy MCP tool `node` is in your tool list.**",
        "1. **Check that the native Workflowy MCP tool `mcp__workflowy__node` is in your tool list.**",
    ),
    (
        'native-grep-glob',
        "Prefer OpenCode's own `grep` and `glob` tools to `rg` / `grep` / `find` in the shell: built on "
        "ripgrep, they honour `.gitignore`, are case-sensitive by default, stop at 100 results with a "
        "note, and time out after 30 seconds. One weakness: `grep` cuts a very long line at 2,000 "
        "characters from its start, so a hit far into a long line (a one-line beacon comment or "
        "docstring) may not show; `rg --column` in the shell finds it.",
        "Prefer Claude Code's own Grep and Glob tools to `rg` / `grep` / `find` in Bash: built on "
        "ripgrep, they honour `.gitignore` and return results grouped by file, with line numbers. A "
        "hit far into a very long line (a one-line beacon comment or docstring) can be cropped in a "
        "preview; `rg --column` in Bash finds it.",
    ),
    (
        'native-context',
        "It is a native tool in your tool list (plugin-provided, beside `shell`/`read`). It reads your "
        "session's model and role and reports, measured from the server's own accounting: tokens "
        "used, your true window, percent, headroom, session cost, and a verdict against **your "
        "target** (a conductor or primary session aims to hand off at it, a worker or seat to land at "
        "it).",
        "In Claude Code it is `mcp__context__context_status`, bound to this launch. It reads your role "
        "and model and reports the input tokens of your previous completed model call, your window, "
        "the percent used and a verdict against **your target** (a conductor or primary session aims "
        "to hand off at it, a worker or seat to land at it); *Native context binding*, at the end of "
        "this prompt, says exactly what it measures.",
    ),
    (
        'native-oversized-output',
        "When a tool result exceeds the host limit, you receive a compact **stub**: total size, the "
        "`outputPath` of the full output on disk, a small sample, and the exact line to continue from. "
        "When you need the full data, **read that path** (with the given offset) — do not re-run the "
        "command that produced it.\n"
        "\n"
        "**Paging in `read`:** the `read` tool returns at most 2,000 lines per call and passes every "
        "line whole; a longer file ends with `[Output truncated. Continue reading with offset: N]`, so "
        "call `read` again from that offset. Other tools' output over the host limit (~50 KB) arrives "
        "as the stub above.",
        "When a tool result says it was truncated or saved to a file, **read that file** (Read with an "
        "offset) instead of re-running the command that produced it.\n"
        "\n"
        "**Paging in Read:** Claude Code's Read returns at most 2,000 lines per call; continue a longer "
        "file with an offset window.",
    ),
)
"""The exact OpenCode-only passages of ``agents/AGENTS.md`` replaced for Claude Code cast workers."""

RESIDUAL_OPENCODE_MARKERS = (
    ('OpenCode-owned tool guidance', re.compile(r"OpenCode['’]s own", re.IGNORECASE)),
    ('OpenCode shell workdir', re.compile(r"shell tool['’]s `workdir`")),
    ('OpenCode grep/glob tools', re.compile(r"the `grep` and `glob` tools")),
    ('OpenCode read tool', re.compile(r"`read` (?:tool|returns)")),
    ('OpenCode output stub', re.compile(r"`outputPath`")),
    ('plugin-provided context tool', re.compile(r"plugin-provided", re.IGNORECASE)),
)
"""Deliberately short watchlist of OpenCode-only mechanics; ``oc_seat.sh`` and OpenCode helpers are legitimate."""


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def without_frontmatter(source: str, path: Path) -> str:
    match = _FRONTMATTER.match(source)
    if match is None:
        raise ValueError(f'{path} has no YAML frontmatter to strip')
    return source[match.end():]


# @beacon[
#   id=seat-prompt@adapt,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=One doctrine file with its exact-anchor overrides applied, all or nothing; an anchor that is missing or repeated (doctrine drift) refuses loudly instead of composing a stale seat prompt.,
# ]
def adapt(path: Path, overrides: tuple, *, what: str) -> tuple[str, list[str], str]:
    """(adapted text, override names applied, source SHA-256) for one doctrine file."""
    raw = Path(path).read_bytes()
    text = raw.decode('utf-8')
    if not text.strip():
        raise ValueError(f'{what} doctrine {path} is empty; refusing to compose a seat prompt')
    applied = []
    for name, anchor, replacement in overrides:
        found = text.count(anchor)
        if found != 1:
            raise ValueError(
                f'{what} doctrine drift: the {name} override anchor must match exactly once in {path} '
                f'(found {found}); refusing to compose a stale Claude seat prompt. Update the anchor in '
                f'scripts/claude_headless/seat_prompt.py to the doctrine\'s new wording.')
        text = text.replace(anchor, replacement, 1)
        applied.append(name)
    return text, applied, _sha256(raw)


def agent_body(agent: str) -> tuple[str, str, Path]:
    """(the agent file's body without its frontmatter, the file's SHA-256, its path)."""
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*', agent or ''):
        raise ValueError(f'{agent!r} is not an agent name')
    path = AGENT_DIR / f'{agent}.md'
    if not path.is_file():
        raise ValueError(f'no agent file {path}')
    raw = path.read_bytes()
    return without_frontmatter(raw.decode('utf-8'), path).strip(), _sha256(raw), path


def residual_opencode_warnings(text: str) -> list[str]:
    warnings = []
    for label, pattern in RESIDUAL_OPENCODE_MARKERS:
        for match in pattern.finditer(text):
            line = text.count('\n', 0, match.start()) + 1
            warnings.append(f'Residual OpenCode-only text: {label} at adapted line {line}: '
                            f'{match.group(0)!r}; add a native override in seat_prompt.py')
    return warnings


def assemble(*, kind: str, agent: str | None, parts: list[str], runtime: str, sources: list[dict],
             overrides: list[str], strict: bool = False) -> dict:
    """Join the adapted parts, scan them for residual OpenCode-only text, then append the runtime and
    the native context binding. → the composition record (see :func:`compose_quick_worker_prompt`)."""
    body = SEPARATOR.join(p.strip() for p in parts if p and p.strip())
    warnings = residual_opencode_warnings(body)
    if strict and warnings:
        raise ValueError('\n'.join(warnings))
    text = body + SEPARATOR + runtime.strip() + '\n\n' + RUNTIME
    return {'text': text, 'kind': kind, 'agent': agent, 'sources': sources, 'overrides': overrides,
            'prompt_sha256': _sha256(text.encode('utf-8')), 'bytes': len(text.encode('utf-8')),
            'warnings': warnings}


# @beacon[
#   id=seat-prompt@compose_quick_worker_prompt,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=The Claude quick worker/helper system prompt: top-level preamble · the quick agent's body · quick-worker/AGENTS.md with its OpenCode-only passages replaced · the native seat runtime · the context binding. Fail-closed on doctrine drift.,
# ]
def compose_quick_worker_prompt(agent: str, *, strict: bool = False, source: Path | None = None) -> dict:
    """The system prompt appended to Claude Code's own for one quick worker or helper.

    Returns ``{"text", "kind", "agent", "sources", "overrides", "prompt_sha256", "bytes", "warnings"}``:
    the prompt, ``quick-worker``, the agent name, ``[{"path", "sha256"}]`` for the agent file and the
    doctrine, the override names applied and the residual warnings. Raises ``ValueError`` on drift (or
    on warnings in strict mode). Workers and helpers share it: the first message says which one."""
    body, body_sha, body_path = agent_body(agent)
    path = Path(source) if source else QUICK_SOURCE
    doctrine, applied, doctrine_sha = adapt(path, QUICK_OVERRIDES, what='quick-worker')
    return assemble(kind='quick-worker', agent=agent, parts=[QUICK_PREAMBLE, body, doctrine],
                    runtime=NATIVE_SEAT_RUNTIME, overrides=applied, strict=strict,
                    sources=[{'path': str(body_path), 'sha256': body_sha},
                             {'path': str(path), 'sha256': doctrine_sha}])


# @beacon[
#   id=seat-prompt@compose_cast_worker_prompt,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=The Claude cast-worker system prompt (for fresh seats): the cast agent's body · agents/AGENTS.md with its OpenCode-only passages replaced · the native seat runtime · the context binding. Fail-closed on doctrine drift.,
# ]
def compose_cast_worker_prompt(agent: str, *, strict: bool = False, source: Path | None = None) -> dict:
    """The system prompt appended to Claude Code's own for a dispatched cast worker, lead seat or seat helper
    (the OpenCode equivalent: the agent body plus ``~/AGENTS.md``). Same record and refusals as
    :func:`compose_quick_worker_prompt`."""
    body, body_sha, body_path = agent_body(agent)
    path = Path(source) if source else CAST_SOURCE
    doctrine, applied, doctrine_sha = adapt(path, CAST_OVERRIDES, what='worker')
    return assemble(kind='cast-worker', agent=agent, parts=[body, doctrine], runtime=NATIVE_SEAT_RUNTIME,
                    overrides=applied, strict=strict,
                    sources=[{'path': str(body_path), 'sha256': body_sha},
                             {'path': str(path), 'sha256': doctrine_sha}])
