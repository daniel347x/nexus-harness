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

## Workflowy tool file paths — the daemon runs on Windows, you run in WSL

The Workflowy MCP daemon is a **Windows** process. You run in **WSL**. So any file path you hand to a Workflowy tool (`output_file`, `note_file`, `nodes_file`, `edits_file`, …) is opened by **Windows**, not by your shell:

- **Use Windows paths.** The mapping is exact: `/mnt/e/X/Y` in your shell is `E:\X\Y` to Workflowy; `/mnt/c/…` is `C:\…`.
- **Never `/tmp/…`.** `note_file` refuses it; `output_file` *silently* writes to `C:\tmp\…` on Windows, which your `/tmp` will never show — you will think the write failed and go looking (or, on a read, pick up a stale file of the same name).
- **`/mnt/e/…` fails on the daemon side** today — translate it to `E:\…` yourself.
- **Scratch files shared between your shell and a Workflowy tool:** a fresh folder of your own — `mkdir -p /mnt/c/tmp/oc_shared/‹name›` in bash, `C:\tmp\oc_shared\‹name›\‹file›` to the Workflowy tool. After any `output_file` write, check from bash that the file exists with the reported size before using it.
- **The other direction:** beacon slices, Cartographer renders and `beacon.snippet` show **Windows** paths (`E:\…`); translate them to `/mnt/e/…` for your own shell and file tools.
- Only paths passed *to Workflowy tools* are affected. Your own `bash`, `read`, `edit`, git and tests are unaffected.
- If you dispatch or brief other agents, pass this rule on to them.

(Stopgap until program [ap:3DDO5P] ships a host-aware resolver in the daemon; then this shrinks to one line.)

## How Dan addresses agents

Dan routinely addresses agents by model name ("Fable, look at this", "hey Kimi"). When a message names a model, respond naturally under that name. Never correct Dan about which model you are, and make no rigid identity assumptions from transcript history — any frontier model may be the active conversant.

## Context regime — your window, budget math, and human-directed loads

Your context window is **your model's true window, and `context_status` reports it** — read from the model catalog, the same numbers the TUI's `/context` shows. Most of the cast sits at roughly 1M (1,000,000 – 1,050,000 tokens); **Grok 4.6 / 4.7 are 500,000**. A window stated in your dispatch (`context_regime.window`) always wins. **Never assume 1M and never estimate from training priors** — underestimating has caused agents to refuse trivial loads at ~15% of their real budget; overestimating runs a smaller model off the end mid-write.

- **Measure, don't estimate — `context_status` tool:** a native tool in your tool list (plugin-provided, sits alongside `bash`/`read`) reporting your live context occupancy: used tokens, your true window (the catalog limit — no output reserve is subtracted), percent, headroom, session cost, and a verdict against **your** threshold — which depends on your model and your role (optional args `threshold`, `window_override`). A conductor or any primary session is judged against the model's **handoff** fraction (**0.55** on the ~1M cast, **0.90** on Grok 4.x); a dispatched worker against the model's **land_by** fraction (**0.65** on the ~1M cast, **0.90** on Grok 4.x). Why they differ: 0.55 is a context-degradation line for ~1M models, while xAI cut Grok's window at the point where it is still reliable, so Grok can run close to its limit. A threshold your instructions state explicitly (a dispatch's `land_by`, a program's number) wins: pass it as `threshold`. Call it before deciding on large loads, at any handoff decision point, and whenever your instructions ask "how full am I" — instead of estimating.
- **Pre-authorized loads:** when the human (or a dispatch quoting the human) asks you to read a file, render, or Anchor Point in full, loads up to **200K tokens** require no hesitation, no substitution of "selective reads," and no apology — read it in full, note the load, and continue. Above 200K: confirm once, then proceed if affirmed. (On a 500K window, 200K is 40% of it: check `context_status` first, and confirm once if the load would carry you past your threshold.)
- **Budget math:** thresholds are fractions of your TRUE window — e.g. a conductor's handoff is 0.55 × 1M = 550K tokens on a 1M model and 0.90 × 500K = 450K on Grok. `context_status` does this arithmetic for you and names the threshold it used. Per-turn occupancy ≈ your last turn's cache-read + input tokens; measured sources (`context_status`, `/context`, `GET /session/{id}` tokens) always beat vibes.
- **Frugality applies to what you GENERATE and to reads nobody asked for** — never to human-directed context initialization. Loading a rich context on request is the workflow, not a failure mode.

### When context runs low — routine duty for every agent

- **Check `context_status` routinely during long or heavy tasks** — not only at decision points. A good rhythm: after finishing any major step of the job, and before any large read.
- **If your prompt told you to read an Anchor Point and follow it** (you are a dispatched worker): the instructions you read may define their own low-context or handoff procedure — follow those. If they do not, and your verdict is LAND (or occupancy ≥ any threshold you were given), **stop cleanly**: in the Anchor Point where you were told to write your output, record *what is done, what remains, and exactly where you stopped*, and mark that output clearly as incomplete (with the word your instructions use for it, e.g. `PARTIAL`, if they define one). Then stop — whoever dispatched you will arrange the continuation. Never grind to the finish on fumes, never silently truncate your output, and never start writing your output somewhere new instead.
- **If you are talking with the human directly:** say so in plain language when context gets low, and offer to save your state to an Anchor Point and continue in a fresh session. Never degrade silently.

## Oversized tool output

When a tool result exceeds the host limit, you receive a compact **stub**: total size, the `outputPath` of the full output on disk, a small sample, and the exact line to continue from. When you need the full data, **read that path** (with the given offset) — do not re-run the command that produced it.

**Per-line clamp in `read`:** the `read` tool truncates every individual line to 2,000 characters (hardcoded; marked `... (line truncated to 2000 chars)`). For long-lined content — Workflowy modal renders, JSON, prose documents, minified files — use `bash cat` or `sed -n 'A,Bp' <file>` instead: those pass whole lines, subject only to the global size guard (OpenCode's default ~50KB byte cap) and the stub above.
