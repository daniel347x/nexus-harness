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

There is one maintained diagram for `opc-runtime-code` (`docs/architecture/opc-runtime-code.md`).
The shell entry adapters above are documented here because the Cartographer map tracks
Python and TypeScript AST symbols. The dynamic beacon slice (`opc-runtime-code`) marks the
29 curated Python/TypeScript selection, loading, installation and readback entry points.
