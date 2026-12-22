# Agents, Models, Capabilities, and Three-Runtime Prompt Assembly

**Beacon tag:** `opc-agents-prompts`.
**Related diagrams:** [Desk](opc-desk.md) (`opc-desk-delivery`), [runtime code](opc-runtime-code.md) (`opc-runtime-code`), [Manager](opc-manager.md) (`opc-manager`), [Claude host sessions](opc-claude-host-sessions.md) (`opc-claude-host-sessions`), [Neon host](opc-neon-host.md) (`opc-neon-host`), [seat allocator](opc-allocator.md) (`opc-allocator`), [data map](opc-data-map.md) (`opc-data-map`), [context module](opc-context-module.md) (context profiles, measurements, tools and G7).
**Status:** Prompt-assembly and launch view for `[ap:B4PRIO]` rev 2.1: 19 declared profiles; role-matched launch doctrine for OpenCode quick, cast, Desk run and Desk Grill through the one native `launch-doctrine` InstructionEntry owner; one shared outside-home worker Location (`QUICK_DIR` = `CAST_CWD`) for default OpenCode quick, cast, standing and daily sessions; retained home worker guidance for Conductor, TUI and explicit-home readers; explicit-home overlap precisely tolerated; OpenCode `sessions.prompt_source` remains NULL honestly. Existing catalog, composition, capability, role-policy and Desk v4 boundaries are preserved. This source view does not attest installation or activation. Separate seam `B1 C3` (`transcription-pane/note_writer.py`) remains owned by its existing changed-dependency check.

One owner exists for each catalog and prompt authority: `config/models.json` (read by `scripts/model_catalog.py` and `plugins/companion-schema.ts`), `config/agents.toml` (155 agents, 2 permission profiles `manager`/`worker`, 5 body templates, read by `scripts/agent_catalog.py`), and `config/prompt_slots.toml` + `agents/prompts/**` + `agents/memory/{desk,proxy}.md` (19 declarative profiles across OpenCode, Claude Code, and Antigravity, composed by `scripts/prompt_composer.py`).

## 1. Unified model, effort, Refine, and Read-Aloud catalog

```mermaid
flowchart LR
    subgraph CFG["Single-Source Model & Capability Catalog"]
        MOD["config/models.json (models-catalog/1)<br/>efforts · claude_max · antigravity<br/>chatgpt_login · gpt_readable_prose · refine · read_aloud"]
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

Antigravity model rows carry no context reference in the catalog. Context policy
belongs to the [context module](opc-context-module.md), which draws the actual
bound Room tool, profile mirror, G7 decisions and display readers; this catalog
view does not define context policy.

## 2. Declarative agent catalog (`config/agents.toml`) and 19-profile prompt assembly (`config/prompt_slots.toml`)

```mermaid
flowchart TB
    subgraph SRC["Declarative Prompt and Agent Sources · Published Snapshot"]
        DOC["Worker, quick, Conductor and Manager documents<br/>Desk and Proxy documents; declared native fragments and overlays"]
        SLOTS["config/prompt_slots.toml · 19 profiles<br/>OpenCode 7 · Claude 6 · Antigravity 6"]
        AGT["config/agents.toml<br/>Catalog models, short bodies and permissions"]
        POC["scripts/oc_pocock.py -> agents/pocock"]
    end
    subgraph COMP["Composition and Catalog Modules"]
        PC["prompt_composer.compose<br/>Declared source and slot assembly; source metadata"]
        AC["agent_catalog.render_opencode_agent_md<br/>No tracked source writes; short role delegation bodies"]
    end
    subgraph CONSUMERS["Runtime Consumers"]
        OC_SRV["opencode_server.install_files<br/>Config and agents; home worker guidance retained<br/>Known quick AGENTS file retired; no quick-file preflight"]
        CALLERS["create · dispatch · quick · step · fresh quick program<br/>standing · daily · Relay on every engine<br/>Desk run/explain/grill · view research"]
        PREP["oc_seat.prepare_launch_inputs<br/>One validation, cwd and composition interface<br/>_compose_system_prompt selects role-matched profile"]
        SEAT_P["oc_seat._start_engine_session<br/>Single explicit delivery implementation<br/>OpenCode entry before birth/M1; native host prompt otherwise"]
        CL_SP["Claude host<br/>Existing prompt.md and native role policy"]
        AGY_P["Antigravity host<br/>Existing system-prompt.txt and systemPrompt.append<br/>Private hook workspace separate from explicit cwd"]
        FORK["Native forks inherit instructions<br/>Resumes retain birth contract; no reinstall"]
        MEM["Existing custom memory doctrine<br/>Same explicit delivery owner, no role-name inference"]
    end
    WD["One existing worker Location<br/>QUICK_DIR and CAST_CWD alias<br/>Default OpenCode quick/cast/standing/daily outside home"]
    CD["CONDUCTOR_CWD = home<br/>Manager destination unchanged"]
    RUN["oc_quick captures the checked worker directory"]
    CHECK["Existing catalog checks at actual chosen directories<br/>No added gate or fallback catalog"]
    EVID["Daily report/evidence folder<br/>Existing brief.md and absolute report.md path unchanged"]
    DAILY["Daily quick launch<br/>OpenCode Location from shared default<br/>Report folder stays explicit assignment data"]
    HOME["Retained home AGENTS guidance<br/>Conductor and TUI readers preserved<br/>Explicit home cwd overlap precisely tolerated"]
    DISC["Native sources remain additive<br/>Default workers have role entry, not a home file<br/>OpenCode prompt_source remains NULL, not a loading certificate"]
    DOC & SLOTS --> PC
    AGT --> AC
    PC --> AC & PREP
    AC --> OC_SRV
    PC --> OC_SRV
    CALLERS --> PREP --> SEAT_P
    MEM --> SEAT_P
    SEAT_P --> CL_SP & AGY_P & DISC
    SEAT_P --> FORK
    PC --> CL_SP & AGY_P
    OC_SRV --> HOME --> DISC
    POC -. "skill readers" .-> CL_SP
    CD & WD --> RUN --> CHECK
    RUN -->|"captured fresh worker cwd"| PREP
    WD --> PREP
    WD --> DAILY --> PREP
    EVID -->|"absolute evidence paths in M1"| DAILY
```

**Location alignment:** the existing quick-program checks and actual fresh creates consume the same role-owned destinations. Conductor and worker catalogs can differ. The optional worker agent and model observations share one directory; exact model and variant carriage, existing errors and checked routes stay unchanged. Native forks inherit their native Location and gain no worker check or move. Allocator attempts gain no per-attempt gate. This aligns Location, not time: no catalog reservation, retry or execution guarantee is added. Independent review, held main publication and actual runtime proof remain separate.

## 3. Profile inventory (`config/prompt_slots.toml`)

| Runtime | Profiles (`19` total) | Documents / overlays | Consumer |
|---|---|---|---|
| **OpenCode** (`7`) | `opencode_worker_doctrine`, `opencode_quick_doctrine`, `opencode_conductor`, `opencode_manager`, `opencode_manager_gpt`, `opencode_desk_run`, `opencode_desk_grill` | `worker_doctrine`, `quick_worker_doctrine`, `conductor`, `manager` (+ GPT bridge for `manager_gpt`); `agents/memory/{desk,proxy}.md` for the two Desk profiles | `scripts/agent_catalog.py` → `scripts/opencode_server.py::install_files`; `scripts/oc_seat.py` composes all four launch modes for native `launch-doctrine` entry carriage |
| **Claude Code** (`6`) | `claude_quick_worker` (also used by `desk-explain`), `claude_cast_worker`, `claude_conductor`, `claude_manager`, `claude_desk_run`, `claude_desk_grill` | Base doctrine or `agents/memory/{desk,proxy}.md` + `fragments/claude/*` + `overlays/claude_*_{preamble,runtime}.md` + `claude_native_context_runtime.md` (zero deleted `context.py` runtime parts) | `scripts/claude_headless/{seat_prompt,manager,launch}.py`, `scripts/oc_seat.py` |
| **Antigravity** (`6`) | `agy_quick_worker` (also used by `desk-explain`), `agy_cast_worker`, `agy_conductor`, `agy_manager`, `agy_desk_run`, `agy_desk_grill` | Base doctrine or `agents/memory/{desk,proxy}.md` + `fragments/antigravity/*` + `overlays/agy_*_{preamble,runtime}.md`; `agy_cast_worker` composes `agy_cast_preamble.md` + `worker_doctrine` (using `antigravity/worker_native_workflowy_tools.md`) + `agy_quick_runtime.md` | `scripts/claude_headless/{seat_prompt,manager,antigravity}.py`, `scripts/oc_seat.py` |

- **Missing Workflowy MCP stop doctrine (`[ap:UK2KKU]` rev 2):** one maintained fragment, `agents/prompts/fragments/missing_workflowy_mcp_stop.md` (expanding `{{OC_SH}}` via `prompt_composer._expand`), is wired through `config/prompt_slots.toml` `parts` into the 9 Workflowy-using worker and Desk-run profiles (`{opencode,claude,agy}` × `{worker/cast, quick, desk-run}`). It requires recording `oc.sh card --failed --covers M-<n> --note 'Workflowy MCP unavailable' --close` (omitting `--close` when instructions keep the session open) so the starter's existing `covered:<n>` wake ring fires immediately with `stop_note: Workflowy MCP unavailable` for caller recovery (e.g. Desk `DR-20261221-107`). Competing plain-text stop passages in `worker_doctrine.md`, `quick_worker_doctrine.md`, `{claude,antigravity}/quick_native_workflowy_tools.md`, and `claude_{seat,cast}_runtime.md` are replaced by pointers. `desk-grill` profiles exclude it (`proxy.md` forbids Workflowy access). **Tolerated (`[ap:UD010Y]`):** Conductor and Manager profiles keep their existing missing-tool wording (preserving the locked 26,000 B Conductor ceiling; no auto-armed launch `covered:` ring), and any concurrent-steer `waiting_mail_pending` refusal on `--close` defers to the engine's own B2 guard remedy (`scripts/engine/state/sessions.py`) and the standing "rerun a refused stop" rule.

- **Prompt source attestation:** every fresh launch using `oc_seat.prepare_launch_inputs` (quick, cast, standing, daily, all three v4 Desk routes and Relay on every engine) composes its role-matched doctrine through `prompt_composer` and passes it to `_start_engine_session`. Native engines record `published_source.identity_from_file(__file__)["commit"]` on `sessions.prompt_source` (`None`/`NULL` honestly on unpublished checkouts; routes that reuse loaded bytes keep the prior value). OpenCode has no companion row attestation write for prepared doctrine: `sessions.prompt_source` stays `NULL` honestly, which is not evidence that no explicit doctrine was delivered or a provider-loading receipt. OpenCode fresh sessions receive the prepared text as one native `launch-doctrine` InstructionEntry PUT after native creation and before managed birth/M1; the durable native entry, composition source metadata and actual provider-bound loading are distinct evidence. `agents/prompts/quick_worker.md` is a short role delegation body: the prepared launch doctrine defines the role, and M1 and its named readings define the assignment.
- **Launch doctrine carriage (`[ap:B4PRIO]` rev 2.1):** `agent_catalog.QUICK_WORKER_DIR` is `/var/lib/opencode-companion/quick-worker`; `oc_seat.QUICK_DIR` and `oc_seat.CAST_CWD` alias that owner. Default OpenCode quick, cast, standing and daily sessions use this shared outside-home worker Location; default Desk run and Desk Grill keep `REPO`, and Manager sessions are unchanged. `prepare_launch_inputs` is the one validation, cwd and composition interface; `_compose_system_prompt` selects the declared role profile (OpenCode quick → `opencode_quick_doctrine`, cast → `opencode_worker_doctrine`, Desk run → `opencode_desk_run`, Desk Grill → `opencode_desk_grill`). Fresh creates omit native `parentID`, leaving lineage and completion to Room. `_start_engine_session` is the one explicit native delivery implementation: a fresh OpenCode session receives one `launch-doctrine` InstructionEntry PUT with HTTP 204 required before managed birth or M1; invalid empty doctrine is refused before create, and a failed PUT best-effort interrupts and leaves only an acknowledged empty unrowed native remnant, never a fallback M1 channel. The same neutral `launch-doctrine` key covers existing custom memory prompts; existing native sessions and inherited entries are not renamed or backfilled. Native forks inherit native entries and resumes do not resend doctrine. No new launch gate, retry, timeout, fallback carrier or native exclusion is added.
- **Home carrier and tolerated overlap:** `opencode_server.install_files` installs the generic `~/AGENTS.md` worker guidance for Conductor, TUI and explicit-home readers and retires only the known managed quick `AGENTS.md` at `QUICK_WORKER_DIR` (absent, including an absent directory, is already retired; other filesystem errors are reported by the ordinary installer). It does not scan worktrees, remove the shared Location directory or add a quick-file preflight. **Tolerated:** an explicitly requested cwd at or under home also discovers the retained home AGENTS file; cast duplicates its worker doctrine, while quick and Desk modes receive it alongside their role-matched launch doctrine.
- **Carrier ordering and activation:** publish the accepted companion revision to `origin/main`; reload already-loaded Python launch consumers onto that publication, including `oc-engine.service` and any old snapshot-bound launch pass, before retiring their discovery carrier; then run the ordinary `restart_oc_server.sh --activate` installation. A push is not proof of resident loading, and the native InstructionEntry endpoint already exists so no OpenCode process replacement, proxy restart, database migration or Claude/Neon host restart is needed merely to deliver the newly composed strings. During the brief ordered cutover, a post-publication/pre-activation `QUICK_DIR` launch may load both its old file and entry, and an older `QUICK_DIR` worker may receive the native file-removal notice at activation; no retrofit or multi-phase rollout machinery is added. Source diagrams do not prove installed bytes or provider-bound loading.
- **Desk v4 launch wiring vs. separate `memory/seats.py` path:** all three v4 Desk fresh launches (`scripts/engine/desk/store.py::Desk.start_run` with `mode="desk-run"`, `scripts/oc_desk.py::cmd_ask_proxy` with `mode="desk-grill"`, and `scripts/oc_desk.py::cmd_explain` with `mode="quick"`) call `oc_seat.prepare_launch_inputs()` before `dispatch_two_tx()`, giving role-matched doctrine on every engine: OpenCode uses `opencode_desk_run` (Desk), `opencode_desk_grill` (Grill) and `opencode_quick_doctrine` (explain) delivered as one `launch-doctrine` entry; native engines keep `desk-run` → `agents/memory/desk.md`, `desk-grill` → `agents/memory/proxy.md`, `desk-explain` → quick-worker doctrine, with zero generic worker text in native Desk/Grill prompts. Antigravity preserves `cwd=None` (private workspace + `.agents/hooks.json`); Claude Code uses `cwd=str(oc_seat.REPO)` and bounded worker role policies (`config/claude-headless-roles.json`); bare-string OpenCode agent `model`/`effort` still resolve from `agent_catalog` before capture. Grill Me M1 no longer carries a `proxy.md` file-read doctrine carrier; current permission/Desk pages and horizon reads remain task authority. `scripts/memory/seats.py::start_seat` remains the separate direct-read path for `scripts/memory/claims.py` (`claim-writer`) and uses the same delivery implementation.
- **Retirements applied (`[ap:U2PV19]`):** native Manager subagent profiles and helpers are deleted whole; `oc_fork_packet.py` reads `agents/prompts/quick_worker_doctrine.md` via `latest_published_root`.
