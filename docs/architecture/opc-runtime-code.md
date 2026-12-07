# How landed code reaches running processes

**Beacon tag:** `opc-runtime-code`

**Scope:** Git publication routes, published-source selection and lock-free materialization
under `/var/lib/opencode-companion/runtime`, stable canonical entry adapters, OpenCode's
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

    E["Stable production entry adapters<br/>scripts/source_entry.sh prelude (--prepare for one-time store setup)"]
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
    Q["Installed opencode.json, agents/*.md, ~/AGENTS.md<br/>opencode.json names C/plugins; /api/agent exposes live prompts"]
    I --> B
    I --> Q
    OC --> B
    Q --> OC

    N["NEXUS origin/main tracking ref"]
    NR["Published NEXUS renderer N (workflowy-glimpse-cache only)<br/>/var/lib/opencode-companion/runtime/workflowy-nexus-mcp-tools/N"]
    N --> M
    M --> NR
    NR --> A
    A --> V["Browser assets at /src/companion/C/... and /src/nexus/N/...<br/>retained tabs still get immutable materialized C1/N1; unknown commit 404"]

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
  `.published-source.json` manifest (`schema: 1`) per commit namespace. NEXUS snapshots
  extract strictly the `workflowy-glimpse-cache` subtree.
- **Stable entry adapters (`scripts/source_entry.sh`):** every production shell wrapper
  and systemd unit keeps its stable canonical checkout path (`stable_entry`). When
  invoked outside a bound snapshot, the wrapper's prelude delegates to `source_entry.sh`
  (scrubbing `PYTHONPATH` and `AGY_SCRIPTS`, refreshing `origin main` on activation
  triggers, and materializing cold misses via `git show <C>:scripts/published_source.py`).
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
| `transcription-pane/start.sh restart` | Refreshes both companion (`C`) and NEXUS (`N`) `origin/main` before quiet wait or stop; passes `--nexus-commit N`. **Every** Manager App change — including browser-only JS/CSS/HTML and Help content — requires `start.sh restart` first, then a browser reload (never "reload only") | `GET /api/pane-quiet` attests `companion_source` and `nexus_source`; `pane_quiet.py --expect-companion --expect-nexus` verifies both; HTML stamps `/src/companion/<C>/` and `/src/nexus/<N>/`; retained tabs still fetch already-materialized `C1`/`N1` (404 for unknown commits) |
| `restart_oc_server.sh` (`--activate`, `--warm`, guarded) & `oc_upgrade.sh` (real upgrade / `--rollback`) | Refreshes companion `origin/main` (`--check` stays checkout-local with zero tracked writes; `oc_upgrade.sh --check` stays local); renders manager agents in memory; removes the 11 legacy copied companion plugins; configures `<C>/plugins` directory package in `opencode.json` | Throwaway probe and live activation/replacement verify `POST /api/rpc/opencode-companion.source/status` (all 11 plugins, `plugin_dir`, `companion_source.commit`, plus honest `mcp_fetch_wrapper_source` lag reporting) |
| `proxy/oc_payload_proxy.sh restart` | Refreshes companion `origin/main` before SO_REUSEPORT handoff; cross-commit `owned()` recognizes prior commit and legacy paths | `GET http://127.0.0.1:4097/_proxy/status` attests successor `source.commit`; draining predecessors retain their startup source |
| `oc.sh engine restart` & keeper (`oc-engine.service`) | Refreshes companion `origin/main` before capture and `systemctl restart`; all 13 systemd unit generators emit canonical `stable_entry` `oc.sh` | Keeper heartbeat `steps` JSON and `oc.sh engine status --json` report `source` cross-checked against `/proc/<MainPID>/cmdline` |
| `oc-phone-links.service` & `oc_memory_cap` (`--install` / watch) | `oc-phone-links.service` launches via `source_entry.sh --python-isolated`; `oc.sh memory_cap --install` refreshes `origin/main` and installs `/usr/local/lib/oc-memory-cap/commits/<C>/memory_cap_exec.py` with atomic relative shell alias symlinks | `/proc/<MainPID>/cmdline` carries `<C>` directly; `oc.sh memory_cap --status` reports watcher cmdline commit and `readlink` shim commit |
| `oc.sh tripwire install` & `oc-tripwire.service` | Refreshes `origin/main` and installs self-contained `/usr/local/lib/oc-tripwire/commits/<C>/oc_tripwire.py` (updating unit `ExecStart`, `sentinels.toml` `trip_script`, and Windows `.ps1`, deleting legacy unversioned script) | `watch()` stays 100% self-contained without `published_source` imports; `oc.sh tripwire status` reports live cmdline commit and Windows `.ps1` SHA-256 |
| Windows NEXUS daemon | Unchanged `deploy/<sha>/venv` + `selected.json` deployment | Independent `system.ping` `package_commit`; untouched by companion restarts |

## Use-time file reads in resident services (current startup-pinned ground truth)

Today every long-running resident process binds its startup snapshot `C0` (via `identity_from_file(__file__)`
and, for the Manager App, startup-pinned NEXUS `N0`), and every file read relative to `__file__` stays pinned
to `C0` / `N0` until that resident process restarts — even when `refs/remotes/origin/main` has moved to a newer
published snapshot `C1` / `N1`:

```mermaid
flowchart TB
    O["Local refs/remotes/origin/main<br/>companion C1 · NEXUS N1<br/>(updated by local pushes & --refresh activations;<br/>ordinary canonical oc.sh materializes without fetching)"]
    S0["Startup-bound snapshot C0<br/>/var/lib/opencode-companion/runtime/opencode-companion/C0"]
    N0["Startup-bound NEXUS N0<br/>/var/lib/opencode-companion/runtime/workflowy-nexus-mcp-tools/N0"]

    subgraph App["Manager App (transcription-pane/server.py :9911)"]
        AStart["main(): pins httpd.companion_source=C0<br/>httpd.nexus_source=N0, httpd.source_store"]
        AHTML["Handler._dispatch HTML_ROUTE_MAP<br/>reads C0/transcription-pane/static/*.html<br/>stamps asset_document(C0, N0)"]
        AAsset["_companion_asset_file & _nexus_md_file<br/>_resolve_commit_root(pinned or materialized_root)<br/>already serves any materialized commit immutably"]
        AMgr["claude_launch.py (New Manager in-process)<br/>compose_manager_prompt / compose_agy_manager_prompt<br/>reads C0/agents/agent/manager.md"]
        ABridge["App bridges (boom/backup/standing/desk/seal/telemetry/usage)<br/>spawn C0/scripts/oc.sh or C0/scripts/oc_usage.py"]
    end

    subgraph Engine["Engine Keeper (oc-engine.service) & Memory/Engine Seats"]
        EStart["oc_engine.main(): SourceKeeper pins C0"]
        EBatch["batch.offer_to_desk -> offer_wrapper -> batch._desk<br/>default LAUNCHER = C0/scripts/oc.sh<br/>(sees .published-source.json, skips source_entry.sh)"]
        ESeats["memory.seats.start_seat(kind)<br/>reads Path(__file__).parents[2]/agents/memory/<kind>.md<br/>(desk, proxy, claim-writer, engine-daily)"]
        EMemCfg["memory.config.load()<br/>reads C0/config/memory.json under ~/.config overlay"]
        ETables["Startup/cached schema-coupled tables<br/>delivery.toml · standing_roles.toml · switchboard_rules.toml<br/>record_kinds.toml · conductor_loads.json"]
    end

    subgraph Host["Claude Code Host (scripts/claude_host.py)"]
        HStart["Host.__init__: pins self.source=C0; forks Reader parent"]
        HLaunch["launch.build_launch & role_policy<br/>reads C0/config/claude-headless-settings.json & roles.json<br/>(schema-coupled to ENVELOPE_REVIEWED_PROFILE_KEYS)"]
        HDel["delete_guard.settings() (per delete-token Bash)<br/>reads C0/config/delete-guard.json under state mode.json"]
        HRoot["root_search.configured_roots() (once per host)<br/>reads C0/config/claude-headless-root-search.json"]
    end

    subgraph Other["Payload Proxy (:4097), OpenCode Plugins (:4096) & Watchers"]
        PProv["oc_payload_proxy -> allocator_providers.load_provider_data<br/>lru_cache on C0/config/allocator-providers.json;<br/>optional C0/proxy/features.json at import"]
        OPlug["plugins/delete-guard.ts readMode<br/>reads state mode.json else sourceRoot()/config/delete-guard.json"]
        Zero["Zero use-time repo data reads:<br/>oc-phone-links (nexus-data/scratch) · oc-memory-cap watch · oc-tripwire watch"]
    end

    S0 --> AStart & EStart & HStart & PProv & OPlug
    N0 --> AStart
    AStart --> AHTML & AAsset & AMgr & ABridge
    AHTML -->|"rewritten /src/companion/C0 & /src/nexus/N0 URLs"| AAsset
    EStart --> EBatch & ETables
    EBatch -->|"runs C0/scripts/oc_desk.py"| ESeats & EMemCfg
    HStart --> HLaunch & HDel & HRoot
    O -.->|"not consulted by resident use-time readers today"| AHTML
    O -.->|"not consulted by resident use-time readers today"| ESeats
```

| Resident service | Snapshot file(s) read | Owning symbol / path | When read today | Code / schema coupling |
|---|---|---|---|---|
| **Manager App** (`server.py`) | `transcription-pane/static/{index,m,m-programs,sessions,tokens,glimpse}.html` | `Handler._dispatch` (`HTML_ROUTE_MAP`) | Per HTML GET (from startup `C0`; stamps `C0` + `N0` via `asset_document`) | HTML + JS may call new server API routes if server Python also changed between `C0` and `C1` |
| **Manager App** (`server.py`) | `transcription-pane/static/*` (incl. `help-content.js`, CSS/JS, `dictation-worklet.js`, `m.webmanifest`) & `chrome-extension/codenomad-session-watcher/{tool-record-text,tool-preview-core}.js` | `Handler._companion_asset_file` via `_resolve_commit_root` | Per `/src/companion/<commit>/` GET (already serves any materialized commit immutably; URL comes from HTML) | Follows HTML's stamped commit `C`; same old-server/new-page contract as HTML |
| **Manager App** (`server.py`) | `workflowy-glimpse-cache/*` (allowlisted `NEXUS_MD_FILES` + `katex/fonts/*`) | `Handler._nexus_md_file` via `_resolve_commit_root` | Per `/src/nexus/<commit>/` GET (already serves any materialized commit immutably; URL comes from HTML) | Pure browser Markdown/KaTeX/PhotoSwipe assets; allowlist (`NEXUS_MD_FILES`) lives in running `server.py` |
| **Manager App** (`claude_launch.py`) & CLI (`claude_manager_headless.py`) | `agents/agent/manager.md` | `claude_headless.manager.compose_manager_prompt` / `compose_agy_manager_prompt` | Per `+ New Manager` launch (in-process from App's `C0`, or CLI via canonical `oc.sh`/restart preflight) | Exact-anchor overrides in `manager.py` (drift warns loudly rather than refusing when `strict=False`) |
| **CLI seat launchers** (`oc_seat.py`, `oc_launch.py`, `oc_quick.py`) | `agents/agent/<agent>.md`, `agents/AGENTS.md`, `agents/agent/conductor.md` | `claude_headless.seat_prompt` (`compose_quick_worker_prompt`, `compose_cast_worker_prompt`, `compose_conductor_prompt`, `compose_agy_conductor_prompt`) | Fresh CLI invocation only (never called by `claude_host.py`); reads newest local `origin/main` via canonical `oc.sh`/`oc_seat.sh`, OR `C0` when spawned via a resident's pinned `<C0>/scripts/oc.sh` or `<C0>/scripts/oc_seat.sh` (`handover.py`, `actions.py`) | Exact-anchor overrides in `seat_prompt.py` (drift warns loudly unless `strict=True`) |
| **Manager App** (bridges) | Child CLI spawns (`oc.sh`, `oc_usage.py`) | `boom_bridge`, `backup_status`, `standing_agents`, `desk_history`, `seal_queue`, `pane_telemetry`, `claude_accounts`, `server.py` | Per bridge invocation (`<C0>/scripts/oc.sh` bypasses `source_entry.sh`) | Executable code boundary (not a data file) |
| **Engine keeper / seats** | `agents/memory/<kind>.md` (`desk`, `proxy`, `claim-writer`, `engine-daily`) | `scripts/memory/seats.py::start_seat` (reached from keeper via `batch.py::LAUNCHER=<C0>/scripts/oc.sh`) | Per seat start (Desk-411 read `C0` because `batch._desk` invoked `<C0>/scripts/oc.sh` and `seats.py` read `Path(__file__).parents[2]`) | Pure Markdown system prompt; zero Python schema coupling |
| **Memory / Optimizer seats** | `agents/memory/claim-extract.md`, `agents/memory/fleet-optimizer.md` | `scripts/memory/claims.py::_start_run`, `scripts/oc_optimizer.py::fleet_prompt` | Per claim-writer or fleet-optimizer run (timers enter via canonical `oc.sh`; pinned only if called from a pinned snapshot) | Pure Markdown prompt template |
| **Engine keeper / Memory** | `config/memory.json` | `scripts/memory/config.py::load` | Per `load()` call (under `~/.config/opencode-companion/memory.json`) | Plain JSON defaults (models, cadence, caps) |
| **Engine keeper** (`oc-engine`) | `config/delivery.toml`, `standing_roles.toml`, `switchboard_rules.toml`, `record_kinds.toml`, `conductor_loads.json` (+ `scripts/oc_relay.py` AST) | `policy.load`, `roles.load`, `rules.load`, `kinds.load_kinds`, `conductor_forks._material_context` | Startup / process-cached (except `conductor_forks` in detached `return-action` child) | Strict closed-vocabulary validation against in-memory Python enums/grammar (`policy.load` explicitly forbids a table newer than running code) |
| **Engine keeper** (child spawns) | Child CLI spawns (`oc.sh`, `oc_seat.sh`) | `batch.py::LAUNCHER`, `keeper.py::LAUNCHER`, `handover.py`, `actions.py`, `return_actions.py`, `conductor_forks.py` | Per detached child launch (`<C0>/scripts/oc.sh` skips `source_entry.sh`) | Executable code boundary (`oc_engine.py` uses `stable_entry`, internal submodules still use `Path(__file__)`) |
| **Claude host** (`claude_host.py`) | `config/claude-headless-settings.json`, `config/claude-headless-roles.json` (fresh launches only; resume/fork reuse recorded `<run_dir>/{launch,settings,mcp,agents}.json` and `prompt.md` bytes without rereading repo files) | `launch.py::_profile_bytes`, `launch.py::role_policy` (via `build_launch`) | Per fresh native Claude launch only (resume/fork skip repo reads) | Tightly code-coupled: `launch.py` checks every key against in-memory `ENVELOPE_REVIEWED_PROFILE_KEYS` and exact 3-field `role_policy` set; unreviewed keys break collectability or refuse launches |
| **Claude host** (`claude_host.py`) | `config/delete-guard.json` | `delete_guard.py::settings` | Per Bash call matching `PREFILTER` (under live state `mode.json`) | Schema-tolerant: filters to `k in DEFAULTS`, falls back safely on error |
| **Claude host** (`claude_host.py`) | `config/claude-headless-root-search.json` | `root_search.py::configured_roots` (via `default_env`) | Once per host process (cached in `_ENV`) | Plain `{"extra_roots": [...]}` JSON; tolerates unreadable/malformed file |
| **Claude host** (`claude_host.py`) | External live `/mnt/e/.../quick-worker/AGENTS.md` | `quick_agent.py::manager_quick_definition` | Per Manager launch/resume | Outside `opencode-companion` snapshot (already live external file) |
| **Payload proxy** (`:4097`) | `config/allocator-providers.json`, optional `proxy/features.json` | `allocator_providers.py::load_provider_data` (`@lru_cache`), `oc_payload_proxy.py` import | Process-lifetime cached / import-time (`features.json` absent in repo) | Strict `_validate` schema (`allocator-providers/1`) paired with hardcoded `ROUTES` and `RETRY_DEFAULTS` in proxy Python |
| **OpenCode plugins** (`:4096`) | `config/delete-guard.json` | `plugins/delete-guard.ts::readMode` | Per OpenCode shell call matching `PREFILTER` (under live state `mode.json`) | Only reads `mode` string (`off`/`shadow`/`enforce`); `source-context.ts` binds `../.published-source.json` at load |
| **Phone links / Memory cap / Tripwire** | Zero companion-repository data reads at use time (still read external runtime/state stores: `nexus-data` & `oc-scratch` for `oc-phone-links`, journald & SQLite outbox for `oc-memory-cap`, `/etc/opencode-companion/tripwire/sentinels.toml` for `oc-tripwire`) | `phone_links_server.serve`, `oc_memory_cap.watch`, `oc_tripwire.watch` | Per request / journal / poll against external state only | N/A (external state, not companion snapshot) |

## Honest boundaries

- **Live-acceptance verification:** never accept a landed change as live (nor clear its Owed
  item) until confirming the running snapshot actually contains the landed commit
  (`git merge-base --is-ancestor <commit> <running_commit>`, reading `GET /api/pane-quiet`
  `companion_source.commit` / `nexus_source.commit` for the Manager App or the component's
  readback seam in the table above).
- Already-running resident processes keep their startup commit until replaced and report
  that commit honestly.
- Warm Claude host adoption retains running native Claude and Antigravity sessions with
  their original `launch.json` snapshots (`companion_source` and `quick_worker_agents_sha256`
  are recorded on fresh launches only).
- Draining payload-proxy predecessors keep their startup code while finishing admitted calls.
- Separately installed upstream binaries (`~/.opencode/bin/opencode`, `~/.local/bin/claude`),
  third-party venv packages (`workflowy-nexus-mcp-tools/.venv-wsl`), user settings
  (`~/.config/opencode-companion/*.json`), and live `quick-worker/AGENTS.md` keep their
  own identities.

There is one maintained architecture document for `opc-runtime-code` (`docs/architecture/opc-runtime-code.md`),
carrying both the publication/loading diagram and the resident use-time file-read ground-truth diagram.
The shell entry adapters above are documented here because the Cartographer map tracks
Python and TypeScript AST symbols. The dynamic beacon slice (`opc-runtime-code`) marks the
43 curated Python/TypeScript selection, loading, installation, use-time read and readback entry points.
