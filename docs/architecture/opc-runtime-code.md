# How landed code reaches running processes

**Beacon tag:** `opc-runtime-code`

**Scope:** Git publication routes, published-source selection and lock-free materialization
under `/var/lib/opencode-companion/runtime`, stable canonical entry adapters, the one shared
shell prelude, structured resident identity registers, the command receipt channel, OpenCode's
directory plugin package, commit-addressed Manager App assets, commit-addressed root-installed
watchers, and the independent Windows NEXUS daemon.

Every normal production load selects published `refs/remotes/origin/main` by construction
rather than primary-checkout or worktree working files. Publication, selection, installation
and activation remain four distinct acts, and every resident process attests its actual
startup source on its own health, status or RPC surface.

```mermaid
flowchart TB
    subgraph Publication["Publication remains ordinary Git"]
        W["Development worktrees"]
        P["Primary checkout<br/>development, Cartographer and existing live data"]
        G["GitHub companion refs/heads/main"]
        O["Shared origin/main tracking ref"]
        W -->|"primary-first or remote-first push"| G
        P -->|"push"| G
        G -->|"fetch on activation; local pushes also update tracking"| O
    end

    E["Stable production entry adapters<br/>scripts/_published_source_prelude.sh (all 16 wrappers) → source_entry.sh<br/>(--prepare for one-time store setup)"]
    M["Published-source module scripts/published_source.py<br/>lock-free hard-linked blob pool; cache hit execs directly"]
    C["Companion commit C<br/>/var/lib/opencode-companion/runtime/opencode-companion/C<br/>hard-linked files plus .published-source.json"]
    W -.->|"invoking a worktree entry still selects origin/main"| E
    P --> E
    E --> M
    O --> M
    M --> C

    D["Existing mutable live data<br/>scripts/.oc_config.json, packages/, ~/.local/state, ~/.config"]
    P -->|"declared ignored data links only"| D
    C -.->|"runtime state, never executable selection"| D

    H["Claude restart lifecycle<br/>recipe binds C; host health and receipt attest C"]
    A["Manager App Python C<br/>/api/pane-quiet attests C and N"]
    X["Payload proxy successor C<br/>GET /_proxy/status attests C; drainers retain prior source"]
    K["Engine keeper, oc-phone-links, memory-cap-watch and timers<br/>execute bound C roots; units keep stable canonical paths"]
    I["OpenCode probe and installer<br/>renders agents in memory; zero tracked source writes"]
    T["Self-contained root installs under commits/C/<br/>oc-tripwire unit and oc-memory-cap shell alias symlinks"]
    C --> H
    C --> A
    C --> X
    C --> K
    C --> I
    C --> T

    OC["Separately installed OpenCode binary"]
    B["Native directory plugin package C/plugins<br/>registers opencode-companion.source/status RPC; no copied TS files"]
    Q["Installed opencode.json, agents/*.md, ~/AGENTS.md,<br/>managed quick-worker/AGENTS.md; opencode.json names C/plugins;<br/>/api/agent exposes live prompts"]
    I --> B
    I --> Q
    OC --> B
    Q --> OC

    N["NEXUS origin/main tracking ref"]
    NR["Published NEXUS renderer N (workflowy-glimpse-cache only)<br/>/var/lib/opencode-companion/runtime/workflowy-nexus-mcp-tools/N"]
    N --> M
    M --> NR
    NR --> A
    A --> V["Browser assets at /src/companion/C/... and /src/nexus/N/...<br/>a pruned commit on main's history is materialized again; any other is 404"]

    NG["GitHub NEXUS refs/heads/main"]
    ND["Existing Windows NEXUS daemon deployment D<br/>unchanged; independent package_commit"]
    NG --> ND
    NG -->|"fetch on App restart"| N
    ND -.->|"independent daemon identity; untouched by this fix"| A
```

## Publication and source selection are decoupled by construction

- **Ordinary Git publication:** both primary-first (`merge` in primary then `push`) and
  remote-first (`push HEAD:main` from a linked worktree, or a GitHub-side merge) publish
  to GitHub `refs/heads/main`. Primary checkout fast-forward remains ordinary development
  and Cartographer hygiene, never a precondition for a production restart to load new code.
- **One published-source store:** `scripts/published_source.py` resolves only the fixed
  canonical clone's `refs/remotes/origin/main` (companion or NEXUS), never `HEAD`, local
  `main`, a worktree branch, or dirty working files. Commits materialize lock-free via a
  hard-linked content-addressed `blobs/` pool and atomic `os.rename`, writing one
  `.published-source.json` manifest (`schema: 1`) per commit namespace. Each manifest also
  carries an explicit `"mode": "published" | "checkout_local"`; a pre-existing schema-1
  manifest without the key reads as `published` (so live materialized trees and the running
  `oc-engine.service` are never stranded), while an unknown `mode`, an unknown `schema`, or
  corrupt JSON fails closed with `SourceError`. NEXUS snapshots extract strictly the
  `workflowy-glimpse-cache` subtree.
- **Stable entry adapters (`scripts/source_entry.sh`):** every production shell wrapper
  and systemd unit keeps its stable canonical checkout path (`stable_entry`). All 16 shell
  launchers source the one `scripts/_published_source_prelude.sh`, declaring
  `OPC_PRELUDE_SCRIPT`, `OPC_PRELUDE_REFRESH`, `OPC_PRELUDE_SKIP` and the optional
  `OPC_PRELUDE_EXTRA_REFRESH_REPO` before it; the prelude makes the in-place-versus-rebind
  decision in one place. When invoked outside a bound snapshot, the prelude delegates to
  `source_entry.sh` (scrubbing `PYTHONPATH` and `AGY_SCRIPTS`, refreshing `origin main` on
  activation triggers, and materializing cold misses via
  `git show <C>:scripts/published_source.py`).
  One-time user-owned store setup runs via `scripts/source_entry.sh --prepare` before any
  Git lookup or materialization.
- **Declared mutable live-data links:** companion snapshots link only the two gitignored
  runtime-state paths (`scripts/.oc_config.json` and `packages/`) back to the canonical
  checkout so consecutive commits share live counters, seatbase maps, locks and caches
  without reading executable code from the checkout.
- **Source-writing tools:** `scripts/oc_pocock.py` (`adopt`) runs from its bound snapshot
  while targeting the canonical development checkout via `stable_entry`. Developer test
  runner `scripts/run_tests.sh` and `restart_oc_server.sh --check` remain checkout-local.

## Loading interfaces and their live source readback

| Interface | Selection & refresh policy | Live source readback & continuity |
|---|---|---|
| `scripts/source_entry.sh --prepare` | Creates user-owned `/var/lib/opencode-companion/runtime` and `blobs/` before any Git lookup | Idempotent directory ownership (`0755`); zero runtime `sudo` afterwards |
| `oc.sh claude_restart` / `claude_restart.sh` | Refreshes companion `origin/main` on physical restart; binds `recipe['target_source']` once before any stop (`--status`/`--operations`/`--recover` stay local) | `Host.__init__`, `host-start-receipt.json` and `health` attest `source`; `service_evidence` rejects missing or mismatched commits; `--recover` materializes recorded target commit; warm adoption preserves native `launch.json` snapshots |
| `claude_host.sh`, `oc_seat.sh`, `oc_measure.sh`, `oc_self_resume.sh`, `oc_map_refresh.sh`, `start_after_reboot.sh` | Local `origin/main` (zero per-tick network coupling); seat/measure/self-resume/map wrappers keep canonical checkout cwd while execing absolute bound `$_BOUND_SCRIPTS/oc_*.py` | `start_after_reboot.sh` calls canonical NEXUS `Start-WorkflowyNexusDaemon.ps1`; `seat_prompt.py` emits canonical `stable_entry` paths |
| `transcription-pane/start.sh restart` | Refreshes both companion (`C`) and NEXUS (`N`) `origin/main` before quiet wait or stop; passes `--nexus-commit N`. Required for server-executing Python changes (and any browser/NEXUS change paired with them) and to fetch GitHub-side merges; pure browser-only companion changes (`transcription-pane/static/*`, shared watcher JS, Help content) and local NEXUS renderer updates go live on reload without restarting the server | `GET /api/pane-quiet` attests startup `companion_source` (`C0`) and `nexus_source` (`N0`) plus additive `page_source` (`served_*`, `latest_*`, `restart_required`, `changed_server_files`); `pane_quiet.py --expect-companion --expect-nexus` verifies startup commits; HTML routes select newest compatible `(C1, N1)` or hold paired `(C0, N0)` with a compact expandable amber title-bar notice (`page-source.js`); retained tabs fetch commit-addressed assets immutably (a pruned commit on `main`'s history is materialized again; any other is 404). The wrapper verifies `pane.registration.json` (`service-runtime/1`: pid + start_ticks + boot_id + commit/mode) through `scripts/proc_witness.py`, keeping `.pid` compatibility |
| `restart_oc_server.sh` (`--activate`, `--warm`, guarded) & `oc_upgrade.sh` (real upgrade / `--rollback`) | Refreshes companion `origin/main` (`--check` stays checkout-local with zero tracked writes; `oc_upgrade.sh --check` stays local); renders the OpenCode agents in memory through `agent_catalog`; removes the 11 legacy copied companion plugins; configures `<C>/plugins` directory package in `opencode.json` | Throwaway probe and live activation/replacement verify `POST /api/rpc/opencode-companion.source/status` (all 12 plugins, including the retired-Conductor guard, `plugin_dir`, `companion_source.commit`, plus honest `mcp_fetch_wrapper_source` lag reporting) |
| `proxy/oc_payload_proxy.sh restart` | Refreshes companion `origin/main` before SO_REUSEPORT handoff; cross-commit `owned()` recognizes prior commit and legacy paths | `GET http://127.0.0.1:4097/_proxy/status` attests successor `source.commit`; draining predecessors retain their startup source. The wrapper verifies `proxy.registration.json` (`service-runtime/1`) through `scripts/proc_witness.py` for liveness and keeps its explicit socket-inode check, instead of `ss -ltnp` / `awk` PID scraping |
| `oc.sh engine restart` & keeper (`oc-engine.service`) | Refreshes companion `origin/main` before capture and `systemctl restart`; all 13 systemd unit generators emit canonical `stable_entry` `oc.sh` | Keeper heartbeat `steps` JSON and `oc.sh engine status --json` report `source` cross-checked against `/proc/<MainPID>/cmdline` |
| `oc-phone-links.service` & `oc_memory_cap` (`--install` / watch) | `oc-phone-links.service` launches via `source_entry.sh --python-isolated`; `oc.sh memory_cap --install` refreshes `origin/main` and installs `/usr/local/lib/oc-memory-cap/commits/<C>/memory_cap_exec.py` with atomic relative shell alias symlinks | `/proc/<MainPID>/cmdline` carries `<C>` directly; `oc.sh memory_cap --status` reports watcher cmdline commit and `readlink` shim commit |
| `oc.sh tripwire install` & `oc-tripwire.service` | Refreshes `origin/main` and installs self-contained `/usr/local/lib/oc-tripwire/commits/<C>/oc_tripwire.py` (updating unit `ExecStart`, `sentinels.toml` `trip_script`, and Windows `.ps1`, deleting legacy unversioned script) | `watch()` stays 100% self-contained without `published_source` imports; `oc.sh tripwire status` reports live cmdline commit and Windows `.ps1` SHA-256 |
| Windows NEXUS daemon | Unchanged `deploy/<sha>/venv` + `selected.json` deployment | Independent `system.ping` `package_commit`; untouched by companion restarts |

## Structured resident identity and the command receipt channel

Two cross-cutting seams carry identity and outcomes between shells, resident processes and
Python: `service-runtime/1` registration files verified by `scripts/proc_witness.py`, and
Contract C v2 receipts written to a caller-owned file.

- **`service-runtime/1` registers:** `scripts/proc_witness.py` owns the one zombie- and
  PID-reuse-aware reader (`boot_id()`, `proc_witness(pid)`, `witness_matches(recorded)`) and
  adds `write --file PATH --service NAME --pid PID [--port] [--commit] [--mode]`,
  `verify --file PATH [--json]` (exit `0` only for a live, non-zombie process with the same
  `boot_id` and `start_ticks`; `1` dead/reused/missing; `2` corrupt) and
  `pid-cpu --pid PID [--json]`. The payload proxy writes `proxy.registration.json` and the
  Manager App writes `pane.registration.json` from the same schema — `pid`, `start_ticks`,
  `boot_id`, `commit`, `mode`, per-process `port`, `started_at` — so PID reuse, a zombie, or a
  `/proc/<pid>/stat` `comm` carrying spaces or parentheses can no longer read as alive. The
  App keeps its `.pid` file for compatibility; the register is the liveness authority.
- **Contract C v2 receipts:** `oc.sh`, `oc_seat.sh` and `restart_oc_server.sh` extract
  `--receipt-file PATH` (or `--receipt-file=PATH`) after the shared prelude and pair
  `OC_RECEIPT_FILE` with `OC_RECEIPT_PID=$$` before `exec`, unsetting both when omitted.
  The missing-venv child branch in `oc.sh` re-pairs with `$BASHPID` in its exec subshell.
  `emit_receipt` resolves that pair per call, ignoring a foreign PID without mutating the
  environment; a direct Python child such as `oc_quick → oc_launch` therefore retains its
  stdout receipt instead of overwriting the parent's file. Explicit `receipt_file` wins.
  The separate `oc_upgrade.sh` path passes its destination explicitly.
  `emit_receipt` writes one compact schema-2 receipt — the same
  15 `FIELDS`, `"schema_version": 2` — atomically beside the caller's path (one complete temp
  file in that folder, one `os.replace`; the destination is wholly old or wholly new) and
  prints nothing to stdout. Without an owned file the v1 stdout channel is unchanged (`"receipt": 1`,
  no `schema_version`) for callers that have not migrated. `read_receipt_file` is authoritative:
  an absent file is `None` and corrupt or non-v2 JSON raises `ValueError`; never a prose or
  last-line fallback. The Ops callers `oc_archive_schedule`, `oc_optimizer` (seat start),
  `oc_restart` and `oc_upgrade_watch` read that file instead of `split_receipt`.

```mermaid
flowchart LR
    L["oc.sh · oc_seat.sh · restart_oc_server.sh<br/>extract --receipt-file PATH after the shared prelude"] --> E["export OC_RECEIPT_FILE + OC_RECEIPT_PID=$$<br/>unset both when omitted · child exec uses BASHPID"]
    E --> P["oc_*.py emit_receipt(...)<br/>stateless process-local custody"]
    P -->|"owned or explicit file"| F[("caller-owned receipt file<br/>schema_version 2 · one atomic os.replace<br/>zero stdout pollution")]
    P -->|"no file or foreign PID"| S["v1 stdout line<br/>receipt: 1 · no schema_version"]
    F --> R["oc_archive_schedule · oc_optimizer · oc_restart · oc_upgrade_watch<br/>read_receipt_file: absent None · corrupt ValueError"]
```

## Use-time file reads in resident services (newest published snapshot)

**Deliberate amendment to published-source spec `[ap:3J3E9E]` Invariant 4 (*"Total root locality"*):**
Previously, Invariant 4 pinned every committed config, prompt, and browser asset served by a
resident process to its startup snapshot `C0` / `N0`. Per Dan's ruling (Manager-Session-376,
`[ap:EW9074]`):

- **Loaded code and code-/schema-coupled tables stay startup-pinned to `C0`** (requiring a service restart).
- **Uncoupled use-time files follow the newest locally published `refs/remotes/origin/main`
  materialized snapshot (`C1` / `N1`)** through one shared helper in `scripts/published_source.py`
  (`SourceStore.latest_published(repository)` and single-parameter `latest_published_root(origin)`),
  never falling back to the primary checkout or a worktree (dirty or clean).
- **Immutable commit-addressed URLs (`/src/companion/<C>/`, `/src/nexus/<N>/`) and honest
  startup-vs-served readback remain intact:** `GET /api/pane-quiet` keeps startup `companion_source`
  (`C0`) and `nexus_source` (`N0`) unchanged and exposes additive `page_source`.
- **Old-server / new-page rule:** `Handler._page_source_plan` compares the running server's exact
  server-executing Python closure (`transcription-pane/*.py` in `C0`/`C1` plus transitive static AST
  imports under `scripts/**/*.py` reachable from `C0/transcription-pane/*.py` plus loaded
  `sys.modules` under `C0`). When unchanged, HTML routes serve `(C1, N1)` with no notice. When
  changed and neither companion browser assets nor NEXUS `workflowy-glimpse-cache/**` changed, HTML
  routes hold `(C0, N0)` with no notice. When changed and either companion browser assets or NEXUS
  renderer assets also changed, HTML routes hold **both** companion and NEXUS at startup pair
  `(C0, N0)` (never mixing `C0` with `N1`) and stamp `<meta>` restart-notice tags rendered by
  `transcription-pane/static/page-source.js` (compact amber toggle right of `#pane-toggles` on
  desktop, mounted through the shared `transcription-pane/static/titlebar-item.js`;
  `.claude-login-warning[data-login-mode="app-restart"]` inside `#m-warning-list` on `/m`;
  never a banner and zero duplicate notices in iframes).
- **Iframe generation coherence and interim states:** post-activation pages pass `?_c=<40-hex>&_n=<40-hex>`
  on embedded iframes via `opcSource.frameUrl(url)` (`app.js`, `m.js`, `sessions.js`, `tokens-open.js`,
  `view-frame.js`, `standing-agents.js`); `Handler._page_source_plan` honors already-materialized,
  server-compatible pins with zero Git materialization and cleanly ignores invalid, unmaterialized,
  or incompatible pins (HTTP 200). Pre-activation tabs retained across activation (no `frameUrl`) or
  post-activation tabs retained across a server-incompatible restart can temporarily mix parent and
  newly lazy-loaded iframe generations until one top-level reload realigns them.

```mermaid
flowchart TB
    O["Local refs/remotes/origin/main<br/>companion C1 · NEXUS N1<br/>(updated by local pushes & --refresh activations;<br/>zero per-request git fetch, zero timer)"]
    HLP["One use-time helper: scripts/published_source.py<br/>SourceStore.latest_published() & latest_published_root(origin)<br/>shared _resolve_origin_main (loose ref -> packed-refs -> rev-parse)<br/>ref-keyed bounded cache; adopts materialized store or materializes lock-free; zero checkout fallback"]
    S0["Startup-bound snapshot C0 (loaded code & coupled tables)<br/>/var/lib/opencode-companion/runtime/opencode-companion/C0"]
    S1["Newest materialized snapshot C1<br/>/var/lib/opencode-companion/runtime/opencode-companion/C1"]
    N1["Newest materialized NEXUS N1<br/>/var/lib/opencode-companion/runtime/workflowy-nexus-mcp-tools/N1"]

    O --> HLP
    HLP --> S1 & N1

    subgraph App["Manager App (transcription-pane/server.py :9911)"]
        AStart["main(): pins startup httpd.companion_source=C0<br/>httpd.nexus_source=N0, httpd.source_store"]
        APlan["Handler._dispatch -> _page_source_plan (HTML_ROUTE_MAP)<br/>compares server Python closure (transcription-pane/*.py + transitive scripts/**/*.py + sys.modules) C0 vs C1<br/>unchanged -> serve (C1, N1) | server+UI/NEXUS changed -> hold (C0, N0) + meta notice<br/>honors materialized compatible ?_c=&_n= for post-activation iframe coherence"]
        ANotice["page-source.js → titlebar-item.js (desktop title bar / /m warning stack)<br/>compact amber restart notice on meta mismatch; frameUrl() pins iframes"]
        AAsset["_companion_asset_file & _nexus_md_file<br/>_resolve_commit_root: a pruned commit on main's history is materialized again; any other is 404"]
        AQuiet["/api/pane-quiet: reports startup C0/N0 + additive page_source"]
        APinnedApp["Pinned to C0: in-process manager.py (+ New Manager)<br/>& child CLI bridges"]
    end

    subgraph Engine["Engine Keeper (oc-engine.service) & Memory/Engine Seats"]
        EStart["oc_engine.main(): SourceKeeper pins C0"]
        EBatch["batch._offer -> offer_wrapper -> batch._desk<br/>LAUNCHER = stable_entry('scripts/oc.sh', origin=__file__)<br/>re-enters source_entry.sh -> C1 oc_desk.py"]
        ESeats["Use-time readers via latest_published_root(__file__):<br/>memory.seats.start_seat (desk, proxy, claim-writer, engine-daily)<br/>memory.claims._start_run (claim-extract.md)<br/>oc_optimizer.fleet_prompt (fleet-optimizer.md)<br/>memory.config.load (config/memory.json)<br/>claude_crunch.policy (config/claude-crunch.json: a crunch's memory seats, sealed calls, Desk report pause; absent since 8cd82b088)"]
        ETables["Pinned to C0: schema-coupled engine TOMLs/JSON<br/>& non-Desk executable child spawns"]
    end

    subgraph HostProxy["Claude Host, Payload Proxy, OpenCode Plugins & Watchers (code & coupled config pinned)"]
        HPinned["Pinned to C0: launch.py (settings/roles), delete_guard.py & delete-guard.ts<br/>(live mode.json external; no asyncio-loop I/O), root_search.py (_ENV),<br/>allocator_providers.py / transport_routes.py (lru_cache) &<br/>companion-schema.ts (JSON configs), seat_prompt.py (CLI enters C1),<br/>managed quick-worker/AGENTS.md (composer-staged)"]
        Zero["External live state only: oc-phone-links · oc-memory-cap · oc-tripwire"]
    end

    S0 --> AStart & EStart & HPinned
    AStart --> APlan & AAsset & AQuiet & APinnedApp
    HLP --> APlan & ESeats
    S1 -->|"browser-only reload (C1, N1)"| APlan
    S0 -->|"server+UI/NEXUS mismatch (C0, N0 + notice)"| APlan
    N1 -->|"when server closure unchanged"| APlan
    APlan --> ANotice
    APlan -->|"rewritten /src/companion/C & /src/nexus/N"| AAsset
    EStart --> EBatch & ETables
    EBatch -->|"canonical oc.sh -> C1"| ESeats
    S1 --> ESeats
```

| Resident service / caller | Snapshot file(s) read | Owning symbol / path | Disposition | Mechanism / reason |
|---|---|---|---|---|
| **Manager App** (`server.py`) | `transcription-pane/static/{index,m,m-programs,sessions,tokens,glimpse}.html` | `Handler._dispatch` via `_page_source_plan` | **Covered** | Resolves `(C1, N1)` via `source_store.latest_published`; serves `(C1, N1)` when running `C0`'s server-executing Python closure is unchanged, or holds paired `(C0, N0)` with `<meta>` notice when server and browser/NEXUS assets both changed; honors compatible materialized `?_c=&_n=` iframe pins |
| **Manager App** (`server.py`) | `transcription-pane/static/*` (incl. `help-content.js`, `page-source.js`, CSS/JS, `dictation-worklet.js`, `m.webmanifest`) & shared watcher JS (`tool-record-text.js`, `tool-preview-core.js`) | `Handler._companion_asset_file` via `_resolve_commit_root` | **Covered** | Follows HTML's stamped `/src/companion/<C>/` commit; `_resolve_commit_root` serves materialized commits immutably and rematerializes pruned commits on local `origin/main`'s history (404 otherwise) |
| **Manager App** (`server.py`) | `workflowy-glimpse-cache/*` (allowlisted `NEXUS_MD_FILES` + `katex/fonts/*`) | `Handler._nexus_md_file` via `_resolve_commit_root` | **Covered** | Follows HTML's stamped `/src/nexus/<N>/` commit from `latest_published("workflowy-nexus-mcp-tools")`, paired with companion on server mismatch (`_resolve_commit_root` rematerializes pruned `origin/main` commits; `NEXUS_MD_FILES` allowlist stays in `server.py`, so adding an allowlist entry triggers the server-closure gate) |
| **Engine keeper → Desk offer** | `scripts/oc.sh` → `oc_desk.py` | `scripts/engine/seats/batch.py::LAUNCHER` (`_desk`) | **Covered** | Uses `published_source.stable_entry("scripts/oc.sh", origin=__file__)` so detached Desk offers re-enter `source_entry.sh` → newest local `origin/main` (`C1`) |
| **Memory / Engine seats** | `agents/memory/<kind>.md` (`desk`, `proxy`, `claim-writer`, `engine-daily`) | `scripts/memory/seats.py::start_seat` | **Covered** | Resolves via `published_source.latest_published_root(__file__)` when `repo_root` is omitted |
| **Claim writer** | `agents/memory/claim-extract.md` | `scripts/memory/claims.py::_start_run` | **Covered** | Resolves via `published_source.latest_published_root(__file__)` (honoring test-monkeypatched `REPO`) |
| **Fleet optimizer** | `agents/memory/fleet-optimizer.md` | `scripts/oc_optimizer.py::fleet_prompt` | **Covered** | Resolves via `published_source.latest_published_root(__file__)` (honoring test-monkeypatched `FLEET_DOCTRINE`) |
| **Memory defaults** | `config/memory.json` (under `~/.config/opencode-companion/memory.json`) | `scripts/memory/config.py::load` | **Covered** | Resolves via `published_source.latest_published_root(__file__)` (honoring explicit `path` or monkeypatched `DEFAULT_FILE`) |
| **A crunch's standing-seat switches** | `config/claude-crunch.json` (memory seats, sealed-call choices and the automatic Desk report pause; its `seat_ladders` key is retired and ignored, the boom's crunch ladders being `crunch_overlay:boom` rows in `engine.sqlite3`) | `scripts/claude_crunch.py::policy` / `sealed_model`, memory config, boom model owners and `note_writer` | **Covered** | Resolves via `published_source.latest_published_root(__file__)`; deleting temporary choices restores the ordinary defaults. The first crunch's file was retired on 2026-12-13 (`8cd82b088`): no file is an empty policy. Loaded Python still needs its component restart; CLI starts enter the newest published tree. |
| **Manager App (`+ New Manager`) & CLI** | `agents/prompts/manager.md` + runtime overlays via `config/prompt_slots.toml` (`claude_manager` / `agy_manager` / `opencode_manager*`) | `claude_headless.manager.compose_manager_prompt` / `compose_agy_manager_prompt`; `agent_catalog.render_opencode_agent_md` | **Pinned (`C0`)** | Declared slot actions replace the old exact-anchor English rewrites; doctrine, overlays and the thin composer callers co-change (CLI `oc.sh` launches already enter `C1`). See [opc-agents-prompts.md](opc-agents-prompts.md). |
| **CLI seat launchers** | `agents/prompts/**` via `config/prompt_slots.toml` (`claude_quick_worker` / `claude_cast_worker` / `claude_conductor`) | `claude_headless.seat_prompt` (`prompt_composer.compose`) | **Pinned (`C0`)** | Declared slot actions replace the old exact-anchor override code; fresh CLI runs (`oc.sh`/`oc_seat.sh`) already start on newest local `origin/main` via `source_entry.sh`. See [opc-agents-prompts.md](opc-agents-prompts.md). |
| **Claude host** (`claude_host.py`) | `config/claude-headless-settings.json`, `config/claude-headless-roles.json` (fresh launches only) | `launch.py::_profile_bytes`, `launch.py::role_policy` | **Pinned (`C0`)** | Strict code/schema coupling to `ENVELOPE_REVIEWED_PROFILE_KEYS` and exact 3-field `role_policy` set (resume/fork reuse recorded `<run_dir>` bytes) |
| **Claude host & OpenCode plugin** | `config/delete-guard.json` | `delete_guard.py::settings`, `plugins/delete-guard.ts::readMode` | **Pinned (`C0`)** | Live `mode` (`off`/`shadow`/`enforce`) is already external in `~/.local/state/opencode-companion/delete-guard/mode.json`; avoids cold materialization on the Claude host `asyncio` loop and avoids duplicating `published_source` in TypeScript |
| **Claude host** (`claude_host.py`) | `config/claude-headless-root-search.json` | `root_search.py::configured_roots` | **Pinned (`C0`)** | Process-lifetime `_ENV` singleton invoked on every Bash/Grep/Glob on the host `asyncio` loop |
| **Engine keeper** (`oc-engine`) | `config/delivery.toml`, `standing_roles.toml`, `switchboard_rules.toml`, `record_kinds.toml`, `conductor_loads.json` | `policy.load`, `roles.load`, `rules.load`, `kinds.load_kinds`, `conductor_forks` | **Pinned (`C0`)** | Strict closed-vocabulary validation against in-memory Python enums/grammar (`policy.load` forbids a table newer than running code) |
| **Payload proxy** (`:4097`) | `config/allocator-providers.json`, `config/transport_routes.json`, `config/proxy_wire_contract.json`, plugin JSON configs (`companion-schema.ts`), optional `proxy/features.json` | `allocator_providers.load_provider_data`, `transport_routes.load_routes`, `oc_payload_proxy.py`, `plugins/companion-schema.ts` | **Pinned (`C0`)** | `@lru_cache`d / import-time; strict `_validate` (`allocator-providers/2`, `transport-routes/1`, `proxy-wire-contract/1`, and the plugin schemas); optional local `proxy/features.json` warns on stderr and falls back on malformed/unknown/retired keys (never aborts `:4097` startup) — retiring the `allocator-providers/1` pairing with hardcoded `ROUTES` and `RETRY_DEFAULTS` |
| **App bridges & non-Desk keeper spawns** | Child `oc.sh`, `oc_seat.sh`, `oc_usage.py` | `boom_bridge`, `backup_status`, `standing_agents`, `desk_history`, `seal_queue`, `pane_telemetry`, `claude_accounts`, `keeper.py::LAUNCHER`, `actions.py::SEAT_SH`, `handover.py`, `return_actions.py`, `conductor_forks.py` | **Pinned (`C0`)** | Executable code boundaries, not use-time data files |
| **Phone links / Memory cap / Tripwire & external live files** | External state (`nexus-data`, `oc-scratch`, SQLite, `sentinels.toml`) | `phone_links_server`, `oc_memory_cap`, `oc_tripwire` | **External (N/A)** | Zero companion-repository snapshot data reads at use time; already live external state/files |
| **Managed quick-worker doctrine** | `~/.local/share/opencode-companion/quick-worker/AGENTS.md` (composed from `agents/prompts/quick_worker_doctrine.md`) | `opencode_server.install_files` via `prompt_composer.compose('opencode_quick_doctrine')` | **Pinned (`C0`)** | Staged by the running tree; OpenCode quick workers require the installed copy, while Claude and Neon compose the tracked doctrine directly. Never the external quick-worker repository. See [opc-agents-prompts.md](opc-agents-prompts.md). |

## What the runtime store keeps, what pins a tree, and what removes one

```mermaid
flowchart LR
    Mat["SourceStore.materialize<br/>a vanished blob is fetched again, once"]
    Res["every resolver sets the tree's manifest time before it returns a root:<br/>materialize, materialized_root, select_published, latest_published"]
    subgraph Store["/var/lib/opencode-companion/runtime"]
        Blobs[("blobs/")]
        Tree[("‹repository›/‹commit›/")]
        Pruning[(".pruning-‹commit›-‹pid›/ and .staging-…")]
    end
    subgraph Holds["What keeps a tree"]
        Stamp["resolved within 24 hours: its manifest time"]
        Proc["a live process: its command line or its working folder names the tree"]
        OCfg["opencode.json: ‹commit›/plugins"]
    end
    subgraph Heals["What makes one again on a miss"]
        Entry["every oc.sh call and unit tick"]
        Resume["a Claude resume or fork:<br/>mcp.json names the running host's tree"]
        App["the App: a tab's asset of a pruned commit on main's history"]
        Recipe["a restart recipe's target"]
    end
    Gate{"the host advertises context_tool_rebind<br/>and the App's loaded commit holds S11.4?"}
    Prune["SourceStore.prune, daily, in oc-census.service<br/>one rename; the manifest time read again on the renamed folder;<br/>then delete, or rename back; blobs with one link, a day old"]
    Rec[("runtime-prune/status.json, read as runtime:prune")]
    Mat --> Blobs
    Mat --> Tree
    Res --> Tree
    Tree --> Stamp
    Tree --> Proc
    Tree --> OCfg
    Holds -->|"kept"| Prune
    Gate -->|"not yet: nothing removed, waiting: host or app"| Rec
    Gate -->|"yes, and latched"| Prune
    Prune -->|"every other tree"| Pruning
    Prune --> Rec
    Heals --> Mat
```

- **One tree per published commit that anything loads, bounded daily by `SourceStore.prune`.**
  Every `oc.sh` call and every unit tick resolves local `origin/main` and materializes it on a
  miss, and every resolver (`materialize`, `materialized_root`, `select_published`,
  `latest_published`) stamps the tree's `.published-source.json` manifest mtime to now before
  returning a root.
- **A tree's tracked files cost directory entries only;** its bytes live in the shared `blobs/`
  pool, while each tree owns its own Python `__pycache__/*.pyc` bytecode. `SourceStore.prune`
  runs daily in `oc-census.service` (`oc.sh source prune --worktrees`, non-blocking `flock` on
  `runtime/.prune.lock`), keeping every tree resolved within 24 hours, every companion or NEXUS
  tree named in any live process's `/proc/<pid>/cmdline` or `cwd` (this user), and the tree
  named in `~/.config/opencode/opencode.json`'s `plugins`.
- **Partner-gated before first prune:** `SourceStore.prune` removes no published tree until the
  Claude host's `health.implemented` advertises `context_tool_rebind` (S11.3, so Claude resumes
  and forks rebind `mcp.json` to the running host's tree) AND the Manager App's
  `/api/pane-quiet` `companion_source.commit` contains S11.4 commit `1d0394b2` (so retained
  tabs rematerialize pruned `origin/main` commits on demand). Until both are observed it
  records `waiting: "host"` / `"app"` / `"host,app"` in `runtime-prune/status.json`; once both
  are seen, readiness latches.
- **Race-safe removal and blob retry:** Every unkept tree is renamed to
  `.pruning-<commit>-<pid>`, its manifest mtime is re-read on the renamed inode (renamed back
  if a concurrent resolver touched it unless a fresh materialization took its name), and only
  otherwise deleted; dead-PID `.pruning-`/`.staging-` folders older than 1 hour are reaped;
  single-link (`st_nlink == 1`) blobs with `ctime` > 24 hours are pruned last. In
  `SourceStore.materialize` (S11.2), a `FileNotFoundError` on `os.link` refetches that blob
  from Git and retries once.
- **Census coverage:** `store:runtime-source` runs with its own 2,000,000-entry walk ceiling
  (4 GB windowed line, judged a week after S11), paired with status line `runtime:prune`
  reading `~/.local/state/opencode-companion/runtime-prune/status.json`.
- **Root installs** keep one folder per installed commit under
  `/usr/local/lib/oc-tripwire/commits/` and `/usr/local/lib/oc-memory-cap/commits/`. They
  grow only at an install, and nothing removes an old one.

## Which Python runs it

```mermaid
flowchart TD
    Call["bash …/scripts/oc.sh ‹name› …"]
    Entry["source_entry.sh binds the published tree"]
    Fast{"oc.sh: on the fast list?"}
    Sys["python3, the system's (or $OC_PY)"]
    Sel["_oc_wsl_env.sh, the one selector:<br/>$OC_PY, then the real path the venv link names, then python3"]
    Venv["~/.local/share/opencode-companion/venv, a link to venvs/‹hash of the requirements file›/, on ext4<br/>each build its own folder, published by replacing the link;<br/>built by oc.sh venv build from scripts/requirements-runtime.txt"]
    Run["exec ‹python› -X utf8 ‹tree›/scripts/oc_‹name›.py"]
    Child["children take sys.executable"]
    Call --> Entry --> Fast
    Fast -->|"yes"| Sys --> Run
    Fast -->|"wfsize, mem search"| Sel
    Fast -->|"no"| Sel --> Venv --> Run
    Run --> Child
```

| Who names the companion venv | How |
|---|---|
| `scripts/_oc_wsl_env.sh` | the one place that names `~/.local/share/opencode-companion/venv`: `$OC_PY`, then the real path the `venv` link names, then `python3`; sourced by `oc.sh` (every command off the fast list, plus `wfsize` and `mem search`), `oc_seat.sh`, `oc_measure.sh`, `oc_map_refresh.sh`, `oc_self_resume.sh`, and `replay_box/box.sh` |

- **No unit names the venv.** Every unit that can reach it runs the canonical
  `oc.sh ‹name›` and reaches it exactly when its command is off the fast list: the keeper
  (`engine run`), the engine's check and daily pass, the export, History's capture and
  sweep, the memory ingest and claims, the census, the archive, the optimizer, the base
  warmer, strands and the upgrade watch. The backups, vitals, `venv` and the memory-cap
  watcher run `oc.sh` commands on the fast list, so the system `python3`. Two units do not
  go through `oc.sh` and cannot reach the venv: `oc-tripwire.service` names
  `/usr/bin/python3 -I` on its installed copy, and `oc-phone-links.service` runs
  `source_entry.sh --python-isolated`, which starts `/usr/bin/python3 -I`.
- **Not on the venv at all:** the Claude host (`claude_host.sh` runs `python3`; the host is
  standard-library only, and its context tool and reviewers take its `sys.executable`), the
  payload proxy, the Manager App server, `oc-phone-links` and the two root installs
  (`/usr/bin/python3 -I`).
- **One companion venv on ext4, immutable per build.** `oc.sh venv build`
  (`scripts/oc_venv.py`, on the fast list so it runs on system `python3` with no venv
  present) builds `~/.local/share/opencode-companion/venvs/‹hash›/` directly at its final
  path from `scripts/requirements-runtime.txt` under a build lock, writes its `complete`
  mark last, atomically replaces `~/.local/share/opencode-companion/venv`, keeps the
  current and one previous folder, and removes older folders only when no live process
  names them. `scripts/requirements-test.txt` pulls `-r requirements-runtime.txt` plus the
  test tools so `test-venv` runs the exact production versions. NEXUS's `.venv-wsl` stays
  untouched for NEXUS's own work and nothing in `opencode-companion` reads it.
- **A relative name set for every agent shell.** `opencode_server.SERVICE_ENV` gives the
  OpenCode service `UV_PROJECT_ENVIRONMENT=.venv-wsl`, so a `uv` command an agent runs
  builds or reuses `‹project›/.venv-wsl` in whatever project it stands in. It keeps WSL's
  `uv` out of a Windows-built `.venv`; it also means a venv moved elsewhere is rebuilt
  beside the project by the next `uv sync` there.
- **Who holds the path while running.** A process reads the selector once, at its start,
  receiving the resolved versioned folder path `venvs/‹hash›/bin/python`. Running
  processes (the keeper, background waits and timers, and boom runs) keep importing from
  their own build folder across upgrades; every new `oc.sh` call resolves the link afresh.

## Command memory cap: installed shim, execution cgroups, watcher and local event store (at `28dab6a91`)

**Beacon tags:** `opc-basic`, `opc-runtime-code`, `opc-stores` (`oc_memory_cap.watch`), `opc-claude-seats` (`memory_cap_exec.run_command`, `launch.command_memory_environment`), `opc-claude-restart` (`memory_cap_host.escape_host`), `opc-proxy-plugins` (`plugins/command-memory-cap.ts`), `opc-allocator-agent` (`oc_memory_cap.deliver`). Drawn from committed source at `28dab6a91` (`scripts/oc_memory_cap.py`, `scripts/memory_cap_exec.py`, `scripts/memory_cap_host.py`, `plugins/command-memory-cap.ts`, `config/command_memory_cap.json`, `scripts/claude_headless/launch.py`, and `scripts/systemd/{engine-room-tools.slice,engine-room-tools-.slice.d/50-session-memory.conf,oc-memory-cap-watch.service}`); describes today's implementation as-is, faults included.

```mermaid
flowchart TB
    subgraph Install["Root install (oc.sh memory_cap --install; oc_memory_cap.install)"]
        Ins["oc_memory_cap.install() [non-root; requires 40-hex published commit]<br/>sudo -n installs:<br/>1. /usr/local/lib/oc-memory-cap/commits/&lt;C&gt;/memory_cap_exec.py (0755)<br/>2. atomic relative symlinks: bash, zsh, sh, pwsh, powershell, cmd, shell, memory_cap_exec.py<br/>3. /etc/systemd/system/engine-room-tools.slice (160/192/24 GiB)<br/>4. /etc/systemd/system/engine-room-tools-.slice.d/50-session-memory.conf (64/80/8 GiB)<br/>5. /etc/systemd/system/oc-memory-cap-watch.service (User=@USER@, SupplementaryGroups=systemd-journal,<br/>   ExecStart=/bin/bash &lt;stable_entry oc.sh&gt; memory_cap --watch)<br/>[restarting the watcher does NOT update commits/&lt;C&gt; or alias symlinks; old commits/ never pruned]"]
    end

    subgraph Exec["Shell interception & per-command cgroup execution (memory_cap_exec.py)"]
        CC["Claude launch.command_memory_environment:<br/>CLAUDE_CODE_SHELL=/usr/local/lib/oc-memory-cap/&lt;bash|zsh&gt;<br/>OC_MEMORY_REAL_SHELL · OC_MEMORY_CLAUDE_ID=cc-&lt;uuid&gt; · OC_MEMORY_CLAUDE_SHELL_PREVIOUS"]
        OC["OpenCode plugin: command-memory-cap.ts<br/>loads config/command_memory_cap.json (6 native_names; 'shell' fallback)<br/>shell create.before -> sets event.shell, OC_MEMORY_REAL_SHELL, deletes OC_MEMORY_CLAUDE_ID<br/>(OpenCode stamps OPENCODE_SESSION_ID afterwards; NO Neon/Antigravity hook)"]
        Shim["memory_cap_exec.shim()<br/>env precedence: OC_MEMORY_CLAUDE_ID wins over OPENCODE_SESSION_ID<br/>(no sid / bad session_key -> direct execvpe uncapped)"]
        Run["run_command(): fresh key = uuid4().hex per command<br/>scope: /engine-room-tools.slice/engine-room-tools-&lt;backend&gt;_&lt;sid&gt;.slice/oc-mem-&lt;key&gt;.scope<br/>fork child paused on pipe -> remember() in events.sqlite3 (swallows sqlite3.Error)<br/>-> sudo -n busctl StartTransientUnit (OOMPolicy=continue, 1s cgroup poll)<br/>-> verify memory.{high,max,swap.max} &amp; oom.group==0 (failure -> move_to origin, run uncapped)<br/>-> await_command(): pidfd_open + memory.events.local poll; kills() coerces OSError -> 0<br/>-> inline_notice(): INSERT OR IGNORE notices + 50ms poll up to 4s (swallows sqlite3.Error)"]
        Esc["memory_cap_host.py: host_argv() / escape_host()<br/>used by claude_host, opencode_server, proxy, start_after_reboot, oc_upgrade<br/>sudo -n tee /sys/fs/cgroup/init.scope/cgroup.procs (swallows OSError)"]
        CC & OC --> Shim --> Run
    end

    subgraph Watch["Watcher, local SQLite store & private outbox (oc_memory_cap.py)"]
        DB[("~/.local/state/opencode-companion/memory-cap/events.sqlite3 (WAL, 0.5s timeout)<br/>commands(id, at, body) · notices(id, at, body, state, receipt)<br/>state: pending -> sending -> admitted (notices never pruned)")]
        Jrnl["oc-memory-cap-watch.service -> watch()<br/>journalctl --system --follow --output=json --since=@min(min(commands.at), now-86400)<br/>event_command(): lookup commands; if missing, synthesizes claude/opencode sid from cgroup path!<br/>record_event() -> cap.observed() (INSERT OR IGNORE notices)"]
        Outbox["watch() outbox loop (20s cooldown per key; 1 child at a time):<br/>timeout 240s bash &lt;stable_entry oc.sh&gt; memory_cap --deliver &lt;key&gt;"]
        Deliver["deliver(key): pending -> sending -> admitted<br/>persists mail_key = memory-cap:&lt;key&gt;:&lt;attempt_seq&gt;<br/>_mail_get(key) via Room.open().mail_get<br/>oc_managers.read_own() + oc_archive_schedule.local_duty(oc_managers.manager_state(fabricated who))<br/>-> oc_steer.run_manager(--manager --asks, on_dispatch=committed)<br/>-> reconcile_dispatch(): delivered -> admitted; withdrawn/returned -> pending (seq+1)"]
        Prune["prune() [hourly]: deletes commands &gt; 7d where /sys/fs/cgroup/&lt;scope&gt; not exists<br/>(no unreadable-cgroup guard; notices never pruned)"]
        Stat["oc.sh memory_cap --status: systemctl is-active + watcher_commit (/proc/MainPID/cmdline)<br/>+ shim_commit (readlink) + cgroup files + events.sqlite3 ?mode=ro (swallows sqlite3.Error: pass!)"]
        Run --> DB
        Jrnl --> DB --> Outbox --> Deliver
        Deliver --> Mail[("engine.sqlite3 Mail<br/>(separate tx from events.sqlite3)")]
        Deliver <--> DB
        Jrnl --> Prune --> DB
        DB -.-> Stat
    end

    Ins -.->|"symlinked shim"| Shim
    Ins -.->|"unit ExecStart"| Jrnl
```

### Current stores, custody seams and faults (`28dab6a91`)

| Kind | Exact site | Current behaviour at `28dab6a91` |
|---|---|---|
| Two-step activation boundary | `oc_memory_cap.install` (`:84–123`) vs `oc-memory-cap-watch.service` | Restarting `oc-memory-cap-watch.service` updates only the watcher process; `/usr/local/lib/oc-memory-cap/commits/<C>/memory_cap_exec.py` and its 8 relative symlinks change only on `oc.sh memory_cap --install`. Old `commits/<old>/` directories are never removed. |
| Config vs code alias split | `config/command_memory_cap.json` (`native_names`: 6) vs `memory_cap_exec.ALIASES` (`:29`: 7 incl. `"shell"`) | `plugins/command-memory-cap.ts` reads the JSON 6-name list and hardcodes `"shell"` fallback; `memory_cap_exec.py` hardcodes all 7 in `ALIASES` plus session/shared GiB constants (`SESSION`, `SHARED`). |
| Env-precedence identity & no Neon hook | `memory_cap_exec.shim` (`:345–372`), `launch.command_memory_environment` (`launch.py:1019–1041`), `plugins/command-memory-cap.ts` | `shim()` trusts `OC_MEMORY_CLAUDE_ID` over `OPENCODE_SESSION_ID` from ambient env (no I-3/Room check); Antigravity/Neon sessions have no shim hook. |
| Separate local store & private outbox | `memory_cap_exec.SCHEMA` (`:42–50`), `oc_memory_cap.deliver` (`:280–336`), `reconcile_dispatch` (`:212–231`) | `events.sqlite3` (`commands`, `notices`) is outside `engine.sqlite3`; `deliver` runs a separate `pending -> sending -> admitted` outbox polling `Room.mail_get`, calling `oc_managers.read_own`, `oc_managers.manager_state` (with fabricated `who`), `oc_archive_schedule.local_duty`, and `oc_steer.run_manager`. |
| Cgroup-path session synthesis | `oc_memory_cap.event_command` (`:147–163`) | When a `commands` row is absent, reconstructs `backend` and `cc-<uuid>` / `ses_...` by slicing the kernel `task_memcg` path string. |
| Coerced errors & swallows | `memory_cap_exec.kills` (`:184–190`), `inline_notice` (`:205–206`), `run_command` (`:306–307`, `:316–324`), `memory_cap_host.host_argv` (`:38–39`), `oc_memory_cap.status` (`:554–555`), `prune` (`:339–343`) | `kills()` returns `0` on `OSError`; `status()` swallows `sqlite3.Error: pass` (can exit 0 on corrupt DB); `prune()` treats any non-existing `/sys/fs/cgroup/<scope>` as gone without guarding unreadable `/sys/fs/cgroup`; `host_argv` swallows `OSError`; `run_command` falls back to running uncapped on `busctl` or limit-readback error. |
| Per-command scope uniqueness | `memory_cap_exec.run_command` (`:261–262`) | Each shell invocation allocates a fresh `uuid.uuid4().hex` (`oc-mem-<hex>.scope`), so distinct commands never share a scope; multiple OOM victims inside one command (`memory.oom.group == 0`) share that command's one `id` (`INSERT OR IGNORE`). |

## Honest boundaries

- **Live-acceptance verification:** never accept a landed change as live (nor clear its Owed
  item) until confirming the active snapshot contains the landed commit
  (`git merge-base --is-ancestor <commit> <active_commit>`): for server/code restarts check
  startup `companion_source.commit` / `nexus_source.commit` on `GET /api/pane-quiet` (or the
  component's startup readback seam in the table above); for browser-only Manager App changes
  confirm `page_source.served_companion_commit` (or `served_nexus_commit`) and `restart_required: false`
  on `GET /api/pane-quiet`.
- **Local tracking-ref boundary:** "newest published" reads local `refs/remotes/origin/main`
  with zero per-request `git fetch`. Every push from this machine (primary checkout or linked
  worktree) updates `refs/remotes/origin/main` immediately; a merge made directly on GitHub
  reaches local `refs/remotes/origin/main` at the next activation `--refresh` fetch (or manual
  `git fetch origin main`).
- Already-running resident processes keep their startup code commit until replaced and report
  that commit honestly.
- Warm Claude host adoption retains running native Claude and Antigravity sessions with
  their original `launch.json` snapshots (`companion_source` and `quick_worker_agents_sha256`
  are recorded on fresh launches only).
- Draining payload-proxy predecessors keep their startup code while finishing admitted calls.
- Separately installed upstream binaries (`~/.opencode/bin/opencode`, `~/.local/bin/claude`),
  third-party venv packages (`workflowy-nexus-mcp-tools/.venv-wsl`) and user settings
  (`~/.config/opencode-companion/*.json`) keep their own identities. The managed
  `~/.local/share/opencode-companion/quick-worker/AGENTS.md` is staged by
  `opencode_server.install_files` from the running tree's composed doctrine, never the external
  quick-worker repository.

There is one maintained architecture document for `opc-runtime-code` (`docs/architecture/opc-runtime-code.md`),
carrying the publication/loading diagram, the as-built resident use-time file-read diagram, the
runtime store's retention diagram, the interpreter diagram, the resident-identity/receipt-channel
diagram, and the command memory-cap shim/execution/watcher diagram.
The shell entry adapters above are documented here because the Cartographer map tracks
Python, JavaScript and TypeScript AST symbols. The dynamic beacon slice (`opc-runtime-code`) marks the
curated Python/JavaScript/TypeScript selection, loading, installation, command memory-cap
execution/watch, use-time read and readback entry points.
