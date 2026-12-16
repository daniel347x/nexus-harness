# Host persistence, `host.sqlite3` schema, C7 transfer, `SO_PEERPIDFD` peer attestation, and restart lifecycle

**Beacon tag:** `opc-host-store`.
**Related diagrams:** [host core, front door and health](opc-host-core.md) (`opc-host-core`), [Claude host sessions](opc-claude-host-sessions.md) (`opc-claude-host-sessions`), [Neon host](opc-neon-host.md) (`opc-neon-host`), [engine stores](opc-engine-stores.md) (`opc-engine-stores`), [trim and History](opc-trim.md) (`opc-history`, `opc-trim`), [stores and retention](opc-stores.md) (`opc-stores`).
**Status:** Replaced whole against merged `2a578068a` source (`scripts/claude_headless/{store,restart_record,transfer,host,launch,antigravity}.py`, `scripts/engine/store.py`, `scripts/engine/neon_gate/{schema,store}.py`, `scripts/engine/warm/schema.py` v2; `C0`, `H1`, `H2`, `H4`+`H4 C2b`, `H6`, `K1`, `W1`, `[ap:95BZJ7]`, `[ap:U2PV19]`, and `[ap:HAOAN5]` applied).

`host.sqlite3` (`0o600`, SQLite WAL, `PRAGMA foreign_keys = ON`, `PRAGMA journal_size_limit = 64 MiB` via `HOST_WAL_LIMIT`, plain inline `PRAGMA synchronous = FULL`) is strictly the Claude/Neon host's **restart and compaction record**. It holds **zero** program, session, message, receipt, card, metadata, or conversation-body state: every managed session fact, `neon_gate`, and `warm_bases` (v2) live in `engine.sqlite3` (opened under U8-P9's shared `<store>.maintenance.lock` flock, `C0`), and conversation bodies live in native engine stores ([opc-engine-stores.md](opc-engine-stores.md)). Restart crash-protocol extras (`[ap:95BZJ7]`) and Manager native-subagent code (`claude_headless/quick_agent.py`, `frontdoor.py`, `[ap:U2PV19]`) are deleted.

## 1. Two-table schema, module boundaries (`store.py`, `restart_record.py`, `transfer.py`), `H4 C2b`/`H6` host writes, and locks

```mermaid
flowchart TB
    subgraph CALLERS["Callers of restart_record.py & transfer.py (H1 · H4 C2b · H6)"]
        RST["claude_headless/restart.py<br/>warm & account restart"]
        HSTART["claude_headless/host_start.py<br/>plain start & recovery"]
        SERVE["claude_host.py serve (host.py · launch.py · antigravity.py)<br/>startup schema + drain · SO_PEERPIDFD peer attestation (H4 C2b / H6)<br/>H6 sealed one-shot Claude writer + I-3 delete-guard denial notices<br/>ZERO agents.json on fresh Manager launch (H4 [ap:U2PV19])"]
        OC_RST["oc_claude_restart.py<br/>operator CLI"]
        XFER["claude_headless/transfer.py (C7 one-time; deleted step 11)<br/>transfer_host_at_c7: copies live Claude + live/closed Neon<br/>into engine.sqlite3 + X6 purges.pending -> drop_legacy_tables()"]
    end

    subgraph OWNER["Host Store Modules · scripts/claude_headless/"]
        RLOCK["<state_root>/restart.lock<br/>(explicit mutual-exclusion flock;<br/>serializes start, restart, recover, compact;<br/>NEVER probed as process-exit predicate)"]
        HLOCK["<state_root>/host.lock<br/>(single-instance owner lock taken before spawn<br/>and inherited by serve; non-blocking flock<br/>is kernel answer that no serve lives)"]
        REC["claude_headless/restart_record.py · RestartRecord<br/>sole SQL writer/reader of restart_operations<br/>and restart_drained_streams (zero second DDL)"]
        HSTORE["claude_headless/store.py · Store<br/>plain inline WAL · synchronous=FULL · foreign_keys=ON · 0o600<br/>HOST_WAL_LIMIT = 64 MiB · ensure_schema ·<br/>present_legacy_tables · drop_legacy_tables()"]
    end

    subgraph HDB["host.sqlite3 · strictly 2 tables (0 meta keys · 0 quota_frames)"]
        ROPS["restart_operations<br/>op_id · kind (start | warm | account | compact)<br/>phase · old_host_* · new_host_*<br/>old_host_drained · timestamps · outcome"]
        RDRN["restart_drained_streams<br/>child FK -> restart_operations(op_id)<br/>streams named by exiting host drain<br/>(valid for first successor only)"]
    end

    subgraph ENGINE["Separate Stores (never mirrored in host.sqlite3)"]
        EDB[("engine.sqlite3 (shared maintenance.lock flock · C0)<br/>state (v6) · login · neon_gate (H2 singleton id=1) ·<br/>purge · warm (v2 warm_bases + idx_warm_bases_active_until · W1)")]
        NAT[("Native Engine Stores<br/>Claude JSONL · OpenCode DB<br/>Antigravity native + run_dir spool")]
    end

    RST --> RLOCK
    HSTART --> RLOCK
    SERVE --> HLOCK
    OC_RST --> RLOCK
    RLOCK --> REC --> HSTORE
    HLOCK --> HSTORE
    XFER -->|"copies rows + X6 purges.pending"| EDB
    XFER -->|"drop_legacy_tables() after Neon count check"| HSTORE
    HSTORE --> ROPS
    HSTORE --> RDRN
    SERVE -->|"Unit 2 writers (sessions, messages, login, neon_gate)"| EDB
    SERVE -. "native I/O only" .-> NAT
```

## 2. Restart and host-only compaction phase machine

```mermaid
stateDiagram-v2
    [*] --> planned: acquire restart.lock + ensure_schema
    planned --> stopping_old: health witness + pidfd SIGTERM to old serve
    stopping_old --> old_stopped: old host serves health & I-8 actuators,<br/>records restart_drained_streams + old_host_drained,<br/>exit event observed + host.lock free
    old_stopped --> compacting: kind == compact (host-only repeatable steps)
    old_stopped --> starting_new: kind in (start, warm, account)<br/>spawn new serve (new_host witness -> go pipe -> ready pipe)
    compacting --> completed: compaction verified
    starting_new --> completed: ready pipe answered
    planned --> aborted: pre-stop refusal
    stopping_old --> failed_uncertain: witness or stop error
    starting_new --> failed_uncertain: spawn or ready failure
```

## 3. Disposed pre-C7 tables, keys, modules, and side files (`2a578068a`)

| Category | Disposition at C7 (`H1` `store.py` + `transfer.py`, `H2` `neon_gate`, `H4`, `[ap:HAOAN5]`, `[ap:U2PV19]`) |
|---|---|
| **12 state-copy tables** | Dropped by `Store.drop_legacy_tables()` after `transfer_host_at_c7`: `sessions`, `receipts`, `controls`, `agy_sessions`, `agy_sends`, `agy_versions`, `agy_cards`, `agy_backfill`, `agy_live`, `agy_delivery`, `stream_ends`, `agy_sources`. Replaced by `engine.sqlite3` core tables (`sessions`, `messages`, `programs`). |
| **15 legacy mechanism & metadata tables** | Dropped by `Store.drop_legacy_tables()`: `quota_checks`, `observer_recoveries`, `recoveries`, `observations`, `background_task_inputs`, `agenda`, `escalations`, `results`, `agy_events`, `agy_event_order`, `agy_meta`, `cards`, `catalog_meta`, `workflowy_invocations`, and **`meta` (all 16 legacy keys removed — 0 keys kept)**. `lifecycle.neon_gate` lives in `engine.sqlite3` module `neon_gate` (`scripts/engine/neon_gate/schema.py`, singleton `id=1`, `state IN ('open','closed')`, CAS `version`). |
| **`quota_frames`** | **Not built** (`F1+F3`): Claude admission reads live provider usage + profile answers at the start act; zero cached rate-limit frame table exists in `host.sqlite3`. |
| **Host-assisted Neon native restore & tombstones** | **Deleted** (`[ap:HAOAN5]`): Antigravity is purge-only; `host.sqlite3` holds zero native tombstone tables or reinstate records. |
| **Deleted durability, subagent & side-store modules** | `claude_headless/{syncer,workflowy,restart_state,reader,call_timing,quick_agent,frontdoor}.py`, `claude_headless/catalog/**` deleted whole. |
| **Deleted private side files** | `host-start-receipt.json`, `call-timings.jsonl`, `sync-boundary`, legacy restart JSON/locks deleted. `<sid>/owner.lock` is never probed via `lock_free`. |
