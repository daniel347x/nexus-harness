# Claude host core, Unix IPC dispatch, peer attestation, and restart store

**Beacon tags:** `opc-host-core`, `opc-claude-host-sessions`.
**Related diagrams:** [Claude host sessions](opc-claude-host-sessions.md) (`opc-claude-host-sessions`), [host store](opc-host-store.md) (`opc-host-store`), [host callers](opc-host-callers.md) (`opc-host-callers`), [Neon host](opc-neon-host.md) (`opc-neon-host`), [runtime code](opc-runtime-code.md) (`opc-runtime-code`).
**Status:** Replaced whole against merged `2a578068a` source (`scripts/claude_host.sh`, `scripts/claude_host.py`, `scripts/claude_headless/{host,host_start,launch,store,restart_record,restart,transfer,delete_guard,wire,channels,client,metrics}.py`, `scripts/claude_rig/host_main.py`, `config/field_ownership.toml`; includes Wave 30 Unit 3 H6 `af075771f` sealed one-shot writer and delete-guard denial notice). Seams `pending final changed-dependency check`: `retained seams [ap:OG7C7M]` and `B1 C3`.

One local supervisor (`claude_host.sh` → `claude_host.py` → `claude_headless/host.py::Host`) owns native Claude Code and Antigravity child processes over a length-prefixed Unix domain socket (`wire.py`). Every managed session state lives in `engine.sqlite3` (`Room`), while `host.sqlite3` (`claude_headless/store.py`) holds strictly the two restart-lifecycle tables (`restart_record.py`).

## 1. Host IPC front door, kernel peer attestation, and dispatch

```mermaid
flowchart LR
    subgraph CALLERS["Same-UID Unix Socket Callers (client.py / wire.py)"]
        CLI["oc_seat.py · oc_launch.py · oc_claude_restart.py<br/>oc_login_watch.py · oc_session_recover.py · oc_tripwire.py"]
        APP["Manager App (:9911)<br/>claude_live.py · claude_accounts.py · note_writer.py (B1 C3 pending)"]
        RIG["scripts/claude_rig/host_main.py<br/>isolated timing & store instrumentation harness"]
    end

    subgraph AUTH["Host.connection (host.py:3034) · Kernel Boundary"]
        CRED["SO_PEERCRED uid == os.getuid() (every connection)"]
        PIDFD["SO_PEERPIDFD (option 77) -> engine.identity.attested_peer_unit<br/>refuses not_attested / act_not_listed before any store or spawn touch:<br/>- interrupt_all -> job:oc-tripwire ONLY<br/>- use_account -> role:primary | role:allocator | job:oc-login-watch<br/>- recovery=True resume -> job:oc-session-recover<br/>- attested_job_start=True launch -> declared job:* with scheduled_start|standing_recover"]
    end

    subgraph DISP["Host.dispatch (host.py:2958) · Surviving Verbs Only"]
        V_CORE["health · launch (incl. H6 sealed one-shot writer)<br/>fork · resume · send · close_session (pidfd stop)<br/>kept CONTROL_VERBS (interrupt, effort; in-place model switch cut)"]
        V_SYS["interrupt_all · use_account · account_status<br/>antigravity (Neon dispatch) · drain<br/>during host exit: ONLY health, close_session, antigravity close"]
    end

    subgraph SUB["Host Internals & Stores"]
        LCH["launch.py (build_launch, prompt.md, output_tokens)<br/>channels.py (FIFO stdio, I-9 OS reads) · metrics.py"]
        DG["delete_guard.py + host.py:873<br/>denies uncontained recursive delete -> I-3 attested notice (call_id) to role:desk"]
        HDB[("host.sqlite3 (store.py · 2 restart tables only)<br/>restart_record.py · restart.py · transfer.py (C7 transfer)")]
        EDB[("engine.sqlite3 (Store.write / Room)<br/>core sessions + F1 login_selection (accounts.commit_selection)")]
    end

    CLI & APP & RIG --> CRED --> PIDFD --> V_CORE & V_SYS
    V_CORE --> LCH & DG
    V_SYS --> HDB & EDB
    LCH --> EDB
    DG --> EDB
```

## 2. Host lifecycle, warm restart, and C7 transfer (`2a578068a`)

| Component | Source path | Verified contract |
|---|---|---|
| Startup & env | `claude_headless/host_start.py`, `claude_host.sh` | Re-execs published snapshot; `clean_host_env` + `service_env.service_environment('claude-host')` (`--env-built`). |
| Peer attestation | `host.py::connection`, `host.py::dispatch` | Rejects caller-supplied `attested_peer`, `auto_initialize`, and IPC resume `cwd`/`system_prompt`; attests privileged unit peers solely via `SO_PEERPIDFD`. |
| Sealed one-shot writer | `host.py` (`one_shot_future`), `launch.py` (`output_tokens`) | Merged in Wave 30 H6 (`af075771f`); single-source `writer_result` and `CLAUDE_CODE_MAX_OUTPUT_TOKENS` forwarding. |
| Delete guard | `claude_headless/delete_guard.py`, `host.py` | Enforces scratch/temp/worktree containment; emits I-3 attested denial notice with `call_id` to `role:desk` without overturning the denial. |
| Restart & C7 transfer | `store.py`, `restart_record.py`, `restart.py`, `transfer.py` | `host.sqlite3` holds strictly restart-operation tables (`drop_legacy_tables`); `transfer_host_at_c7` maps live legacy Claude/Neon rows into `engine.sqlite3` at C7 step 8. |
