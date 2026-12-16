# Harness stores: sole writers, read paths, retention, and backup groups

**Beacon tags:** `opc-stores`, `opc-data-map`, `opc-history`.
**Related diagrams:** [data map](opc-data-map.md) (`opc-data-map`), [host store](opc-host-store.md) (`opc-host-store`), [engine stores](opc-engine-stores.md) (`opc-engine-stores`), [trim and History](opc-trim.md) (`opc-trim`, `opc-history`), [usage store](opc-usage-store.md) (`opc-usage-store`), [memory stores](opc-memory.md) (`opc-memory`), [backup and custody](opc-backup.md) (`opc-backup`).
**Status:** Replaced whole against joined `346e1db56` source (`scripts/engine/store.py`, `scripts/engine/proxy/store.py`, `scripts/engine/refusals/store.py`, `scripts/claude_headless/{store,restart_record}.py`, `scripts/oc_usage_db.py`, `scripts/oc_mem.py`, `scripts/oc_history.py`, `config/backup.json`; `[ap:HAOAN5]`, `[ap:TNKX15]`, `[ap:ERM79I]`, `[ap:U2PV19]` applied). Consumer-pending for `10d`: `O7`/`O8` backup restore/catalog clients and `C0` residual retention hookup.

Every persistent store in the Engine Room has **one** owner, **one** read contract, an explicit retention rule, and an explicit backup group. Managed state lives exclusively in `engine.sqlite3` (`Room` is the sole read path); `host.sqlite3` holds only Claude/Neon restart records; Antigravity/Neon conversation files are purge-only (zero raw `.tar.gz` archive and excluded from Group C backup per Dan `[ap:TNKX15]`).

## 1. Store topology: sole writers, readers, retention, and backup boundary

```mermaid
flowchart LR
    subgraph STATE["Managed State & Host Restart Stores"]
        EDB[("engine.sqlite3<br/>20 write modules · 23 kept schemas<br/>sole reader: Room (I-4)<br/>incl. proxy_exchanges + 30 d refusals_events")]
        HDB[("host.sqlite3 (0o600 · WAL 64 MiB)<br/>sole writer: claude_headless/restart_record.py<br/>2 tables: restart_operations · restart_drained_streams<br/>(ZERO session/message/meta state)")]
    end

    subgraph ANALYTICS["Derived Read-Only Analytics & Search Stores"]
        UDB[("usage.sqlite (v7)<br/>sole writer: oc_usage_db.py<br/>order-closed fold + refusals + login obs")]
        MDB[("index.sqlite3 + vectors/ + claims.sqlite3<br/>sole writer: oc_mem.py<br/>L1–L5 search & hourly claims")]
        WFS[("workflowy-size/status.json + nights/<br/>sole writer: oc_wfsize.py<br/>30-night retention")]
    end

    subgraph HISTORY["History, Archives & Native Engine Stores"]
        ADB[("archive.sqlite3 + .tar.gz originals<br/>sole writer: oc_history.py<br/>reduced History (3 engines)<br/>originals: Claude & OpenCode ONLY")]
        NAT[("Native Engine Stores<br/>Claude ~/.claude/projects/<slug>/*.jsonl<br/>OpenCode opencode.db (HTTP API)<br/>Neon ~/.gemini/antigravity-cli + run_dir spool<br/>(Neon purge-only [ap:TNKX15])")]
        WFA[("Workflowy archives & nexus-data Git<br/>oc_archive_{cut,sealed,daily} · oc_carry_forward<br/>oc_export.py -> nexus-data")]
    end

    subgraph BACKUP["Backup Vault & Manager Library (config/backup.json · O7/O8 clients pending 10d)"]
        BAK["Asset Catalog v2 (shared 14-day ladder)<br/>Group A (.config/antigravity) · Group C (Claude only)<br/>Group D (archive.sqlite3) · Group F (host.sqlite3)<br/>Group J (antigravity-known-good) · Group N (engine.sqlite3)"]
    end

    EDB -->|"Room (I-4)"| UDB
    EDB -->|"Room (I-4)"| MDB
    EDB -->|"Room (I-4)"| ADB
    EDB -->|"Room (I-4)"| WFA
    NAT -->|"pure {claude,opencode,agy}_records.py"| ADB
    NAT -->|"pure engine readers"| UDB
    ADB -->|"read-only reduced History"| MDB
    EDB -. "Group N + retention" .-> BAK
    HDB -. "Group F" .-> BAK
    ADB -. "Group D" .-> BAK
    UDB -. "usage-db-backup" .-> BAK
    NAT -. "Group C (Claude only; Neon excluded)" .-> BAK
```

## 2. Store-by-store ownership, retention, and backup contract (`346e1db56`)

| Store | Sole writer | Readers | Retention rule | Backup group / notes |
|---|---|---|---|---|
| `engine.sqlite3` | `Store.write` (20 modules, `scripts/engine/store.py`) | `Room` (`scripts/engine/room.py`, I-4) | `job:oc-engine-retention` (`drop_body`, `prune_refusals` 30 d); `ProxyStore` (`proxy_exchange_retention_days` from `scripts/.oc_config.json`) | Group N (`O7`/`O8` restore client pending `10d`); zero `records` table (`[ap:ERM79I]`) |
| `host.sqlite3` | `claude_headless/restart_record.py` (opened via `claude_headless/store.py`) | `claude_headless/{restart,host_start}.py`, `oc_claude_restart.py` | 2 restart tables only; C7 `transfer_host_at_c7` drops all 27 legacy tables | Group F; zero `meta` keys, zero `quota_frames`, zero Neon tombstones (`[ap:HAOAN5]`) |
| `usage.sqlite` | `scripts/oc_usage_db.py` (`usage-db-build`) | `oc.sh usage_db`, `oc.sh usage`, `oc_meter_check`, Manager App (`9h` pending `10d`) | Order-closed `usage_db_horizon.fold` (`fold_anchor_id`) + daily `VACUUM` | `usage-db-backup` compressed copy to Manager Library |
| `index.sqlite3` / `vectors/` / `claims.sqlite3` | `scripts/oc_mem.py` (`oc-mem-ingest`, `oc-mem-claims`) | `oc.sh mem search \| context \| status` | `oc.sh mem prune` strictly on recorded timestamps (zero `st_mtime` fallback) | Reconstructible from `archive.sqlite3`, `Room`, and maintained docs |
| `archive.sqlite3` + originals | `scripts/oc_history.py` (History) + `scripts/history_trim.py` (F2 originals) | `oc.sh history`, `oc_mem.py` (read-only), `history_trim.restore` | Permanent reduced History; `.tar.gz` originals for Claude & OpenCode only | Group D (`archive.sqlite3`); zero new Neon `.tar.gz` originals (`[ap:TNKX15]`) |
| Native engine stores + Neon wire spool (`transcript_full.jsonl`) | Each engine + Claude/Neon host (`run_dir` spool) | Pure `scripts/{claude,opencode,agy}_records.py` | F2 `purges` state machine (`history_trim.py`); unowned foreign Claude/Neon plain unlink (`[ap:HAOAN5]`) | Group C = Claude only (Neon raw `conversations`/`brain`/`annotations`/`hooks.bin` excluded `[ap:TNKX15]`; `.config/antigravity` in Group A, binary in Group J) |
| Workflowy exports & `workflowy-size/` | `oc_archive_{cut,sealed,daily}.py`, `oc_carry_forward.py`, `oc_export.py`, `oc_wfsize.py` | NEXUS archives, `nexus-data` Git, `oc_managers.py`, `oc_census.py` | `workflowy-size/nights/` 30-night retention; `archive_daily` / `carry_forward` receipt count retention | Library `workflowy/` folder + `nexus-data` Git |
