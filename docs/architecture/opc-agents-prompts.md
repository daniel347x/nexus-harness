# Agents, Models, Capabilities, and Three-Runtime Prompt Assembly

**Beacon tag:** `opc-agents-prompts`.
**Related diagrams:** [runtime code](opc-runtime-code.md) (`opc-runtime-code`), [Manager](opc-manager.md) (`opc-manager`), [Claude host sessions](opc-claude-host-sessions.md) (`opc-claude-host-sessions`), [Neon host](opc-neon-host.md) (`opc-neon-host`), [seat allocator](opc-allocator.md) (`opc-allocator`), [data map](opc-data-map.md) (`opc-data-map`).
**Status:** Replaced whole against merged `2a578068a` source (`config/models.json`, `config/agents.toml`, `config/prompt_slots.toml`, `scripts/model_catalog.py`, `scripts/agent_catalog.py`, `scripts/prompt_composer.py`, `scripts/opencode_server.py`, `scripts/claude_headless/{manager,seat_prompt,launch,antigravity}.py`, `scripts/oc_fork_packet.py`, `scripts/oc_pocock.py`; Dan's cuts `[ap:U2PV19]` applied — zero native-subagent Manager quick route and zero retired replay kit). Seam `pending final changed-dependency check`: `B1 C3` (`transcription-pane/note_writer.py`).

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
        PC["scripts/prompt_composer.py<br/>compose_profile(name, strict=True|False) · check_all_profiles()"]
        AC["scripts/agent_catalog.py<br/>render_agents_in_memory() (zero tracked-file writes)"]
    end

    subgraph CONSUMERS["Three-Runtime Prompt Consumers"]
        OC_SRV["scripts/opencode_server.py<br/>probe_candidate_config() (strict=True) -> install_files()<br/>writes ~/.config/opencode/{opencode.json,agents/*.md} & ~/AGENTS.md"]
        CL_SP["scripts/claude_headless/{seat_prompt,manager,launch}.py<br/>compose_{quick,cast_worker,conductor,manager}_prompt()<br/>writes session prompt.md (no manager subagent agents.json)"]
        AGY_P["scripts/claude_headless/{seat_prompt,manager,antigravity}.py<br/>compose_agy_{quick,conductor,manager}_prompt()<br/>passes systemPrompt.append & records doctrine_source on fork"]
        FORK["scripts/oc_fork_packet.py<br/>QUICK_RULES_REL = agents/prompts/quick_worker_doctrine.md<br/>resolved via published_source.latest_published_root()"]
        MEM["scripts/memory/seats.py + agents/memory/*.md<br/>act-5 job seats (engine-daily, claim-writer, fleet-optimizer, desk, proxy)"]
    end

    DOC & SLOTS --> PC
    AGT --> AC
    PC --> AC
    AC --> OC_SRV
    PC --> OC_SRV & CL_SP & AGY_P
    DOC --> FORK
    POC -. "read by skill loaders" .-> OC_SRV
    MEM -. "launched via oc_seat" .-> CL_SP
```

## 3. Profile inventory (`config/prompt_slots.toml` at `2a578068a`)

| Runtime | Profiles (`12` total) | Documents / overlays | Consumer |
|---|---|---|---|
| **OpenCode** (`5`) | `opencode_worker_doctrine`, `opencode_quick_doctrine`, `opencode_conductor`, `opencode_manager`, `opencode_manager_gpt` | `worker_doctrine`, `quick_worker_doctrine`, `conductor`, `manager` (+ GPT bridge for `manager_gpt`) | `scripts/agent_catalog.py` → `scripts/opencode_server.py::install_files` |
| **Claude Code** (`4`) | `claude_quick_worker`, `claude_cast_worker`, `claude_conductor`, `claude_manager` | Base doctrine + `fragments/claude/*` + `overlays/claude_*_runtime.md` (zero deleted `context.py` runtime parts) | `scripts/claude_headless/{seat_prompt,manager,launch}.py` |
| **Antigravity** (`3`) | `agy_quick_worker`, `agy_conductor`, `agy_manager` | Base doctrine + `fragments/antigravity/*` + `overlays/agy_*_runtime.md` | `scripts/claude_headless/{seat_prompt,manager,antigravity}.py` |

- **Prompt source attestation:** every fresh launch composes from the running published snapshot (`published_source.latest_published_root`) and records its commit on `sessions.prompt_source` (written solely by the act that composed the prompt; routes that reuse loaded bytes keep the prior value).
- **Retirements applied (`[ap:U2PV19]`):** native Manager subagent profiles and helpers are deleted whole; `oc_fork_packet.py` reads `agents/prompts/quick_worker_doctrine.md` via `latest_published_root`.
