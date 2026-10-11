# opencode-companion

Dan's private repository that makes OpenCode his daily-driver agent harness and powers the Manager seat of the
Program Conductor Toolkit. **Canonical documentation lives in Workflowy:** the OPENCODE-COMPANION Project Map
(`ba1ea3f1`) and the 🔥🔥🔥 OpenCode Deployment/Usage Instructions Dock (`6e3035ea`).

## What lives here

| Dir | What lives here |
|---|---|
| `scripts/` | The **Manager CLI** (`oc_*.py`, all on `oc_client.py`, the one client of the OpenCode server API): the boom `oc_view`, `oc_steer`, `oc_launch`, `oc_preflight`, `oc_peek`, `oc_seal`, `oc_session`, `oc_sessions`, `oc_shelves`, and `oc_quick` (a QUICK PROGRAM in one command: root, job, worker, Board row and Conductor). The **seat machinery** (`oc_seat` on `oc_pack`, `oc_measure`) and the conductor's WSL wrappers (`oc_seat.sh`, `oc_self_resume.sh`, `oc_map_refresh.sh`). The **restart and upgrade scripts** (`restart_oc_server.sh` → `opencode_server.py`, `oc_upgrade.sh`). Live checks: `oc_cache_check.py` (the ChatGPT plan's prompt cache hits through OpenCode, in a session and on a fork's first turn) and `oc_mcp_silence_test.py` (a long, silent MCP call survives). The tests (`test_*.py`). |
| `proxy/` | The **payload proxy** in front of every API-key provider (Anthropic, OpenRouter, xAI, Moonshot): Anthropic prompt-cache TTL, 429/5xx backoff before OpenCode sees it, the request log. The ChatGPT plan (`openai/*`) does not go through it. |
| `plugins/` | **OpenCode plugins:** the tool-output guard (`tool-output-stub.ts`), `context_status` (`context-status.ts`), the MCP fetch timeout (`mcp-fetch-timeout.ts`), the ChatGPT cache affinity (`chatgpt-cache-affinity.ts`: sends the `session-id` header that OpenAI routes the plan's prompt cache by; keep it while the plan uses the Sign in with ChatGPT login), and the OpenAI usage tap (`openai-usage-tap.ts`: one line per ChatGPT-plan call in `~/.local/state/opencode-companion/openai-usage.jsonl`, with the usage OpenAI reported, cache reads included). |
| `agents/` | **The cast** (`agents/agent/*.md`, each with `model: provider/model#variant`; the workers are `mode: subagent` and deny six unused tools), **the Manager** (`agents/agent/manager.md`, `mode: primary`: its body is the whole Manager system prompt, the default agent in the `manager-sessions` project), and `AGENTS.md`, the worker instructions, installed to `~/AGENTS.md` so it reaches every session in the home folder and never the Manager. |
| `config/` | `opencode.json`, the master config. |
| `packages/` | `seatbases.json` (seat-base handle → parked session id) and manifests. |
| `chrome-extension/` | Home for the Chrome extension for the OpenCode web view (README only so far). |

## How it runs

- **OpenCode runs as its own background service in WSL:** 127.0.0.1:4096, managed with `opencode service …`,
  Basic auth (user `opencode`, password in `~/.config/opencode/service.json`). Plain `opencode` attaches to it.
- **Install this repo's config, prompt, plugins and agents, and restart:**
  `wsl bash -lc "bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/restart_oc_server.sh"`
  (`--check` checks the candidate config only). What it does: `docs/server-lifecycle.md`.
- **Upgrade OpenCode:** `scripts/oc_upgrade.sh --check`, then without `--check` (`--rollback` undoes the last one).
- **The Manager CLI runs through one launcher**, from any folder: `bash scripts/oc.sh ‹name› …` (`oc.sh view "[ap:PROG]"`
  is the boom; from a Windows shell, put `wsl` in front). The conductor's wrappers run in WSL. Every edit is committed and pushed.
- **Tests:** `python -X utf8 -m pytest scripts -q --ignore=scripts/test_opencode_server.py --ignore=scripts/oc_mcp_silence_test.py`
  (Windows; `oc_mcp_silence_test.py` is a live check that pytest would collect by its name) and
  `python3 -m pytest scripts/test_opencode_server.py -q` (WSL).

## The boom

`oc.sh view` (or `oc.sh view --running`) lists every server-wide active session once, grouped by
program/Manager ownership with task, agent and model/thinking. It reads no conversation histories or reports
and pushes no modal. By default it makes no Workflowy calls; `--verify-programs` opts into bounded
small-root registry/name verification (not with `--no-workflowy`).
Unverified/unknown ownership stays visible; unavailable live status is an error, never “zero running”.
`oc.sh view "[ap:PROG]"`, `--title`, `--sid` and `--recent` retain their existing compact/detail views.
Running mode cannot be combined with these selectors or detail/modal options. Script changes apply immediately,
without a server restart. Canonical usage: Workflowy [ap:8Z49BK].

## Quick-run model selection

`oc.sh quick` defaults to Sol Fast/high workers and a Sol Fast/medium Conductor. Independently select
`--worker-speed fast|standard`, `--worker-thinking low|medium|high|xhigh|max`,
`--conductor-speed fast|standard`, and `--conductor-thinking low|medium|high|xhigh|max` (`--variant` still works).
Existing selectors remain; do not combine `--worker` with worker dimension flags, or `--model` with `--conductor-speed`.
Worker choices persist for scouted starts and fresh continuations; forks still inherit the Manager's model/level.
Manager-direct `subagent` uses `agent: manager-quick` (Fast/high) and its native `model` override, e.g.
`openai/gpt-6.1-sol#medium` or `openai/gpt-6.1-sol-fast#xhigh`; always specify the level when overriding.
New agents/defaults and Fast's 872K ceiling need the normal idle-only restart. Real quick launches refuse
missing agents or unsupported live models/levels before writes; dry-run reports pending agent activation.
Canonical procedure and examples: Workflowy [ap:XUWU84] and [ap:XLJKT1].

## What does NOT live here

- **TypingMind extensions** (payload interceptor `prompt-caching-header-fix.js` + Transcription
  Control `deepgram-typingmind-extension.js`): source at
  `E:\__daniel347x\__NotesDir\__Example NotesDir\--TypingMind\Projects - All\Projects - Individual\TODO\`,
  distributed via `daniel347x/typingmind_extension` (GitHub Pages).
- **Workflowy MCP tooling**: `workflowy-nexus-mcp-tools` (separate, open-source).
- **LLM Relay** (transport-only dedup proxy): **standalone repo** at
  `E:\__daniel347x\__Dan_Root\__repos\llm-relay`. Spec: `[ap:LGDT9Y]` · dock: 🔀 LLM Relay.
