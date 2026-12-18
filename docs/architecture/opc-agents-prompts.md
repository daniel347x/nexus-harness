# Agents, Models, Capabilities, and Three-Runtime Prompt Assembly

**Beacon tag:** `opc-agents-prompts`.
**Related diagrams:** [Desk](opc-desk.md) (`opc-desk-delivery`), [runtime code](opc-runtime-code.md) (`opc-runtime-code`), [Manager](opc-manager.md) (`opc-manager`), [Claude host sessions](opc-claude-host-sessions.md) (`opc-claude-host-sessions`), [Neon host](opc-neon-host.md) (`opc-neon-host`), [seat allocator](opc-allocator.md) (`opc-allocator`), [data map](opc-data-map.md) (`opc-data-map`).
**Status:** Replaced whole against merged `2a578068a` source (`config/models.json`, `config/agents.toml`, `config/prompt_slots.toml`, `scripts/model_catalog.py`, `scripts/agent_catalog.py`, `scripts/prompt_composer.py`, `scripts/opencode_server.py`, `scripts/claude_headless/{manager,seat_prompt,launch,antigravity}.py`, `scripts/oc_fork_packet.py`, `scripts/oc_pocock.py`; Dan's cuts `[ap:U2PV19]` applied — zero native-subagent Manager quick route and zero retired replay kit); §2–§3 updated against `173201ba2` for current Before reality on `scripts/oc_seat.py`, `scripts/memory/seats.py`, and the three v4 Desk launch routes. Seam `pending final changed-dependency check`: `B1 C3` (`transcription-pane/note_writer.py`).

One owner exists for each catalog and prompt authority: `config/models.json` (read by `scripts/model_catalog.py` and `plugins/companion-schema.ts`), `config/agents.toml` (145 agents, 2 permission profiles `manager`/`worker`, 5 body templates, read by `scripts/agent_catalog.py`), and `config/prompt_slots.toml` + `agents/prompts/**` (12 declarative profiles across OpenCode, Claude Code, and Antigravity, composed by `scripts/prompt_composer.py`).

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

## 2. Declarative agent catalog (`config/agents.toml`) and 12-profile prompt assembly (`config/prompt_slots.toml`)

```mermaid
flowchart TB
    subgraph SRC["Declarative Prompt & Agent Sources (Published Snapshot)"]
        DOC["agents/prompts/{worker_doctrine,quick_worker_doctrine,conductor,manager}.md<br/>+ fragments/{claude,antigravity}/*.md + overlays/*.md<br/>(@slot / @end spans, bounded depth-2 nesting)"]
        SLOTS["config/prompt_slots.toml (12 profiles · 0 native-subagent profiles)<br/>OpenCode (5): worker_doctrine · quick_doctrine · conductor · manager · manager_gpt<br/>Claude (4): quick_worker · cast_worker · conductor · manager<br/>Antigravity (3): quick_worker · conductor · manager"]
        AGT["config/agents.toml<br/>2 permission_profiles (manager, worker)<br/>5 body_templates · 145 agent entries"]
        POC["scripts/oc_pocock.py -> agents/pocock/** (6 generated upstream skills)"]
    end

    subgraph COMP["In-Memory Composition & Validation"]
        PC["scripts/prompt_composer.py<br/>compose(profile_id, strict=True|False) · check_all_profiles()"]
        AC["scripts/agent_catalog.py<br/>render_opencode_agent_md() (zero tracked-file writes)"]
    end

    subgraph CONSUMERS["Three-Runtime Prompt Consumers & Current Before Desk Bypass"]
        OC_SRV["scripts/opencode_server.py<br/>probe_candidate_config() (strict=True) -> install_files()<br/>writes ~/.config/opencode/{opencode.json,agents/*.md} & ~/AGENTS.md"]
        SEAT_P["scripts/oc_seat.py<br/>_validate_engine_launch_choice() · _compose_system_prompt(engine, mode, agent)<br/>_start_engine_session() -> _resolve_prompt_source() (only when fork_base is None and system_prompt is not None)<br/>ordinary fresh launches: oc_seat, oc_standing, oc_engine daily, oc_quick, oc_step, oc_optimizer"]
        CL_SP["scripts/claude_headless/{seat_prompt,manager,launch,host}.py<br/>compose_{quick,cast_worker,conductor,manager}_prompt() · Host.launch<br/>requires non-None cwd, model, effort, system_prompt; writes prompt.md & records sessions.prompt_source<br/>config/claude-headless-roles.json: default, Manager, conductor, worker, helper, base (no desk-* keys)"]
        AGY_P["scripts/claude_headless/{seat_prompt,manager,antigravity}.py<br/>compose_quick_worker_prompt() · compose_conductor_prompt() · compose_agy_{conductor,manager}_prompt()<br/>Runtime.launch writes system-prompt.txt (0 bytes when omitted), passes systemPrompt.append & records sessions.prompt_source"]
        FORK["scripts/oc_fork_packet.py<br/>QUICK_RULES_REL = agents/prompts/quick_worker_doctrine.md<br/>resolved via published_source.latest_published_root()"]
        MEM["scripts/memory/seats.py::start_seat + agents/memory/claim-writer.md<br/>separate claim-writer path (sole production caller: scripts/memory/claims.py)<br/>reads agents/memory/{kind}.md directly -> oc_seat.dispatch_two_tx(system_prompt=...)"]
        DESK_BYPASS["v4 Desk fresh launches (CURRENT BEFORE · bypasses memory/seats.py & _compose_system_prompt)<br/>Desk.start_run (desk-run) · oc_desk.cmd_ask_proxy (desk-grill) · oc_desk.cmd_explain (desk-explain)<br/>direct oc_seat.dispatch_two_tx(system_prompt=None, prompt_source=None, cwd=None)<br/>Neon: 0-byte system-prompt.txt + prompt_source=NULL · Claude: invalid_argument · OpenCode: no desk.md / relative proxy.md / model=None on string writer"]
    end

    DOC & SLOTS --> PC
    AGT --> AC
    PC --> AC
    AC --> OC_SRV
    PC --> OC_SRV & SEAT_P & CL_SP & AGY_P
    SEAT_P --> CL_SP & AGY_P
    DOC --> FORK
    POC -. "read by skill loaders" .-> OC_SRV
    MEM -. "direct system_prompt -> dispatch_two_tx" .-> SEAT_P
    DESK_BYPASS -. "system_prompt=None -> dispatch_two_tx (skips composition & _resolve_prompt_source)" .-> SEAT_P
```

## 3. Profile inventory (`config/prompt_slots.toml` at `173201ba2`)

| Runtime | Profiles (`12` total) | Documents / overlays | Consumer |
|---|---|---|---|
| **OpenCode** (`5`) | `opencode_worker_doctrine`, `opencode_quick_doctrine`, `opencode_conductor`, `opencode_manager`, `opencode_manager_gpt` | `worker_doctrine`, `quick_worker_doctrine`, `conductor`, `manager` (+ GPT bridge for `manager_gpt`) | `scripts/agent_catalog.py` → `scripts/opencode_server.py::install_files` |
| **Claude Code** (`4`) | `claude_quick_worker`, `claude_cast_worker`, `claude_conductor`, `claude_manager` | Base doctrine + `fragments/claude/*` + `overlays/claude_*_runtime.md` (zero deleted `context.py` runtime parts) | `scripts/claude_headless/{seat_prompt,manager,launch}.py`, `scripts/oc_seat.py` |
| **Antigravity** (`3`) | `agy_quick_worker`, `agy_conductor`, `agy_manager` | Base doctrine + `fragments/antigravity/*` + `overlays/agy_*_runtime.md` | `scripts/claude_headless/{seat_prompt,manager,antigravity}.py`, `scripts/oc_seat.py` |

- **Prompt source attestation:** ordinary native fresh launches compose through `prompt_composer` (`oc_seat._compose_system_prompt`, `oc_launch.py`, or `claude_headless/manager.py`) and record `published_source.identity_from_file(__file__)["commit"]` on `sessions.prompt_source` (`None`/`NULL` on unpublished checkouts; routes that reuse loaded bytes keep the prior value). OpenCode `POST /api/session` takes no `system_prompt` field and leaves `sessions.prompt_source = NULL`.
- **Separate `memory/seats.py` path vs. current v4 Desk bypass (Before baseline):** `config/prompt_slots.toml` currently declares zero Desk or Grill Me documents/profiles. `scripts/memory/seats.py::start_seat` remains a separate direct-read path (`agents/memory/{kind}.md` → `oc_seat.dispatch_two_tx(system_prompt=...)`) whose only production caller is `scripts/memory/claims.py` (`claim-writer`); `engine-daily` (`scripts/oc_engine.py`) and `fleet-optimizer` (`scripts/oc_optimizer.py` via `oc_seat.sh quick`) compose through `oc_seat._compose_system_prompt(..., mode="quick")`. By contrast, all three v4 Desk fresh launches (`scripts/engine/desk/store.py::Desk.start_run`, `scripts/oc_desk.py::cmd_ask_proxy`, `scripts/oc_desk.py::cmd_explain`) bypass both `memory/seats.py` and `oc_seat._compose_system_prompt` and call `oc_seat.dispatch_two_tx` directly with `system_prompt=None`, `prompt_source=None`, and `cwd=None`, so `_start_engine_session` skips `_resolve_prompt_source()` and leaves `sessions.prompt_source = NULL` (0-byte `system-prompt.txt` on Neon `desk-run`; `Host.launch` `invalid_argument` refusal on Claude Code; omitted `desk.md`, bare relative `proxy.md` in M1, and `model=None` on bare-string `desk_reports.writer` on OpenCode).
- **Retirements applied (`[ap:U2PV19]`):** native Manager subagent profiles and helpers are deleted whole; `oc_fork_packet.py` reads `agents/prompts/quick_worker_doctrine.md` via `latest_published_root`.
