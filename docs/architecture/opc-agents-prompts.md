# Agents, Models, Capabilities, and Three-Runtime Prompt Assembly

**Beacon tag:** `opc-agents-prompts`.
**Related diagrams:** [Desk](opc-desk.md) (`opc-desk-delivery`), [runtime code](opc-runtime-code.md) (`opc-runtime-code`), [Manager](opc-manager.md) (`opc-manager`), [Claude host sessions](opc-claude-host-sessions.md) (`opc-claude-host-sessions`), [Neon host](opc-neon-host.md) (`opc-neon-host`), [seat allocator](opc-allocator.md) (`opc-allocator`), [data map](opc-data-map.md) (`opc-data-map`).
**Status:** Replaced whole against merged `2a578068a` source (`config/models.json`, `config/agents.toml`, `config/prompt_slots.toml`, `scripts/model_catalog.py`, `scripts/agent_catalog.py`, `scripts/prompt_composer.py`, `scripts/opencode_server.py`, `scripts/claude_headless/{manager,seat_prompt,launch,antigravity}.py`, `scripts/oc_fork_packet.py`, `scripts/oc_pocock.py`; Dan's cuts `[ap:U2PV19]` applied — zero native-subagent Manager quick route and zero retired replay kit); §2–§3 updated for Desk prompt composition & source provenance (`[ap:9MIKSE]` rev 1: 16 declared profiles in `config/prompt_slots.toml`, `oc_seat.prepare_launch_inputs` + deepened `_compose_system_prompt`, `desk-{run,explain,grill}` entries in `config/claude-headless-roles.json`, and all three v4 Desk routes wired through `oc_seat`). Before grounding updated at `64af68c13` to show managed `quick-worker/AGENTS.md` staging under `$HOME`, the live OpenCode `cwd`/`system_prompt` drop in `oc_seat`, and OpenCode `v2.5.1`'s unwired `instructions/entries/:key` endpoint accurately (no proposed carriage fix drawn as live). Seam `pending final changed-dependency check`: `B1 C3` (`transcription-pane/note_writer.py`).

One owner exists for each catalog and prompt authority: `config/models.json` (read by `scripts/model_catalog.py` and `plugins/companion-schema.ts`), `config/agents.toml` (145 agents, 2 permission profiles `manager`/`worker`, 5 body templates, read by `scripts/agent_catalog.py`), and `config/prompt_slots.toml` + `agents/prompts/**` + `agents/memory/{desk,proxy}.md` (16 declarative profiles across OpenCode, Claude Code, and Antigravity, composed by `scripts/prompt_composer.py`).

## 1. Unified model, effort, Refine, and Read-Aloud catalog

```mermaid
flowchart LR
    subgraph CFG["Single-Source Model & Capability Catalog"]
        MOD["config/models.json (models-catalog/1)<br/>efforts · claude_max · antigravity (+ context_reference)<br/>chatgpt_login · gpt_readable_prose · refine · read_aloud"]
        ML["scripts/model_catalog.py<br/>stat-cached stdlib json · fail-closed<br/>app_metadata_projection() · neon_context_reference()"]
        TS["plugins/companion-schema.ts<br/>loadModelsCatalog() (Bun + Node)"]
        PR["config/prompt_rules.json<br/>rule & reminder only"]
    end

    subgraph PY_CLI["Python CLI, Host & Usage Readers"]
        UDL["scripts/usage_db_login.py · chatgpt_accounts.py<br/>chatgpt_public_models()"]
        UNN["scripts/oc_usage_neon.py · agy_context.py<br/>neon_transcript_models() · neon_context_reference()"]
        CH_L["scripts/claude_headless/launch.py · oc_preflight.py<br/>claude_max_families · canonical_efforts · is_valid_claude_max_model"]
        ALLOC["scripts/oc_seat_posture.py · background_seat_policy.py<br/>oc_allocator_compile.py · oc_backend.py · oc_provider_check.py"]
    end

    subgraph TS_PLG["OpenCode Plugin"]
        RP["plugins/readable-prose.ts<br/>gpt_readable_prose + prompt_rules.json"]
    end

    subgraph PANE["Manager App (:9911) Descriptors & Browser JS"]
        PANE_PY["transcription-pane/{claude_launch,server,note_writer,read_aloud,app_metadata}.py<br/>GET /api/app/metadata · GET /api/claude/launch-defaults<br/>(note_writer.py: B1 C3 pending final changed-dependency check)"]
        PANE_JS["transcription-pane/static/{refine-settings,refine-core,read-aloud,note-editor,app,m}.js<br/>server-projected live getters"]
    end

    MOD --> ML & TS
    ML --> UDL & UNN & CH_L & ALLOC & PANE_PY
    TS --> RP
    PR --> RP
    PANE_PY --> PANE_JS
```

## 2. Declarative agent catalog (`config/agents.toml`) and 16-profile prompt assembly (`config/prompt_slots.toml`)

```mermaid
flowchart TB
    subgraph SRC["Declarative Prompt & Agent Sources (Published Snapshot)"]
        DOC["agents/prompts/{worker_doctrine,quick_worker_doctrine,conductor,manager}.md<br/>+ agents/memory/{desk,proxy}.md<br/>+ fragments/{claude,antigravity}/*.md + overlays/*.md<br/>(@slot / @end spans, bounded depth-2 nesting)"]
        SLOTS["config/prompt_slots.toml (16 profiles · 0 native-subagent profiles)<br/>OpenCode (5): worker_doctrine · quick_doctrine · conductor · manager · manager_gpt<br/>Claude (6): quick_worker · cast_worker · conductor · manager · desk_run · desk_grill<br/>Antigravity (5): quick_worker · conductor · manager · desk_run · desk_grill"]
        AGT["config/agents.toml<br/>2 permission_profiles (manager, worker)<br/>5 body_templates · 145 agent entries"]
        POC["scripts/oc_pocock.py -> agents/pocock/** (6 generated upstream skills)"]
    end

    subgraph COMP["In-Memory Composition & Validation"]
        PC["scripts/prompt_composer.py<br/>compose(profile_id, strict=True|False) · check_all_profiles()"]
        AC["scripts/agent_catalog.py<br/>render_opencode_agent_md() (zero tracked-file writes)"]
    end

    subgraph CONSUMERS["Three-Runtime Prompt Consumers"]
        OC_SRV["scripts/opencode_server.py<br/>probe_candidate_config() (strict=True) -> install_files()<br/>writes ~/.config/opencode/{opencode.json,agents/*.md}, ~/AGENTS.md<br/>& ~/.local/share/opencode-companion/quick-worker/AGENTS.md (inside $HOME)"]
        SEAT_P["scripts/oc_seat.py<br/>prepare_launch_inputs() · _validate_engine_launch_choice() · _compose_system_prompt()<br/>_start_engine_session() -> _resolve_prompt_source() (fresh native launches with composed bytes)<br/>BEFORE FAULT (OpenCode): builders set cwd=None & _start_engine_session drops cwd + system_prompt<br/>serves quick/cast/standing/engine-daily + Desk (desk-run, desk-grill, desk-explain)"]
        CL_SP["scripts/claude_headless/{seat_prompt,manager,launch,host}.py<br/>compose_{quick,cast_worker,conductor,manager}_prompt() · Host.launch<br/>config/claude-headless-roles.json (incl. desk-run, desk-explain, desk-grill)<br/>writes session prompt.md & records sessions.prompt_source"]
        AGY_P["scripts/claude_headless/{seat_prompt,manager,antigravity}.py<br/>compose_quick_worker_prompt() · compose_conductor_prompt() · compose_agy_{conductor,manager}_prompt()<br/>Runtime.launch writes system-prompt.txt, passes systemPrompt.append & records sessions.prompt_source<br/>keeps cwd=None (private session_dir/workspace + .agents/hooks.json delete-guard hook)"]
        FORK["scripts/oc_fork_packet.py<br/>QUICK_RULES_REL = agents/prompts/quick_worker_doctrine.md<br/>resolved via published_source.latest_published_root()"]
        MEM["scripts/memory/seats.py::start_seat + agents/memory/claim-writer.md<br/>separate claim-writer path (sole production caller: scripts/memory/claims.py)<br/>Desk v4 routes use oc_seat.prepare_launch_inputs() + dispatch_two_tx() directly"]
    end

    DOC & SLOTS --> PC
    AGT --> AC
    PC --> AC
    AC --> OC_SRV
    PC --> OC_SRV & SEAT_P & CL_SP & AGY_P
    SEAT_P --> CL_SP & AGY_P
    DOC --> FORK
    POC -. "read by skill loaders" .-> OC_SRV
    MEM -. "cwd + direct system_prompt -> dispatch_two_tx (BEFORE FAULT: dropped on OpenCode)" .-> SEAT_P
```

## 3. Profile inventory (`config/prompt_slots.toml`)

| Runtime | Profiles (`16` total) | Documents / overlays | Consumer |
|---|---|---|---|
| **OpenCode** (`5`) | `opencode_worker_doctrine`, `opencode_quick_doctrine`, `opencode_conductor`, `opencode_manager`, `opencode_manager_gpt` | `worker_doctrine`, `quick_worker_doctrine`, `conductor`, `manager` (+ GPT bridge for `manager_gpt`) | `scripts/agent_catalog.py` → `scripts/opencode_server.py::install_files` |
| **Claude Code** (`6`) | `claude_quick_worker` (also used by `desk-explain`), `claude_cast_worker`, `claude_conductor`, `claude_manager`, `claude_desk_run`, `claude_desk_grill` | Base doctrine or `agents/memory/{desk,proxy}.md` + `fragments/claude/*` + `overlays/claude_*_{preamble,runtime}.md` + `claude_native_context_runtime.md` (zero deleted `context.py` runtime parts) | `scripts/claude_headless/{seat_prompt,manager,launch}.py`, `scripts/oc_seat.py` |
| **Antigravity** (`5`) | `agy_quick_worker` (also used by `desk-explain` if policy-admitted), `agy_conductor`, `agy_manager`, `agy_desk_run`, `agy_desk_grill` | Base doctrine or `agents/memory/{desk,proxy}.md` + `fragments/antigravity/*` + `overlays/agy_*_{preamble,runtime}.md` | `scripts/claude_headless/{seat_prompt,manager,antigravity}.py`, `scripts/oc_seat.py` |

- **Prompt source attestation:** every fresh native launch (ordinary seats, standing seats, and all three v4 Desk routes via `oc_seat.prepare_launch_inputs` → `_compose_system_prompt` → `_start_engine_session`) composes through `prompt_composer` and records `published_source.identity_from_file(__file__)["commit"]` on `sessions.prompt_source` (`None`/`NULL` honestly on unpublished checkouts; routes that reuse loaded bytes keep the prior value). OpenCode `POST /api/session` takes no `system_prompt` field and leaves `sessions.prompt_source = NULL`; installed `agents/prompts/quick_worker.md` delegates task authority to M1 and its named published documents (`REPO/agents/memory/{desk,proxy}.md`).
- **Live Before OpenCode directory and doctrine carriage faults (`64af68c13`):** `opencode_server.install_files()` (`scripts/opencode_server.py:895–900`) atomically writes `opencode_quick_doctrine` to `~/.local/share/opencode-companion/quick-worker/AGENTS.md` (matching `oc_seat.QUICK_DIR:106` and `agent_catalog.MANAGED_QUICK_WORKER_DOCTRINE:37–38`, while `oc_permission_preflight.QUICK_LOCATION:20` still points at `/mnt/e/__daniel347x/__Dan_Root/__repos/quick-worker`). Two live faults break OpenCode directory and role-doctrine carriage today: (1) OpenCode launch builders set `eff_cwd = None` (`scripts/oc_seat.py:709, 2958, 4103, 4396, 4648`; `scripts/oc_quick.py:908`; `scripts/oc_step.py:353`; `scripts/oc_engine.py:1368`), and `_start_engine_session` (`scripts/oc_seat.py:1871–1877`) calls `oc_client.oc_create_session(title=..., agent=..., model=..., parent=native_parent)` without passing `directory=cwd` or installing `system_prompt` — so OpenCode quick workers, helpers, and `scripts/memory/seats.py::start_seat:142–143` (`claim-writer`, which passes `cwd=str(run_dir)` and wrapped `agents/memory/claim-writer.md`) drop both `cwd` and `system_prompt` on OpenCode and fall back to the OpenCode service cwd (`~`, loading `~/AGENTS.md`); (2) in OpenCode `v2.5.1`, any `location.directory` inside `$HOME` still walks ancestors up to `$HOME` (`packages/core/src/config/plugin/instruction.ts:44–48`), so a quick-worker path under `~/.local/share/...` would also load `~/AGENTS.md`. OpenCode `v2.5.1` supports durable per-session instruction entries via `PUT /api/experimental/session/:sessionID/instructions/entries/:key` (`packages/protocol/src/groups/session.ts:722–739`, `packages/server/src/handlers/session.ts:641–647`, copied on native fork in `projector.ts:216–217`), which companion does not yet call at `64af68c13`.
- **Desk v4 launch wiring vs. separate `memory/seats.py` path:** all three v4 Desk fresh launches (`scripts/engine/desk/store.py::Desk.start_run` with `mode="desk-run"`, `scripts/oc_desk.py::cmd_ask_proxy` with `mode="desk-grill"`, and `scripts/oc_desk.py::cmd_explain` with `mode="quick"`) call `oc_seat.prepare_launch_inputs()` before `dispatch_two_tx()`, giving strict role separation on native engines (`desk-run` → `agents/memory/desk.md`, `desk-grill` → `agents/memory/proxy.md`, `desk-explain` → quick-worker doctrine; zero generic worker text in native Desk/Grill prompts), preserving `cwd=None` on Antigravity (private workspace + `.agents/hooks.json`), passing `cwd=str(oc_seat.REPO)` + bounded worker role policies (`config/claude-headless-roles.json`) on Claude Code, and resolving bare-string OpenCode agent `model`/`effort` from `agent_catalog`. `scripts/memory/seats.py::start_seat` remains the separate direct-read path for `scripts/memory/claims.py` (`claim-writer`).
- **Retirements applied (`[ap:U2PV19]`):** native Manager subagent profiles and helpers are deleted whole; `oc_fork_packet.py` reads `agents/prompts/quick_worker_doctrine.md` via `latest_published_root`.
