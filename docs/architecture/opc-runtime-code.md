# How landed code reaches running processes

**Beacon tag:** `opc-runtime-code`.
**Related diagrams:** [runtime compatibility](opc-runtime-compat.md) (`opc-runtime-compat`), [OpenCode sessions](opc-opencode-sessions.md) (`opc-opencode-sessions`), [engine supervision](opc-engine-check.md) (`opc-engine-check`), [host core](opc-host-core.md) (`opc-host-core`), [App surface](opc-app-surface.md) (`opc-app-surface`).
**Status:** After `[ap:9TFDW6]` rev 1 (LOCK `[ap:GPZCWX]`, veto `[ap:280V3C]` pass, over Before `0849fe170` on `c07b81926`, extending `[ap:IQMLRO]` rev 2; `scripts/source_entry.sh`, `scripts/_published_source_prelude.sh`, `scripts/_oc_wsl_env.sh`, `scripts/oc.sh`, `scripts/published_source.py`, `scripts/restart_oc_server.sh`, `scripts/opencode_server.py`, `scripts/oc_client.py`, `scripts/oc_upgrade_checks.py`, `plugins/source-context.ts`, `scripts/claude_host.sh`, `transcription-pane/start.sh`, `scripts/oc_tripwire.py`, `scripts/oc_memory_cap.py`, `scripts/oc_receipt.py`). Retired baton-wrapper and replay scripts are deleted.

Ordinary production entries select published `refs/remotes/origin/main` by construction rather than primary-checkout or worktree working files; `scripts/restart_oc_server.sh:31` explicitly skips `_published_source_prelude.sh` rebinding (`OPC_PRELUDE_SKIP=1`) for `--check`, `-h`, `--help`, and `--request-status`. Publication (Git push), materialization (lock-free hard-linked snapshot), installation (config/units), and activation (service start/restart) are four distinct acts; every resident process attests its startup commit directly.

## 1. Publication, lock-free materialization, and resident processes

```mermaid
flowchart TB
    subgraph PUB["1. Publication & Local Candidate Sources"]
        WT["Development worktrees"]
        PRI["Primary checkout (development & Cartographer)"]
        GH["GitHub refs/heads/main"]
        OM["Shared refs/remotes/origin/main tracking ref"]
        WT & PRI -- "git push" --> GH -- "fetch / push update" --> OM
    end

    subgraph ENTRY["2. Stable Entry Adapters & Published Materialization"]
        PRE["scripts/_published_source_prelude.sh (13 wrappers)<br/>oc.sh · oc_seat.sh · claude_host.sh · claude_restart.sh<br/>claude_manager_headless.sh · restart_oc_server.sh · oc_upgrade.sh<br/>oc_map_refresh.sh · oc_measure.sh · start_after_reboot.sh<br/>claude_version.sh · agy_version.sh · transcription-pane/start.sh<br/>(restart_oc_server.sh --check/-h/--help/--request-status set OPC_PRELUDE_SKIP=1)"]
        SE["scripts/source_entry.sh<br/>--read-mode (published | checkout_local) · --prepare · --refresh-repo<br/>re-execs inside published snapshot"]
        PS["scripts/published_source.py (stdlib only · oc.sh source)<br/>SourceStore lock-free hard-linked blob pool · latest_published_root (MODE_PUBLISHED only)<br/>write_checkout_local_manifest (isolated non-.git staging only; commit=None, tree=None)<br/>CLI: materialize · prune · status (--json)"]
        SNAP["Immutable published snapshot commit C<br/>/var/lib/opencode-companion/runtime/opencode-companion/C/<br/>hard-linked files + .published-source.json (mode='published', 40-hex commit/tree)"]
        ENV["scripts/_oc_wsl_env.sh<br/>resolves ~/.local/share/opencode-companion/venv python"]
    end

    subgraph DATA["3. Mutable Live Data (Never Selected as Code)"]
        LIVE["scripts/.oc_config.json · ~/.local/state/opencode-companion/<br/>~/.config/opencode/ · engine.sqlite3 · host.sqlite3"]
    end

    subgraph RES["4. Resident Processes, Commit-Addressed Installs & OpenCode Candidate Check"]
        CH["Claude host (scripts/claude_host.sh -> claude_host.py)<br/>health & restart receipt attest C"]
        APP["Manager App (oc-manager-app.service · Type=notify · NotifyAccess=main -> start.sh serve)<br/>memory_cap_host.py -> service_env.py (forwards NOTIFY_SOCKET) -> server.py<br/>sends READY=1 after :9911 bind+init; /api/pane-quiet attests C; asset_document() stamps JS/CSS URLs"]
        PRX["Payload proxy (oc-payload-proxy.service)<br/>GET /_proxy/status attests C"]
        ENG["Engine & 36 system timer units (scripts/systemd/*)<br/>exec stable /bin/bash .../scripts/oc.sh; oc.sh source -> published_source.py"]
        OCS_PUB_LIVE["OpenCode live install/restart (--activate · --warm · guarded)<br/>probe_candidate_config(checkout_local=False) -> C/plugins directly;<br/>install_files() -> ~/.config/opencode/opencode.json -> C/plugins;<br/>--activate (when config_changed): reload_active_locations() evicts host-absent cached Locations then POST /api/location/reload (§1b);<br/>verify_active_plugin_source(expected_mode='published', expected_commit=C)"]
        OCS_PUB_CHK["OpenCode published-snapshot --check (check-only; installs nothing)<br/>bound_ident present (mode='published') -> bound-identity branch probes C/plugins directly;<br/>verify_active_plugin_source(expected_mode='published', expected_commit=C);<br/>no routine install or service change (existing foreign-plugin move-aside still applies)"]
        OCS_CHK["OpenCode checkout/worktree --check (bound_ident is None, checkout_local=True)<br/>probe_candidate_config stages tmpdir/candidate/ (copied plugins/, symlinked config/ & scripts/,<br/>.published-source.json mode='checkout_local', commit=null, tree=null);<br/>verify_active_plugin_source(expected_mode='checkout_local', expected_commit=None);<br/>finally rmtree(tmpdir); zero checkout writes, no routine install or service change<br/>(existing foreign-plugin move-aside still applies)"]
        SC["plugins/source-context.ts (fail-closed module load)<br/>requires ../.published-source.json matching realpath(root);<br/>published -> 40-hex commit/tree; checkout_local -> paired null or paired 40-hex"]
        ROOT["Root-installed closures under commits/C/<br/>/usr/local/lib/oc-tripwire/commits/C (oc-tripwire.service)<br/>/usr/local/lib/oc-memory-cap/commits/C (oc-memory-cap-watch.service + bash shim)"]
    end

    OM --> SE
    PRI --> PRE
    WT -. "ordinary modes select origin/main;<br/>restart_oc_server.sh --check stays local" .-> PRE
    PRE -- "ordinary modes" --> SE --> PS --> SNAP
    PRE -- "checkout/worktree --check<br/>(OPC_PRELUDE_SKIP=1)" --> OCS_CHK
    PS -. "write_checkout_local_manifest" .-> OCS_CHK
    SNAP --> ENV
    SNAP --> CH & APP & PRX & ENG & OCS_PUB_LIVE & ROOT
    SNAP -- "published --check" --> OCS_PUB_CHK
    OCS_PUB_LIVE & OCS_PUB_CHK & OCS_CHK --> SC
    LIVE -. "declared ignored data links & state paths only" .-> SNAP
```

*Adjacent skip-line note:* `scripts/restart_oc_server.sh:31` also places `--request-status` on the same `OPC_PRELUDE_SKIP=1` case, causing checkout invocations to hit `EngineStore.open` `live_store_refused_from_checkout`; that separate repair belongs to sibling `[ap:7NCPJY]` (`[ap:NIBOLO]`), not `[ap:IXPZ2Y]`.

*Tolerated (manually crafted field-invalid schema-1 manifest in a checkout):* an ordinary git checkout or worktree carries no `.published-source.json`, and `published_source.write_checkout_local_manifest` refuses any directory containing `.git`; if a schema-1 `.published-source.json` carrying a valid `mode` but an invalid `commit`/`tree`/`remote`/`branch`/`root` were placed by hand in a checkout, `_read_manifest(..., strict=True)` returns `None` and checkout-local `--check` enters its throwaway staging branch rather than refusing, while unreadable/corrupt JSON, non-schema-1, and invalid `mode` still raise `SourceError("manifest_invalid")` and published `--activate`/restarts remain fail-closed on `plugins/source-context.ts`.

## 1b. OpenCode `--activate` config reload & `LocationServiceMap` (`[ap:9TFDW6]` rev 1 · `[ap:6FAE48]`)

```mermaid
flowchart TB
    subgraph REMOVERS["Local Directory Deletions (within 60m LocationActivity TTL)"]
        RM_WT["oc.sh worktree remove (scripts/oc_worktree.py::remove)<br/>git worktree remove + dev_roots state='removed'; zero OpenCode HTTP"]
        RM_OTHER["oc.sh dev_artifacts clean · git worktree remove · rm -rf scratch/logs<br/>Antigravity/run workspace cleanup"]
    end

    subgraph ACT["scripts/opencode_server.py::_run_service_operation (--activate)"]
        INST["install_files() -> ~/.config/opencode/opencode.json -> C/plugins<br/>config_changed == True on every origin/main commit C"]
        PRE_EV["reload_active_locations() (sole reload owner)<br/>1. oc_loaded_locations() -> GET /api/debug/location<br/>2. os.stat(dir): strictly ENOENT/ENOTDIR only (live & EACCES untouched)<br/>3. oc_evict_location(dir) -> DELETE /api/debug/location?location[directory]=..."]
        CALL["4. oc_call('POST', '/api/location/reload') ONCE<br/>zero retries · zero 503 swallows · fail closed on GET/DELETE/POST/ValueError"]
        VER["verify_active_plugin_source() + ok receipt (lines 2075-2093)"]
    end

    subgraph OC["Upstream OpenCode v2.6.6 (bd15a6c20 · ~/.opencode/bin/opencode)"]
        MAP["LocationServiceMap (location-services.ts)<br/>surviving Locations + any vanished dirs still inside 60m TTL"]
        DBG["Debug routes (server/src/handlers/debug.ts · pinned UP-18)<br/>GET /api/debug/location -> locations.keys<br/>DELETE /api/debug/location -> locations.invalidate(requestRef)"]
        RLD["POST /api/location/reload (location-services.ts:249-253)<br/>evictAll(surviving keys) -> settle(surviving keys)"]
    end

    RM_WT & RM_OTHER -. "directory deleted on disk;<br/>cached key stays up to 60m until reload or TTL" .-> MAP
    INST -- "config_changed == True" --> PRE_EV
    PRE_EV -- "GET keys · DELETE vanished only" --> DBG --> MAP
    PRE_EV --> CALL --> RLD
    MAP -- "surviving Locations only" --> RLD
    RLD -- "HTTP 204" --> VER
```

*Tolerated (residual idle Location retention between deletion and reload/TTL):* between any directory deletion (`oc.sh worktree remove`, `oc.sh dev_artifacts clean`, `git worktree remove`, or scratch `rm -rf`) and either the next `--activate` or OpenCode's 60-minute `LocationActivity` sweep, OpenCode keeps the deleted directory's cached graph/watchers in memory. With `ssh-gpu1`'s `cwd` pinned to `/home/daniel347x` (`7d9927890`), this neither blocks `oc_worktree.remove` nor breaks `oc_running_shells`; no second eviction owner is added to `oc_worktree.py` or `oc_dev_artifacts.py`.

*Tolerated (narrow mid-reload deletion race):* if an unrelated process deletes a previously existing cached directory in the milliseconds between `reload_active_locations()`'s `os.stat` probe and `POST /api/location/reload`, OpenCode returns HTTP 503 and `--activate` fails loudly with zero retry loop or filesystem lock.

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

## 3. Source-attestation surfaces (`[ap:9TFDW6]` rev 1)

| Component | Attestation path | Notes |
|---|---|---|
| Published snapshot CLI | `oc.sh source status --json` (`published_source.py`) | Reports bound commit `C`, snapshot root, manifest validity; `oc.sh source prune` cleans gone-witness staging (run by `oc-census.service`). |
| Claude host | `host.health()` + `scripts/claude_headless/restart_record.py` | Binds `C` in restart recipe; attests live commit and process witness. |
| Manager App | `transcription-pane/start.sh` (`oc-manager-app.service`) + `GET /api/pane-quiet` | System unit only (`Type=notify`, `NotifyAccess=main`; no detached child or PID file); `service_env.py` forwards `NOTIFY_SOCKET` and `server.py` sends `READY=1` after `:9911` bind+init so `systemctl start`/`restart` is synchronously ready before `pane_quiet.py --ready`; `start.sh restart` refreshes both `opencode-companion` and `workflowy-nexus-mcp-tools`; `published_source.asset_document` stamps static asset URLs with commit `C`. |
| Payload proxy | `GET /_proxy/status` | Reports running commit `C`; draining old workers keep their startup commit. |
| OpenCode plugins | `C/plugins/index.ts` + `plugins/source-context.ts` | Loaded directly as native directory plugin package from `C/plugins` (zero copied `.ts` files). `plugins/source-context.ts::loadSourceIdentity()` enforces fail-closed `../.published-source.json` validation at module load (`mode='published'` requires 40-hex `commit`/`tree`; `mode='checkout_local'` accepts paired `null` or paired 40-hex; zero `PARENT_ROOT` fallback). Checkout/worktree `restart_oc_server.sh --check` probes an isolated throwaway `candidate/` view carrying `published_source.write_checkout_local_manifest` (`mode='checkout_local'`, `commit=null`, `tree=null`) and verifies RPC against `(expected_mode, expected_commit, expected_plugin_dir)`, leaving the checkout untouched while live `--activate`/restarts always require `mode='published'`. When `opencode.json` changes, live `--activate` runs `opencode_server.reload_active_locations()`, reading cached Locations via `oc_client.oc_loaded_locations` (`GET /api/debug/location`), evicting strictly host-absent directories (`os.stat` `ENOENT`/`ENOTDIR` only) via `oc_client.oc_evict_location` (`DELETE /api/debug/location`, pinned in `UP-18`), and invoking `POST /api/location/reload` once with zero retries or 503 swallows before `verify_active_plugin_source` (`[ap:6FAE48]`). |
| Root watchers | `/usr/local/lib/oc-tripwire/commits/C` · `/usr/local/lib/oc-memory-cap/commits/C` | Self-contained closures verified under `python3 -I` (`oc_memory_cap.validate_closure_imports` / `verify_closure_python_i`). |
