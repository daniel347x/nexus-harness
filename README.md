# opencode-companion

Dan's private repository that makes OpenCode his daily-driver agent harness and powers the Manager seat of the
Program Conductor Toolkit. **Canonical documentation lives in Workflowy:** the OPENCODE-COMPANION Project Map
(`ba1ea3f1`) and the 🔥🔥🔥 OpenCode Deployment/Usage Instructions Dock (`6e3035ea`).

## What lives here

| Dir | What lives here |
|---|---|
| `scripts/` | The **Manager CLI** (`oc_*.py`, all on `oc_client.py`, the one client of the OpenCode server API): the boom `oc_view`, `oc_steer`, `oc_launch`, `oc_preflight`, `oc_peek`, `oc_seal`, `oc_session`, `oc_sessions`, `oc_shelves`. The **seat machinery** (`oc_seat` on `oc_pack`, `oc_measure`) and the conductor's WSL wrappers (`oc_seat.sh`, `oc_self_resume.sh`, `oc_map_refresh.sh`). The **restart and upgrade scripts** (`restart_oc_server.sh` → `opencode_server.py`, `oc_upgrade.sh`). The tests (`test_*.py`). |
| `proxy/` | The **payload proxy** in front of every API-key provider: Anthropic prompt-cache TTL, 429/5xx backoff before OpenCode sees it, the request log. |
| `plugins/` | **OpenCode plugins:** the tool-output guard (`tool-output-stub.ts`), `context_status`, the MCP fetch timeout, and the OpenAI usage tap (`openai-usage-tap.ts`: one line per ChatGPT-plan call in `~/.local/state/opencode-companion/openai-usage.jsonl`, with the usage OpenAI reported, cache reads included). |
| `agents/` | **The cast** (`agents/agent/*.md`, each with `model: provider/model#variant`) and the global system prompt `AGENTS.md`. |
| `config/` | `opencode.json`, the master config. |
| `packages/` | `seatbases.json` (seat-base handle → parked session id) and manifests. |
| `chrome-extension/` | Home for the Chrome extension for the OpenCode web view (README only so far). |

## How it runs

- **OpenCode (V2) runs as its own background service in WSL:** 127.0.0.1:4096, managed with `opencode service …`,
  Basic auth (user `opencode`, password in `~/.config/opencode/service.json`). Plain `opencode` attaches to it.
- **Install this repo's config, prompt, plugins and agents, and restart:**
  `wsl bash -lc "bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/restart_oc_server.sh"`
  (`--check` checks the candidate config only). What it does: `docs/server-lifecycle.md`.
- **Upgrade OpenCode:** `scripts/oc_upgrade.sh --check`, then without `--check` (`--rollback` undoes the last one).
- **The Manager CLI runs on Windows** from the repo root: `python -X utf8 scripts\oc_….py`. The conductor's wrappers
  run in WSL. Every edit is committed and pushed.
- **Tests:** `python -X utf8 -m pytest scripts -q --ignore=scripts/test_opencode_server.py` (Windows) and
  `python3 -m pytest scripts/test_opencode_server.py -q` (WSL).

## What does NOT live here

- **TypingMind extensions** (payload interceptor `prompt-caching-header-fix.js` + Transcription
  Control `deepgram-typingmind-extension.js`): source at
  `E:\__daniel347x\__NotesDir\__Example NotesDir\--TypingMind\Projects - All\Projects - Individual\TODO\`,
  distributed via `daniel347x/typingmind_extension` (GitHub Pages).
- **Workflowy MCP tooling**: `workflowy-nexus-mcp-tools` (separate, open-source).
- **LLM Relay** (transport-only dedup proxy): **standalone repo** at
  `E:\__daniel347x\__Dan_Root\__repos\llm-relay`. Spec: `[ap:LGDT9Y]` · dock: 🔀 LLM Relay.
