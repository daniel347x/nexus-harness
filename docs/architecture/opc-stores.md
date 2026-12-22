# Harness stores: sole writers, read paths, retention, and backup groups

**Beacon tags:** `opc-stores`, `opc-data-map`, `opc-history`.
**Related diagrams:** [data map](opc-data-map.md) (`opc-data-map`), [host store](opc-host-store.md) (`opc-host-store`), [engine stores](opc-engine-stores.md) (`opc-engine-stores`), [trim and History](opc-trim.md) (`opc-trim`, `opc-history`), [usage store](opc-usage-store.md) (`opc-usage-store`), [memory stores](opc-memory.md) (`opc-memory`), [backup and custody](opc-backup.md) (`opc-backup`).
**Status:** Replaced whole against merged `2a578068a` source (`scripts/engine/store.py`, `scripts/oc_engine_retention.py`, `scripts/engine/warm/schema.py` v2, `scripts/engine/proxy/store.py`, `scripts/engine/refusals/store.py`, `scripts/claude_headless/{store,restart_record}.py`, `scripts/oc_usage_db.py`, `scripts/oc_mem.py`, `scripts/oc_history.py`, `scripts/backup/*`, `config/backup.json`, `config/field_ownership.toml`; `C0`, `W1`, `K1`, `O7`/`O8`, `J2`, `9h`, `[ap:HAOAN5]`, `[ap:TNKX15]`, `[ap:ERM79I]`, `[ap:U2PV19]`, and `[ap:CDRNX9]` applied). Section 3 documents the same-user daily census process-memory route (`scripts/adapters/os_probes.py`, `scripts/oc_census.py`, `config/census.json`, `scripts/systemd/oc-census.service`, `scripts/oc_managers.py`; `[ap:4R6OCU]` rev 2).

Every persistent store in the Engine Room has **one** owner, **one** read contract, an explicit retention rule, and an explicit backup group. Managed state lives exclusively in `engine.sqlite3` (`Store.open`/`Store.reader` share the U8-P9 `<store>.maintenance.lock` flock; `Room` is the sole read path); `host.sqlite3` holds only Claude/Neon restart records; Antigravity/Neon conversation files are purge-only (zero raw `.tar.gz` archive and excluded from Group C backup per Dan `[ap:TNKX15]`).

## 1. Store topology: sole writers, readers, retention, and backup boundary

```mermaid
flowchart LR
    subgraph STATE["Managed State & Host Restart Stores"]
        EDB[("engine.sqlite3<br/>20 write modules · 23 kept schemas (declared versions: state v17 · warm v2 · relay v2 · boom v4)<br/>shared <store>.maintenance.lock flock (C0/U8-P9)<br/>sole reader: Room (I-4)")]
        RET["job:oc-engine-retention (oc_engine_retention.py · daily)<br/>3 independent single-module steps:<br/>1) state drop_body + incremental_vacuum<br/>2) proxy ProxyStore.prune_older_than<br/>3) refusals prune_refusals (30 d)"]
        HDB[("host.sqlite3 (0o600 · WAL 64 MiB)<br/>sole writer: claude_headless/restart_record.py<br/>2 tables: restart_operations · restart_drained_streams<br/>(ZERO session/message/meta state)")]
    end

    subgraph ANALYTICS["Derived Read-Only Analytics & Search Stores"]
        UDB[("usage.sqlite (v9)<br/>sole writer: oc_usage_db.py<br/>usage-db-{build,sample,backup}.{service,timer} (J2)<br/>order-closed fold + refusals + login observations + meter_builds<br/>purged-only permanent settlement; reversible stopped-generation marks")]
        MDB[("index.sqlite3 + vectors/ + claims.sqlite3<br/>sole writer: oc_mem.py<br/>L1–L5 search & hourly claims")]
        WFS[("workflowy-size/status.json + nights/<br/>sole writer: oc_wfsize.py<br/>30-night retention")]
    end

    subgraph HISTORY["History, Archives & Native Engine Stores"]
        ADB[("archive.sqlite3 + .tar.gz originals<br/>sole writer: oc_history.py<br/>reduced History (3 engines)<br/>originals: Claude & OpenCode ONLY")]
        NAT[("Native Engine Stores & Host Run Roots<br/>Claude ~/.claude/projects/<slug>/*.jsonl (native transcript)<br/>OpenCode opencode.db (HTTP API)<br/>Neon ~/.gemini/antigravity-cli/brain/<cid>/.../transcript_full.jsonl (purge-only [ap:TNKX15])<br/>Host run_dir/g<gen>/stdout.bin wire spools (running-phase truncate: Host; final root: F2)")]
        WFA[("Workflowy archives & nexus-data Git<br/>oc_archive_{cut,sealed,daily} · oc_carry_forward<br/>oc_export.py -> nexus-data")]
    end

    subgraph BACKUP["Backup Vault & Manager Library (O7/O8/J2 · scripts/backup/*)"]
        BAK["config/backup.json Asset Catalog v2 (14-day ladder)<br/>6 pause-class wsl-backup-* units (X-12 check_timer_registry_for_enable)<br/>Group A (.config/antigravity) · Group C (Claude only)<br/>Group D (archive.sqlite3) · Group F (host.sqlite3)<br/>Group J (antigravity-known-good) · Group N (engine.sqlite3)"]
    end

    RET -->|"single-module Store.write"| EDB
    EDB -->|"Room (I-4)"| UDB
    EDB -->|"Room (I-4)"| MDB
    EDB -->|"Room (I-4)"| ADB
    EDB -->|"Room (I-4)"| WFA
    NAT -->|"pure {claude,opencode,agy}_records.py"| ADB
    NAT -->|"pure engine readers"| UDB
    ADB -->|"read-only reduced History"| MDB
    EDB -. "Group N + exclusive maintenance.lock restore" .-> BAK
    HDB -. "Group F" .-> BAK
    ADB -. "Group D" .-> BAK
    UDB -. "usage-db-backup" .-> BAK
    NAT -. "Group C (Claude native + shared host state root w/ exclusions; Neon native excluded)" .-> BAK
```

## 2. Store-by-store ownership, retention, and backup contract (`2a578068a`)

| Store | Sole writer | Readers | Retention rule | Backup group / notes |
|---|---|---|---|---|
| `engine.sqlite3` | `Store.write` (20 modules, `scripts/engine/store.py`; U8-P9 shared `maintenance.lock` flock, `create=False` default) | `Room` (`scripts/engine/room.py`, 135 methods, I-4) | `job:oc-engine-retention` (`scripts/oc_engine_retention.py`, `oc-engine-retention.{service,timer}`): fail-closed `message_body_retention_days` (`drop_body` + `incremental_vacuum`), `proxy_exchange_retention_days` (`ProxyStore.prune_older_than`), fixed 30 d `prune_refusals`; `warm_bases` v2 (`idx_warm_bases_active_until`) | Group N (`scripts/backup/vault.py` exclusive `maintenance.lock` restore + `messages.mark_restored`); zero `records` table (`[ap:ERM79I]`) |
| `host.sqlite3` | `claude_headless/restart_record.py` (opened via `claude_headless/store.py`) | `claude_headless/{restart,host_start}.py`, `oc_claude_restart.py` | 2 restart tables only; C7 `transfer_host_at_c7` drops all 27 legacy tables | Group F; zero `meta` keys, zero `quota_frames`, zero Neon tombstones (`[ap:HAOAN5]`) |
| `usage.sqlite` | `scripts/oc_usage_db.py` (`usage-db-build.{service,timer}`) | `oc.sh usage_db`, `oc.sh usage`, `oc_meter_check`, Manager App (`9h` UI) | Due daily `usage_db_horizon.run_daily` calls the order-closed `fold` (`fold_anchor_id`), reading / `meter_builds` retention and `PRAGMA incremental_vacuum`; `VACUUM` runs only when the ledger first needs conversion to incremental auto-vacuum | `usage-db-backup.{service,timer}` compressed copy to Manager Library (X-12 gated in `J2`) |
| `index.sqlite3` / `vectors/` / `claims.sqlite3` | `scripts/oc_mem.py` (`oc-mem-ingest`, `oc-mem-claims`) | `oc.sh mem search \| show \| walk \| status` | `oc.sh mem prune` strictly on recorded timestamps (zero `st_mtime` fallback) | Declared Group M backs up the search index, including paid embeddings; Group P backs up authoritative `claims.sqlite3`. A search index or one-way Git render is not a claims-database restore; complete preservation and recovery remain required |
| `archive.sqlite3` + originals | `scripts/oc_history.py` (History) + `scripts/history_trim.py` (F2 originals) | `oc.sh history`, `oc_mem.py` (read-only), `history_trim.restore` | Permanent reduced History; `.tar.gz` originals for Claude & OpenCode only | Group D (`archive.sqlite3`); zero new Neon `.tar.gz` originals (`[ap:TNKX15]`) |
| Native engine stores & host wire spools (`run_dir/g<gen>/stdout.bin` vs native `transcript_full.jsonl` / `*.jsonl`) | Each engine (native transcripts) + Claude/Neon host (`run_dir` spools/channels) | Pure `scripts/{claude,opencode,agy}_records.py` (native transcripts); host `channels` / `adoption` (wire spools) | Running-phase superseded drained stdout zero-length retirement via `Host.truncate_superseded_stdout` (`live_state == 'running'`, excluding replay spool; no root/sibling removal; *Tolerated:* stopped sessions wait until resume or F2 purge; D2-023 direct-root residue waits for F2); final recorded run-root & native removal solely via F2 `purges` (`history_trim.py`, with typed Claude FIFO `runtime_channels`); unowned foreign Claude/Neon plain unlink (`[ap:HAOAN5]`) | Group C covers Claude native plus shared host state root with declared exclusions; Neon native raw `conversations`/`brain`/`annotations`/`hooks.bin` excluded (`[ap:TNKX15]`; `.config/antigravity` in Group A, binary in Group J) |
| Workflowy exports & `workflowy-size/` | `oc_archive_{cut,sealed,daily}.py`, `oc_carry_forward.py`, `oc_export.py`, `oc_wfsize.py` | NEXUS archives, `nexus-data` Git, `oc_managers.py`, `oc_census.py` | `workflowy-size/nights/` 30-night retention; `archive_daily` / `carry_forward` receipt count retention | Library `workflowy/` folder + `nexus-data` Git; `oc_archive.py` watch census covers 23 locations (deleted `CACHE_DIR` removed in `G2`) |

## 3. Daily census rule ownership and process-memory route

Each named rule is judged once on its own status line. A dependent windowed
store retains its configured rule id and checks its own size, not another copy
of the rule's failure or staleness. The rule item carries the writer's status
record once. Current owners are explicitly assigned in `config/census.json`;
the census projects `owner` into item detail rather than discovering successors.

Process-memory sampling for the six daily census alarm lines lives in one adapter function (`scripts/adapters/os_probes.py::list_processes`), scoped by kernel UID ownership (`os.lstat(entry).st_uid == os.geteuid()`). Other users' entries are skipped before reading fields. Each own-user `ProcessSample` preserves a denied `exe`, `argv`, `rss` or `comm` as `None` with its OS error in `field_errors`; the census applies its existing match predicates per field, so only genuinely unresolved totals become not known. Unreadable root/lstat, unexpected OS errors and malformed `statm` remain scan-wide `OsProbeUnknown`.

```mermaid
flowchart LR
    UNIT["oc-census.service / .timer (daily 19:30 UTC)<br/>User=@USER@ (installed: daniel347x) · Group=@USER@<br/>ExecStart: source prune -> oc.sh census<br/>(Sundays: census --tables, census --weekly)"]
    CFG["config/census.json: assigned owners, rule ids and limits<br/>6 kind=process, way=alarm, judged_from=now lines:<br/>memory:host (2 GiB) · memory:opencode (2 GiB)<br/>memory:app (3 GiB) · memory:keeper (2 GiB)<br/>memory:proxy (2 GiB) · pty (4 GiB)"]
    RULE["named rule status lines: one writer record each<br/>daily_record / runtime_prune check failure and staleness once"]
    SIZES["dependent windowed store lines<br/>configured rule id; independent size and SQLite divergence checks"]
    PROC[("/proc/&lt;pid&gt; (kernel procfs)<br/>other-UID entries (e.g. /proc/1) skipped by st_uid<br/>own-UID entries (st_uid == os.geteuid()) sampled")]
    LP["adapters.os_probes.list_processes(proc_root=proc)<br/>sole production caller: oc_census.measure<br/>uid = os.geteuid(); skips other UIDs and exited entries<br/>independent exe/argv/rss/comm; denied field or missing comm<br/>stays None with its OS error in field_errors"]
    MATCH["oc_census.measure -> _process_reading(spec, rows, home)<br/>measure caches the sample list once, including nullable fields<br/>existing exe + optional comm/script/args predicates:<br/>any known mismatch excludes; otherwise missing required field is unresolved<br/>unresolved membership or unreadable matched RSS -> value=None + PID/field/error<br/>known matching PIDs retained; no subtotal; 0 matches stays unknown"]
    CATCH["oc_census.measure per-line RuntimeError catch<br/>(only on OsProbeUnknown; bypasses source() wrapper)<br/>sets value=None, missing='OsProbeUnknown: not known (...)'<br/>does NOT add to report['source_errors']"]
    JUDGE["oc_census.judge<br/>complete total -> clear / crossed against GiB limit<br/>value is None -> unknown (retains prior open causes)"]
    MAIN["oc_census.main<br/>exits 1 ONLY on source_errors or Mail failure"]
    RPT[("~/.local/state/opencode-companion/census/<br/>YYYY-MM-DD.json (60-day retention)<br/>written atomically by save_report")]
    MAIL["publish_items -> Mail.send<br/>(kind=notice, to=role:inbox, job:oc-census;<br/>skipped under --report-only)"]
    CLI["oc.sh census --status [--all] [--json]<br/>(oc_census.status: stale &gt; 36 h,<br/>visible error on corrupt report)"]
    MGR["oc.sh managers (Stores: line)<br/>oc_managers.read_stores_status -> oc_census.status()"]

    UNIT --> MAIN
    CFG --> MAIN
    MAIN --> RULE & SIZES
    RULE --> JUDGE
    SIZES --> JUDGE
    MAIN --> LP
    PROC --> LP
    LP -- "own-user ProcessSample list<br/>(observed values + field-local unknowns)" --> MATCH
    LP -- "scan-wide OsProbeUnknown<br/>(unreadable root/lstat, unexpected OS error, bad statm)" --> CATCH
    MATCH --> JUDGE
    CATCH --> JUDGE
    JUDGE --> RPT
    JUDGE --> MAIL
    RPT --> CLI
    RPT --> MGR
```

### Six process lines (`config/census.json`)

| Line | Match criteria (`_process_reading`) | Alarm limit | Basis |
|---|---|---|---|
| `memory:host` | `exe` `*/python*`, `comm` `python*`, `argv[1:]` runtime or repo `scripts/claude_host.py` | 2 GiB (`2147483648`) | rev 3 §4.8, host core only |
| `memory:opencode` | `exe` `*/opencode`, `argv[1:]` contains `serve` | 2 GiB (`2147483648`) | rev 3 §4.8 |
| `memory:app` | `exe` `*/python*`, `argv[1:]` runtime or repo `transcription-pane/server.py` | 3 GiB (`3221225472`) | rev 3 §4.8 |
| `memory:keeper` | `exe` `*/python*`, `argv[1:]` runtime or repo `scripts/oc_engine.py`, `args` contains `run` | 2 GiB (`2147483648`) | rev 3 §4.8 |
| `memory:proxy` | `exe` `*/python*`, `argv[1:]` runtime or repo `proxy/oc_payload_proxy.py` | 2 GiB (`2147483648`) | rev 3 §4.8 |
| `pty` | `exe` `*/opencode-pty`, `argv[1:]` contains `daemon` | 4 GiB (`4294967296`) | rev 3 §5.8, S7 |

### Failure, boundary, and tolerated semantics

- **Same-user kernel scoping:** `scripts/adapters/os_probes.py::list_processes` reads `uid = os.geteuid()` once per call and checks `os.lstat(entry).st_uid != uid` inside each numeric `/proc/<pid>` entry before reading `exe`, `cmdline`, `statm`, or `comm`. Other-UID entries and mid-read exits (`FileNotFoundError`/`ProcessLookupError` on ownership, `exe`, `cmdline` or `statm`) are skipped cleanly.
- **Field-local unknowns:** A field's `PermissionError` (EACCES or EPERM) sets only that field to `None` and records its OS error in the sample's `field_errors`; remaining fields and processes are still read. A missing `comm` likewise stays not known, never an executable basename. Observed empty arguments, empty command names and zero RSS remain concrete values. There is no executable substitution, process-name exception or guessed RSS.
- **Line-local completeness:** `_process_reading` uses only the fields required by each line's existing predicates. A known mismatch excludes the process even when another required field is unreadable. With no mismatch, missing required fields leave membership unresolved. An unresolved candidate or a known match with missing RSS makes that line's complete `value` `None`, retains known matching `pids`, and names the unresolved PID, field and OS error in `missing`; no known subtotal is published as the total. Unused denied fields do not invalidate a line. A completed scan matching zero processes still yields `value: None`, `pids: []`, `missing: "no process matched the executable path"`, and `judgment: "unknown"` (never `0` or `"clear"`). `judge` retains prior open causes on `unknown`.
- **Scan-wide structural errors:** Unreadable `proc_root`, unreadable `os.lstat(entry)`, unexpected field OS errors, or malformed own-user `statm` (`ValueError`/`IndexError`) still raise `OsProbeUnknown` (`"not known (<reason>)"`). `oc_census.measure` caches a successful list, including nullable fields, once in `cache["processes"]`; on a scan exception it leaves that cache unset and records `value: None` and `missing: "OsProbeUnknown: not known (...)"` without adding to `report["source_errors"]`. Processes under a different UID remain outside this population, with no second sampler, PID registry or cgroup/unit-memory fallback.
- **Separate boundaries:** `memory:available` (`vitals_memory`), `memory:trim` (`daily_record`), `backup:{unit}` (`systemctl show` `MemoryPeak`), and Room managed session lifecycle stay separate from these six `/proc` RSS lines. Sibling probes in `scripts/adapters/os_probes.py` (`scan_proc_fds` with `hidden_count`, `parse_singleton_lock`, `find_singleton_locks`, `lock_held`) keep their all-user fail-closed backup/delete-guard semantics untouched.
