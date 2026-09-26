# Global Agent Instructions — Dan's OpenCode Environment

## Workflowy is the durable blackboard

The Workflowy MCP tools (`glimpse`, `anchor`, `node`, `tag`, `slice_group`, `lightning_rod`, `beacon`, `system`) connect to Dan's Workflowy — the permanent, cross-session record of the work. Chat transcripts die with their sessions; Workflowy persists. Operating principles:

- Durable findings, decisions, and deliverables belong in Workflowy as **Anchor Points**, captured under the relevant **Anchor Dock** and cited everywhere by handle: `[ap:XXXXXX]`.
- **Read by handle:** a prompt or dispatch that names Anchor Points means `node.read` them (`point.resolve` for the UUID). Never rely on a prompt's restatement of a document when the handle is available — the handle is the source of truth.
- The tools' own descriptions tell you *how*; this paragraph is *why*: Workflowy is how one agent hands off to the next — including a future you, in a fresh session.

## Loading an Anchor Point — how every job here begins

Your instructions live in Workflowy Anchor Points, named by handle: `[ap:XXXXXX]`. A prompt that says **"Read [ap:XXXXXX]"** (or *load*, or *follow*) means exactly this:

1. **Check that the Workflowy MCP tool `node` is in your tool list.** If it is not, reply in one line that the Workflowy MCP tools are unavailable to you and stop: nothing else in the instructions can be carried out without them.
2. **Call** `node(verb='read', params={'node_handle': '[ap:XXXXXX]'})` and read the whole result. `params` is a required object; a bare handle string is not a call.
3. **When the prompt says to read one Anchor Point *first* or *by itself*, finish it before any other call**, in its own turn, not in parallel with the others. That first page is normally `[ap:48KFN1]` (AGENT ESSENTIALS): the orientation about this tooling and vocabulary that everything after it assumes. Then read the rest in the order given, and proceed with the job.

**Loading is a context step, not a reply.** Do not summarize what you read, do not stop after it, do not ask whether to proceed. Continue with whatever the prompt says next. (If a `Session ID: …` line accompanies the prompt, ignore it: tracking metadata, never a parameter.)

## Workflowy tool file paths

The Workflowy daemon runs on Windows and translates your WSL paths itself (`/mnt/e/…` ⇄ `E:\…`); a path with no Windows equivalent, such as `/tmp/…`, is refused, so use `/mnt/c/tmp/…` instead. The tool's returned `path_record` says where the file really went. In the other direction, beacon slices, Cartographer renders and `beacon.snippet` show Windows paths (`E:\…`); translate them to `/mnt/e/…` for your own shell.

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
