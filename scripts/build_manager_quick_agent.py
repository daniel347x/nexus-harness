#!/usr/bin/env python3
"""build_manager_quick_agent.py — generate agents/agent/manager-quick.md from the quick-worker repository's AGENTS.md.

`manager-quick` is the agent the MANAGER starts with OpenCode's `subagent` tool. A subagent runs in its caller's folder;
the Manager's folder (manager-sessions) has no AGENTS.md, so the child's system prompt is just this agent's body. The body
is therefore the quick worker's whole doctrine (quick-worker/AGENTS.md, the ONE source), behind a short preamble for the
differences. Never edit manager-quick.md by hand: edit quick-worker/AGENTS.md; the restart script regenerates this file.
`--source PATH` regenerates from another copy of that doctrine (a sibling repository's worktree), for a branch whose
doctrine edit has not reached the primary checkout yet.
"""
from __future__ import annotations

import argparse
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SOURCE = Path("/mnt/e/__daniel347x/__Dan_Root/__repos/quick-worker/AGENTS.md")
TARGET = REPO / "agents" / "agent" / "manager-quick.md"

HEADER = """---
description: '[QUICK WORKER FOR THE MANAGER · wrapper fallback GPT-6.1 Sol Fast/XHIGH] GPT speed has no default: choose Fast (priority service tier: 2 times the Standard rate in API pricing; subscription points unmeasured) or ordinary non-Fast Sol at the same level by program load and allotment risk before the next reset. At each launch and steer, pass speed/thinking explicitly through the subagent model string, e.g. model openai/gpt-6.1-sol#medium or openai/gpt-6.1-sol-fast#max. Sol is $2 input / $0.10 cached input / $10 output per M Standard ($4 / $0.20 / $15 above 272K input); 872,000-token harness operating window. Its body is generated from quick-worker/AGENTS.md by scripts/build_manager_quick_agent.py; never edit it by hand.'
mode: subagent
model: openai/gpt-6.1-sol-fast#xhigh
permissions:
  - {action: subagent, resource: "*", effect: deny}
  - {action: execute, resource: "*", effect: deny}
  - {action: question, resource: "*", effect: deny}
  - {action: skill, resource: "*", effect: deny}
---
"""

PREAMBLE = """# You were started by the Manager

You are a **QUICK WORKER** started directly by Dan's Manager with the `subagent` tool, not by a conductor and not by `oc_seat quick`. Everything in the instructions below applies to you, with three differences, which win wherever the text below says otherwise:

1. **Your task is your first message** (after OpenCode's line *"You are a subagent spawned by another session."*). If it names a socket, read the socket and write your result there as below; if it names none, your final reply is your whole result.
2. **Your session id is not in your first message: get it from `context_status`.** Its first line reads `CONTEXT STATUS — session ses_… (agent: manager-quick)`; that `ses_…` is your session id. Pass it as `--parent-seat` when you start a helper, exactly as §6 says, so the helper is filed under you. (Only if you truly cannot read it: `--helper` in place of `--parent-seat ‹id›` starts an unfiled helper.)
3. **Your working directory is the Manager's folder (`manager-sessions`), not your project.** The same rule holds: never write there; use the absolute path of the repository your task names.

---

"""


# @beacon[
#   id=build-manager-quick@render,
#   slice_labels=opc-agents-prompts,
#   kind=ast,
#   comment=Renders OpenCode manager-quick.md in memory by prepending hardcoded YAML frontmatter and subagent preamble onto external quick-worker/AGENTS.md.,
# ]
def render(source: Path = SOURCE) -> str:
    """Pure in-memory rendering of manager-quick.md from the quick-worker doctrine."""
    source_path = SOURCE if source is None else Path(source)
    body = source_path.read_text(encoding="utf-8")
    return HEADER + PREAMBLE + body


def build(source: Path | None = None) -> bool:
    """Write the agent file; True when it changed."""
    text = render(SOURCE if source is None else source)
    if TARGET.exists() and TARGET.read_text(encoding="utf-8") == text:
        return False
    TARGET.write_text(text, encoding="utf-8", newline="\n")
    return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Regenerate agents/agent/manager-quick.md from the quick-worker doctrine.")
    parser.add_argument("--source", type=Path, default=SOURCE,
                        help="the doctrine copy to generate from (default: the primary quick-worker checkout)")
    args = parser.parse_args()
    print(f"{TARGET.name}: {'regenerated' if build(args.source) else 'already current'} from {args.source}")
