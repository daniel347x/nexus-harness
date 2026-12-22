# How landed code reaches running processes

**Beacon tag:** `opc-runtime-code`.
**Related diagrams:** [runtime compatibility](opc-runtime-compat.md) (`opc-runtime-compat`), [OpenCode sessions](opc-opencode-sessions.md) (`opc-opencode-sessions`), [engine supervision](opc-engine-check.md) (`opc-engine-check`), [host core](opc-host-core.md) (`opc-host-core`), [App surface](opc-app-surface.md) (`opc-app-surface`).
**Status:** Baseline Before ground truth at `1097c6f63` (`scripts/source_entry.sh`, `scripts/_published_source_prelude.sh`, `scripts/_oc_wsl_env.sh`, `scripts/oc.sh`, `scripts/published_source.py`, `scripts/restart_oc_server.sh`, `scripts/opencode_server.py`, `plugins/source-context.ts`, `scripts/claude_host.sh`, `transcription-pane/start.sh`, `scripts/oc_tripwire.py`, `scripts/oc_memory_cap.py`, `scripts/oc_receipt.py`; Level 1 touch-up for `[ap:IXPZ2Y]` / Tower `[ap:QV5P0H]`). Retired baton-wrapper and replay scripts are deleted.

Ordinary production entries select published `refs/remotes/origin/main` by construction rather than primary-checkout or worktree working files; `scripts/restart_oc_server.sh:31` explicitly skips `_published_source_prelude.sh` rebinding (`OPC_PRELUDE_SKIP=1`) for `--check`, `-h`, `--help`, and `--request-status`. Publication (Git push), materialization (lock-free hard-linked snapshot), installation (config/units), and activation (service start/restart) are four distinct acts; every resident process attests its startup commit directly.

## 1. Publication, lock-free materialization, and resident processes

```mermaid
flowchart TB
    subgraph PUB["1. Publication (Ordinary Git)"]
        WT["Development worktrees"]
        PRI["Primary checkout (development & Cartographer)"]
        GH["GitHub refs/heads/main"]
        OM["Shared refs/remotes/origin/main tracking ref"]
        WT & PRI -- "git push" --> GH -- "fetch / push update" --> OM
    end

    subgraph ENTRY["2. Stable Entry Adapters & Materialization"]
        PRE["scripts/_published_source_prelude.sh (13 wrappers)<br/>oc.sh · oc_seat.sh · claude_host.sh · claude_restart.sh<br/>claude_manager_headless.sh · restart_oc_server.sh · oc_upgrade.sh<br/>oc_map_refresh.sh · oc_measure.sh · start_after_reboot.sh<br/>claude_version.sh · agy_version.sh · transcription-pane/start.sh<br/>(restart_oc_server.sh --check/-h/--help/--request-status set OPC_PRELUDE_SKIP=1)"]
        SE["scripts/source_entry.sh<br/>--read-mode / --prepare / --refresh-repo<br/>re-execs inside published snapshot"]
        PS["scripts/published_source.py (stdlib only · oc.sh source)<br/>SourceStore lock-free hard-linked blob pool<br/>CLI: materialize · prune · status (--json)"]
        SNAP["Immutable snapshot commit C<br/>/var/lib/opencode-companion/runtime/opencode-companion/C/<br/>hard-linked files + .published-source.json"]
        ENV["scripts/_oc_wsl_env.sh<br/>resolves ~/.local/share/opencode-companion/venv python"]
    end

    subgraph DATA["3. Mutable Live Data (Never Selected as Code)"]
        LIVE["scripts/.oc_config.json · ~/.local/state/opencode-companion/<br/>~/.config/opencode/ · engine.sqlite3 · host.sqlite3"]
    end

    subgraph RES["4. Resident Processes, Commit-Addressed Installs & Current --check Seam"]
        CH["Claude host (scripts/claude_host.sh -> claude_host.py)<br/>health & restart receipt attest C"]
        APP["Manager App (oc-manager-app.service · Type=notify · NotifyAccess=main -> start.sh serve)<br/>memory_cap_host.py -> service_env.py (forwards NOTIFY_SOCKET) -> server.py<br/>sends READY=1 after :9911 bind+init; /api/pane-quiet attests C; asset_document() stamps JS/CSS URLs"]
        PRX["Payload proxy (oc-payload-proxy.service)<br/>GET /_proxy/status attests C"]
        ENG["Engine & 36 system timer units (scripts/systemd/*)<br/>exec stable /bin/bash .../scripts/oc.sh; oc.sh source -> published_source.py"]
        OCS["OpenCode installer — published modes (--activate/--warm/default install; published --check probes only)<br/>renders agents in memory; loads directory plugin package C/plugins;<br/>verify_active_plugin_source checks companion_source.commit == C"]
        OCS_CHK["Checkout/worktree --check (BROKEN at 1097c6f63 · [ap:IXPZ2Y])<br/>restart_oc_server.sh skips rebinding (OPC_PRELUDE_SKIP=1);<br/>probe_candidate_config points throwaway server directly at unmanifested REPO/plugins<br/>and expects require_unbound=(bound_ident is None) -> companion_source=None;<br/>plugins/source-context.ts::loadSourceIdentity() fails closed (ENOENT on ../.published-source.json)"]
        ROOT["Root-installed closures under commits/C/<br/>/usr/local/lib/oc-tripwire/commits/C (oc-tripwire.service)<br/>/usr/local/lib/oc-memory-cap/commits/C (oc-memory-cap-watch.service + bash shim)"]
    end

    OM --> SE
    PRI --> PRE
    WT -. "ordinary modes select origin/main;<br/>restart_oc_server.sh --check skips rebinding locally" .-> PRE
    PRE -- "ordinary modes" --> SE --> PS --> SNAP
    PRE -- "restart_oc_server.sh --check<br/>(OPC_PRELUDE_SKIP=1)" --> OCS_CHK
    SNAP --> ENV
    SNAP --> CH & APP & PRX & ENG & OCS & ROOT
    LIVE -. "declared ignored data links & state paths only" .-> SNAP
```

*Adjacent skip-line note:* `scripts/restart_oc_server.sh:31` also places `--request-status` on the same `OPC_PRELUDE_SKIP=1` case, causing checkout invocations to hit `EngineStore.open` `live_store_refused_from_checkout`; that separate repair belongs to sibling `[ap:7NCPJY]` (`[ap:NIBOLO]`), not `[ap:IXPZ2Y]`.

## 2. Entrypoint routing (`scripts/oc.sh` & `scripts/published_source.py`)

```mermaid
sequenceDiagram
    participant Caller as Caller / systemd unit
    participant OC as scripts/oc.sh
    participant Pre as _published_source_prelude.sh + source_entry.sh
    participant Py as _oc_wsl_env.sh + target script
    participant Rec as scripts/oc_receipt.py
    Caller->>OC: oc.sh ‹name› [--receipt-file PATH] [args...]
    OC->>Pre: check --read-mode; if not inside published snapshot, materialize origin/main & re-exec
    Pre->>OC: re-exec inside /var/lib/opencode-companion/runtime/opencode-companion/‹C›/scripts/oc.sh
    OC->>OC: strip --receipt-file -> export OC_RECEIPT_FILE, OC_RECEIPT_PID
    OC->>Py: source -> published_source.py; other ‹name› -> oc_‹name›.py
    Py->>Rec: optional structured JSON command receipt (Contract C)
```

## 3. Source-attestation surfaces (`1097c6f63`)

| Component | Attestation path | Notes |
|---|---|---|
| Published snapshot CLI | `oc.sh source status --json` (`published_source.py`) | Reports bound commit `C`, snapshot root, manifest validity; `oc.sh source prune` cleans gone-witness staging (run by `oc-census.service`). |
| Claude host | `host.health()` + `scripts/claude_headless/restart_record.py` | Binds `C` in restart recipe; attests live commit and process witness. |
| Manager App | `transcription-pane/start.sh` (`oc-manager-app.service`) + `GET /api/pane-quiet` | System unit only (`Type=notify`, `NotifyAccess=main`; no detached child or PID file); `service_env.py` forwards `NOTIFY_SOCKET` and `server.py` sends `READY=1` after `:9911` bind+init so `systemctl start`/`restart` is synchronously ready before `pane_quiet.py --ready`; `start.sh restart` refreshes both `opencode-companion` and `workflowy-nexus-mcp-tools`; `published_source.asset_document` stamps static asset URLs with commit `C`. |
| Payload proxy | `GET /_proxy/status` | Reports running commit `C`; draining old workers keep their startup commit. |
| OpenCode plugins | `C/plugins/index.ts` + `plugins/source-context.ts` | Loaded directly as native directory plugin package from `C/plugins` (zero copied `.ts` files). `plugins/source-context.ts::loadSourceIdentity()` requires a valid `../.published-source.json` at module load with zero `PARENT_ROOT` fallback; checkout/worktree `restart_oc_server.sh --check` currently skips rebinding (`OPC_PRELUDE_SKIP=1`), probes unmanifested `REPO/plugins` expecting `require_unbound=True` (`companion_source=None`), and therefore fails closed with `ENOENT` (`[ap:IXPZ2Y]`). |
| Root watchers | `/usr/local/lib/oc-tripwire/commits/C` · `/usr/local/lib/oc-memory-cap/commits/C` | Self-contained closures verified under `python3 -I` (`oc_memory_cap.validate_closure_imports` / `verify_closure_python_i`). |
