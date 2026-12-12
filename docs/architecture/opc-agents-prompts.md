# Agents, Models, Capabilities, and Three-Runtime Prompt Assembly (Current State)

**Beacon tag:** `opc-agents-prompts`.
Related tags: `opc-basic`, `opc-claude-seats`, `opc-manager`, `opc-pane`, `opc-runtime-code`,
`opc-allocator`, `opc-neon-usage`, `opc-neon-host`, `opc-boom`, `opc-claude-host-sessions`.
Neighbouring diagrams keep their own depth: [runtime code](opc-runtime-code.md),
[Manager launch](opc-manager.md), [Claude host sessions](opc-claude-host-sessions.md),
[Neon host](opc-neon-host.md), [seat allocator](opc-allocator.md), and
[data map](opc-data-map.md).

**Drawn from:** committed `origin/main` at `6a25bb7bc9ebff4e4358cc6591946523463e4b45` (tree
`00bf5de7a6d8e6d5dd2e6c40164723f7c6ea1c18`). This page describes what the codebase actually
does today — scattered model and effort lists, 144 hand-duplicated Markdown agent files beside
a separate native JSON registry, 14+ independent frontmatter scrapers, and exact-anchor English
string rewrites across three runtimes. It draws no unbuilt future architecture.

---

## 1. Scattered model, effort, Refine, and Read-Aloud capability lists

Today there is no shared model or capability catalog across Python, TypeScript, and browser JS.
Each subsystem defines its own hardcoded tuples, sets, regexes, or display-price tables, and
there is no `GET /api/app/metadata` endpoint projecting descriptors to the browser.

```mermaid
flowchart LR
    subgraph PY_CLI["CLI and Usage Python Hardcoded Lists"]
        UDL["scripts/usage_db_login.py<br/>PUBLIC_MODELS (21 ChatGPT IDs)"]
        CGA["scripts/chatgpt_accounts.py<br/>login_evidence imports PUBLIC_MODELS"]
        UNN["scripts/oc_usage_neon.py<br/>MODELS (5 gemini-4-neon variants)<br/>checked in _call & calibrate_reading"]
        CH_L["scripts/claude_headless/launch.py<br/>MAX_MODEL_FAMILIES (4) · EFFORT_LEVELS (6)<br/>inline claude-(haiku|sonnet|opus|fable) regex"]
        AG_C["scripts/claude_headless/agy_context.py<br/>context_report reads native_context_reference label<br/>fallback literals: 498303 / 544628 / 0.90 / 0.95"]
    end

    subgraph TS_PLG["OpenCode TS Plugin"]
        RP["plugins/readable-prose.ts<br/>GPT_FAMILIES (9) · GPT_MODEL_IDS (8)<br/>isGptModel + ctx.model.list() cache"]
    end

    subgraph PANE_PY["Manager App Python Hardcoded Lists (:9911)"]
        CL["transcription-pane/claude_launch.py<br/>DEFAULT_MODEL/EFFORT · MODELS (5)<br/>AGY_DEFAULT_* · AGY_MODELS (1) · AGY_EFFORTS (4)"]
        SRV["transcription-pane/server.py<br/>GET /api/claude/launch-defaults<br/>inline efforts=['low','medium','high','xhigh','max']"]
        NW["transcription-pane/note_writer.py<br/>MODEL regex · EFFORTS (5)<br/>parse_choice + _write_opencode"]
        RA["transcription-pane/read_aloud.py<br/>DEFAULTS · MP3_BITRATE (7) · REWRITE_PROVIDERS (3)<br/>REWRITE_THINKING (5) · FALLBACK_TTS_MODELS (4)"]
    end

    subgraph PANE_JS["Manager App Browser JS Hardcoded Lists"]
        RS["static/refine-settings.js<br/>PROVIDERS (3) · DEFAULT_MODELS (3)<br/>WRITER_MODEL_OPTIONS (5) · WRITER_THINKING_OPTIONS (5)"]
        RC["static/refine-core.js<br/>ANTHROPIC_PRICING (8 regexes + haiku-5-5 tier)<br/>refineOutputPolicy (opus-5-5 128K) · THINK_LEVELS (5)<br/>COSTLY_THINKING (2) · thinkClampFor (2 regexes)"]
        RAJ["static/read-aloud.js<br/>DEFAULT_MODELS · PROVIDER_LABEL (3)<br/>uses opcRefineResolver & opcRefineCore.THINK_LEVELS"]
        APPJS["static/app.js · static/m.js<br/>applyNativeRuntimeChoices / applyPhoneNativeChoices<br/>inline 'claude-opus-5-5' / 'gemini-4-neon' & 5-model fallbacks"]
    end

    UDL --> CGA
    CL --> SRV
    SRV -.->|"GET /api/claude/launch-defaults"| APPJS
    RA -.->|"GET /api/read-aloud/settings"| RAJ
    RS --> RAJ & APPJS
    RC --> RAJ & APPJS
```

### 1.1 Ground-truth inventory of hardcoded model and capability sites

| File | Symbol / constant | Current `@6a25bb7bc` content | Consumers & notes |
|---|---|---|---|
| `scripts/usage_db_login.py` | `PUBLIC_MODELS` (`L22`), `record_sampled_login_success` (`L72`) | 21 ChatGPT `gpt-*` public model IDs (`frozenset`) | `_record`, `record_sampled_login_success`, and imported directly by `scripts/chatgpt_accounts.py` (`L37`, `L294`) |
| `scripts/usage_db_claude.py` | *(verified clean)* | Zero hardcoded model or alias dicts | `ingest_claude` reads native transcripts directly; untouched |
| `plugins/readable-prose.ts` | `GPT_FAMILIES` (`L5`), `GPT_MODEL_IDS` (`L6`), `isGptModel` (`L13`), `ReadableProsePlugin` (`L74`) | 9 GPT family names + 8 exact fallback model IDs | `ctx.model.list()` populates `catalogFamilies`; `GPT_MODEL_IDS` acts as fallback when catalog is absent |
| `scripts/oc_usage_neon.py` | `MODELS` (`L51`), `_call` (`L787`), `calibrate_reading` (`L1135`) | 5 strings: `gemini-4-neon` + `-low/-medium/-high/-xhigh` | Validates transcript invocations (`L800`) and filters manual calibration windows (`L1157`) |
| `scripts/claude_headless/launch.py` | `EFFORT_LEVELS` (`L111`), `MAX_MODEL_FAMILIES` (`L958`), `_validated_model` (`L964`), `build_launch` (`L1043`) | 6 efforts (`low..max`, `ultracode`), 4 families (`haiku`, `sonnet`, `opus`, `fable`), inline regex `claude-(?:haiku\|sonnet\|opus\|fable)-[0-9][0-9.-]*` | Enforced on every Claude host launch and imported by `oc_backend.claude_launch_choice`; `config/claude-headless-roles.json` and `claude-headless-settings.json` stay startup-pinned |
| `scripts/claude_headless/agy_context.py` | `context_report` (`L1125`) | Fallback literals `498303`, `544628`, `'[ap:DDJT7J] section 4'`, `0.90`, `0.95`, `'gemini-4-neon-xhigh'` | Reads launch label `native_context_reference` (stamped at launch from `config/native-quick-workers.json`); falls back to inline literals when absent |
| `transcription-pane/claude_launch.py` | `DEFAULT_MODEL`, `DEFAULT_EFFORT`, `MODELS`, `AGY_DEFAULT_*`, `AGY_MODELS`, `AGY_EFFORTS` (`L45–54`), `launch_manager` (`L446`) | Claude `claude-opus-5-5`/`xhigh` + 5 suggestions; Neon `gemini-4-neon`/`xhigh` + 4 efforts | Served by `server.py:/api/claude/launch-defaults` and validated in `_validated_choices` |
| `transcription-pane/server.py` | `Handler._claude_launch_route` (`L4159`) | Inline `efforts=['low', 'medium', 'high', 'xhigh', 'max']` (`L4198`) beside `claude_launch` constants | Serves `GET /api/claude/launch-defaults` |
| `transcription-pane/note_writer.py` | `MODEL` regex (`L42`), `EFFORTS` (`L43`), `parse_choice` (`L64`) | Inline Claude family regex + 5 efforts (`low..max`) | Validates sealed writer choices; `_write_opencode` (`L439`) owns cold-404 readiness replay |
| `transcription-pane/read_aloud.py` | `DEFAULTS`, `MP3_BITRATE`, `REWRITE_PROVIDERS`, `REWRITE_THINKING`, `FALLBACK_TTS_MODELS` (`L35–71`), `ReadAloudSettings` (`L416`) | ElevenLabs defaults, 7 MP3 bitrates, 3 rewrite providers, 5 thinking levels, 4 fallback TTS models | Served and validated through `ReadAloudConfig` and `ReadAloudSettings` behind `Handler._read_aloud_route` |
| `transcription-pane/static/refine-settings.js` | `PROVIDERS`, `DEFAULT_MODELS`, `WRITER_MODEL_OPTIONS`, `WRITER_THINKING_OPTIONS`, `WRITER_DEFAULTS` (`L32–74`), `resolveRefineSettings` (`L169`), `resolveWriterSettings` (`L231`) | 3 providers (5 Anthropic, 4 OpenRouter, 1 DeepInfra models), Opus 5.5 defaults, 5 writer models & 5 thinking levels | Shared browser resolver for desktop main, phone, note editor, Reply, and Read Aloud |
| `transcription-pane/static/refine-core.js` | `ANTHROPIC_PRICING` (`L10`), `refineOutputPolicy` (`L26`), `THINK_LEVELS` (`L35`), `COSTLY_THINKING` (`L38`), `thinkClampFor` (`L67`), `estimateAnthropicCost` (`L240`) | 8 pricing regexes + `claude-haiku-5-5` 100K tier; `claude-opus-5-5` 128K output cap; 2 routed thinking-clamp regexes (`qwen`; `kimi-k3`/`glm-5.3+`/`glm-6+`/`deepseek`) | Direct Anthropic API UI cost estimates are display-only and strictly separate from `config/allocator-providers.json` calibrated subscription pricing |
| `transcription-pane/static/read-aloud.js` | `DEFAULT_MODELS` (`L30`), `PROVIDER_LABEL` (`L31`), `settingsPanel` (`L1247`) | 3 provider labels + delegates catalogues/levels to `opcRefineResolver` & `opcRefineCore.THINK_LEVELS` | Builds Read Aloud rewrite provider/model/thinking pickers on desktop and phone |
| `transcription-pane/static/app.js` & `m.js` | `applyNativeRuntimeChoices` (`app.js:2427`), `applyPhoneNativeChoices` (`m.js:3996`), launch handlers (`app.js:2578`, `m.js:4164,4559`) | Hardcoded `'claude-opus-5-5'`, `'gemini-4-neon'`, `'xhigh'`, and 5-item Claude suggestion fallback arrays | Fallbacks when `/api/claude/launch-defaults` has not loaded yet or omits fields |

---

## 2. Agent registry, frontmatter scrapers, guards, and OpenCode staging

All 146 registered agents are split across two incompatible disk formats: **144 individual
Markdown files** under `agents/agent/*.md` (YAML frontmatter + prompt body) and **2 JSON
entries** in `config/native-quick-workers.json` (`quick-neon-xhigh`, `quick-neon-high`). Across
the 144 Markdown files, there are only **6 distinct body templates** (73 identical cast-worker
copies, 67 identical quick-worker copies, plus `conductor`, `manager`, `manager-gpt`, and
`manager-quick`).

```mermaid
flowchart LR
    subgraph SRC["Split Agent Sources on Disk (146 Total)"]
        MD["agents/agent/*.md (144 files)<br/>117 OpenCode · 27 backend: claude-code<br/>141 subagent · 3 primary (conductor, manager, manager-gpt)<br/>111 active · 31 [NOT FOR USE · 2 retired:<br/>only 6 distinct bodies (73 cast · 67 quick · 4 unique)"]
        NQW["config/native-quick-workers.json (2 entries)<br/>quick-neon-xhigh · quick-neon-high<br/>duplicated quota_note, doctrine_source,<br/>context_reference (498303 / 544628)"]
        MGPT["agents/manager-gpt/<br/>opening.md · bridge.md · closing.md"]
        QEXT["External Git repo:<br/>quick-worker/AGENTS.md (32,857 B)"]
    end

    subgraph STAGE["OpenCode In-Memory Staging & Install (D6 Enforced)"]
        BMG["scripts/build_manager_gpt_agent.py<br/>render() splices at BRIDGE_ANCHOR"]
        BMQ["scripts/build_manager_quick_agent.py<br/>render() wraps quick-worker/AGENTS.md"]
        OCS["scripts/opencode_server.py<br/>claude_code_only() regex filters 27 Claude files<br/>rendered_agent_bytes() loads 117 OpenCode files<br/>probe_candidate_config() · install_files()"]
        OC_DISK["~/.config/opencode/agents/*.md (117)<br/>removes stale claude-code copies<br/>copies agents/AGENTS.md → ~/AGENTS.md"]
    end

    subgraph ROUTE["Routing, Guards & 14+ Frontmatter Scrapers"]
        OCB["scripts/oc_backend.py<br/>agent_front_matter() · native_quick_workers()<br/>backend_for() · claude_launch_choice() · agy_launch_choice()"]
        GRD["scripts/gpt62_launch_guard.py (4-tuple prefix loop)<br/>scripts/background_seat_policy.py (Neon standing refusal)"]
        CLI["CLI Scrapers (each re-reads agents/agent/*.md)<br/>oc_seat (agent_model / agent_variant / cast_agent)<br/>oc_seat_posture (model_of_agent) · oc_preflight (agent_file_variant)<br/>oc_provider_check (_agents glob) · oc_view_research (_registered_quick)"]
        ALL["Allocator Scrapers<br/>allocator_providers.agent_model (lru_cache)<br/>oc_allocator.Agents.model · oc_allocator_compile.SeatCatalog<br/>allocator_status._level (inside read_ledger_burn)"]
        APP["Manager App & Host Scrapers<br/>boom_bridge._description_pointer / _cast_problem<br/>claude_headless/{seat_prompt,manager}.py (_FRONTMATTER)<br/>claude_manager_interim.sh (awk frontmatter strip)"]
    end

    MD --> BMG & OCS & OCB & CLI & ALL & APP
    MGPT --> BMG --> OCS
    QEXT --> BMQ --> OCS
    OCS --> OC_DISK
    NQW --> OCB & CLI & ALL
    OCB --> GRD & CLI & ALL & APP
```

### 2.1 Inventory of independent agent-file scrapers at `@6a25bb7bc`

| File | Symbol | What it reads / scrapes |
|---|---|---|
| `scripts/opencode_server.py` | `claude_code_only`, `opencode_agent_files`, `rendered_agent_bytes`, `probe_candidate_config`, `install_files` | Globs `agents/agent/*.md`; regex `^backend:\s*claude-code` excludes 27 Claude-only files (D6); renders `manager-quick.md` and `manager-gpt.md` in memory |
| `scripts/oc_backend.py` | `agent_front_matter`, `native_quick_workers`, `backend_for`, `claude_launch_choice`, `agy_launch_choice` | Reads `AGENT_DIR/<agent>.md` with `^(model\|backend):` regex; sole file reader of `config/native-quick-workers.json` |
| `scripts/gpt62_launch_guard.py` | `check_launch` | Hardcoded 4-tuple agent prefix rewrite (`quick-sol62`/`sol62`/`quick-astra62`/`astra62`) paired with `allocator_providers.model_twin` |
| `scripts/background_seat_policy.py` | `is_neon`, `check_launch` | Hardcoded Neon name set plus `oc_backend.native_quick_worker` and `agent_front_matter`; refuses standing/background Neon launches |
| `scripts/oc_seat.py` | `agent_model`, `agent_variant`, `cast_agent` | Opens `agents/agent/<agent>.md` directly and regex-matches `^model:` and `^mode:` |
| `scripts/oc_seat_posture.py` | `model_of_agent` | Checks `oc_backend.native_quick_worker`, then regex-matches `^model:` in `agents/agent/<agent>.md` |
| `scripts/oc_preflight.py` | `agent_file_variant`, `thinking_level_check` | Checks `native_quick_worker` and regex-matches `^model:` in `agents/agent/<agent>.md` against local `VARIANTS` |
| `scripts/oc_provider_check.py` | `_agents`, `check_provider` | Globs `agents/agent/*.md` twice (`L72`, `L299`) with `^model:` regex |
| `scripts/allocator_providers.py` | `agent_model`, `agent_model_family` | `@lru_cache` regex scraper of `^model:` in `agents/agent/<agent>.md` |
| `scripts/oc_allocator.py` | `Agents.model` | Checks `native_quick_worker`, strips `---` frontmatter, and matches `_MODEL_LINE` |
| `scripts/oc_allocator_compile.py` | `SeatCatalog` | Wraps `Agents` and `native_quick_workers()` to resolve names, `quick-` twins, and `model@level` |
| `scripts/allocator_status.py` | `_level` (called by `read_ledger_burn`) | Regex-scrapes `^model:\s*\S+#([^\s]+)` from `agents/agent/<agent>.md` when a burn row lacks `thinking_level` |
| `scripts/oc_view_research.py` | `_registered_quick` | Thin validator checking `_QUICK_AGENT` regex + `oc_seat_posture.model_of_agent` |
| `transcription-pane/boom_bridge.py` | `_description_pointer`, `_cast_problem` | Scrapes `description:` frontmatter from `agents/agent/<agent>.md` for `[NOT FOR USE` and `retired:` strings |
| `scripts/claude_headless/seat_prompt.py` & `manager.py` | `without_frontmatter`, `agent_body`, `_without_frontmatter` | Strips YAML frontmatter (`_FRONTMATTER`) from `agents/agent/<agent>.md`, `conductor.md`, and `manager.md` |
| `scripts/claude_manager_interim.sh` | `awk` pipeline (`L33`) | Strips YAML frontmatter from `agents/agent/manager.md` and appends `manager-sessions/claude/claude-runtime-wsl.md` |

*(Non-runtime reference: `replay_box/kit.py:L223` also compares live installed OpenCode agents against `agents/agent/` for offline A/B replay verification.)*

---

## 3. Three-runtime prompt assembly and exact-anchor overrides

Prompt composition currently runs through **three separate adaptation pipelines** anchored on
verbatim English sentences inside OpenCode-first Markdown documents, two ad-hoc HTML comment
conventions (`<!-- worker-only:start/end -->` and `<!-- opencode-only: ... -->`), and one
external Git repository (`quick-worker/AGENTS.md`).

```mermaid
flowchart TD
    subgraph DOCTRINE["Current Prompt Sources (4 Files + 3 Overlays)"]
        WD["agents/AGENTS.md (30,793 B)<br/>6 worker-only:start/end spans"]
        QWD["External repo: quick-worker/AGENTS.md (32,857 B)<br/>separate .git · 0 HTML markers"]
        MGD["agents/agent/manager.md<br/>frontmatter + 5 opencode-only pairs<br/>+ heading BRIDGE_ANCHOR"]
        CND["agents/agent/conductor.md<br/>frontmatter + 0 HTML markers"]
        AGT_B["agents/agent/*.md bodies<br/>(73 identical cast · 67 identical quick)"]
        MGO["agents/manager-gpt/<br/>opening.md · bridge.md · closing.md"]
    end

    subgraph OC_PATH["OpenCode Runtime Assembly"]
        OC_INST["opencode_server.install_files()<br/>copies agents/AGENTS.md → ~/AGENTS.md<br/>installs 117 agents/*.md"]
        OC_CWD["oc_seat.QUICK_DIR<br/>points OpenCode cwd at external quick-worker/"]
        OC_MG["build_manager_gpt_agent.render()<br/>splices opening + bridge@BRIDGE_ANCHOR + closing"]
        OC_MQ["build_manager_quick_agent.render()<br/>prepends HEADER onto quick-worker/AGENTS.md"]
    end

    subgraph CC_PATH["Claude Code Runtime Assembly (claude_headless)"]
        SP_CC["seat_prompt.py (adapt · apply_overrides · strip_worker_only_spans)<br/>compose_quick_worker_prompt (6 QUICK_OVERRIDES)<br/>compose_cast_worker_prompt (4 CAST_OVERRIDES)<br/>compose_conductor_prompt (2 CONDUCTOR + strip + 1 CAST)"]
        MG_CC["manager.py (_apply_overrides · OPENCODE_ONLY_MARKER)<br/>compose_manager_prompt (5 BODY_OVERRIDES + NATIVE_RUNTIME + context)"]
        QA_CC["quick_agent.py: manager_quick_definition()<br/>raw quick-worker/AGENTS.md + PREAMBLE + 4 EFFORT_VARIANTS<br/>(no QUICK_OVERRIDES applied)"]
        INT_SH["claude_manager_interim.sh<br/>awk strips manager.md + claude-runtime-wsl.md"]
    end

    subgraph AGY_PATH["Antigravity / Neon Runtime Assembly"]
        AG_Q["antigravity.py: compose_quick_worker_prompt()<br/>reuses QUICK_OVERRIDES anchors (6 _REPLACEMENTS) + AGY runtime"]
        AG_C["antigravity.py → seat_prompt.compose_agy_conductor_prompt()<br/>2 AGY_CONDUCTOR + strip_worker_only_spans + 1 AGY_CONDUCTOR_CAST"]
        AG_M["manager.py: compose_agy_manager_prompt()<br/>5 AGY_MANAGER_OVERRIDES + AGY preamble & runtime"]
    end

    subgraph EXT_CPL["External Coupling"]
        POC["scripts/oc_pocock.py: build()<br/>imports seat_prompt.apply_overrides for mattpocock-skills"]
    end

    WD --> OC_INST & SP_CC & AG_C
    QWD --> OC_CWD & OC_MQ & SP_CC & QA_CC & AG_Q
    MGD --> OC_INST & OC_MG & MG_CC & AG_M & INT_SH
    MGO --> OC_MG
    CND --> OC_INST & SP_CC & AG_C
    AGT_B --> OC_INST & SP_CC
    SP_CC -.->|"apply_overrides imported"| POC
```

### 3.1 Exact-anchor override and marker matrix across all 13 prompt paths

| Runtime | Role / Profile | Entry point | Sources & frontmatter handling | Adaptation & markers | Drift behavior |
|---|---|---|---|---|---|
| OpenCode | Worker doctrine | `opencode_server.install_files` | `agents/AGENTS.md` copied verbatim → `~/AGENTS.md` | None (`worker-only` comments remain in file) | None |
| OpenCode | Quick-worker doctrine | `oc_seat.QUICK_DIR` | External `quick-worker/AGENTS.md` read by OpenCode cwd | None | Existence check only (`oc_seat.py:2190`) |
| OpenCode | Manager | `opencode_server.rendered_agent_bytes` | `agents/agent/manager.md` verbatim | None (`opencode-only` comments remain) | OpenCode throwaway probe |
| OpenCode | Manager (GPT) | `build_manager_gpt_agent.render` | `manager.md` + `agents/manager-gpt/{opening,bridge,closing}.md` | String find on `BRIDGE_ANCHOR` (`### Filesystem, Shell and Search`) | Silently falls back to appending `bridge` after `opening` (caught only by test) |
| OpenCode | Manager quick subagent | `build_manager_quick_agent.render` | External `quick-worker/AGENTS.md` + hardcoded `HEADER` | None | None |
| Claude Code | Quick worker / helper | `seat_prompt.compose_quick_worker_prompt` | `agents/agent/<agent>.md` (`without_frontmatter`) + `quick-worker/AGENTS.md` | 6 `QUICK_OVERRIDES` exact-sentence `.replace()` + `QUICK_PREAMBLE` + `NATIVE_SEAT_RUNTIME` + `context.RUNTIME` | `strict=False`: skip drifted anchor + `DOCTRINE DRIFT` warning + `prompt_drift` label; `strict=True` raises |
| Claude Code | Cast worker / lead seat | `seat_prompt.compose_cast_worker_prompt` | `agents/agent/<agent>.md` (`without_frontmatter`) + `agents/AGENTS.md` | 4 `CAST_OVERRIDES` exact-sentence `.replace()` (keeps `worker-only` spans) + `CAST_PREAMBLE` + `NATIVE_CAST_RUNTIME` + `context.RUNTIME` | Same (`strict=False` warns; `strict=True` raises) |
| Claude Code | Conductor (replace mode) | `seat_prompt.compose_conductor_prompt` | `agents/agent/conductor.md` + `agents/AGENTS.md` | 2 `CONDUCTOR_OVERRIDES` + `strip_worker_only_spans` (6 spans) + 1 `CONDUCTOR_CAST_OVERRIDES` + `CONDUCTOR_PREAMBLE` + `NATIVE_CONDUCTOR_RUNTIME` + `context.RUNTIME` | Same + `CONDUCTOR_RESIDUAL_MARKERS` scan |
| Claude Code | Manager | `manager.compose_manager_prompt` | `agents/agent/manager.md` (`_without_frontmatter`) | 5 `BODY_OVERRIDES` + `OPENCODE_ONLY_MARKER` residual scan + `manager_quick_definition()` preflight + `NATIVE_RUNTIME` + `context.RUNTIME` | Same; live launch warns, never blocks |
| Claude Code | Manager quick subagent | `quick_agent.manager_quick_definition` | External `quick-worker/AGENTS.md` | Prepends `PREAMBLE` + clones 4 `EFFORT_VARIANTS` (`medium..max`); applies zero `QUICK_OVERRIDES` | Raises only on empty doctrine |
| Antigravity | Quick worker / helper | `antigravity.compose_quick_worker_prompt` | External `quick-worker/AGENTS.md` | 6 `OVERRIDES` (reusing `QUICK_OVERRIDES` anchors with Neon `_REPLACEMENTS`) + `PREAMBLE` + `NATIVE_RUNTIME` | Same (`strict=False` warns to stderr; `strict=True` raises) |
| Antigravity | Conductor | `antigravity.compose_conductor_prompt` → `seat_prompt.compose_agy_conductor_prompt` | `agents/agent/conductor.md` + `agents/AGENTS.md` | 2 `AGY_CONDUCTOR_OVERRIDES` + `strip_worker_only_spans` + 1 `AGY_CONDUCTOR_CAST_OVERRIDES` + `AGY_CONDUCTOR_PREAMBLE` + `AGY_CONDUCTOR_RUNTIME` | Same + `CONDUCTOR_RESIDUAL_MARKERS` scan |
| Antigravity | Manager | `manager.compose_agy_manager_prompt` | `agents/agent/manager.md` (`_without_frontmatter`) | 5 `AGY_MANAGER_OVERRIDES` + `OPENCODE_ONLY_MARKER` residual scan + `AGY_MANAGER_PREAMBLE` + `AGY_MANAGER_RUNTIME` | Same (`strict=False` warns; `strict=True` raises) |

*(An interim shell wrapper `scripts/claude_manager_interim.sh` also strips `agents/agent/manager.md` via `awk` and concatenates `manager-sessions/claude/claude-runtime-wsl.md`.)*

---

## 4. Current drift seams and preserved deliberate policies

### Structural drift seams in `@6a25bb7bc`
1. **Multi-file model updates:** Adding one Claude, Neon, GPT, or Refine model or effort level currently requires synchronized edits across up to 10+ Python, TypeScript, and browser JS files (`usage_db_login`, `oc_usage_neon`, `claude_headless/launch`, `claude_launch`, `note_writer`, `read_aloud`, `server.py`, `readable-prose.ts`, `refine-settings.js`, `refine-core.js`, `read-aloud.js`, `app.js`, `m.js`).
2. **Duplicated agent files & split registry:** 140 of the 144 `agents/agent/*.md` files copy-paste one of two identical prompt bodies, while Antigravity quick agents live separately in `config/native-quick-workers.json` with duplicated `quota_note`, `doctrine_source`, and `context_reference` blocks, and 14+ independent regex scrapers parse frontmatter and `[NOT FOR USE` / `retired:` prose markers.
3. **Brittle English-sentence prompt anchors:** Rewording one sentence inside `agents/AGENTS.md`, `agents/agent/manager.md`, `agents/agent/conductor.md`, or external `quick-worker/AGENTS.md` silently breaks exact-substring matches across `seat_prompt.py`, `manager.py`, `antigravity.py`, or `build_manager_gpt_agent.py`.
4. **External repo & skill coupling:** OpenCode quick workers and three native composers read `/mnt/e/__daniel347x/__Dan_Root/__repos/quick-worker/AGENTS.md` from a separate Git checkout, and `scripts/oc_pocock.py` imports `seat_prompt.apply_overrides` for upstream `mattpocock-skills` text patching.

### Deliberate policies enforced today (carried forward intact)
1. **Calibrated subscription pricing vs launch eligibility:** `config/allocator-providers.json` and `usage_db_prices.py` calibrate subscription usage separately from launch eligibility; `refine-core.js:ANTHROPIC_PRICING` provides UI-only direct API display estimates.
2. **Neon standing/background exclusion:** `scripts/background_seat_policy.py` unconditionally refuses Antigravity/Neon aliases and models for standing or background roles.
3. **GPT-6.2 launch guard:** `scripts/gpt62_launch_guard.py` (`WARNING_ONLY = True`, `--allow-gpt62` / `OC_ALLOW_GPT62=1`) guards new GPT-6.2 launches and names the older 6.1 twin.
4. **D6 Claude-Code-only isolation:** `opencode_server.py` never stages or installs any `backend: claude-code` agent into `~/.config/opencode/agents/` and deletes stale installed copies.
5. **Startup-pinned host policies & cold-404 replay:** `config/claude-headless-roles.json`, `config/claude-headless-settings.json`, `launch.UNRECOGNIZED_MODEL_ENV`, `launch.FORCED_PROFILE_SETTINGS`, and `note_writer._write_opencode`'s cold-404 readiness replay remain owned by their respective host and writer paths.
6. **Non-blocking live prompt drift:** Live prompt composition (`strict=False`) warns loudly and stamps `prompt_drift` rather than wedging emergency launches, while tests and preflight checks (`strict=True`) fail closed.
