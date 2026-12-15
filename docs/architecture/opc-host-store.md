# Host persistence, `host.sqlite3` schema, durability, and restart lifecycle

**Beacon tag:** `opc-host-store`.
**Related diagrams:** [host core, front door and health](opc-host-core.md) (`opc-host-core`), [Claude host sessions](opc-claude-host-sessions.md) (`opc-claude-host-sessions`), [Neon host](opc-neon-host.md) (`opc-neon-host`), [engine stores](opc-engine-stores.md) (`opc-engine-stores`), [trim and History](opc-trim.md) (`opc-history`, `opc-trim`), [stores and retention](opc-stores.md) (`opc-stores`).
**Status:** Drafted against locked Destination 2 contracts at `d2/part2 @ 51fe65433` (tree `2d81d715f86ea29a8df7520d7019a8fa7fcab99d`): Unit 3 LOCK `[ap:FWA0FU]` (`U3-P2`, `3e` built `@2d7334ca2`), F1+F3 LOCK `[ap:8F4HCI]`, and Dan `[ap:HAOAN5]`. Pending `10d` final source-edge check against merged `d2/part2` tip.

`host.sqlite3` (`0o600`, SQLite WAL, `PRAGMA foreign_keys = ON`, `PRAGMA journal_size_limit = 64 MiB` via `HOST_WAL_LIMIT`, plain inline `PRAGMA synchronous = FULL`) is strictly the Claude/Neon host's **restart and compaction record**. It holds **zero** program, session, message, receipt, card, metadata, or conversation-body state: every managed session fact lives in `engine.sqlite3` (Unit 2), and conversation bodies live in native engine stores ([opc-engine-stores.md](opc-engine-stores.md)). No other component reads `host.sqlite3` to decide any program, session, or message fact.

## 1. Two-table schema, lock ownership, and store boundary

```mermaid
flowchart TB
    subgraph CALLERS["Sole Callers of restart_record.py (Unit 3)"]
        RST["claude_headless/restart.py<br/>warm & account restart"]
        HSTART["claude_headless/host_start.py<br/>plain start & recovery"]
        SERVE["claude_host.py serve<br/>startup schema + drain"]
        OC_RST["oc_claude_restart.py<br/>operator CLI"]
    end

    subgraph OWNER["Single Store Owner: claude_headless/restart_record.py"]
        RLOCK["<state_root>/restart.lock<br/>(explicit mutual-exclusion flock;<br/>serializes start, restart, recover, compact;<br/>NEVER probed as process-exit predicate)"]
        HLOCK["<state_root>/host.lock<br/>(single-instance owner lock taken before spawn<br/>and inherited by serve; non-blocking flock<br/>is kernel answer that no serve lives)"]
        REC["RestartRecord<br/>plain inline WAL · synchronous=FULL<br/>foreign_keys=ON · 0o600<br/>HOST_WAL_LIMIT = 64 MiB"]
        DROP["drop_legacy_tables() · one transaction at C7 step 8<br/>(after backup & host transfer)<br/>drops all 27 legacy tables incl. meta"]
    end

    subgraph HDB["host.sqlite3 · strictly 2 tables (0 meta keys · 0 quota_frames)"]
        ROPS["restart_operations<br/>op_id · kind (start | warm | account | compact)<br/>phase · old_host_* · new_host_*<br/>old_host_drained · timestamps · outcome"]
        RDRN["restart_drained_streams<br/>child FK -> restart_operations(op_id)<br/>streams named by exiting host drain<br/>(valid for first successor only)"]
    end

    subgraph ENGINE["Separate Stores (never mirrored in host.sqlite3)"]
        EDB[("engine.sqlite3 (Unit 2)<br/>state · login · neon_gate · warm<br/>sole store for sessions, messages,<br/>programs & neon_gate")]
        NAT[("Native Engine Stores<br/>Claude JSONL · OpenCode DB<br/>Antigravity native + run_dir spool")]
    end

    RST --> RLOCK
    HSTART --> RLOCK
    SERVE --> HLOCK
    OC_RST --> RLOCK
    RLOCK --> REC
    HLOCK --> REC
    REC --> ROPS
    REC --> RDRN
    REC --> DROP
    DROP -. "removes all 27 legacy tables" .-> HDB
    SERVE -->|"Unit 2 writers (sessions, messages)"| EDB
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

## 3. Disposed pre-C7 tables, keys, modules, and side files

| Category | Disposition at C7 (Unit 3 `U3-P2`, F1+F3 `[ap:8F4HCI]`, Dan `[ap:HAOAN5]`) |
|---|---|
| **12 state-copy tables** | Dropped by `drop_legacy_tables()`: `sessions`, `receipts`, `controls`, `agy_sessions`, `agy_sends`, `agy_versions`, `agy_cards`, `agy_backfill`, `agy_live`, `agy_delivery`, `stream_ends`, `agy_sources`. Replaced by `engine.sqlite3` core tables (`sessions`, `messages`, `programs`). |
| **15 legacy mechanism & metadata tables** | Dropped by `drop_legacy_tables()`: `quota_checks`, `observer_recoveries`, `recoveries`, `observations`, `background_task_inputs`, `agenda`, `escalations`, `results`, `agy_events`, `agy_event_order`, `agy_meta`, `cards`, `catalog_meta`, `workflowy_invocations`, and **`meta` (all 16 legacy keys removed — 0 keys kept)**. `lifecycle.neon_gate` moves to `engine.sqlite3` module `neon_gate`. |
| **`quota_frames`** | **Not built** (`F1+F3` `[ap:8F4HCI]`): Claude admission reads live provider usage + profile answers at the start act; zero cached rate-limit frame table exists in `host.sqlite3`. |
| **Host-assisted Neon native restore & tombstones** | **Deleted** (`[ap:HAOAN5]`): Antigravity is purge-only; `host.sqlite3` holds zero native tombstone tables or reinstate records. |
| **Deleted durability & side-store modules** | `claude_headless/syncer.py` (multi-threaded group sync, `sync_switch`, `sync-boundary`), `claude_headless/workflowy.py`, `claude_headless/restart_state.py`, `claude_headless/reader.py`, `claude_headless/catalog/**`, `claude_headless/call_timing.py` deleted whole. |
| **Deleted private side files** | `host-start-receipt.json`, `call-timings.jsonl`, `sync-boundary`, `RestartControl` JSON/locks deleted. `<sid>/owner.lock` is never probed via `lock_free`. |
