# Agents, Models, Capabilities, and Three-Runtime Prompt Assembly

**Beacon tag:** `opc-agents-prompts`.
**Related diagrams:** [Desk](opc-desk.md) (`opc-desk-delivery`), [runtime code](opc-runtime-code.md) (`opc-runtime-code`), [Manager](opc-manager.md) (`opc-manager`), [Claude host sessions](opc-claude-host-sessions.md) (`opc-claude-host-sessions`), [Neon host](opc-neon-host.md) (`opc-neon-host`), [seat allocator](opc-allocator.md) (`opc-allocator`), [data map](opc-data-map.md) (`opc-data-map`), [context module](opc-context-module.md) (context profiles, measurements, tools and G7).
**Status:** Launch Phase B After view for `[ap:X7XMQ5]` revision 3 over `061241482`: shared non-home quick carrier, explicit OpenCode directories, native InstructionEntry carriage, and unchanged native prompt attestation and Desk v4 contracts. Existing catalog, composition, capability and role boundaries are preserved. This source view does not attest installation or activation. Separate seam `B1 C3` (`transcription-pane/note_writer.py`) remains owned by its existing changed-dependency check.

One owner exists for each catalog and prompt authority: `config/models.json` (read by `scripts/model_catalog.py` and `plugins/companion-schema.ts`), `config/agents.toml` (145 agents, 2 permission profiles `manager`/`worker`, 5 body templates, read by `scripts/agent_catalog.py`), and `config/prompt_slots.toml` + `agents/prompts/**` + `agents/memory/{desk,proxy}.md` (16 declarative profiles across OpenCode, Claude Code, and Antigravity, composed by `scripts/prompt_composer.py`).

## 1. Unified model, effort, Refine, and Read-Aloud catalog

```mermaid
flowchart LR
    subgraph CFG["Single-Source Model & Capability Catalog"]
        MOD["config/models.json (models-catalog/1)<br/>efforts · claude_max · antigravity (+ context_reference)<br/>chatgpt_login · gpt_readable_prose · refine · read_aloud"]
        ML["scripts/model_catalog.py<br/>stat-cached stdlib json · fail-closed<br/>app_metadata_projection() · launch and capability readers"]
        TS["plugins/companion-schema.ts<br/>loadModelsCatalog() (Bun + Node)"]
        PR["config/prompt_rules.json<br/>rule & reminder only"]
    end

    subgraph PY_CLI["Python CLI, Host & Usage Readers"]
        UDL["scripts/usage_db_login.py · chatgpt_accounts.py<br/>chatgpt_public_models()"]
        UNN["scripts/oc_usage_neon.py<br/>neon_transcript_models()"]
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

The catalog still validates and carries Antigravity `context_reference`, including
its copy in `agent_catalog.native_quick_workers_projection`. It is not a live
context denominator: `neon_context_reference` has no production caller and
`agy_context.py` is absent. The [context module](opc-context-module.md) draws
these unused data paths alongside the actual bound Room tool, profile mirror,
G7 decisions and display readers; this catalog view does not define context policy.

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
        OC_SRV["scripts/opencode_server.py<br/>strict compose -> install_files with up-front directory preflight<br/>writes ~/.config/opencode/{opencode.json,agents/*.md}, ~/AGENTS.md<br/>and QUICK_WORKER_DIR/AGENTS.md outside home; legacy quick file untouched"]
        SEAT_P["scripts/oc_seat.py<br/>prepare_launch_inputs -> _start_engine_session<br/>Fresh OpenCode: directory=cwd, zero parentID<br/>quick -> captured QUICK_DIR; cast -> home; Manager -> manager-sessions<br/>Explicit system_prompt -> native InstructionEntry PUT, 204 required before Tx1/M1<br/>Desk OpenCode system_prompt remains None; native prompt_source attestation retained"]
        CL_SP["scripts/claude_headless/{seat_prompt,manager,launch,host}.py<br/>compose_{quick,cast_worker,conductor,manager}_prompt() · Host.launch<br/>config/claude-headless-roles.json (incl. desk-run, desk-explain, desk-grill)<br/>writes session prompt.md & records sessions.prompt_source"]
        AGY_P["scripts/claude_headless/{seat_prompt,manager,antigravity}.py<br/>compose_quick_worker_prompt() · compose_conductor_prompt() · compose_agy_{conductor,manager}_prompt()<br/>Runtime.launch writes system-prompt.txt, passes systemPrompt.append & records sessions.prompt_source<br/>keeps cwd=None (private session_dir/workspace + .agents/hooks.json delete-guard hook)"]
        FORK["scripts/oc_fork_packet.py<br/>QUICK_RULES_REL = agents/prompts/quick_worker_doctrine.md<br/>resolved via published_source.latest_published_root()"]
        MEM["scripts/memory/seats.py::start_seat + agents/memory/claim-writer.md<br/>separate claim-writer path (sole production caller: scripts/memory/claims.py)<br/>Desk v4 routes use oc_seat.prepare_launch_inputs() + dispatch_two_tx() directly"]
    end

    CD["oc_launch.CONDUCTOR_CWD<br/>Existing Conductor home choice, named once"]
    WD["oc_seat.QUICK_DIR<br/>Existing quick-worker destination"]
    RUN["oc_quick._run_quick<br/>Read both owner destinations before existing preflight<br/>Capture worker_directory for fresh OpenCode create"]
    CHECK["check_runtimes -> validate_quick_runtime<br/>Existing OpenCode Conductor and optional installed worker only<br/>Separate directories; optional agent before exact model presence"]
    NATIVE["Existing oc_client.oc_models(directory=...)<br/>oc_get(URL-encoded agent Location query)<br/>Native model/agent services at the explicit directory; no default rescue"]
    COND["birth_program -> _start_conductor_no_input<br/>POST session: directory = str(CONDUCTOR_CWD)"]
    CD & WD --> RUN --> CHECK --> NATIVE
    CD --> COND
    RUN --> COND
    RUN -->|"fresh worker: captured worker_directory"| SEAT_P

    DOC & SLOTS --> PC
    AGT --> AC
    PC --> AC
    AC --> OC_SRV
    PC --> OC_SRV & SEAT_P & CL_SP & AGY_P
    SEAT_P --> CL_SP & AGY_P
    DOC --> FORK
    POC -. "read by skill loaders" .-> OC_SRV
    MEM -. "run_dir + wrapped claim-writer doctrine -> native InstructionEntry before birth" .-> SEAT_P
```

**Revision 4 private After extension:** the existing quick-program checks and actual fresh creates consume the same role-owned destinations. Conductor and worker catalogs can differ. The optional worker agent and model observations share one directory; exact model and variant carriage, existing errors and checked routes stay unchanged. Native forks inherit their native Location and gain no worker check or move. Allocator attempts gain no per-attempt gate. This aligns Location, not time: no catalog reservation, retry or execution guarantee is added. Independent review, held main publication and actual runtime proof remain separate.

## 3. Profile inventory (`config/prompt_slots.toml`)

| Runtime | Profiles (`16` total) | Documents / overlays | Consumer |
|---|---|---|---|
| **OpenCode** (`5`) | `opencode_worker_doctrine`, `opencode_quick_doctrine`, `opencode_conductor`, `opencode_manager`, `opencode_manager_gpt` | `worker_doctrine`, `quick_worker_doctrine`, `conductor`, `manager` (+ GPT bridge for `manager_gpt`) | `scripts/agent_catalog.py` → `scripts/opencode_server.py::install_files` |
| **Claude Code** (`6`) | `claude_quick_worker` (also used by `desk-explain`), `claude_cast_worker`, `claude_conductor`, `claude_manager`, `claude_desk_run`, `claude_desk_grill` | Base doctrine or `agents/memory/{desk,proxy}.md` + `fragments/claude/*` + `overlays/claude_*_{preamble,runtime}.md` + `claude_native_context_runtime.md` (zero deleted `context.py` runtime parts) | `scripts/claude_headless/{seat_prompt,manager,launch}.py`, `scripts/oc_seat.py` |
| **Antigravity** (`5`) | `agy_quick_worker` (also used by `desk-explain`), `agy_conductor`, `agy_manager`, `agy_desk_run`, `agy_desk_grill` | Base doctrine or `agents/memory/{desk,proxy}.md` + `fragments/antigravity/*` + `overlays/agy_*_{preamble,runtime}.md` | `scripts/claude_headless/{seat_prompt,manager,antigravity}.py`, `scripts/oc_seat.py` |

- **Prompt source attestation:** every fresh native launch (ordinary seats, standing seats, and all three v4 Desk routes via `oc_seat.prepare_launch_inputs` → `_compose_system_prompt` → `_start_engine_session`) composes through `prompt_composer` and records `published_source.identity_from_file(__file__)["commit"]` on `sessions.prompt_source` (`None`/`NULL` honestly on unpublished checkouts; routes that reuse loaded bytes keep the prior value). OpenCode `POST /api/session` takes no `system_prompt` field and leaves `sessions.prompt_source = NULL`; installed `agents/prompts/quick_worker.md` delegates task authority to M1 and its named published documents (`REPO/agents/memory/{desk,proxy}.md`).
- **Launch Phase B After carriage (`[ap:X7XMQ5]` revision 3):** `agent_catalog.QUICK_WORKER_DIR` is `/var/lib/opencode-companion/quick-worker`; catalog projection, launchers, installer and permission preflight share it. Native discovery outside home stops at the non-Git location root and reads only its quick `AGENTS.md`. All listed OpenCode launch builders forward their intended directory; fresh creates omit native `parentID`, leaving lineage and completion to Room. Explicit memory doctrine is installed as `memory-doctrine` through supported native InstructionEntry PUT with HTTP 204 required before managed birth or M1. Invalid empty doctrine is refused before create; a failed PUT best-effort interrupts and leaves an acknowledged empty unrowed native remnant, never a fallback M1 channel.
- **Carrier ordering:** Phase A and actual Manager Act 1 staged and verified the new quick file and schema before Phase B consumers. The installer now writes only the current carrier and leaves any existing legacy file untouched. Feature publication and later Manager Act 2 running-native proof remain distinct; source diagrams do not prove installed bytes.
- **Desk v4 launch wiring vs. separate `memory/seats.py` path:** all three v4 Desk fresh launches (`scripts/engine/desk/store.py::Desk.start_run` with `mode="desk-run"`, `scripts/oc_desk.py::cmd_ask_proxy` with `mode="desk-grill"`, and `scripts/oc_desk.py::cmd_explain` with `mode="quick"`) call `oc_seat.prepare_launch_inputs()` before `dispatch_two_tx()`, giving strict role separation on native engines (`desk-run` → `agents/memory/desk.md`, `desk-grill` → `agents/memory/proxy.md`, `desk-explain` → quick-worker doctrine; zero generic worker text in native Desk/Grill prompts), preserving `cwd=None` on Antigravity (private workspace + `.agents/hooks.json`), passing `cwd=str(oc_seat.REPO)` + bounded worker role policies (`config/claude-headless-roles.json`) on Claude Code, and resolving bare-string OpenCode agent `model`/`effort` from `agent_catalog`. `scripts/memory/seats.py::start_seat` remains the separate direct-read path for `scripts/memory/claims.py` (`claim-writer`).
- **Retirements applied (`[ap:U2PV19]`):** native Manager subagent profiles and helpers are deleted whole; `oc_fork_packet.py` reads `agents/prompts/quick_worker_doctrine.md` via `latest_published_root`.
