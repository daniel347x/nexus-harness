# Agents, Models, Capabilities, and Three-Runtime Prompt Assembly

**Beacon tag:** `opc-agents-prompts`.
Related tags: `opc-basic`, `opc-claude-seats`, `opc-manager`, `opc-pane`, `opc-runtime-code`,
`opc-allocator`, `opc-neon-usage`, `opc-neon-host`, `opc-boom`, `opc-claude-host-sessions`.
Neighbouring diagrams keep their own depth: [runtime code](opc-runtime-code.md),
[Manager launch](opc-manager.md), [Claude host sessions](opc-claude-host-sessions.md),
[Neon host](opc-neon-host.md), [seat allocator](opc-allocator.md), and
[data map](opc-data-map.md).

The Tail Packet 2 architecture has one owner for each truth: `config/models.json` is read by
`scripts/model_catalog.py` and `plugins/companion-schema.ts`; `config/agents.toml` is read by
`scripts/agent_catalog.py` and rendered in memory for OpenCode's D6 staging; and
`config/prompt_slots.toml` plus `agents/prompts/**` feed `scripts/prompt_composer.py`.
The composer supports 14 profiles, inline and block slots, and bounded depth-2 nesting.
These are the three After-Diagram panels from the locked contract [ap:TYHEJP] §6.2.

## 1. Unified model, effort, Refine, and Read-Aloud catalog

```mermaid
flowchart LR
    subgraph CFG1["Single-Source Model & Capability Catalog (Zero Twins)"]
        MOD["config/models.json<br/>(models-catalog/1 · Python + Bun/Node TS:<br/>efforts, Claude Max, Neon + context_reference,<br/>ChatGPT public_models, gpt_readable_prose,<br/>Refine & Read-Aloud descriptors)"]
        ML["scripts/model_catalog.py<br/>stat-cached stdlib json · fail-closed<br/>app_metadata_projection() · neon_context_reference()"]
        TS["plugins/companion-schema.ts<br/>loadModelsCatalog() (Bun + Node v24)"]
        PR["config/prompt_rules.json<br/>rule & reminder ONLY (gpt_match deleted in AP-P4<br/>after [ap:98DI74] amendment)"]
    end

    subgraph PY_CLI["CLI and Usage Python Readers (Zero Hardcoded Lists)"]
        UDL["scripts/usage_db_login.py<br/>model_catalog.chatgpt_public_models()<br/>(PUBLIC_MODELS deleted)"]
        CGA["scripts/chatgpt_accounts.py<br/>login_evidence reads model_catalog"]
        UNN["scripts/oc_usage_neon.py<br/>_call & calibrate_reading read<br/>model_catalog.neon_transcript_models() (MODELS deleted)"]
        CH_L["scripts/claude_headless/launch.py<br/>model_catalog.{claude_max_families, canonical_efforts,<br/>is_valid_claude_max_model} (ultracode intentionally dropped)"]
        PF["oc_preflight.thinking_level_check<br/>model_catalog.canonical_efforts() · no local VARIANTS"]
        AG_C["scripts/claude_headless/agy_context.py<br/>context_report missing-label fallback wired to<br/>model_catalog.neon_context_reference() (literals deleted)"]
    end

    subgraph TS_PLG["OpenCode TS Plugin"]
        RP["plugins/readable-prose.ts<br/>isGptModel reads gpt_readable_prose from loadModelsCatalog()<br/>+ rule/reminder from loadPromptRules()"]
    end

    subgraph PANE_PY["Manager App Python Descriptors (:9911)"]
        CL["transcription-pane/claude_launch.py<br/>launch_defaults_payload() from model_catalog<br/>(hardcoded Claude/AGY tuples deleted)"]
        SRV["transcription-pane/server.py<br/>GET /api/app/metadata (schema_version=1, ETag, models)<br/>+ GET /api/claude/launch-defaults from claude_launch"]
        NW["transcription-pane/note_writer.py<br/>parse_choice via model_catalog<br/>(_write_opencode cold-404 replay preserved)"]
        RA["transcription-pane/read_aloud.py<br/>ReadAloudSettings via model_catalog.read_aloud_descriptor()<br/>(hardcoded DEFAULTS/MP3_BITRATE/FALLBACK deleted)"]
    end

    subgraph PANE_JS["Manager App Browser JS (Server-Projected, Zero Regexes or Parse-Time Captures)"]
        RS["static/refine-settings.js<br/>owns opcModelDescriptors 4-state boot + live getters<br/>(PROVIDERS / WRITER_* / inline fallbacks deleted)"]
        RC["static/refine-core.js<br/>live THINK_LEVELS getter · data-driven policies/clamps/pricing<br/>(Trigger (d) Anthropic refuse / router omit max_tokens)"]
        RAJ["static/read-aloud.js<br/>live getters + subscribe() (PROVIDER_LABEL deleted)"]
        NER["static/note-editor.js · static/reply.js<br/>live writer/thinking getters + subscribe() + degraded guard"]
        APPJS["static/app.js · static/m.js<br/>live getters + subscribe() · applyNativeRuntimeChoices /<br/>applyPhoneNativeChoices (inline arrays deleted)"]
    end

    MOD --> ML & TS
    ML --> UDL & CGA & UNN & CH_L & AG_C & CL & SRV & NW & RA & PF
    TS --> RP
    PR --> RP
    CL --> SRV
    SRV -.->|"GET /api/app/metadata (models) · /api/claude/launch-defaults"| RS & RC & RAJ & NER & APPJS
    RA -.->|"GET /api/read-aloud/settings"| RAJ
    RS --> RAJ & NER & APPJS
    RC --> RAJ & NER & APPJS
```

## 2. Unified agent catalog, in-memory OpenCode staging, and zero scrapers

```mermaid
flowchart LR
    subgraph SRC["Unified Agent & Prompt Sources (146 Agents · Zero Split Registry)"]
        AGT["config/agents.toml (schema_version=1 · 146 agents)<br/>117 OpenCode · 27 claude-code · 2 antigravity<br/>143 subagent · 3 primary · typed status/twin_agent<br/>(144 agents/agent/*.md & native-quick-workers.json DELETED)"]
        PRM["agents/prompts/** (100% frontmatter-free)<br/>cast_worker · quick_worker · conductor · manager<br/>manager_gpt/{opening,bridge,closing}.md"]
        MOD2["config/models.json<br/>antigravity quota_note & context_reference (once)"]
        AL["scripts/agent_catalog.py<br/>stat-cached tomllib · fail-closed D6 invariants<br/>render_opencode_agent_md() · native_quick_workers_projection()<br/>shared prompt_composer.LEAK_RE (worker-only with or without colon)"]
    end

    subgraph STAGE["OpenCode In-Memory Staging & Install (D6 Enforced)"]
        OCS["scripts/opencode_server.py<br/>rendered_agent_bytes() renders 117 OpenCode agents in memory<br/>claude_only_agents() from agent_catalog (claude_code_only regex DELETED)<br/>probe_candidate_config() · install_files()<br/>(build_manager_gpt_agent.py & build_manager_quick_agent.py DELETED)"]
        OC_DISK["~/.config/opencode/agents/*.md (117 · atomic write_if_changed)<br/>MANAGED_AGENT_HEADER YAML comment (zero sidecar manifest)<br/>unlinks D6 excluded unconditionally + removed managed copies;<br/>preserves foreign .md untouched · stages ~/AGENTS.md & managed quick-worker dir"]
    end

    subgraph ROUTE["Routing, Guards & Catalog Readers (Zero Frontmatter Scrapers)"]
        OCB["scripts/oc_backend.py<br/>agent_front_matter() · native_quick_workers() (8 keys preserved; A4)<br/>backend_for() · claude_launch_choice() · agy_launch_choice()"]
        GRD["scripts/gpt62_launch_guard.py (agent_catalog.twin_agent)<br/>scripts/background_seat_policy.py (Neon standing refusal preserved)"]
        CLI["CLI Readers (via agent_catalog)<br/>oc_seat (agent_model / agent_variant) · oc_seat_posture<br/>oc_preflight · oc_provider_check · oc_view_research"]
        ALL["Allocator Readers (via agent_catalog)<br/>allocator_providers.agent_model · oc_allocator.Agents<br/>oc_allocator_compile.SeatCatalog · allocator_status"]
        APP["Manager App & Host Readers (via agent_catalog)<br/>boom_bridge._cast_problem (spec.status; _description_pointer DELETED)<br/>claude_headless/{seat_prompt,manager}.py (_FRONTMATTER DELETED)<br/>claude_manager_interim.sh (awk deleted; H22 routes via prompt_composer)"]
    end

    AGT --> AL
    PRM --> AL
    MOD2 --> AL
    AL --> OCS & OCB & GRD & CLI & ALL & APP
    OCS --> OC_DISK
    OCB --> GRD & CLI & ALL & APP
```

*(Tier 2 frozen historical reference: `replay_box/kit.py:L223` reads git blobs at frozen commit `MAIN_AT_CUT = bc8638d9` via `git show`, never live `agents/agent/`, so it remains untouched and unbroken.)*

## 3. Three-runtime `@slot` prompt assembly and external adapter isolation

```mermaid
flowchart TD
    subgraph DOCTRINE["Frontmatter-Free Dual-Form & Bounded Depth-2 Slot-Marked Prompt Sources (H22)"]
        SLT["config/prompt_slots.toml (schema_version=1)<br/>14 declared profiles across opencode (6) · claude (5) · antigravity (3)<br/>block & inline @slot · bounded depth-2 allow_inner_slots on worker_only_*<br/>actions: keep_default · omit · replace + {{OC_*}}"]
        WD["agents/prompts/worker_doctrine.md<br/>(replaces agents/AGENTS.md; 6 block worker_only_* [allow_inner_slots=true]<br/>enclosing 2 inline + 1 block runtime slots + 1 top-level inline native_context)"]
        QWD["agents/prompts/quick_worker_doctrine.md<br/>(Option A inside opencode-companion; 5 inline + 1 block @slot)"]
        MGD["agents/prompts/manager.md<br/>(2 inline + 3 block @slot + manager_gpt_bridge; zero opencode-only)"]
        CND["agents/prompts/conductor.md<br/>(2 inline @slot spans: native_context, native_conductor_wait)"]
        OVR["agents/prompts/{cast_worker,quick_worker}.md<br/>manager_gpt/ · overlays/*.md · fragments/{claude,antigravity}/*.md"]
    end

    subgraph COMP["Single Symmetric Slot Composer"]
        PC["scripts/prompt_composer.py<br/>resolve_slots(..., strict=True) · compose() · check_all_profiles() [14]<br/>CRLF/LF-safe · 2-frame stack parser · typed PromptSlotError (strict=True)<br/>strict=False 9-fault + outer/inner/illegal-nesting recovery · zero leaked @slot/@end"]
    end

    subgraph OC_PATH["OpenCode Runtime Assembly (6 Profiles)"]
        OC_INST["opencode_server.install_files() + probe_candidate_config()<br/>stages ~/AGENTS.md + ~/.local/share/opencode-companion/quick-worker/AGENTS.md<br/>renders conductor, manager, manager-gpt, manager-quick via agent_catalog → prompt_composer"]
        OC_CWD["oc_seat.py<br/>points OpenCode quick cwd at managed runtime quick-worker dir"]
    end

    subgraph CC_PATH["Claude Code Runtime Assembly (5 Profiles)"]
        SP_CC["seat_prompt.py → prompt_composer.compose()<br/>claude_quick_worker · claude_cast_worker · claude_conductor<br/>(all *_OVERRIDES, strip_worker_only_spans, apply_overrides DELETED)"]
        MG_CC["manager.py → prompt_composer.compose('claude_manager')<br/>(BODY_OVERRIDES, OPENCODE_ONLY_MARKER DELETED)"]
        QA_CC["quick_agent.py → prompt_composer.compose('claude_manager_quick')<br/>(keep_default on all 6 slots; zero QUICK_OVERRIDES; strips markers only)"]
        INT_SH["claude_manager_interim.sh<br/>python3 -I prompt_composer.compose('opencode_manager') + claude-runtime-wsl.md<br/>(zero raw @slot/@end markers)"]
    end

    subgraph AGY_PATH["Antigravity / Neon Runtime Assembly (3 Profiles)"]
        AG_Q["antigravity.py → prompt_composer.compose('agy_quick_worker')<br/>(OVERRIDES / _REPLACEMENTS DELETED; doctrine_source → managed file in AP-P7)"]
        AG_C["antigravity.py → seat_prompt.compose_agy_conductor_prompt<br/>→ prompt_composer.compose('agy_conductor')"]
        AG_M["manager.py → prompt_composer.compose('agy_manager')"]
    end

    subgraph EXT_CPL["Isolated External Skill Adapter"]
        POC["scripts/oc_pocock.py: build()<br/>self-contained inline adapter for mattpocock-skills<br/>(zero import from seat_prompt.py)"]
    end

    SLT & WD & QWD & MGD & CND & OVR --> PC
    PC --> OC_INST & SP_CC & MG_CC & QA_CC & INT_SH & AG_Q & AG_C & AG_M
    OC_INST --> OC_CWD
```

## 4. Where the composed text is carried (at `28dab6a91`)

Section 3 ends at the composers. Each one runs at a **start act only** (`oc_seat.py` for a quick, cast or Conductor seat, `oc_launch.py` for a Conductor, `claude_manager_headless.py` for a Manager); what it returns is one text, `system_prompt`, and from there the text travels as stored bytes. A Claude fork, a Claude resume, a reconnect that keeps the live process, a warm adoption and a Neon `session/resume` or `session/load` all carry the text their own record or their base was started with. Only a fresh Claude launch (a new `--session-id`) and a fresh Neon `session/new` read a newly composed text; a changed source page changes nothing already launched.

```mermaid
flowchart TD
    Start["The start acts: oc_seat.py · oc_launch.py · claude_manager_headless.py<br/>call the composers of section 3 and pass one text, system_prompt"]

    subgraph CC["Claude Code: scripts/claude_headless/launch.py and host.py"]
        BL["launch.build_launch(system_prompt, resume, fork_from, snapshot_source)<br/>fresh: writes run/prompt.md from the text; the record keeps prompt_sha256<br/>argv: --append-system-prompt-file run/prompt.md<br/>(--system-prompt-file when the role policy says replace)"]
        AG["A Manager's launch: quick_agent.manager_quick_definition() -> run/agents.json (--agents)<br/>A fork of a Manager, and its resumes: the base's agents.json, byte-identical"]
        Fresh["Host.launch, fresh: system_prompt required"]
        Fork["Host.launch(fork_from=BASE)<br/>the base's run/prompt.md is the fork's system prompt:<br/>omitted, the base's is used; given, it must equal it"]
        Resume["Host.launch(resume=True)<br/>the text must hash to the stored prompt_sha256<br/>(the exact launch snapshot: no new prompt, settings or MCP config)"]
        RS["Host.resume_snapshot<br/>reads the old run/prompt.md and calls launch(resume=True);<br/>refused when the run directory is gone"]
        Rec["Host.reconnect (Manager only)<br/>a live process is kept as it is;<br/>a proved-gone owner is replaced through resume_snapshot"]
        Warm["Warm adoption after a host restart (adoption.takeover / build)<br/>the running claude process is taken over; it never launches, resumes or sends"]
    end

    subgraph NEON["Antigravity / Neon: scripts/claude_headless/antigravity.py"]
        NL["Runtime.launch(system_prompt, doctrine_source)<br/>the text is stored on the execution record,<br/>written to generation-1/system-prompt.txt and hashed (prompt_sha256)"]
        SPF["system_prompt_for(record)<br/>the record's text, else generation-1/system-prompt.txt"]
        NF["Runtime.fork<br/>the base's text, unless the caller passes one"]
        NR["Runtime.resume · Runtime.load -> _attach<br/>a new generation folder written from system_prompt_for(record);<br/>neither interface takes a prompt text"]
        NS["Native.setup<br/>_meta.antigravity.systemPrompt.append = system_prompt_for(record), sent with<br/>session/new · session/fork · session/resume · session/load"]
        NW["Warm attachment (Runtime.reconstruct of a live generation)<br/>the live frontend is taken over: Native.setup does not run and no prompt is sent"]
    end

    Start -->|"fresh"| Fresh --> BL
    Start -->|"resume"| RS --> Resume --> BL
    Fork --> BL
    BL --> AG
    Rec --> RS
    Warm -.-> CC
    Start --> NL --> SPF
    SPF --> NF
    SPF --> NR --> NS
    NW -.-> NEON
```

- **Claude's carrier is a file the child reads at start:** `build_launch` writes `prompt.md`, `settings.json` and `mcp.json` into the private run directory and names `prompt.md` on the argv; no prompt body enters the argv. For a resume or a fork the caller's text must equal the snapshot's `prompt.md` byte for byte (`'resume prompt differs from snapshot'` / `'fork prompt differs from snapshot'`), which is what lets the first call read the base from the prompt cache.
- **A resume is the snapshot, not a re-composition:** `Host.launch(resume=True)` also requires the same cwd, model, effort and role as the stored record, and `Host.resume_snapshot` passes them from the record.
- **Neon's carrier is the record:** `system_prompt_for` is called only on an explicit setup, fork or attach, never on a control read, so `session/resume` and `session/load` send the text the execution was launched with. `Native.setup` refuses a native ACP that does not advertise the `systemPrompt.append` route.

## Preserved deliberate policies

Calibrated subscription pricing stays separate from launch eligibility; Refine API prices are
display-only. Neon standing-role exclusions, the GPT-6.2 warning/override policy, D6 host-only
isolation, startup-pinned host policies, and the note writer's cold-404 replay remain with
their existing owners. Strict composition checks fail loudly; live `strict=False` composition
warns and records `prompt_drift` without blocking emergency launches. The exact ownership and
activation record is [ap:TYHEJP] §§0 and 7; this diagram does not claim live activation.
