# Seat Allocator — Current Architecture (`opc-allocator` & `opc-allocator-agent`)

**Baseline commit:** `28dab6a910b22852c71fc774cf05a14f3e9d78cb`  
**Beacon tags:** `opc-allocator` (live policy, start-side choice, deterministic look engine, SQLite `alloc_*` store, cockpit) and `opc-allocator-agent` (standing `Allocator-NNN` role, `oc.sh posture`, and its shared status-page/inbox overlap).  
**Scope note:** This document describes the code **as it exists at `28dab6a91`** — including every current guess, label read, private file, lock, cache, threshold, environment switch, swallowed failure, and running-session read. It proposes no new mechanism.  
**Related diagrams:** Claude seat start admission (`oc_backend.quota_guard`, `busy_sessions`, `quota_snapshot`, `oc_claude.launch_preconditions`/`start`, `oc_seat.live_manager_forks`/`fork_precheck`) is drawn in `docs/architecture/opc-claude-seats.md` (committed on `origin/d2/curation-claude-seats`, `@ba11672e3`) and referenced below rather than redrawn. Provider policy and subscription readers live in `docs/architecture/opc-provider-billing.md`; `usage.sqlite` lives in `docs/architecture/opc-usage-store.md`; `engine.sqlite3` store ownership lives in `docs/architecture/opc-data-map.md`.

---

## 1. Live path, standing Allocator role, SQLite authority & start-side seat choice

```mermaid
flowchart TB
    subgraph Config["Config & Private State Outside engine.sqlite3"]
        PROV["config/allocator-providers.json<br/>allocator_providers.load_provider_data (@lru_cache)"]
        ROLES_TOML["config/standing_roles.toml<br/>[role.allocator]: dock [ap:5HJ140],<br/>grace=65m, wake=50m, fallback quick-opus55-max"]
        CRUNCH_CFG["config/claude-crunch.json<br/>(published_source; swallow -> {})"]
        SUBS["~/.config/opencode-companion/subscriptions.json<br/>(private registry; _reader_configured & _ledger_settings)"]
        CL_ACCT["$XDG_STATE_HOME/opencode-companion/claude-account.json<br/>(private selected Claude login)"]
        NEON_QUOTA["$XDG_STATE_HOME/opencode-companion/<br/>api-key-usage/neon-native-quota.json<br/>(private Neon validation_required state)"]
        USG_DB[("~/.local/state/opencode-companion/usage.sqlite<br/>(or $OC_USAGE_DB)")]
    end

    subgraph Standing["Standing Allocator Role (Allocator-NNN)"]
        SEAT_H["engine/seats/health.py :: Seats.health<br/>engine_heartbeat (STALE_AFTER=5m), seats_tenures,<br/>seats_duties (LATE_AFTER=10m), optional oc_standing.read_session"]
        AG_SHIM["scripts/oc_allocator_agent.py<br/>status (collapses unknown -> stopped exit 5),<br/>beat (50m), start, stop"]
        POSTURE["scripts/oc_posture.py (oc.sh posture)<br/>read_logins · _band · family_table · selected_logins<br/>propose_logins · build_posture · hold_release<br/>(LIVE WRITE SIDE EFFECT: _mark_spikes_started!)"]
    end

    subgraph EngineSQL["engine.sqlite3 (17 alloc_* tables + msg_*)"]
        ALLOC_WR["engine/alloc/store.py :: Allocator (sole writer)<br/>_admitted gate (17 tables + imported_w6_at)<br/>set_policy · commit_directive_and_notify ('alloc','msg')<br/>record_look · commit_look_checkpoint<br/>begin/attach/finish/resolve_external_actuation<br/>reconcile_step · prune_step · reclaim_artifacts"]
        ALLOC_DB[("alloc_program_policy · alloc_look_state<br/>alloc_queue · alloc_holds · alloc_hold_blockers<br/>alloc_spikes · alloc_spike_programs · alloc_spike_families<br/>alloc_ladders · alloc_ladder_rungs<br/>alloc_directives · alloc_directive_seats<br/>alloc_actuations · alloc_price_runs · alloc_price_cells<br/>alloc_artifacts · alloc_notices")]
        ROOM_RD["engine/room.py :: Room (read-only Store.reader)<br/>allocator() · allocator_queue/holds/spikes/ladders<br/>allocator_directives/actuations/artifacts/report"]
        KEEPER["engine/keeper.py :: Keeper._alloc_step<br/>reconcile_step (meta_programs.records resumed_at,<br/>sealed blockers, spike aging, Mail settle) + prune_step"]
    end

    subgraph Writers["CLI Writers & One-Way Mirrors"]
        OC_ROOM["scripts/oc_room.py :: _allocator_sub / _allocator_set<br/>(--dry-run previews via preview_policy; zero writes)<br/>directive commit · queue/holds/spikes/ladders · reclaim-artifacts"]
        OC_QUEUE["scripts/oc_allocator_queue.py<br/>thin CLI over Allocator; check() scrapes<br/>Workflowy *📨 Steer* notes for 'Dan rules:'"]
        OC_LAUNCH["scripts/oc_launch.py :: seed_allocator_policy"]
        OC_STEER["scripts/oc_steer.py<br/>--allocator refuses program targets (exit 2);<br/>--manager --allocator posts Manager inbox notices"]
        MIRRORS["engine/alloc/render.py :: sync_queue/ladders_mirror<br/>flock mirror-{queue,ladders}.lock -> [ap:153CP4] & [ap:UM3CSW]<br/>(one-way post-commit; mirror errors swallowed)"]
    end

    subgraph StartChoice["Start-Side Seat Choice (oc_seat_posture.py & Callers)"]
        OSP_BAND["oc_seat_posture.read_bands (25s subprocess<br/>oc_posture --json --no-view --no-queue)<br/>bypassed by OC_SEAT_POSTURE=off/0/no/false"]
        OSP_CLOSE["oc_seat_posture.closed_families(program)<br/>fail-closed Room.allocator(program)"]
        OSP_LAD["oc_seat_posture.read_ladder_policy / read_ladders<br/>Room.allocator_ladders(resolved=True); swallow -> None"]
        OSP_GATE["oc_seat_posture.neon_gate_closed()<br/>host health IPC (2s, OC_CLAUDE_HOST_SOCKET); swallow -> None"]
        OSP_PICK["pick_standing · standing_seat (swallow -> default)<br/>helper_rungs · step_down (coldest open DeepSeek)<br/>posture_lines (advisory; swallow)"]
        CALLERS["Callers:<br/>oc_seat.helper_seat / worker_seat<br/>  (RESEARCH.explain / MGR_TOOL.desk_report probe oc_backend.quota_guard;<br/>   see docs/architecture/opc-claude-seats.md)<br/>engine/switchboard/admission.py · oc_optimizer.choose_seat<br/>claude_crunch.ladders/policy · engine/seats/policy.critical_programs"]
    end

    ROLES_TOML --> SEAT_H --> AG_SHIM
    PROV --> POSTURE & OSP_PICK
    USG_DB -->|"ro 60s; OperationalError fallback opens writable pace_report"| POSTURE
    SUBS -->|"_reader_configured"| POSTURE
    CL_ACCT -->|"selected_logins (fallback: usage.sqlite calls)"| POSTURE
    ROOM_RD -->|"queue/holds/spikes, running sessions, programs"| POSTURE
    POSTURE -->|"_mark_spikes_started (writable Store.open, swallowed)"| ALLOC_WR

    OC_ROOM & OC_QUEUE & OC_LAUNCH --> ALLOC_WR --> ALLOC_DB
    ALLOC_DB --> ROOM_RD
    ALLOC_DB --> KEEPER --> ALLOC_WR
    OC_ROOM & OC_QUEUE --> MIRRORS

    NEON_QUOTA -->|"neon_validation_closed() + antigravity.login_account()"| ROOM_RD
    ROOM_RD --> OSP_CLOSE & OSP_LAD
    POSTURE --> OSP_BAND
    OSP_BAND & OSP_CLOSE & OSP_LAD & OSP_GATE --> OSP_PICK --> CALLERS
    CRUNCH_CFG --> CALLERS
    ROOM_RD -->|"allocator_queue(critical) 300s cache; OC_STATUS_PAGE=off"| CALLERS
```

---

## 2. Deterministic look engine (`oc.sh allocator run`), statements, private files & cockpit

```mermaid
flowchart TB
    subgraph Trigger["Invocation & Lock"]
        CLI_RUN["oc.sh allocator run (oc_allocator_loop.main_run)<br/>or oc.sh allocator act/freeze/go/undo (main -> _persist_loop_state)<br/>timer() writes ~/.config/systemd/user/opencode-allocator.{service,timer}<br/>(15m calendar; NOT INSTALLED on either manager at 28dab6a91)"]
        LOCK["oc_allocator_loop.LookLock<br/>fcntl.flock on <state_dir>/lock<br/>($OC_ALLOCATOR_STATE, default ~/.local/state/opencode-companion/allocator)<br/>main_run: non-blocking; main: wait up to 300s"]
    end

    subgraph ReadLive["read_live() — Parallel Live Gather (3 threads + main)"]
        T_RUN["Thread 1: observe_running()<br/>subprocess oc.sh view --running --json --no-workflowy (120s)<br/>(SWALLOWS Exception -> empty seat attribution)<br/>+ room_execution() (fail-closed Room.programs & Room.sessions)"]
        T_USG["Thread 2: oc.sh usage --json (120s)"]
        T_TEL["Thread 3: read_telemetry()<br/>$OC_USAGE_DB (?mode=ro: 14d rates/speed/multipliers/demand,<br/>7d reserve, cursor_at - 7200s overlap)<br/>(SWALLOWS sqlite3.Error/OSError -> unmeasured)"]
        T_STMT["Main thread: oc.sh allocator_statements read (120s)<br/>-> oc_allocator_statements.read(): 5 Room reads + per-root _program():<br/>  1. Live Workflowy wf.read_note(root) -> title + unused program_interface YAML<br/>  2. Room.tenures (index_only=True)<br/>  3. Room.policy(root) (kind, cast/worker, demand, conductor_model)<br/>  4. oc_view_research.company_facing(root) (Room.program_sensitivity)<br/>  5. Fallback conductor_model from oc.sh view --running --json (300s, swallowed -> {})"]
        T_COMP["oc_allocator_compile.compile_programs<br/>SeatCatalog (agent_catalog + subscriptions.json; .md fixture fallback)<br/>+ oc.sh usage_db query OpenRouter cash (swallowed)<br/>+ _ledger_settings() (subscriptions.json, swallowed)<br/>+ STANDING_SEAT_CAPS={'kimi':4}, DEFAULT_REMAINING_HOURS=2.0<br/>+ oc_allocator_price.option_ratios (seed=1, runs=200, horizon=168h)"]
    end

    subgraph Look["perform_look() — Deterministic Look Pipeline"]
        SNAP["Step A/B: _look_snapshot (calling_session; swallow -> OPENCODE_SESSION_ID)<br/>attempted_actions (limit=500, swallow -> []) + _recover_external (3 swallows)<br/>observe() (repairs lines==0; infers planned_running)<br/>build_problem() + initialize_line_credit ($OC_USAGE_DB ro, swallowed)<br/>apply_rules() (p90 in-flight/committed, LANGUAGE defaults) + apply_login_stands"]
        REC_LOOK["Step C: record_look() -> Allocator.record_look<br/>writes closures to alloc_look_state (scope '*' and 'program:[ap:...]')"]
        LAST_REC["latest_record(): Room.allocator_artifacts(look_snapshot, limit=1)<br/>(swallows Exception -> {}) -> READS <state_dir>/looks/<stamp>.json FROM DISK"]
        DECIDE["decide() -> oc_allocator_plan (solver/fill, solve_seconds=600,<br/>unheld vs held Claude stand comparison)<br/>+ keep_stable() + enforce_seat_caps()"]
        ACT["Step D/E Actuation (only if acting & not frozen):<br/>1. perform_login_switches -> _witnessed_effect (begin/attach/finish_external_actuation)<br/>2. perform_overhead_notices + flush_manager_notices (oc.sh steer --manager --allocator)<br/>3. starts (--dry-run then _witnessed_effect; 300s timeout, start_new_session=True)<br/>4. steers -> Allocator.commit_directive_and_notify ('alloc','msg' + C15 witnesses)"]
        ART["Step F: _artifact_record() WRITES 3 FILES UNDER <state_dir>:<br/>1. looks/<stamp>[-N].json (look_snapshot, atomic JSON + fsync)<br/>2. looks/<stamp>-problem-input.json (problem_input, atomic JSON + fsync)<br/>3. cockpit.txt (cockpit_text, NON-ATOMIC Path.write_text)"]
        CKPT["Step H: Allocator.commit_look_checkpoint()<br/>CAS on post_record_version -> updates alloc_look_state cursor/stands,<br/>alloc_queue ledgers, alloc_notices, alloc_artifacts (SHA-256 + path)"]
    end

    subgraph DiskAndCockpit["Private Files & Readers"]
        DISK_FILES[("<state_dir>/lock<br/><state_dir>/looks/<stamp>[-N].json<br/><state_dir>/looks/<stamp>-problem-input.json<br/><state_dir>/cockpit.txt<br/>(allocator_status also writes status.json & cockpit.txt to DEFAULT_OUT)")]
        COCKPIT["oc_allocator_cockpit._latest()<br/>Room.allocator_report + Room.allocator_artifacts (SHA-256 check, CoverageError exit 5)<br/>reads look_snapshot JSON from disk + _load_loop_state()"]
        PUB["oc_allocator_statements.publish<br/>reads OC_ALLOCATOR_COCKPIT_NODE fallback -> Workflowy node.edit"]
        RECLAIM["Allocator.reclaim_artifacts (limit=32, budget=10s)<br/>unlinks reclaim_eligible=1 files under $XDG_STATE_HOME/opencode-companion/allocator<br/>(NOTE: ignores $OC_ALLOCATOR_STATE; swallows OSError)"]
    end

    CLI_RUN --> LOCK --> T_RUN & T_USG & T_TEL & T_STMT
    T_STMT --> T_COMP
    T_RUN & T_USG & T_TEL & T_COMP --> SNAP --> REC_LOOK --> LAST_REC --> DECIDE --> ACT --> ART --> CKPT
    DISK_FILES -->|"read_json"| LAST_REC
    ART --> DISK_FILES
    DISK_FILES --> COCKPIT --> PUB
    CKPT --> COCKPIT
    DISK_FILES -.->|"unlinks eligible"| RECLAIM
```

---

## 3. Who decides what, from which inputs, and where each input comes from

| Decision | Owner (`file:symbol`) | Inputs consulted | Input source(s) | Output / side effect |
|---|---|---|---|---|
| Standing allocator liveness (`covering` / `starting` / `overdue` / `stopped` / `unknown`) | `engine/seats/health.py:health`; CLI wrapper `oc_allocator_agent.py:status` | `engine_heartbeat`, `seats_tenures`, `seats_duties`, `config/standing_roles.toml` (`grace=65m`, `wake=50m`), optional live `oc_standing.read_session` | `engine.sqlite3` + TOML + optional backend liveness check | `oc_allocator_agent.status` collapses `"unknown"` to `"stopped"` (exit 5); `covering`=0, `starting`=3, `overdue`=4 |
| Subscription family posture bands (`cold`, `on line`, `hot`, `wall`), login proposals, hold-release hints, 6 h spend | `oc_posture.py:build_posture`, `family_table`, `_band`, `propose_logins`, `hold_release`, `selected_logins` | `usage.sqlite` (`pace_report`, `quota_readings`, `calls`/`sessions`), `subscriptions.json`, `claude-account.json`, Neon live readings (`oc_subscriptions.read_all("neon", renew="never")`), `ClaudeMeterRead` + `oc_backend.quota_snapshot`, `Room` (`allocator_queue`/`holds`/`spikes`, `sessions(running=True)`, `programs`), `ProgramCards().all()`, `pauses()`, `oc_seal_ledger.latest()` | `usage.sqlite` (`?mode=ro` 60 s, writable fallback on `OperationalError`), private JSON files, `engine.sqlite3` via `Room`, Claude host quota | JSON/text on stdout; **live write:** `_mark_spikes_started` opens writable `Store.open()` and mutates `alloc_spikes`; Neon reader may refresh local scalar cache |
| Program policy, queue, holds, spikes, ladders, directives | `engine/alloc/store.py:Allocator` (sole writer); CLI `oc_room.py:_allocator_sub`/`_allocator_set`, `oc_allocator_queue.py`, `oc_launch.py:seed_allocator_policy` | CLI flags / caller payloads; C15 generation witnesses on `commit_directive_and_notify`; `require_conductor_hold` | Caller args + `engine.sqlite3` + `conductor_fence` | Atomic SQLite writes (`alloc_*`, and `msg_*` for directives); post-commit one-way Workflowy mirrors `[ap:153CP4]` & `[ap:UM3CSW]` under `flock` |
| Start-side seat & pool choice (workers, helpers, standing seats, boom, optimizer) | `oc_seat_posture.py:closed_families`, `read_bands`, `read_ladder_policy`, `neon_gate_closed`, `pick_standing`, `standing_seat`, `helper_rungs`, `step_down`; callers `oc_seat.{helper,worker}_seat`, `engine/switchboard/admission.py`, `oc_optimizer.choose_seat`, `claude_crunch.ladders` | `Room.allocator(program)` (which also folds in `neon_validation_closed()`), `Room.allocator_ladders(resolved=True)`, subprocess `oc_posture --json --no-view --no-queue`, Claude host `health` IPC, `config/allocator-providers.json`, `config/claude-crunch.json`, `background_seat_policy`, `oc_view_research.company_facing`; `RESEARCH.explain`/`MGR_TOOL.desk_report` also probe `oc_backend.quota_guard` | `engine.sqlite3`, private `neon-native-quota.json` + `antigravity.login_account()`, `usage.sqlite` (via subprocess), host Unix socket, JSON configs | Returns chosen agent/model/pool + advisory notes; warns and steps down on posture, never refuses on band posture alone (Claude seat-cap/quota refusal lives in `opc-claude-seats.md`) |
| Look statements & compiled program inputs | `oc_allocator_statements.py:read`, `_program`; `oc_allocator_compile.py:compile_programs`, `SeatCatalog` | 5 `Room` allocator reads; per rooted entry: **live Workflowy `wf.read_note(root)`** (`title` + unused `program_interface` YAML), `Room.tenures`, `Room.policy(root)`, `company_facing(root)`, fallback `oc.sh view --running --json`; `agent_catalog` + `subscriptions.json` (or `.md` fixture dir) | `engine.sqlite3`, **live Workflowy**, subprocess `oc.sh view --running --json`, `subscriptions.json`, `agents/agent/*.md` | JSON to stdout (or atomic `--out` file) consumed by `oc_allocator_loop.read_live` |
| Deterministic look allocation, steers, starts, login switches, Manager notices | `oc_allocator_loop.py:read_live`, `perform_look`, `observe`, `build_problem`, `apply_rules`, `record_look`, `latest_record`, `decide`, `perform_login_switches`, `perform_overhead_notices`, `flush_manager_notices`, `_artifact_record` | `Room` programs & live sessions + optional `view --running` seat attribution, `allocator_statements read`, `usage --json`, `usage.sqlite` telemetry & OpenRouter cash query, `subscriptions.json`, `alloc_look_state`, last 500 `alloc_actuations`/`alloc_directives`, prior `look_snapshot` JSON read from disk (`latest_record`) | `engine.sqlite3`, `usage.sqlite`, subprocesses (`view --running`, `allocator_statements`, `usage`, `usage_db query`), Workflowy (via statements), private `<state_dir>/looks/<stamp>.json` | Writes `alloc_look_state` closures (`record_look`); acts via 3-phase `_witnessed_effect` (login switch/start), `commit_directive_and_notify` (steers), `oc.sh steer --manager --allocator` (Manager notices); writes 3 files under `<state_dir>` (`looks/*.json`, `cockpit.txt`); commits `commit_look_checkpoint` |
| Periodic reconciliation, pruning & artifact deletion | `engine/keeper.py:_alloc_step` (`Allocator.reconcile_step`, `prune_step`); `oc.sh room allocator reclaim-artifacts` (`Allocator.reclaim_artifacts`) | `meta_programs` (sealed programs & `records` JSON `resumed_at`), `msg_messages` (steer delivery states), `alloc_*` ages/eligibility | Local `engine.sqlite3` only (`_alloc_step` does zero HTTP/disk I/O); `reclaim_artifacts` unlinks on disk under `$XDG_STATE_HOME/opencode-companion/allocator` | Releases holds (`at`/`sealed`/`resume`), advances spikes (`pending→late→expired`), settles steer actuations, clears sealed notices, prunes 30d/90d rows, unlinks eligible artifact files |

### Corrected Inputs & Outputs Summary (replacing the contradicted statements table)

| Script / module | Actual reads at `28dab6a91` | Actual writes at `28dab6a91` |
|---|---|---|
| `scripts/oc_allocator_statements.py` | `Room` (`allocator_queue`, `allocator_holds`, `allocator_ladders` raw+resolved, `allocator_loop_state`, `tenures`, `policy`, `program_sensitivity` via `company_facing`); **live Workflowy `wf.read_note(root)`** per rooted entry (extracting `title` and unused `program_interface` YAML); subprocess `oc.sh view --running --json` (300 s, swallowed on error) | stdout JSON (or atomic `--out` file); `publish` edits a Workflowy node (`--cockpit-node` or `$OC_ALLOCATOR_COCKPIT_NODE`); queue/ladder mutations open `Store.reader()` to push Workflowy mirrors under `flock` |
| `scripts/oc_allocator_loop.py` | `Room` (`programs`, `sessions(running=True)`, `allocator_report`, `allocator_artifacts`); `Allocator` (`alloc_look_state`, last 500 `alloc_actuations`/`alloc_directives`, `alloc_notices`); **disk read of `<state_dir>/looks/<stamp>.json` in `latest_record()`**; subprocesses `view --running --json --no-workflowy`, `allocator_statements read`, `usage --json`, `usage_db query`; direct `?mode=ro` `usage.sqlite` (`read_telemetry`, `read_priced_history`); private `subscriptions.json` (`_ledger_settings`) | `fcntl.flock` `<state_dir>/lock`; `alloc_look_state` (`record_look`, `_persist_loop_state`, `commit_look_checkpoint`); `alloc_directives`/`alloc_directive_seats`/`alloc_program_policy`/`msg_messages`/`alloc_actuations` (`commit_directive_and_notify`, 3-phase external actuation); Manager notices via `oc.sh steer --manager --allocator`; **disk writes of `<state_dir>/looks/<stamp>[-N].json`, `<state_dir>/looks/<stamp>-problem-input.json`, and non-atomic `<state_dir>/cockpit.txt`** (`_artifact_record`); `timer()` writes `~/.config/systemd/user/opencode-allocator.{service,timer}` |
| `scripts/oc_posture.py` | `usage.sqlite` (`?mode=ro` 60 s; **writable `pace_report` fallback on `OperationalError`** because `build_posture` passes `read_only=False`); `subscriptions.json`; `$XDG_STATE_HOME/opencode-companion/claude-account.json`; `oc_subscriptions.read_all("neon", renew="never")`; `ClaudeMeterRead` + `oc_backend.quota_snapshot`; `Room` (`allocator_queue`/`holds`/`spikes`, `sessions(running=True)`, `programs`); `ProgramCards().all()`, `pauses()`, `oc_seal_ledger.latest()` | stdout JSON/text; **live write:** `_mark_spikes_started` opens writable `Store.open()` and writes `alloc_spikes` (`mark_spike_started`); Neon reader may update its scalar cache |
| `scripts/engine/room.py` (`Room.allocator*`) | `engine.sqlite3` (`Store.reader()` WAL snapshot); **`Room.allocator()` additionally calls `oc_seat_posture.neon_validation_closed()` → reads private `api-key-usage/neon-native-quota.json` and `antigravity.login_account()`** | None (read-only) |
| `scripts/oc_seat_posture.py` | `Room.allocator(program)` (includes `neon-native-quota.json`), `Room.allocator_ladders(resolved=True)`, subprocess `oc_posture.py --json --no-view --no-queue` (25 s), Claude host `health` Unix socket IPC (2 s), `agent_catalog` / legacy `.md` frontmatter, `config/allocator-providers.json` | None directly (subprocess `oc_posture --no-view --no-queue` skips queue/spikes so `_mark_spikes_started` has no spikes to mark) |
| `scripts/oc_allocator_cockpit.py` & `scripts/allocator_status.py` | `Room.allocator_report` + `Room.allocator_artifacts` (verifies SHA-256) + **disk read of `<state_dir>/looks/<stamp>.json`** + `_load_loop_state()`; `allocator_status` reads `usage.sqlite` (`?mode=ro` 10 s), `agent_catalog` / `.md` fallback | `allocator_status.write_status` writes `cockpit.txt` and `status.json` to `--out` (`DEFAULT_OUT = ~/.local/state/opencode-companion/allocator`) |

---

## 4. Plain-Words Ledger (Every Current Guess, Private File, Lock, Cache, Threshold, Env Switch, Swallow & Running-Session Read at `28dab6a91`)

### 4.1 Guesses, heuristics, and label reads

| Location (`scripts/...`) | What the code guesses, infers, or reads by label/regex |
|---|---|
| `oc_allocator_statements.py:135-136` | Calls live `await wf.read_note(root)` and parses `extract_yaml_block(note, "program_interface")` into an **unused** local `interface` (`title` is used in `result["title"]`). |
| `oc_allocator_statements.py:168-181` | Infers `conductor_model` from the last running session where `row["program"] == root` and `role.casefold() == "conductor"` whenever `Room.tenures` has no recorded model. |
| `oc_posture.py:491-515` (`selected_logins`) | Infers selected Claude login from newest `usage.sqlite` `calls JOIN sessions` (`provider='anthropic'`, `ORDER BY s.first_call DESC LIMIT 1`) if `claude-account.json` is missing/unreadable; **always** infers selected ChatGPT login from newest `calls` (`provider='openai'`, `ORDER BY timestamp DESC LIMIT 1`). |
| `oc_posture.py:727-740` (`aggregate_spend`) | Infers a role group has `"landed"` when its last call in `usage.sqlite` is older than `LANDED_AFTER` (15 m); allocates family meter points across programs by API-dollar share. |
| `oc_posture.py:604-605, 696-697` (`_band`, `family_table`) | Bumps band up by one tier (`cold → on line`, `on line → hot`) during provider peak hours (`peak_families()`); treats `denominator <= 0 and burn6 > 0` (exhausted Claude buffer) as `"hot"`. |
| `oc_posture.py:1122-1123` | Flags a session/family as a `"runaway"` heuristic if `burn_h1 >= 3` and `burn_h1 > 3 * burn_h6`. |
| `oc_posture.py:964` | Maps spike target entries by case-insensitive `words` title match (`by_words`) when an entry does not start with `[ap:`. |
| `oc_allocator_agent.py:77` | Maps `"unknown"` returned by `Seats.health` to `"stopped"` (`EXIT.get(state, 5)` / `status` treats non-`covering`/`starting`/`overdue` as `"stopped"`). |
| `oc_allocator_queue.py:553-576` (`check`) | Scrapes Workflowy `*📨 Steer*` notes for literal `"Dan rules:"` and extracts session numbers with regex `(?:Manager-Session-|Dan,\s*)(\d+)`. |
| `oc_allocator_queue.py:692` & `engine/alloc/render.py:130` & `oc_room.py:1791` | Defaults omitted/unknown hold `release_kind` to `"resume"`. |
| `oc_allocator_loop.py:4696-4782` (`observe`) | Repairs `lines == 0` when `observed > 0`; infers `state = "planned_running"` when `start_attempted` or `started_root` is saved with no live session; derives `running_accounts` / `seats` from running session rows. |
| `oc_allocator_loop.py:4870-4878` (`_look_snapshot`) | Falls back to ambient `OPENCODE_SESSION_ID` env var when `engine.meta.calling_session()` raises. |
| `oc_allocator_loop.py:394, 433-434, 487-495` (`build_problem`) | Uses `chatgpt_same_plan_priors` (borrowing personal priors for work accounts), `in_flight_p90` / `committed_p90` statistical estimates, and weighted donor means when native price cells are missing. |
| `oc_allocator_loop.py:5488-5494` | Skips non-exceptional steers inside `dwell_minutes` (45 m) after `last_steer_at`. |
| `oc_allocator_compile.py:323` & `engine/room.py:1558` | Treats an absent `openrouter_dollars_a_day` (`None`) as `cash_open = True` (cash routes open unless explicitly set to `<= 0`). |
| `oc_allocator_compile.py:423-444` & `oc_seat_posture.py:427-435` & `allocator_status.py:58-67` | Retain Markdown frontmatter (`model:` line) scraper fallbacks when an explicit non-default `agents_dir` fixture path is passed. |
| `allocator_actuation.py:356-415` (`dry_run_start`) | Runs `oc.sh launch HANDLE --dry-run --json` and parses stdout with regexes when structured fields are absent. |
| `engine/keeper.py:669-684` (`_alloc_step`) | Decodes `meta_programs.records` JSON blob in Python to find `resumed_at` (top-level or nested under `card`) for `resume` hold release. |
| `engine/alloc/store.py:567-576` | Generates wall-clock fallback IDs (`f"directive:{prog}:{at}"`, `f"actuation:{prog}:{at}"`) when a caller omits `directive_id`/`actuation_id`. |
| `allocator_actuation.py:234` (`send_steer`) | Synthesizes wall-clock millisecond `msg_key` (`int(time.time() * 1000)`). |
| `background_seat_policy.py:66-85` (`check_record`) | Reads host `record["labels"]` (`role`, `lifetime_class`) plus `oc_stamp.read_launch_stamp` to decide standing/background exclusion. |
| `oc_seat.py:2038-2110` (`worker_seat`) | Special-cases `RESEARCH.explain` / `MGR_TOOL.desk_report` prose writers by probing `oc_backend.quota_guard` directly on the Claude host (see `docs/architecture/opc-claude-seats.md`). |
| `engine/room.py:1372-1390` (`Room.allocator`) | Mixes SQLite `alloc_program_policy` / `alloc_look_state` with out-of-band `oc_seat_posture.neon_validation_closed()` (private file `neon-native-quota.json` + live `antigravity.login_account()`). |

### 4.2 Private files and locks

| Path | Reader(s) | Writer(s) | Lock / atomicity / notes |
|---|---|---|---|
| `<state_dir>/lock` (`$OC_ALLOCATOR_STATE`, default `~/.local/state/opencode-companion/allocator/lock`) | `oc_allocator_loop.LookLock` (`:110-132`) | `LookLock` (creates file) | `fcntl.flock(LOCK_EX)`; `main_run` uses `wait=False` (non-blocking); `main` uses `wait=True` (300 s deadline, 0.1 s poll) |
| `<state_dir>/looks/<UTC-stamp>[-N].json` (`look_snapshot`) | `oc_allocator_loop.latest_record` (`:4791-4815`), `oc_allocator_cockpit._latest` (`:723-774`), `Room.allocator_artifacts` (SHA-256 check) | `oc_allocator_loop._artifact_record` (`:5079-5090`) via `perform_look` (`:5611`) | Atomic temp + `fsync` + rename + dir `fsync` (`atomic_json`); registered in `alloc_artifacts`; unlinked by `Allocator.reclaim_artifacts` (`store.py:1056-1077`) only under `$XDG_STATE_HOME/opencode-companion/allocator` (ignores `$OC_ALLOCATOR_STATE`) |
| `<state_dir>/looks/<UTC-stamp>-problem-input.json` (`problem_input`) | Replay / cockpit diagnostics (`Room.allocator_artifacts`) | `oc_allocator_loop._artifact_record` (`:5612`) | Atomic JSON (`atomic_json`); registered in `alloc_artifacts` |
| `<state_dir>/cockpit.txt` (`cockpit_text`) | Humans / `oc_allocator_statements.publish` | `oc_allocator_loop._artifact_record` (`:5084`, `:5614`); also `allocator_status.write_status` (`allocator_status.py:368-383`, into `DEFAULT_OUT`) | **`_artifact_record(..., text=True)` uses non-atomic `Path.write_text`** despite docstring claiming "atomically"; `allocator_status.write_status` uses atomic temp-rename into hardcoded `~/.local/state/opencode-companion/allocator` |
| `~/.local/state/opencode-companion/allocator/status.json` | Diagnostic callers | `allocator_status.write_status` (`:368-383`) | Atomic temp-rename into hardcoded `DEFAULT_OUT` (ignores `$OC_ALLOCATOR_STATE` and `$XDG_STATE_HOME`) |
| `$XDG_STATE_HOME/opencode-companion/engine/mirror-{queue,ladders}.lock` | `engine/alloc/render.py` (`:38-55`) | `sync_queue_mirror`, `sync_ladders_mirror` | Per-page `fcntl.flock` serializing one-way Workflowy mirror edits to `[ap:153CP4]` and `[ap:UM3CSW]` |
| `$XDG_STATE_HOME/opencode-companion/api-key-usage/neon-native-quota.json` | `oc_usage_neon.native_state` → `signed_in_validation_required` → `oc_seat_posture.neon_validation_closed` → **`Room.allocator()`** (`engine/room.py:1372-1390`) | `oc_usage_neon` | Private file read inside `Room.allocator()` whenever any seat checks `closed_families()` |
| `$XDG_STATE_HOME/opencode-companion/claude-account.json` | `oc_posture.selected_logins` (`:491-505`) | Account switch commands | Private JSON; errors swallowed into `usage.sqlite` call-history fallback |
| `~/.config/opencode-companion/subscriptions.json` | `oc_posture._reader_configured` (`:321-328`), `oc_allocator._ledger_settings`, `oc_allocator_compile.SeatCatalog`, `oc_allocator_loop.read_live` (`:5841`) | Account/subscription setup | Private subscription registry; errors swallowed into `{}` / `False` |
| `config/claude-crunch.json` (in published source root) | `claude_crunch.policy()` (`:28-38`) | Repo config | Read from `published_source.latest_published_root(__file__)`; errors swallowed into `{}` |
| `~/.config/systemd/user/opencode-allocator.{service,timer}` | `systemd --user` | `oc_allocator_loop.timer()` (`:5961-5990`) | 15-minute `OnCalendar=*-*-* *:00,15,30,45:00`, `Persistent=true`. **Installed on neither manager at `28dab6a91`** (`0 unit files listed`). |
| Legacy retired paths (cutover-only, zero live writes) | `oc_room._allocator_import` (`:2356-2358`), `engine/alloc/migrate.py` (`import_w6`), `oc_allocator_agent.STATE_DIR` (`standing migrate` only) | None in steady state | `state.json`, `actions.sqlite3`, `statements.json`, `settings.json`, `allocator-agent/` carry no steady-state authority; `oc_allocator_agent.load()` returns `{}` |

### 4.3 Caches

| Location | Mechanism | TTL / invalidation | Notes |
|---|---|---|---|
| `allocator_providers.py` (`load_provider_data`, `single_account_map`, etc.) | `@lru_cache` | Process lifetime | Caches `config/allocator-providers.json` in memory |
| `engine/seats/policy.py:290-317` (`critical_programs`) | Module global `_CRITICAL_CACHE` | `CRITICAL_TTL = 300 s`; on failure `CRITICAL_RETRY = 60 s` | Caches `Room.allocator_queue(class_name="critical")` |
| `oc_usage_neon.py:51-53` (`_NATIVE_SCALARS`, `_TRANSCRIPT_PREFIXES`) | In-process dicts under `_NATIVE_LOCK` | Process lifetime / per call | Accessed when `oc_posture.build_posture` calls `oc_subscriptions.read_all("neon", renew="never")` |
| `oc_usage.py` (`_shared_claude_usage`, called via `ClaudeMeterRead`) | Shared usage cache | `120 s` (see `opc-claude-seats.md`) | Feeds `oc_posture.main` Claude login health |

### 4.4 Thresholds and magic constants

| File | Constant / threshold | Value & meaning |
|---|---|---|
| `oc_posture.py:45-56, 595-606, 775-905, 1123` | `DEFAULT_PROGRAM_LIMIT`, `AIM`, `BUFFER_POINTS_A_DAY`, `NEXT_WAKE_MINUTES`, `SPEND_WINDOW`, `LANDED_AFTER`, `STALE_AFTER`, `QUIET_DRIFT`, `SPIKE_EARLY`, `COLD_BELOW`, `HOT_OVER`, `WALL_MARGIN`, `REFILL_WITHIN_H`, peak bump, runaway, login proposals | Top `15` burners; `95.0%` aim; `10.0` Claude pts/day buffer (`10/24` pts/h); `50.0` m next wake; `6 h` spend window; `15 m` landed silence; `15 m` meter staleness; `24 h` quiet drift; `2 h` spike early start; `cold < 0.7`, `hot > 1.3`, `wall` within `3.0` pts of aim or `>= 100%`; `3.0 h` refill horizon (for periods `> 24 h`); `+1` band bump on `peak_families()`; runaway `burn_h1 >= 3` and `> 3 * burn_h6`; login proposals: target `< 90%`, `aim - used >= 10`, Claude expiry `<= 36 h` & `_room_lost >= 15`, ChatGPT expiry `<= 24 h` & `_room_lost >= 20` |
| `oc_allocator_compile.py:58-90` (`LANGUAGE["defaults"]`) | Look/solver defaults | `aim=0.95`, `hard_cap=1.0`, `window_watch=0.9`, `unfilled=0.9`, `wait_hours=3`, `throttle_hours=4`, `credit_hours=24`, `seat_stand_hours=6`, `dwell_minutes=45`, `kappa_line_hours=0.25`, `near_tie=0.01`, `max_lines=3`, `look_minutes=15`, `solve_seconds=600`, `unfilled_looks >= 2`, default horizon `168 h` |
| `oc_allocator_loop.py:38-42, 3125, 3722-3828, 5400, 5633, 5660-5865` | Loop operational thresholds | `SPEND_OVERLAP_SECONDS = 7200` (2 h); `SPAWN_SETTLE_SECONDS = 0.35`, `SPAWN_SETTLE_MILLISECONDS = 5`; `LookLock` `main` wait `300 s` (`0.1 s` poll); subprocess read timeouts `120 s`; `attempted_actions` `limit = 500`; `read_telemetry` `14 d` rates/demand & `7 d` reserve; `option_ratios` `seed=1, runs=200, horizon_hours=168`; `statements_read_at` stale warning `> 3600 s`; `demand_exposure` prune `14 d`; Manager notice hysteresis: `count >= 2` looks, `>= 0.05` (5%) overhead bucket margin, `2 h` (`7200 s`) recovery before clear; `undo` pin `seat_stand_hours * 3600` (6 h) |
| `oc_allocator.py` | Static solver caps & timeouts | `STANDING_SEAT_CAPS = {'kimi': 4}`, `DEFAULT_REMAINING_HOURS = 2.0`, `READ_TIMEOUT = 300.0` (used by `oc_allocator_statements._run`) |
| `allocator_actuation.py` | External command timeout | `COMMAND_TIMEOUT = 300` s (also used by `_witnessed_effect`) |
| `oc_seat_posture.py:51, 264-312, 499, 574-647` | Start-side timeouts & band ranks | `POSTURE_TIMEOUT_S = 25` s; `neon_gate_closed` IPC deadline `2.0` s; `pick_standing` band rank `{cold:0, on line:0, unknown:0, hot:1, wall:2}`; `step_down` DeepSeek band rank `{cold:0, on line:1, hot:2, unknown:3}` |
| `engine/alloc/store.py:978-1077` | Retention & reclaim bounds | `PRUNE_DIRECTIVE_SECONDS = 90 d`, `PRUNE_ACTUATION_SECONDS = 90 d` (also holds & spikes), `PRUNE_PRICE_SECONDS = 30 d` (and `alloc_artifacts.reclaim_eligible`), `PRUNE_NOTICE_SECONDS = 30 d`; `prune_step` `limit = 50`/table; `reclaim_artifacts` `limit = 32`, `budget_s = 10.0` |
| `config/standing_roles.toml` & `engine/seats/{health,clock}.py` | Standing role health timers | `grace = 65 m`, `wake every = 50 m` (`oc_allocator_agent.beat` `next_s = 3000.0`), `STALE_AFTER = 5 m` (`engine_heartbeat`), `LATE_AFTER = 10 m` (`seats_duties`) |
| `allocator_status.py:115` | Ledger connect timeout | `usage.sqlite` `?mode=ro`, `timeout = 10` s (`oc_posture.main` uses `timeout = 60` s) |

### 4.5 Environment switches and overrides

| Variable | Reader(s) | Effect |
|---|---|---|
| `OC_SEAT_POSTURE` | `oc_seat_posture.disabled()` (`:65-67`) | Values `off`/`0`/`no`/`false` disable live posture reads in `standing_seat`, `posture_lines`, `oc_seat.helper_seat`, and the `RESEARCH.explain`/`MGR_TOOL.desk_report` prose-writer branch of `oc_seat.worker_seat` |
| `OC_CLAUDE_HOST_SOCKET` | `oc_seat_posture.neon_gate_closed()` (`:498`) | Overrides default `claude_headless.client.SOCKET_PATH` for the 2 s non-blocking `health` IPC |
| `OC_ALLOCATOR_STATE` | `oc_allocator_loop.state_dir()` (`:73`), `oc_allocator_compile.state_dir()` (`:186`), `oc_allocator_cockpit.state_dir()` (`:24`), `engine/alloc/migrate.py:62` | Overrides `~/.local/state/opencode-companion/allocator` for `LookLock`, `looks/*.json`, `cockpit.txt`, and migration; **ignored by `Allocator._artifact_root()` (`store.py:410`) and `allocator_status.DEFAULT_OUT` (`:28`)** |
| `XDG_STATE_HOME` | `engine/alloc/store.py:410`, `engine/alloc/render.py:40`, `engine/alloc/migrate.py:65`, `oc_posture.py:59`, `oc_allocator_agent.py:28`, `oc_usage_api.py:33` | Base state root for `reclaim_artifacts`, mirror locks, `claude-account.json`, `neon-native-quota.json`, and legacy `allocator-agent/` |
| `OC_ALLOCATOR_COCKPIT_NODE` | `oc_allocator_statements.py:473, 493` | Fallback Workflowy handle for `publish` when `--cockpit-node` is omitted |
| `OC_USAGE_DB` | `oc_allocator_loop.py:822, 5675`, `allocator_status.py:238` | Overrides `~/.local/state/opencode-companion/usage.sqlite` for look telemetry, line-credit history, and `allocator_status` |
| `OPENCODE_SESSION_ID` | `oc_allocator_loop._look_snapshot` (`:4878`) | Fallback caller session when `engine.meta.calling_session()` raises |
| `OC_STATUS_PAGE` | `engine/seats/policy.py:292` | `OC_STATUS_PAGE=off` disables `critical_programs()` lookup against `Room.allocator_queue(class_name="critical")` |
| `OC_DELIVERY_TABLE` | `engine/seats/policy.py:148` | Overrides `config/delivery.toml` path |

### 4.6 Swallowed failures

| Location | Exception(s) caught | Silent / degraded outcome |
|---|---|---|
| `oc_allocator_statements.py:505-506` (`_run`) | `(ValueError, RuntimeError)` on `oc.sh view --running --json` | Falls back to `{}` (drops running-session conductor-model fallback silently) |
| `oc_allocator_statements.py:285, 306` (`_mirror_queue`/`_ladders`) & `oc_room.py:1743, 1747` & `engine/alloc/render.py` | `Exception` on Workflowy mirror sync | Prints warning / returns `mirror_synced: False`; SQLite commit stands |
| `oc_allocator_loop.py:5765` (`read_live` → `observe_running`) | `Exception` on `oc.sh view --running --json --no-workflowy` | Degrades to empty `seat_attribution` (`sessions: []`, `status: "partial"`); Room liveness still fail-closed |
| `oc_allocator_loop.py:5800` (`read_live` → `read_telemetry`) | `(sqlite3.Error, OSError)` on `usage.sqlite` | Proceeds with unmeasured prices + note |
| `oc_allocator_loop.py:5836` (`read_live` → OpenRouter cash) | `Exception` on `oc.sh usage_db query` | Proceeds without today's cash spend + note |
| `oc_allocator_loop.py:5850, 5864` (`read_live`) | `ModuleNotFoundError` (`allocator_actuation`, `oc_allocator_price`) | Skips running-line count / Monte Carlo `option_ratios` |
| `oc_allocator_loop.py:3002` (`_load_loop_state`) | `Exception` on `Room.open()` | Returns `initial_state()` as if first look |
| `oc_allocator_loop.py:3133, 3140` (`attempted_actions`) | `Exception` on `Room.open()` / queries | Returns `[]` (treats history as empty) |
| `oc_allocator_loop.py:4798, 4808` (`latest_record`) | `Exception` on `Room.open()` / `allocator_artifacts()` | Returns `{}` (no prior look record) |
| `oc_allocator_loop.py:4877` (`_look_snapshot`) | `Exception` on `calling_session()` | Falls back to `OPENCODE_SESSION_ID` env var |
| `oc_allocator_loop.py:5046, 5051, 5073` (`_recover_external`) | `Exception` on resolving/noticing crashed external acts | Continues look without failing |
| `oc_allocator_loop.py:5113` (`_manager_candidates`) | `Exception` reading typed notices | Returns empty candidates |
| `oc_allocator_loop.py:3810, 3872` (`flush_manager_notices`, `login_notice`) | `Exception` on `record_actuation` | Continues after send without persisting actuation row |
| `oc_allocator_loop.py:807` (`initialize_line_credit`) & `:828` (`read_priced_history`) | `(OSError, ValueError, RuntimeError)` / `sqlite3.Error` | Skips historical credit initialization |
| `oc_allocator_loop.py:5594` (`perform_look`) | `ModuleNotFoundError` on `oc_allocator_cockpit` | Falls back to `fallback_render` |
| `oc_allocator.py` (`_ledger_settings`) | `Exception` reading `subscriptions.json` | Returns `{}` |
| `oc_seat_posture.py:107-111` (`read_bands`) | `TimeoutExpired`, `(OSError, ValueError, AttributeError, TypeError)` | Returns `(None, None, reason)` — start proceeds without bands |
| `oc_seat_posture.py:121` (`_read_ladders_answer`) | `Exception` on `Room.allocator_ladders` | Returns `None` |
| `oc_seat_posture.py:330` (`standing_seat`) | `Exception` | Falls back to `default` agent |
| `oc_seat_posture.py:407` (`posture_lines`) | `Exception` | Returns `[]` (courtesy check never stops launch) |
| `oc_seat_posture.py:504` (`neon_gate_closed`) | `Exception` on host IPC | Returns `None` (treats gate as unknown/not-closed; does not block Neon) |
| `oc_posture.py:152, 158` (`read_queue_from_room`) | `Exception` | Returns `(None, source, warning)` |
| `oc_posture.py:326` (`_reader_configured`) | `subs.RegistryError` | Returns `False` |
| `oc_posture.py:352-357` (`read_logins`) | `sqlite3.OperationalError` | Re-opens `usage.sqlite` via writable `pace_report(str(db_path))` (since `build_posture` passes `read_only=False`) |
| `oc_posture.py:467` (`read_spend`) | `sqlite3.OperationalError` | Falls back to legacy `s.stamp_row` query |
| `oc_posture.py:503` (`selected_logins`) | `(OSError, ValueError, TypeError)` on `claude-account.json` | Falls back to `usage.sqlite` call-history inference |
| `oc_posture.py:589` (`read_view`) | `Exception` on `Room.sessions`/`programs` | Returns `({}, error)` |
| `oc_posture.py:915, 924, 926, 931` (`_mark_spikes_started`) | `Exception` on writable `Store.open()` / `mark_spike_started` | Continues silently without persisting spike start |
| `engine/alloc/store.py:1073` (`reclaim_artifacts`) | `OSError` unlinking an artifact file | Skips file and continues batch |
| `engine/keeper.py:678` (`_alloc_step`) | `Exception` decoding `meta_programs.records` JSON | Skips malformed row when collecting `resumed_at` |
| `oc_allocator_queue.py:380-405, 473+, 721` | Non-`ConductorRetiredError` `Exception` in `edit`, `lifecycle`, `event`, `card_done`, `_render_mirror`, `_verb_programs` | Prints warning to stderr and returns `False`/fallback |
| `oc_allocator_compile.py` (`SeatCatalog.resolve`) | `(ValueError, OSError)` | Returns unresolved seat entry |
| `oc_launch.py:865` (`seed_allocator_policy`) | `Exception` | Prints one warning, never fails launch |
| `claude_crunch.py:36, 134` | `Exception` reading `claude-crunch.json` or `Room.allocator_ladders` | Returns `{}` / `None` |
| `engine/seats/policy.py:306` (`critical_programs`) | `Exception` reading `Room.allocator_queue` | Returns `None` and sets 60 s retry backoff |

### 4.7 Running-session reads in this area

| Caller | How running sessions are read | What it does with them |
|---|---|---|
| `oc_allocator_loop.py:5755-5770` (`read_live` → `observe_running`) + `room_execution` (`:4629-4687`) | Subprocess `oc.sh view --running --json --no-workflowy` (120 s, swallowed on error) joined onto fail-closed `Room.sessions(running=True)` + `Room.programs` | Liveness comes strictly from `Room`; optional `view --running` supplies `pool`, `agent`, `model`, `seat_role`, `owner_kind`; feeds `observe()`, `perform_overhead_notices()`, `demand_exposure`, and stray `not_on_queue` rows |
| `oc_allocator_statements.py:166-185, 501-509` (`_program`, `_run`) | Subprocess `oc.sh view --running --json` (`READ_TIMEOUT=300 s`, `(ValueError, RuntimeError)` swallowed → `{}`) | Fallback source of `conductor_model` when `Room.tenures` has none, and attaches `running_sessions` to each program's statement |
| `oc_posture.py:558-590` (`read_view`) | `Room.sessions(running=True)` + `Room.programs(include_sealed=True)` (swallowed → `({}, error)`; skipped on `--no-view` / `--at`) | Positively observed live busy sessions per program (never aggregate view counts) |
| `allocator_actuation.py` (`count_lines` / `count_lines_from_running`) | Subprocess `oc.sh view --running --json --no-workflowy` (`COMMAND_TIMEOUT=300 s`) or passed `running` dict | Counts observed worker lines per program for `observe()` and stray `not_on_queue` rows |
| `engine/switchboard/admission.py` (`read`) | `oc_running.running_envelope()` → `oc_allocator_loop.room_execution` → `observe()` | Computes live observed lines/accounts for Switchboard admission preview |
| `oc_backend.busy_sessions` (via `oc_seat.worker_seat` prose-writer probe & Claude starts) | Claude host live busy sessions | Drawn in `docs/architecture/opc-claude-seats.md` (not redrawn here) |
