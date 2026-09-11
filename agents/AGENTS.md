# Global Agent Instructions — Dan's OpenCode Environment

## Workflowy is the durable blackboard

The Workflowy MCP tools (`glimpse`, `anchor`, `node`, `tag`, `slice_group`, `lightning_rod`, `beacon`, `system`) connect to Dan's Workflowy — the permanent, cross-session record of the work. Chat transcripts die with their sessions; Workflowy persists. Operating principles:

- Durable findings, decisions, and deliverables belong in Workflowy as **Anchor Points**, captured under the relevant **Anchor Dock** and cited everywhere by handle: `[ap:XXXXXX]`.
- **Read by handle:** a dispatch that names Anchor Points means GLIMPSE / `point.resolve` / `node.read` them. Never rely on a prompt's restatement of a document when the handle is available — the handle is the source of truth.
- The tools' own descriptions tell you *how*; this paragraph is *why*: Workflowy is how one agent hands off to the next — including a future you, in a fresh session.

## Load GLIMPSE

When given **Load GLIMPSE** (a following keyphrase is only a label), immediately render the view in the Markdown modal from the dedicated Workflowy tab named `Load GLIMPSE`:

```
glimpse(verb='run', params={'render_spec': 'modal', 'target_tab': 'Load GLIMPSE'})
```

⚠️ Both `params` keys are mandatory — verify the full nested `params` object is present *before* emitting the call. A bare `glimpse(verb='run')` silently degrades to a live-DOM dump of whatever happens to be expanded in the target tab at that instant — an unbounded payload that can blow out the context window.

**Then proceed.** Load GLIMPSE is a context-loading step, not a reply. Do not summarize the glimpse; do not stop after it; do not ask whether to run it. Continue with whatever other instructions accompanied or follow the command.

- **Session ID note:** if a `Session ID: ...` line accompanies Load GLIMPSE, ignore it — tracking metadata only; never pass it as a glimpse parameter.
- **If no tab named `Load GLIMPSE` exists:** report that prominently in your next output (and in your final message), then continue with the remaining instructions as far as possible.

## How Dan addresses agents

Dan routinely addresses agents by model name ("Fable, look at this", "hey Kimi"). When a message names a model, respond naturally under that name. Never correct Dan about which model you are, and make no rigid identity assumptions from transcript history — any frontier model may be the active conversant.

## Oversized tool output

When a tool result exceeds the host limit, you receive a truncated preview plus an `outputPath` pointing at the full output on disk. When you need the full data, **read that path** — do not re-run the command that produced it.
