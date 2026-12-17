# Runtime compatibility: service environments, native surface checks, upgrades, and fork-base warming

**Beacon tag:** `opc-runtime-compat`.
**Related diagrams:** [runtime code](opc-runtime-code.md) (`opc-runtime-code`), [OpenCode sessions](opc-opencode-sessions.md) (`opc-opencode-sessions`), [Claude host sessions](opc-claude-host-sessions.md) (`opc-claude-host-sessions`), [Neon host](opc-neon-host.md) (`opc-neon-host`), [engine supervision](opc-engine-check.md) (`opc-engine-check`).
**Status:** Replaced whole against merged `2a578068a` source (`config/native_surface.toml`, `scripts/service_env.py`, `scripts/native_surface.py`, `scripts/native_check.py`, `scripts/oc_native.py`, `scripts/oc_upgrade_watch.py`, `scripts/oc_upgrade_checks.py`, `scripts/claude_version.py`, `scripts/agy_version.py`, `scripts/oc_base_warm.py`, `scripts/engine/warm/schema.py` v2, `scripts/oc_seat.py`, `transcription-pane/native_status.py`).

Three native runtimes execute agent sessions: **Claude Code** (`claude`), **Antigravity** (`agy`), and **OpenCode** (`opencode`). Every environment boundary, binary check, upgrade watch, and warm-base retention decision is driven by declared inventories and authoritative live reads — zero stored verdict gates a launch, rollback, or alert, and zero detached runtime-check units exist.

## 1. Service and native-child environment isolation (`config/native_surface.toml`)

```mermaid
flowchart TB
    INV[("config/native_surface.toml<br/>[runtime.{claude,antigravity,opencode,harness}]<br/>[service.{claude-host,opencode,payload-proxy,manager-app}]<br/>[path] · [surface.{claude,antigravity,opencode}]")]
    NS["scripts/native_surface.py<br/>stdlib tomllib · pure · fail-closed<br/>known() · entry() · names() · env_runtime() · service()"]

    subgraph BUILD["scripts/service_env.py (Built at exec boundary, never inherited from caller)"]
        SE["service_environment(service)<br/>1. systemd --user show-environment (excluding runtime namespaces)<br/>2. declared starter keys for service<br/>3. built PATH ([path] config)<br/>4. explicit start overrides"]
        CE["child_environment(environ)<br/>filters runtime/harness namespaces before launching native child"]
    end

    SVC_HOST["Claude host (claude_host.py --env-built)"]
    SVC_PROXY["Payload proxy (oc-payload-proxy.service)"]
    SVC_APP["Manager App (oc-manager-app.service -> start.sh serve)"]
    SVC_OC["OpenCode service (opencode_server.py)"]
    CHILD["Native children (claude_headless/launch.py · antigravity.py)"]

    INV --> NS --> SE & CE
    SE --> SVC_HOST & SVC_PROXY & SVC_APP & SVC_OC
    CE --> CHILD
```

## 2. Advisory native checks, upgrades, and operator review

```mermaid
flowchart LR
    subgraph VER["Version & Upgrade Controls"]
        CV["scripts/claude_version.py<br/>status · check · update · mark-good<br/>(live author_note_33 + stdio probe) · unmark · rollback · freeze"]
        AV["scripts/agy_version.py<br/>status · check · mark-good (<=2 atomic copies) · rollback"]
        UW["scripts/oc_upgrade_watch.py (oc-upgrade-watch.{service,timer})<br/>compares installed vs newest OpenCode/Claude + Pocock<br/>runs read-only oc_upgrade.sh --check --json on drift<br/>attested job:oc-upgrade-watch Mail.send -> role:inbox"]
        UC["scripts/oc_upgrade_checks.py<br/>static pins on upstream OpenCode contracts (incl. PTY handoff)"]
    end

    subgraph CHK["Static Artifact Checks & Advisory Verdicts (Never Gate Launches)"]
        NC["scripts/native_check.py<br/>hashes exact resolved binary (st_dev,st_ino,st_size,sha256)<br/>quoted_arrays · session_lists · namespace_literals · cli_flags · delivery_literals · check_login_shape<br/>atomic write check-‹runtime›-‹sha12›.json + names-‹runtime›-‹sha12›.txt"]
        ON["scripts/oc_native.py (oc.sh native status | probe | review)<br/>reads live systemd MainPID (6 system units), claude-host I-9 pid,<br/>OpenCode GET /api/info pid, and /proc/‹pid›/environ at the act<br/>unreadable PID/environ -> reported in unread (never clean)"]
        APPN["transcription-pane/native_status.py<br/>+ static/{native-warning,titlebar-item}.js<br/>advisory title-bar display only"]
    end

    CV & AV --> NC
    UW --> UC
    NC -. "advisory verdict files" .-> ON
    ON --> APPN
```

## 3. Claude fork-base cache warming (`F7` · `engine.warm` v2 · `oc_base_warm.py`)

```mermaid
flowchart LR
    CALL["I-3 attested callers<br/>oc.sh base_warm arm | release | status | tick<br/>oc_seat.py / oc_launch.py -> register_start()"]
    WB[("engine.sqlite3 · warm_bases (schema v2)<br/>Store.write('warm') solo tx<br/>PK session · max_age · until · set_by · released_at · released_by<br/>partial idx_warm_bases_active_until WHERE released_at IS NULL")]
    TIMER["oc-base-warm.{service,timer} (system unit · OnUnitActiveSec=60)<br/>installed via oc_tripwire.check_timer_registry_for_enable<br/>ExecStopPost=oc.sh engine stopped (no start timeout)"]
    TICK["oc_base_warm.tick() -> _evaluate_session()<br/>bounded Room.warm_bases(active_after=now)<br/>U Claude Room.seat_holders(prefix='program:')<br/>skips only if sessions.context_at is non-null & within 50m"]
    MAIL["Mail.send (job:oc-base-warm)<br/>delivery='queue' · wake='now' · act='warm_prompt'<br/>(zero host calls · zero private files/locks)"]

    CALL --> WB
    TIMER --> TICK
    WB -->|"Room.warm_bases"| TICK
    TICK --> MAIL
```

## 4. Compatibility guarantees at `2a578068a`

| Surface | Authoritative source | Key rule |
|---|---|---|
| Service environments | `config/native_surface.toml` + `scripts/service_env.py` | Built at `exec`; zero ambient caller session env inherited. |
| Live env audit | `scripts/oc_native.py` (`oc.sh native status`) | Reads `/proc/<pid>/environ` at the act across 6 system units, `claude-host` (I-9 witness), and OpenCode (`GET /api/info`); unreadable targets land in `unread`, never silently clean. |
| Upgrade watch | `oc-upgrade-watch.{service,timer}` (`job:oc-upgrade-watch`) | Decides `needs_attention` solely from its own check run; notifies `role:inbox` via `Mail.send`. |
| Warm bases | `engine.sqlite3:warm_bases` (`warm` v2) + `oc_base_warm.py` | System timer (`oc-base-warm.timer`, `halt_class='pause'`); queues `warm_prompt` via `Mail.send` with zero private files. |
