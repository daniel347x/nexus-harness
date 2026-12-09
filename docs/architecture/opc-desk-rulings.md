# The Desk's ruling store, read paths, and sibling scan patterns

**Beacon tags:** `opc-desk-rulings` (this focused slice: the Desk ruling store's writers, durable
request/delivery queue, readers, caches, and remaining full-scan/subprocess-per-record paths in the
Desk and memory data layer), beside `opc-memory` ([memory stores](opc-memory.md),
[Desk start & commands](opc-desk.md)), `opc-export` ([nexus-data lock](opc-export.md)), and
`opc-desk-delivery`.
**Drawn from:** `main` at `2cc3c369` (post-P4 S10: S10.1–S10.6 landed, before M1's read-only index
opener and state trim; live `nexus-data` move to WSL ext4 runs via `oc.sh export relocate --apply`).
This is the architecture as it exists today, faults included; it draws no planned fix.
**Scope:** where Desk rulings are written, queued, delivered, and stored after S10; every caller
that reads or mutates them; how the historical 801 `git show` incident unfolded and what
`[ap:75PI5Q]` plus P4 S10 changed versus left intact; what `index.sqlite3` already holds for
Level 5 (including its checked 730-day retention window); and every remaining full-scan or
subprocess-per-record pattern in the Desk/memory data layer.

Baseline scale observed read-only on 2026-12-07 (~08:18 EST, pre-S10; counts grow daily):
- `nexus-data` HEAD `bff8b56b2`: **811+ committed rulings** across day folders (growing ~150–200/day,
  **5.95 MiB+** working-tree bytes), **21 claim topic files** (251+ claims), `desk-modes.yaml`,
  `horizon.md`, `README.md`, plus post-S10 `memory/rulings/open-cards.json`.
- `~/.local/state/opencode-companion/memory/`: **408+ Desk run folders** (`desk/runs/DK-*/run.json`,
  growing ~70–100/day, never pruned), post-S10 `requests/active/` and `requests/done/` (serialized by
  `requests.lock`), `ingest.log` (**21.8 MiB+**, never rotated), `counters.json`.
- `~/.cache/opencode-companion/memory/`: `desk-rulings.sqlite3` (**7.18 MiB+**, added by `83f0d5cf`,
  schema v2) and `index.sqlite3` (**2.53 GiB+**, converted `schema_version=2`, `auto_vacuum=2`, WAL,
  730-day L5 retention).
- Active cards at that snapshot: **2** (`1` `to-dan`, `1` `to-manager`) out of 811 total rulings.

## Four overlapping stores for ruling state today

```mermaid
flowchart TB
    subgraph WRITERS["Desk and memory writers (zero oc_desk.main pre-write scan)"]
        RULE["oc_desk.cmd_rule<br/>confirm_offer -> find_existing_rule -> evaluate quote check -> allocate<br/>-> MemoryWriter.submit('rule') -> run.json -> complete() -> deliver_rule_request -> detached L5"]
        FIN["oc_desk.cmd_finish<br/>confirm_offer -> submit unsynced receipts -> drain_now -> block on IN_FLIGHT_STATES<br/>-> finish under run.lock -> read_rulings(paths/ruling_ids) -> card notice -> detached explain"]
        FATE["oc_desk.cmd_fate (close/confirm/overrule/wipe)<br/>read_rulings(ruling_id) -> MemoryWriter.submit('fate') -> complete()"]
        EXP["oc_desk.cmd_explain + _ExplainCard<br/>explicit ruling_id or backlog glob of all DK-*/run.json + Repo.show<br/>-> _ExplainCard.persist submits durable 'report' request"]
        MODE["oc_desk.cmd_mode<br/>MemoryWriter.submit('mode') -> complete()"]
        DELIV["oc_desk.deliver_rule_request / cmd_resolve_delivery / oc_export.cmd_run<br/>claim_delivery -> on_dispatch binding -> oc_steer -> reconcile_delivery (Door.look)<br/>oc_export drains pending under Repo.bulk() and advances active outside writer.lock"]
        CLM["claims.cmd_claim_add / _change_claim / cmd_claims_horizon<br/>read_topics (1 git show/topic outside lock) -> MemoryWriter.submit('claim'/'horizon')<br/>-> drain runs read_topics once inside writer.lock"]
    end

    MW["MemoryWriter + gitwriter.drain<br/>submit persists to requests/active/ under requests.lock before any wait;<br/>complete/drain_now take writer.lock via Repo.foreground() (waiting mark, blocking flock, 900 s)<br/>drain enforces batch.confirm_offer, Request trailer ancestry, pure HEAD appliers + open-cards.json"]
    WL[("writer.lock (.git/nexus-export-locks/)<br/>split from run.lock; Repo.bulk() yields to waiting marks;<br/>git gc detached at idle priority; timeout -> exit 4 queued")]
    CL[("counters.json.lock<br/>+ ls-tree & working-tree glob per DR id")]

    subgraph S1["Store 1 · Authoritative record (nexus-data Git; E: 9P until live export relocate to ext4)"]
        RMD["memory/rulings/YYYY/MM/DD/DR-*.md<br/>Markdown+YAML ruling files"]
        OCJ["memory/rulings/open-cards.json<br/>sorted active card IDs (updated atomically in rule/fate commits)"]
        CMD["memory/claims/*.md (topic files)<br/>desk-modes.yaml, horizon.md, README.md"]
    end

    subgraph S2["Store 2 · Local run & request state (~/.local/state/.../memory/, ext4)"]
        REQS["requests/active/ -> requests/done/ + requests.lock<br/>durable write & delivery queue (done 24h, failed 7d, uncertain retained)"]
        RUNS["desk/runs/DK-*/run.lock + run.json + batch.json + cards.json<br/>unbounded, never pruned (not scanned by main; scanned by backlog explain)"]
        CNT["counters.json"]
        ILOG["ingest.log (unbounded)"]
    end

    subgraph S3["Store 3 · Lazy read-time ruling cache (~/.cache/.../memory/, ext4, v2)"]
        RCACHE[("desk-rulings.sqlite3 (WAL)<br/>keyed by HEAD:memory/rulings tree SHA + blob SHA<br/>indexes: (outcome, state), (day) only<br/>no program/run/written_ts index; 2 s lock fallback")]
    end

    subgraph S4["Store 4 · Derived search index (~/.cache/.../memory/, ext4)"]
        IDX[("index.sqlite3 (WAL, schema v2, auto_vacuum=2)<br/>docs(level=5): meta_json minus notes; chunks/fts_l5/vec/edges<br/>730d L5 retention (admission + post-ingest prune)<br/>open_index opens RW + PRAGMA incremental_vacuum")]
    end

    subgraph READERS["Ruling readers"]
        COPEN["cmd_cards --open<br/>read_open_cards + read_rulings(ruling_ids)<br/>(bypasses Store 3 when open-cards.json exists)"]
        CARDS["cmd_cards (all / fallback)<br/>read_rulings(outcomes=CARDS)"]
        SETTLED["cmd_settled (--since)<br/>since_day + WITHOUT_DAN"]
        HIST["cmd_history (--since | --id)<br/>+ _report_view lead.json probes"]
        APP["Manager App: DeskHistory<br/>oc.sh desk history --json (90 s cap, 15 s cache)"]
        L5ING["l45_files.ingest_rulings<br/>GitRead pinned SHA diff + cat-file --batch<br/>skips >730d + retention.prune"]
        MEM["oc.sh mem search / show / walk<br/>+ desk_records.evaluate quote check"]
    end

    RULE --> CL --> CNT
    RULE -->|"ls-tree + working-tree glob"| RMD
    RULE -->|"submit + complete"| MW
    RULE -->|"project under run.lock"| RUNS
    RULE -->|"deliver outside writer.lock"| DELIV
    RULE -.->|"detached oc-desk-ingest-*"| L5ING
    FIN -->|"submit receipts + drain_now"| MW
    FIN -->|"finish under run.lock"| RUNS
    FATE -->|"submit + complete"| MW
    EXP -->|"backlog: all DK-*/run.json"| RUNS
    EXP -->|"submit 'report' + complete"| MW
    MODE -->|"submit + complete"| MW
    CLM -->|"submit + complete"| MW
    DELIV -->|"claim/reconcile/advance"| REQS
    DELIV -->|"submit receipts"| MW
    DELIV -->|"project delivery"| RUNS

    MW -->|"persist before wait"| REQS
    MW -->|"Repo.foreground()"| WL
    WL -->|"gitwriter.drain"| RMD
    WL -->|"atomic card list update"| OCJ
    WL -->|"claims/modes/horizon/seed"| CMD

    COPEN -->|"1 cat-file --batch"| OCJ
    COPEN -.->|"ruling_ids: day ls-tree + cat-file --batch"| RMD
    CARDS --> RCACHE
    SETTLED --> RCACHE
    APP --> HIST --> RCACHE
    RCACHE -.->|"tree SHA miss: ls-tree + cat-file --batch<br/>+ CSafeLoader YAML parse + SQLite write"| RMD
    HIST -.->|"--id: 1 day ls-tree + cat-file --batch"| RMD
    FATE -.->|"ruling_id: 1 day ls-tree + cat-file --batch"| RMD
    FIN -.->|"paths/ruling_ids: cat-file --batch"| RMD
    EXP -.->|"ruling_id or per-item Repo.show"| RMD
    L5ING -->|"15-min timer or detached child<br/>skips silently if ingest.lock held"| IDX
    L5ING -.->|"pinned commit diff"| RMD
    MEM -->|"open_index RW + incremental_vacuum"| IDX
    RULE -->|"evaluate quote check (RW open)"| IDX
```

## Write and read sequence (current `main` at `2cc3c369`)

```mermaid
sequenceDiagram
    autonumber
    participant C as Caller (Desk seat, Manager, App)
    participant D as oc_desk.py
    participant Q as requests/active/ (requests.lock)
    participant W as MemoryWriter + Repo.foreground + writer.lock
    participant G as nexus-data Git (E: 9P until relocate)
    participant RC as desk-rulings.sqlite3 (cache)
    participant I as index.sqlite3 (WAL, v2, 730d L5)

    Note over C,I: Write path (desk rule) — zero main() run-folder scan, durable request before wait
    C->>D: oc.sh desk rule --run DK-... --file draft.yaml
    D->>D: batch.confirm_offer(offer) if offered (withdrawn -> exit 1, zero writes)
    D->>Q: find_existing_rule(run, item_ref) (adopts existing active/projected request before DR alloc)
    D->>I: store.open_index() RW + commit() -> PRAGMA incremental_vacuum (desk_records.evaluate quote check)
    D->>G: allocate(): git ls-tree UTC day folder + working-tree glob under counters.json.lock
    D->>Q: MemoryWriter.submit('rule', dedupe=True) -> atomic fsync requests/active/<seq>-<id>.json
    D->>D: project_rule_requested into run.json under <run_dir>/run.lock
    D->>W: MemoryWriter.complete() -> Repo.foreground() (waiting mark + blocking writer.lock, <=1 export apply ahead, 900 s)
    W->>G: gitwriter.drain: confirm_offer, Request trailer ancestry check, write DR-*.md + open-cards.json, git commit
    Note over D,W: Wait expiry -> prints 'queued · <identity>' (exit 4); request stands in requests/active/ for next drain
    D->>Q: deliver_rule_request (outside writer.lock): claim_delivery -> on_dispatch binding -> oc_steer -> receipts request -> done (or uncertain)
    D--)I: ingest_level5: spawns detached oc-desk-ingest-* child (non-blocking; skips if ingest.lock held)

    Note over C,I: Read path A (desk cards --open) — bypasses desk-rulings.sqlite3 when open-cards.json exists
    C->>D: oc.sh desk cards --open
    D->>G: read_open_cards(): 1 git cat-file --batch for HEAD:memory/rulings/open-cards.json
    D->>G: read_rulings(ruling_ids=open_ids): ls-tree only those day folders + 1 git cat-file --batch

    Note over C,I: Read path B (desk settled --since / history --since / unfiltered desk cards)
    C->>D: oc.sh desk settled --since 24h
    D->>G: rev-parse HEAD:memory/rulings (tree SHA)
    alt tree SHA matches cache meta (one WAL read snapshot)
        D->>RC: SQL SELECT on (outcome, state) or (day)
    else tree SHA changed (every new ruling, fate, receipts or report commit)
        D->>G: git ls-tree -r -z <tree> (exact sampled tree SHA)
        D->>G: git cat-file --batch for changed blob SHAs (outside write lock)
        D->>RC: BEGIN IMMEDIATE: reconcile live rows + UPSERT/DELETE + update tree SHA + SELECT
    end
    Note over D,RC: On SQLite 2 s lock error or missing cache_dir: falls back to uncached day-folder ls-tree (when since_day set) + cat-file --batch
```

## Origin of the 801 `git show` incident and post-S10 evolution

1. **Born as an O(N) subprocess loop (`a45f61a4`, 2026-12-02 06:47 EST).** The initial Desk commit
   wrote `ruling_files()` (`git ls-files -- memory/rulings/**/*.md`) and `read_rulings()` as a
   three-line list comprehension running `git show HEAD:<path>` once per file. At birth there were
   fewer than 30 rulings, so the O(N) loop was invisible.
2. **Narrow selectors were bolted on for one caller only (`9cc9f9af` Dec 2, `56e943bb` Dec 3).**
   `since_day` and `ruling_id` were added to `read_rulings()` for `cmd_history` and the Manager
   App's single-ruling view (`GET /api/desk/history?id=…`). Four callers still scanned every ruling:
   `cmd_cards`, `cmd_settled`, `cmd_fate`, and `cmd_finish`.
3. **Failure at 801 files (`95a5d8ae`, 2026-12-07).** On WSL `/mnt/e` (9P), 801 `git show`
   subprocesses exceeded both 15 s and 90 s timeouts (`exit 124`, zero output) for `desk cards --open`
   and `desk settled` in Manager-Session-375 (`[ap:Y593N2]` §2), and hung `desk close DR-20261207-124`
   in Manager-Session-376 until killed.
4. **Near-term read stopgap (`[ap:75PI5Q]`, `83f0d5cf` + `28a3a303`, 2026-12-07).** Replaced the
   per-file `git show` loop in `read_rulings()` with single-process `git ls-tree -r -z` +
   `git cat-file --batch`, narrowed `cmd_fate` (`ruling_id=`), `cmd_finish` (`paths=`), and
   `cmd_settled` (`since_day=`), switched `formats.py` to `CSafeLoader`, and added Store 3 — the
   lazy read-time SQLite cache `desk-rulings.sqlite3` (v2 pinned tree-SHA reconciliation).
5. **P4 S10 (`S10.1–S10.6`, landed on `main` through `2cc3c369`) changed vs left intact:**
   - **Changed:** S10.1 split `run.lock` from `writer.lock` in `.git/nexus-export-locks/`, moved
     export preparation outside `writer.lock`, added `Repo.foreground()` waiting marks +
     `Repo.bulk()` yielding, and detached idle-priority `git gc`. S10.2 replaced direct
     drop-on-`Busy` writes with `MemoryWriter.submit` + `requests/active/` + `requests.lock` +
     `gitwriter.drain` (enforcing `batch.confirm_offer` and `Request:` trailer ancestry), moved
     post-commit delivery outside `writer.lock` with `on_dispatch` binding and `Door.look`
     reconciliation (`deliver_rule_request`, `reconcile_delivery`, `cmd_resolve_delivery`,
     `oc-desk-deliver-*`), and removed `oc_desk.main`'s pre-write run-folder scan (one-time
     `migrate_unsynced_runs_once` moved to `oc_export.cmd_run`). S10.3 added
     `memory/rulings/open-cards.json` (routing `cmd_cards --open` past `desk-rulings.sqlite3`) and
     day-folder-scoped uncached `since_day` / batched `ruling_ids=` reads. S10.4 detached
     `ingest_level5` into non-blocking `oc-desk-ingest-*`. S10.5 landed `oc.sh export relocate` +
     `publish_view` and deleted `gitwriter.recover`/`git-intent.json`. S10.6 added `export/status.json`.
   - **Left intact:** rulings remain Markdown files in `nexus-data` Git behind `writer.lock` (plus
     the `open-cards.json` sidecar); Store 3 (`desk-rulings.sqlite3`) remains for `settled`,
     `history --since`, and unfiltered `cards`; Store 2 (`desk/runs/`, `requests/`, `counters.json`,
     `ingest.log`) remains unpruned flat JSON/log files (`cmd_explain` backlog still globs every
     `DK-*/run.json` + per-item `Repo.show`); `allocate()` still globs working-tree rulings under
     `counters.json.lock`; `store.open_index` remains read-write with `PRAGMA incremental_vacuum`
     (M1's `open_reader` and state trim are not yet built).

## Every caller of Desk rulings (at `2cc3c369`)

| Caller | File & symbol | Selector & current path | Underlying I/O today |
|---|---|---|---|
| `desk cards --open` | `scripts/oc_desk.py:cmd_cards` | `l45_files.read_open_cards` (`HEAD:memory/rulings/open-cards.json`), then `read_rulings(ruling_ids=open_ids, outcomes=CARDS, states=('active',), exclude_states=('wiped',))` | 1 `cat-file --batch` for `open-cards.json`, then day-folder `ls-tree` + 1 `cat-file --batch` for only those active cards (**bypasses Store 3**; falls back to `read_rulings` / Store 3 only if `open-cards.json` is absent) |
| `desk cards` (all) | `scripts/oc_desk.py:cmd_cards` | `read_rulings(outcomes=CARDS, exclude_states=('wiped',))` | `git rev-parse HEAD:memory/rulings` + `desk-rulings.sqlite3` (on tree miss: full `ls-tree` + `cat-file --batch` + YAML parse + SQLite write; 2 s lock fallback: uncached full batch) |
| `desk settled [--since]` | `scripts/oc_desk.py:cmd_settled` | `read_rulings(since_day=…, outcomes=WITHOUT_DAN, exclude_states=('wiped',))` | Store 3 `desk-rulings.sqlite3` filtered by `day >= since_day`, then exact `written.at >= cutoff` in Python (uncached fallback lists only day folders `>= since_day` + 1 `cat-file --batch`) |
| `desk history [--since\|--id]` | `scripts/oc_desk.py:cmd_history` | `--id`: `read_rulings(ruling_id=…)` (1 day `ls-tree` + 1 `cat-file --batch`, bypasses Store 3). `--since`: Store 3 `read_rulings(since_day=…, errors=…)` | Plus `_report_view` per ruling with `report`: filesystem `is_dir`/`is_file`/`lead.json` read on `nexus-data` |
| Manager App Desk sheet | `transcription-pane/desk_history.py:DeskHistory` | Spawns `oc.sh desk history --json --since 1h\|6h\|24h\|7d\|0` or `--id`, and `oc.sh desk explain ID --json` | History: 90 s child timeout, 15 s in-memory reuse per key; `explain`: no timeout, shares in-flight starts per id, clears & generation-fences history cache |
| `desk rule` | `scripts/oc_desk.py:cmd_rule` | `batch.confirm_offer` → `find_existing_rule` → `open_index` quote check → `allocate` → `MemoryWriter.submit("rule")` → `complete()` → `deliver_rule_request` → detached `ingest_level5` | Durable `requests/active/` fsync + `Repo.foreground()` `writer.lock` (`gitwriter.drain` writes `DR-*.md` + `open-cards.json`) + `run.lock` projection + outside-lock delivery + non-blocking `oc-desk-ingest-*` |
| `desk finish` | `scripts/oc_desk.py:cmd_finish` | `batch.confirm_offer` → submits unsynced `receipts` requests → `MemoryWriter.drain_now()` → refuses if `IN_FLIGHT_STATES` → marks finished under `<run_dir>/run.lock` → `read_rulings(paths=run_paths)` + `read_rulings(ruling_ids=extra_ids)` | Batched `cat-file --batch` for this run's paths/ids only, card notice via `steer`, detached `desk explain` unless `claude-crunch.json` sets `desk_reports_auto: false` |
| `desk close\|confirm\|overrule\|wipe` | `scripts/oc_desk.py:cmd_fate` | `read_rulings(ruling_id=…)` outside lock → `MemoryWriter.submit("fate")` → `complete()` | 1 day `ls-tree` + 1 `cat-file --batch`, then `gitwriter._apply_fate` (`repo.show` + `update_open_cards_bytes` + commit) under `Repo.foreground()` `writer.lock` |
| `desk explain [IDs]` | `scripts/oc_desk.py:cmd_explain` + `_ExplainCard` | Explicit IDs: `read_rulings(ruling_id=…)` + `_ExplainCard.visit` `Repo.show` + `persist` durable `"report"` request. Backlog: globs all `DK-*/run.json` + per-item `Repo.show` | Per-card flock, `MemoryWriter` durable `"report"` request (`_apply_report` runs `repo.show` + commit under `writer.lock`); bare backlog still O(runs) + O(items) `git show` |
| `desk mode` | `scripts/oc_desk.py:cmd_mode` | `--show`: reads working-tree `memory/desk-modes.yaml`. Write: `MemoryWriter.submit("mode")` → `complete()` | `gitwriter._apply_mode` reads/writes `memory/desk-modes.yaml` under `Repo.foreground()` `writer.lock` |
| `desk resolve-delivery` / `deliver-request` | `scripts/oc_desk.py:cmd_resolve_delivery`, `cmd_deliver_request`, `deliver_rule_request` | `gitwriter.resolve_delivery` / `claim_delivery` / `reconcile_delivery` / `advance_delivered` on `requests/active/` | `requests.lock` JSON transitions, `Door.look` receipt verification, `MemoryWriter.submit("receipts")` + `drain_now` on `--confirmed` |
| Export tick request driver | `scripts/oc_export.py:cmd_run` | `migrate_unsynced_runs_once` → `Exporter.drain_pending` (`Repo.bulk()`) → `gitwriter.advance_active` (outside `writer.lock`) | Drains pending requests every minute; spawns `oc-desk-deliver-*` for `committed`/dead `delivering` rules and reconciles `uncertain` requests |
| Memory L5 ingest | `scripts/memory/l45_files.py:ingest_rulings` | `GitRead(nexus_data)`: `git diff --name-only l5_commit..HEAD -- memory/rulings` + `cat-file --batch` | Skips rulings older than 730 days (`retention.is_expired`), writes `docs(level=5)` (`notes` stripped from `meta_json`), `chunks`, `fts_l5`, `edges` under `ingest.lock`; `oc_mem.cmd_ingest` also runs `retention.prune` |
| Memory selftest | `scripts/oc_mem.py:cmd_selftest` | `SELECT key, meta_json FROM docs WHERE level=5 AND state!='wiped'` | Loads all L5 rows + per-row `SELECT 1 FROM edges` |

## What `index.sqlite3` already holds for Level 5 (and why it is not the ruling store today)

`index.sqlite3` (`docs WHERE level=5`) holds all non-expired rulings (`key = 'ruling:DR-…'`,
`state`, `program`, `path`, `event_ts`, `modified_ts`, `title`, and `meta_json` containing every
YAML field: `id`, `outcome`, `state`, `question`, `ruling`, `recommend`, `written`, `item`, `sent`,
`fate`, `attention`, `show_dan`, `report`, `rests_on`, `bar`, `bar_met`, `gate1`, `grill`, `waiting`,
`undoable`, `see_also`), plus grill notes rendered as `chunks` rows. It cannot serve authoritative
Desk reads today for four structural reasons:
1. **Asynchronous and skippable:** `cmd_rule` spawns a **detached** `oc-desk-ingest-*` child that
   skips silently if `ingest.lock` is held by the 15-min timer; `cmd_fate`, `receipts`, and
   `cmd_explain` do not trigger L5 ingest at all (waiting for the 15-min timer).
2. **Lossy projection:** `ruling_document` strips `notes` out of `meta_json` (turning them into
   stamp-stripped text chunks), and `docs` has no indexed columns for `outcome`, `run`, `report`, or
   `show_dan`.
3. **Retention-windowed cache:** L5 documents are gated at admission (`l45_files._ingest`) and
   pruned post-ingest (`oc_mem.cmd_ingest` → `retention.prune`) after **730 days**
   (`config/memory.json` and `scripts/memory/retention.py:30`, `DEFAULT_RETENTION_DAYS[5] = 730`),
   and the file is a rebuildable multi-GiB vector/FTS cache in `~/.cache/`.
4. **Write-lock contention on open:** `store.open_index` still opens it read-write and calls
   `commit()` → `PRAGMA incremental_vacuum` on every reader open (live `schema_version=2`,
   `auto_vacuum=2`), because M1's read-only `open_reader` is not yet built.

## Full-scan and subprocess-per-record patterns in the Desk/memory data layer (status at `2cc3c369`)

P4 S10 resolved two of the original fifteen patterns (`oc_desk.main`'s pre-write run-folder scan and
`cmd_rule`'s synchronous 900 s `ingest_level5` wait) and narrowed four more (`cmd_cards --open`,
`claims._change_claim`, `sync_receipts`, and `oc_export` prepare phase). Every pattern below is
checked against committed source at `2cc3c369`:

| # | File & symbol | Pattern / status at `2cc3c369` | Scale / trigger | Structural consequence |
|---|---|---|---|---|
| 1 | `scripts/memory/claims.py:read_topics`, `cmd_claim_add`, `_change_claim`, `cmd_claims_list`, `cmd_claims_horizon`, `_start_run` | **Still O(T) `git show` (narrowed in S10.2):** `read_topics` runs `repo.ls_files("memory/claims/")` then **one `git show HEAD:<rel>` subprocess per topic file**. `cmd_claim_add` calls it once outside lock (prepare) and `gitwriter._apply_claim` calls it once inside `writer.lock` (no longer twice inside lock); `_change_claim` now re-reads the single topic file inside `writer.lock` via `MemoryWriter` (fixing the old TOCTOU lost update), falling back to `read_topics` only if moved; `_apply_horizon` calls `read_topics` inside `writer.lock`. | 21+ topic files (251+ claims) → 1 `git show`/topic outside + 1 `git show`/topic inside `writer.lock` on `claim add` | O(T) subprocess loop under `writer.lock` on every claim add and horizon compile |
| 2 | `scripts/oc_desk.py:main` (line 2554) | **Resolved in S10.2:** pre-write scan of `desk/runs/DK-*/run.json` removed; `main()` runs zero repair preamble and takes zero `nexus-data` lock. One-time migration of pre-S10 unsynced runs moved to `gitwriter.migrate_unsynced_runs_once` (invoked once by `oc_export.cmd_run`). | Zero per-command scan | Fixed (historical folders remain unpruned on disk until M1 trim) |
| 3 | `scripts/oc_desk.py:cmd_explain` backlog mode (lines 2092–2108) + `_ExplainCard.visit`/`persist` | **Still present:** no-arg backlog globs and parses **every `DK-*/run.json` ever written**, then spawns **one `Repo.show` (`git show`) per item** of enrolled runs; `_ExplainCard.visit` runs another `Repo.show`, and `persist` submits a durable `"report"` request (`_apply_report` runs `repo.show` under `writer.lock`). | 408+ runs, unbounded | O(R) run scan + O(items) `git show` subprocesses whenever automatic backlog runs |
| 4 | `scripts/oc_desk.py:cmd_finish` / `sync_receipts` / `gitwriter._apply_receipts` | **Changed in S10.2:** `cmd_finish` (and `advance_delivered`) submit one durable `"receipts"` request per pathed item (superseding `sync_receipts`, which has zero production callers); `gitwriter.drain` runs `_apply_receipts` (`repo.show` + commit) once per item under `writer.lock`. | 1–N items per batch | Still O(items) `git show` + O(items) commits under `writer.lock` when draining receipts |
| 5 | `scripts/oc_desk.py:allocate` (lines 105–131) | **Still present:** under `counters.json.lock`, every DR allocation runs `git ls-tree` on the UTC day folder **plus** working-tree `folder.glob("DR-*.md")`; cold-start `"desk"` runs `git grep` over `HEAD` **plus** `folder.rglob("*.md")` reading every ruling file on disk. | ~150–200 files/day; all rulings on cold-start | Unbounded working-tree walk under exclusive counter lock (crosses 9P until live relocate) |
| 6 | `scripts/oc_desk.py:proxy_context` (lines 2353–2354) | **Still present:** runs `git ls-files -- programs/**/*--{core}--*/CARD.md quick/**/*--{core}--*/CARD.md` over the entire `nexus-data` Git index. | Whole `nexus-data` index (~90k files/yr) | Scans entire Git index on every Grill Me proxy start |
| 7 | `scripts/oc_desk.py:cmd_rule` → `ingest_level5` (lines 747–761, 946–950) | **Resolved in S10.4 (non-blocking):** `ingest_level5` spawns a detached `oc-desk-ingest-*` child and returns immediately (no longer blocks `cmd_rule` up to 900 s). Detached child still opens `index.sqlite3` RW and skips silently when `ingest.lock` is held (15-min timer is the backstop). | Every `desk rule` (~150–200/day) | Non-blocking; still relies on 15-min timer during `ingest.lock` contention |
| 8 | `scripts/memory/claims.py:_previous_runs` (lines 594–597) | **Still present:** globs and `json.loads` **every `claims/runs/CW-*/run.json` ever written**, solely to inspect `previous[0]`. | Grows 1/day forever | O(days) file scan to read 1 newest run |
| 9 | `scripts/oc_mem.py:status_data` (lines 340–349) | **Still present:** `log.read_text().splitlines()[-10:]` reads the **entire append-only `ingest.log`** into memory to return the last 10 lines. | 21.8 MiB+ (unbounded) | Linear RAM/I/O growth on every `oc.sh mem status` |
| 10 | `scripts/memory/store.py:open_index` + `Index.commit` (lines 122–165) | **Still present (until M1 `open_reader`):** every reader opens `index.sqlite3` **read-write** and calls `commit()` → `PRAGMA incremental_vacuum` (a write lock on converted `auto_vacuum=2` files). | 2.53 GiB+ DB, every search & Desk quote check | Readers block up to 10 s behind 15-min ingest and fail with `index cannot be opened` |
| 11 | `scripts/memory/search.py:attach_context` (lines 291–297) | **Still present:** for **each returned L1 hit**, scans **every L4 claim** (`SELECT key,event_ts,meta_json FROM docs WHERE level=4`) and runs per-claim `edges` + `chunk_by_ref` queries (N+1). | 251+ claims × up to 8 L1 hits (unbounded) | O(hits × claims) SQLite queries on every L1 search |
| 12 | `scripts/memory/vectors.py:source` / `level_matrix` / `build_matrix` | **Still present (until M1):** single global `vec_generation` invalidates cached `.npy` matrices across all levels on any document replacement, embed, or retention prune; the next search rebuilds every queried level's matrix inline from SQLite. | 2.53 GiB+ index, 6 levels | Read-path latency spikes proportional to full level size |
| 13 | `scripts/oc_desk.py:_report_view` (lines 1738–1774) | **Still present:** called per ruling with a `report` field in `cmd_history --json`; executes `is_dir()`, `is_file()`, `read_json(lead.json)` and falls back to `oc_export.artifact_dir` walk on `nexus-data`. | 1+ stats/reads per explained card | O(explained cards in window) synchronous filesystem I/O (9P until live relocate) |
| 14 | `scripts/oc_desk.py:_read_rulings_cached` (lines 1187–1325) | **Still present (narrowed in S10.3):** `cmd_cards --open` now bypasses it via `open-cards.json`, but `cmd_settled --since`, `cmd_history --since`, and unfiltered `cmd_cards` still use this lazy read-time cache. Every ruling commit invalidates `HEAD:memory/rulings`, pushing full `ls-tree` + 2 SQLite table scans + Python diffs onto the next reader; lacks indexes on `program`, `run`, `written_ts`, `show_dan`, `report`. | 811+ rulings, 7.18 MiB+ cache | Fourth copy of ruling state; `O(N)` miss work on every ruling commit; 2 s lock contention falls back to uncached batch |
| 15 | `scripts/oc_export.py:export_unit` / `apply_unit` / `journaled_removals` (lines 729, 775, 917–932) | **Narrowed in S10.1:** `_prepare_chapters` (`repo.show(README.md)` per folder) moved outside `writer.lock` into `prepare_unit`. Inside `writer.lock` (`apply_unit` under `Repo.bulk()`), `journaled_removals` still runs `git grep` + `repo.show(path)` per deleted node, though export now releases `writer.lock` between units and yields to waiting marks. | Per deleted node during unit apply | Bounded to at most one unit apply ahead of foreground waiters |

## Read paths as built, per call (at `2cc3c369`)

`[ap:75PI5Q]` (`83f0d5cf` + `28a3a303`) replaced per-file `git show` with batched `cat-file --batch`
and added Store 3 (`desk-rulings.sqlite3`, `_RULINGS_CACHE_VERSION = "2"`). P4 S10.3 (`139582fd`)
then added `memory/rulings/open-cards.json` (`l45_files.read_open_cards` / `update_open_cards_bytes`),
scoped uncached `since_day` reads to day folders `>= since_day`, and routed `ruling_id`/`ruling_ids`
through one `cat-file --batch`.

**What each read path executes as `N` (total rulings ever written) grows** (`scripts/oc_desk.py:1008–1411` and `scripts/memory/l45_files.py:293–369` at `2cc3c369`):

| Read path | Callers | Exact steps executed | Growth with `N` (total rulings ever written) |
|---|---|---|---|
| **Open-card kept list** (`l45_files.read_open_cards` + `read_rulings(ruling_ids=…)`) | `cmd_cards --open` (when `open-cards.json` exists at HEAD) | 1 `git cat-file --batch` for `HEAD:memory/rulings/open-cards.json` → `_ls_ruling_blobs_in_folders` on only those open cards' day folders → 1 `git cat-file --batch` + `CSafeLoader` parse. **Bypasses `desk-rulings.sqlite3`.** | **`O(k_open * d)`** where `k_open` is active cards and `d` is rulings on their day folders; independent of total history `N`. |
| **Warm cache hit** (`_try_warm_read`, lines 1113–1144) | `cmd_settled --since`, `cmd_history --since`, unfiltered `cmd_cards` (and `cmd_cards --open` fallback if `open-cards.json` is absent) when `meta.tree == HEAD:memory/rulings` | 1 `git rev-parse --verify -q HEAD:memory/rulings` → SQLite open (`timeout=2`, `isolation_level=None`) → single WAL read snapshot checking `meta(version, repo, tree)` + `_query_cached_rulings` (`SELECT path, record_json … ORDER BY path`) + `json.loads` per returned row. | `cmd_settled` / windowed `cmd_history`: `O(k_window + log N)` via `rulings_day` (plus any `day IS NULL` rows). Unfiltered `cmd_cards`: `O(k_cards)`. `cmd_history --since 0`: `O(N)` scan + JSON decode. No index on `program`, `run`, `written_ts`, `show_dan`, or `report`. |
| **First cached read after any ruling commit** (tree SHA miss, lines 1216–1306; triggered by every `rule`, `fate`, `receipts`, or `report` commit) | Same cached callers after any commit under `memory/rulings` | (1) `git rev-parse HEAD:memory/rulings` (`O(1)`); (2) `_try_warm_read` runs `SELECT path, blob FROM rulings` (**full-table scan #1**); (3) `_ls_ruling_blobs(nexus, tree=tree)` runs `git ls-tree -r -z <tree>` over all `N` entries; (4) diffs `N` entries vs `hint_cached`; (5) `git cat-file --batch` + `CSafeLoader` parse + `json.dumps` for `k_changed` blobs (`N` on cold fill); (6) inside `BEGIN IMMEDIATE`, runs `SELECT path, blob FROM rulings` AGAIN (**full-table scan #2**), diffs all `N` entries, upserts/deletes, stamps `meta.tree` (or deletes `meta.tree` if `parse_errors` is non-empty, forcing a miss on every subsequent call), queries and commits; (7) scans all `N` entries for `parse_errors`. | **`O(N)` on every commit-invalidated read** (hundreds of times/day): 1 full `ls-tree` over all `N` ruling paths + **2 full SQLite `rulings` table scans** + in-lock `O(N)` Python diffs + `O(k_changed)` blob fetch/parse. Cold fill is `O(N)` blobs + parses + inserts. |
| **Uncached fallback** (2 s SQLite lock error or missing `cache_dir`, lines 1393–1398) | Same cached callers when `_read_rulings_cached` returns `None` | When `since_day` is set: `_day_folders_since` (`git ls-tree -r -d -z --name-only`) + `_ls_ruling_blobs_in_folders` on only day folders `>= since_day` + 1 `git cat-file --batch`. When `since_day` is `None` (unfiltered `cards` or `--since 0`): full `_ls_ruling_blobs` + 1 `cat-file --batch`. | Windowed `cmd_settled`/`cmd_history`: `O(days + k_window)` blobs/parses. Unbounded `since_day=None`: `O(N)` blobs + `O(N)` YAML parses. |
| **`ruling_id=` / `ruling_ids=`** (lines 1367–1385) | `cmd_fate`, `cmd_cards --open`, `cmd_explain` explicit IDs, `cmd_history --id`, `cmd_finish` extra IDs | Bypasses `_read_rulings_cached`; extracts `YYYY/MM/DD` from each `DR-YYYYMMDD-NNN`, runs `_ls_ruling_blobs_in_folders` on only those day folders, then one `git cat-file --batch` + YAML parse for matching basenames. | **`O(k * d)`** across the named days; does not grow with total history `N`. |
| **`paths=`** (lines 1043–1060, 1386–1391) | `cmd_finish` (item paths from `run.json`) | Bypasses `_read_rulings_cached`; deduplicates `k` paths, pins `HEAD` when `k > 200`, runs `git ls-tree -r -z <rev> -- <chunk>` in 200-path chunks, then one `git cat-file --batch` + YAML parse for those `k` blobs. | **`O(k)`** in the run's item count; does not grow with total history `N`. |

**Historical measurements on real `nexus-data` (read-only; `[ap:BZ3HWQ]` and `[ap:3XQLMF]`, pre-S10.3 `open-cards.json`):**
- **Pre-patch (`95a5d8ae`, 809 rulings, `oc.sh`):** `desk cards --open` **95.11 s**, `desk settled` **154.68 s** (`exit 124` timeouts in Manager-Session-375 `[ap:Y593N2]` §2).
- **Leg 1 (`83f0d5cf`, 811 rulings):** `oc.sh` `cards --open` **4.52 s** (8.69 s first run), `settled` **3.20 s** (~3–4 s `oc.sh` venv startup); in-process `cards --open` **0.125 s** warm / **0.481 s** +1-blob miss / **2.382 s** uncached.
- **Leg 2 (`28a3a303`, 822 rulings):** in-process `cards --open` **0.098 s** warm / **0.259 s** +1-blob miss / **1.714 s** cold fill / **1.770 s** uncached; `settled --since 24h` **0.150 s** warm; full read (822) **0.130 s** warm / **2.045 s** uncached; `oc.sh` `cards --open` **3.79 s** (v2 rebuild) / **4.39 s** (warm), `settled` **3.41 s**.

**What remains in place post-S10.** Rulings are still Markdown files in `nexus-data` Git behind
`writer.lock` (plus the `open-cards.json` sidecar, on `/mnt/e` 9P until live `export relocate`);
Store 3 (`desk-rulings.sqlite3`) remains a fourth overlapping store with `O(N)` commit-invalidated
miss work for `settled`, `history --since`, and unfiltered `cards`; Store 2 (`desk/runs/`,
`requests/`, `counters.json`, `ingest.log`) remains unpruned flat JSON/log files (`cmd_explain`
backlog still scans every `DK-*/run.json` + per-item `Repo.show`, and `allocate()` still globs
working-tree rulings); `index.sqlite3` still opens RW with `PRAGMA incremental_vacuum` until M1's
`open_reader` lands; and the remaining sibling scan patterns above stay untouched.

## Where rulings meet Program Core, the engine store and the Docket today

Distinguishing what is built on `origin/main` (`2cc3c369`) from what exists only as unbuilt or uncleared design:

- **The engine's one SQLite store and Program Core as its reader (built).** `scripts/engine/store.py` (`Store.open`, `Store.write`) provides one durable SQLite database on WSL ext4 (refuses `/mnt/`, WAL, `synchronous=FULL`, per-module table-prefix SQLite authorizer, `engine_schema`, `engine_once`, `engine_events`). Program Core (`Meta`, `docs/architecture/opc-program-core.md`) runs inside `Keeper.run_pass` (nominal 5 s cadence, `meta_*` rebuildable tables + durable `meta_records`/`meta_retypes` + `engine_events`) and is strictly a **reader** of external feeds; `ProgramCards` is the one writer of local typed card sections. Program Core holds no Desk ruling rows today, and `Store` has no `"desk"` module yet.
- **Record kinds (`config/record_kinds.toml`, built).** `config/record_kinds.toml` (`list_version = 1`) defines 19 program record words plus `page` and `unknown`, including `decision` (`prog-decision`) and `steer` (`prog-steer`), stamped at Workflowy birth and projected into `meta_records` (`oc.sh meta kind`). Those classify Workflowy Anchor Points inside programs, not the Desk's ruling files in `nexus-data`. The same file also lists four Docket entry kinds under `[entries.*]` (`question`, `notice`, `act`, `wait`), for which no store holds an entry yet.
- **The Desk's run and offer path through the engine (built, P3 E3.1 + P4 S10.2).** `scripts/engine/seats/batch.py:offer_to_desk` commits an `offering` claim with a UUID token into `seats_batches` in the engine SQLite store and spawns a detached transient child (`oc-desk-offer-<token>`) running `oc.sh desk run` (`scripts/oc_desk.py:cmd_run`). `cmd_run` writes `desk/runs/DK-…/run.json` (carrying `offer` for offered runs, `null` for hand-started runs), executes CAS `offering(T) → claimed(T)` before starting the Desk seat, and promotes `claimed(T) → accepted(T)` on launch (or `released(T)` on `SeatError`); `batch.reconcile_offers` settles accepted items to `desk` in `seats_items`. `batch.confirm_offer` (`scripts/engine/seats/batch.py:1106`) is the one shared linearization point on `seats_batches(role, batch)`, **now enforced by all three callers: `oc_desk.cmd_rule`, `memory/gitwriter.py:drain` (`:909, 946–966`, built in S10.2), and `oc_desk.cmd_finish`**. Once launched, no engine table tracks Desk rulings or open cards: `seats_items` prunes settled `desk` items after 7 days regardless of ruling state.
- **P4 S10 · nexus-data's write & read path (built on `main`, `S10.1–S10.6`).** Split `run.lock` / `writer.lock` in `.git/nexus-export-locks/` + `Repo.foreground()`/`Repo.bulk()` + detached `git gc` (S10.1); durable `requests/active/` queue + `requests.lock` + `gitwriter.drain` enforcing `batch.confirm_offer` and `Request:` trailers + target-bound `on_dispatch`/`Door.look` delivery reconciliation + removal of `oc_desk.main`'s run-folder scan (S10.2); `memory/rulings/open-cards.json` kept list + scoped day-folder/batched reads (S10.3); detached `oc-desk-ingest-*` level-5 ingest (S10.4); `oc.sh export relocate` + `publish_view` and deletion of `gitwriter.recover`/`git-intent.json` (S10.5 — code landed, live move awaits `oc.sh export relocate --to ~/nexus-data --apply`); `export/status.json` alarms (S10.6).
- **M1 · Manager memory's index (retention & compaction built; `open_reader` & state trim unbuilt).** Landed on `main`: `config/memory.json` and `scripts/memory/retention.py` (`DEFAULT_RETENTION_DAYS`, line 30) enforce the checked per-level retention windows (**L5 rulings and grill notes = 730 days**, L2 = 730 days, L3 = 180 days, L1/L4/L6 = none; applied on admission in `l45_files._ingest` and post-ingest via `retention.prune`), and `memory/compact.py` + `memory/codec.py` provide 4-bit vector compaction and external-content FTS5 (`schema_version=2`, `auto_vacuum=2`). Still unbuilt: read-only `store.open_reader(cfg)` (readers still open `index.sqlite3` RW and run `PRAGMA incremental_vacuum`), writer-only `vectors/` publication under `ingest.lock`, and trimming `ingest.log` / packing historical `desk/runs/` folders.
- **T10QLX's Docket (designed, unbuilt, not cleared by its Tower).** Reviewed design `[ap:3ULS14]` rev 2 proposes `docket_*` tables inside the engine's one SQLite store; on `main`, only read/card seams exist with zero production callers (`engine/meta/rules.py:rebuild_reading`, `milestone_verdict`; `ProgramCards.typed_wait`, `milestone`; `[entries.*]` in `record_kinds.toml`). No `docket_*` table, CLI, or keeper step is built.

## The curated slice (`opc-desk-rulings`)

Thirty-eight entry points carry `opc-desk-rulings` (kept alongside `opc-memory` / `opc-export` /
`opc-desk-delivery` / `opc-memory-time` / `opc-pane` where already present).

| File | Symbols |
|---|---|
| `scripts/oc_desk.py` | `allocate`, `cmd_run`, `deliver_rule_request`, `ingest_level5`, `cmd_rule`, `_read_rulings_cached`, `read_rulings`, `cmd_finish`, `cmd_cards`, `cmd_settled`, `cmd_history`, `_report_view`, `_ExplainCard`, `cmd_explain`, `cmd_mode`, `cmd_fate`, `cmd_resolve_delivery`, `proxy_context`, `main` |
| `scripts/memory/gitwriter.py` | `drain`, `claim_delivery`, `reconcile_delivery`, `advance_active`, `MemoryWriter` |
| `scripts/memory/l45_files.py` | `ruling_document`, `ingest_rulings`, `read_open_cards`, `update_open_cards_bytes` |
| `scripts/memory/formats.py` | `render_ruling`, `parse_ruling_file` |
| `scripts/memory/retention.py` | `prune` |
| `scripts/memory/store.py` | `Index.commit`, `open_index` |
| `scripts/memory/claims.py` | `read_topics`, `cmd_claim_add` |
| `scripts/oc_mem.py` | `status_data`, `main` |
| `transcription-pane/desk_history.py` | `DeskHistory` |

---

## Proposed: after the redesign (not built)

*Proposed Architecture delta for `[ap:GF1M66]` Leg 3 (rev 9, amended for Tower landing flight 2 `[ap:IFHJ6T]` R3.A–R3.B on the S10 import partition; candidate `desk_*` slice of `[ap:TE5SN4]`'s one shared database schema and one API; design only — nothing below is built or activated yet). Full specification and lifecycle checks live in `[ap:3TBSI8]` rev 9.*

**What disappears before anything is added (deletion test first):**
- **Stores collapsed from 4 to 1 authority + 1 derived cache:** Store 3 (`desk-rulings.sqlite3`, `[ap:75PI5Q]` stopgap) is deleted; Store 1 (`nexus-data/memory/rulings/` incl. S10.3 `open-cards.json` + `memory/desk-modes.yaml`) is retired as an operational store — after pausing `oc-engine.service`, `oc-export.timer`, and `oc-mem-{ingest,claims}.timer` (draining running `oc-export.service` + `oc-mem-{ingest,claims}.service` to `inactive`), draining all active Desk/proxy seats, `oc-desk-{offer,explain,ingest,deliver}-*` units, and S10 `pending`/`delivered` requests on old code, publishing fail-closed `cutover_state`, completing the verified pre-flip transition of the entire permitted `manager`/operator cohort, and holding `writer.lock` + `run.lock` + `ingest.lock` + `state_dir/requests/requests.lock`, `import-legacy` migrates remaining S10 Desk requests out of `requests/active/` into `desk_deliveries` by exact route & receipt (`committed` with null `claim`/`dispatched`/`receipt` or proved pre-dispatch direct-steer dead-claim → `pending`, `legacy_imported=0`; unbound dead-claim old `standing_role` or any `uncertain` [bound or unbound] → `uncertain`, `legacy_imported=1` in `desk_deliveries_legacy_open`; outer `delivered` mapped strictly by `delivery.receipt.state`: `delivered`/`queued`/`logged` preserved distinctly, definite unsent `failed` → retryable `failed`/`legacy_imported=0` or `superseded`, missing/inconsistent receipt → `uncertain`/`legacy_imported=1`), moves legacy Git files atomically to `memory/archive/{rulings-pre-db/,desk-modes-pre-db.yaml}` (preserving 100% of Git history and fencing update writers), and flips `cutover_state='live'`; Store 2's operational files (`run.json`, `cards.json`, `counters.json` + lock) move into `desk_*` tables (run folders keep optional raw debug scratch only, never scanned by Desk commands).
- **Removed paths & retired S10 Desk sidecars (revalidated at `9a2d1cea` / `276278d2`):** `oc_desk.py` drops `read_rulings`, `_read_rulings_cached` (+ 5 helpers), `ruling_files`, `sync_receipts`, `main()`'s run-folder scan, `cmd_explain`'s run-folder scan + per-item `Repo.show`, `allocate()`'s 9P glob/lock, synchronous `ingest_level5`, regex `send_state`, and all `MemoryWriter` / `writer.lock` calls. The S10.3 `open-cards.json` sidecar, S10.2 Desk-only request kinds/delivery handlers (`oc-desk-deliver-*`, `migrate_unsynced_runs_once`), Desk-writing `seed` subpaths (`gitwriter._apply_seed` `part == "desk_modes"` / `"open_cards"`, and `part == "readme"`'s `bootstrap_open_cards_bytes` block at `gitwriter.py:868–870`), `memory/units.py:write_nexus_files`'s `seed:desk-modes` call (`units.py:216–230`), and `oc_export.cmd_run`'s Desk delivery/migration calls (`oc_export.py:1714, 1730, 1732`) are deleted/retired (retaining S10.1, S10.2 `requests/active/` + `oc-export.service` drain for non-Desk kinds `claim`/`horizon`/`seed(readme)`/`artifact`, S10.4 detached ingest reading `desk_*`, S10.5, S10.6).
- **Unchanged invariants:** `Store.write(module)` single-module-per-transaction isolation (`scripts/engine/store.py`, module `"desk"` added beside `engine`/`seats`/`meta`/`sb`, plus Store-owned `Store.read_snapshot()` using trusted `_run()` `BEGIN DEFERRED`/`COMMIT`/`ROLLBACK` and `_READ_ONLY` caller SQL); `batch.confirm_offer` monotonic offer latch transferred into `desk_runs.offer_accepted_at_ms` (driven within 60 s by `oc-desk-sweep.timer` with a `seats.prune_queue` retention guard until stamped); Program Core (`meta_*`) strictly read-only; `ProgramCards` sole local card writer; no blind resend or post-supersession send across both delivery routes (`direct_steer`: `oc_steer` + already-landed `e8d901a6` `dispatch_hook` post-compose `message_sha256` + `attempt_seq` fencing + `may_resume` R10 + `Door.look`; `standing_role` for `role:allocator`: 4-file additive guard chain `Seats.deliver(..., guard=...)` → `address.deliver(..., guard=...)` → `Door.send(..., guard=...)` → `Act.intend(..., guard=...)` linearizing the first `engine_once` intent against `Desk.set_fate` via SQLite `BEGIN IMMEDIATE`, with `OnceCancelled` preventing late sends and `Door.receipt` reconciling accepted intents); closed 3-kind delivery vocabulary (`ruling_to_program`, `ruling_to_manager`, `card_notice` covering both open `to-dan` cards and `show_dan` decisions); immutable `desk_seq_log(seq, chain_hash)` witness for L5 incremental vs restore reconciliation; zero Desk I/O on the 5 s `Keeper.run_pass` or read-only `oc-engine-check.timer`.

### Proposed store architecture (1 authority + 1 derived search cache)

```mermaid
flowchart TB
    subgraph WRITERS["Desk writers (zero nexus-data writer.lock, zero run-folder scans)"]
        RUN["oc_desk.cmd_run<br/>CAS offer claim -> desk_runs + desk_run_items + desk_counters"]
        RULE["oc_desk.cmd_rule<br/>existing-ruling retry check first -> open_reader quote check -> confirm_offer latch -> atomic desk tx -> DeliverySeam -> detached L5 kick"]
        FIN["oc_desk.cmd_finish<br/>confirm_offer -> indexed run check -> card_notice DeliverySeam -> enroll explain"]
        FATE["oc_desk.cmd_fate (close/confirm/overrule/wipe)<br/>atomic desk_rulings + desk_ruling_fates (R6 actor/rev) +<br/>answered/overruled/wiped supersede unsent deliveries &amp; empty card_notice + desk_seq_log"]
        EXP["oc_desk.cmd_explain + _ExplainCard<br/>indexed desk_runs_explain_pending -> report_* update + desk_seq_log"]
        MODE["oc_desk.cmd_mode<br/>desk_modes primary-key write"]
        SWEEP["oc-desk-sweep.timer (1 min, watched by oc-engine-check JOBS)<br/>fast indexed scan only -> offer-acceptance transfer + spawns detached units:<br/>oc-desk-deliver-&lt;key&gt; · oc-desk-explain · abandoned-run check"]
    end

    subgraph SHARED["Engine Room shared SQLite DB (WSL ext4, WAL, synchronous=FULL, Group A online backup)"]
        SEATS[("seats_* (module 'seats')<br/>seats_batches: batch.confirm_offer latch;<br/>seats.prune_queue retains accepted offer until desk_runs.offer_accepted_at_ms set")]
        subgraph DESKMOD["desk_* slice (module 'desk', scripts/engine/desk/)"]
            HOT[("Hot operational tables<br/>desk_rulings (PK ruling_id, partial UNIQUE live_item(run_id,item_ref),<br/>partial idx open_cards & settled, UNIQUE updated_seq,<br/>nullable FK decision_id -> future Docket)<br/>desk_seq_log (immutable PK seq -> chain_hash witness)<br/>desk_runs (offer_accepted_at_ms, partial idx pending_acceptance) · desk_run_items<br/>desk_deliveries (kind: ruling_to_program|ruling_to_manager|card_notice,<br/>route_kind: direct_steer|standing_role, door_key, attempt_seq, partial idx work & legacy_open)<br/>desk_modes · desk_counters (cutover_state) · desk_import_errors")]
            COLD[("Cold payload & audit tables (same DB, same tx)<br/>desk_ruling_bodies · desk_ruling_notes<br/>desk_ruling_evidence · desk_ruling_fates")]
        end
        META[("meta_* (Program Core: strictly read-only)<br/>docket_* (future T10QLX: reads desk_rulings via decision_id)")]
    end

    subgraph DERIVED["Derived search & vector cache (~/.cache/.../memory/, ext4)"]
        IDX[("index.sqlite3 (M1: 180d L5 window, read-only open_reader)<br/>docs(level=5, path='desk:DR-...'), chunks, fts_l5, vec, edges<br/>watermark: l5_desk_store_id + l5_desk_seq + l5_desk_chain_hash")]
    end

    subgraph FROZEN["Frozen pre-cutover history (archived under writer.lock + run.lock + ingest.lock + requests/requests.lock at cutover_state='live')"]
        GIT[("nexus-data/memory/archive/rulings-pre-db/<br/>837+ pre-cutover DR-*.md files (git mv preserves full history;<br/>fences update writers; drain + caller transition exclude create writers; zero new Desk commits)")]
    end

    subgraph READERS["Ruling readers (one shared Python API: engine.desk via Store.read_snapshot)"]
        CARDS["cmd_cards --open<br/>partial index desk_rulings_open_cards: O(k_open + log N)"]
        SETTLED["cmd_settled --since<br/>partial index desk_rulings_settled: O(k_window + log N)"]
        HIST["cmd_history --since | --id + App DeskHistory<br/>written_at_ms / PK lookup: O(k_window + log N)"]
        L5ING["l45_files.ingest_rulings (15 min timer + detached kick)<br/>Store.read_snapshot() verifies desk_seq_log[l5_seq].chain_hash:<br/>incremental O(k_changed + log N) · 180d keyset+eligibility rebuild O(k_180d + log N)"]
        MEM["oc.sh mem search / show / walk<br/>M1 store.open_reader(cfg)"]
    end

    SEAM[["DeliverySeam (single cutover swap point for TE5SN4 messages_as_rows / broker / T10QLX Door)<br/>direct_steer: oc_steer + dispatch_hook message_sha256 (landed e8d901a6) + may_resume R10 + Door.look<br/>standing_role (role:allocator): Seats.deliver -> address.deliver -> Door.send -> Act.intend(guard) BEGIN IMMEDIATE fence"]]

    RUN -->|"1. seats tx: claim/accept"| SEATS
    RUN -->|"2. desk tx"| HOT
    RULE -->|"1. seats tx: confirm_offer latch"| SEATS
    RULE -->|"2. one atomic desk tx"| HOT
    RULE -->|"same desk tx"| COLD
    RULE -->|"read-only quote check"| IDX
    RULE -->|"3. bound-target delivery"| SEAM
    SEAM -->|"receipt + desk_seq_log"| HOT
    RULE -.->|"4. detached non-blocking kick"| L5ING
    FIN -->|"confirm_offer"| SEATS
    FIN --> HOT
    FIN -->|"card_notice"| SEAM
    FATE --> HOT
    FATE --> COLD
    EXP --> HOT
    MODE --> HOT
    SWEEP -->|"reconcile / spawn detached"| SEAM
    SWEEP -.->|"partial index read + offer transfer"| HOT
    SWEEP -.->|"read-only seats_batches check"| SEATS

    CARDS -.->|"Store.reader()"| HOT
    SETTLED -.->|"Store.reader()"| HOT
    HIST -.->|"Store.reader()"| HOT
    HIST -.->|"cold join"| COLD
    L5ING -.->|"Store.reader() desk_seq_log + updated_seq"| HOT
    L5ING -.->|"structured notes & evidence"| COLD
    L5ING -->|"under ingest.lock"| IDX
    MEM -.->|"open_reader (RO)"| IDX
    GIT -.->|"one-time idempotent C2 import under writer.lock"| HOT
    META -.->|"future Docket reads"| HOT
```

### Proposed write and read sequence (after redesign, not built)

```mermaid
sequenceDiagram
    autonumber
    participant C as Caller (Desk seat, Manager, App)
    participant D as oc_desk.py
    participant API as engine.desk (Store / WAL ext4)
    participant S as seats_batches (confirm_offer)
    participant DEL as DeliverySeam (oc_steer / Door)
    participant I as index.sqlite3 (L5 derived)

    Note over C,I: Write path (desk rule) — zero writer.lock, zero 9P glob, zero sync L5 wait
    C->>D: oc.sh desk rule --run DK-... --file draft.yaml
    D->>I: store.open_reader(cfg) (read-only quote evaluation; no write lock)
    D->>S: batch.confirm_offer(store, offer) if offer_accepted_at_ms IS NULL (irreversible CLAIMED -> ACCEPTED latch)
    D->>API: BEGIN IMMEDIATE (module 'desk', <5 ms on ext4):<br/>check desk_run_items.ruling_id first (idempotent retry before active-run gate);<br/>on new issue: verify active run & offer_accepted_at_ms, bump desk_counters,<br/>INSERT desk_rulings + bodies/notes/evidence + desk_deliveries + desk_seq_log(seq, chain_hash),<br/>UPDATE desk_run_items.ruling_id -> COMMIT
    opt outcome delivers (TO_PROGRAM or to-manager)
        D->>API: claim desk_deliveries row (state IN pending/failed, legacy_imported=0, per-kind valid:<br/>ruling_to_program active/confirmed · ruling_to_manager active · card_notice finished & open to-dan OR active/confirmed show_dan)
        D->>DEL: direct_steer: on_dispatch persists (session,backend,mid,sha256) WHERE attempt_seq=? AND valid;<br/>standing_role (role:allocator): Seats.deliver -> address.deliver -> Door.send -> Act.intend checks _READ_ONLY guard + INSERT engine_once in one BEGIN IMMEDIATE (OnceCancelled if fate won)
        DEL-->>D: structured outcome (delivered | logged | failed | uncertain | OnceCancelled; may_resume R10 on direct_steer; Door.receipt on standing_role)
        D->>API: UPDATE desk_deliveries (direct_steer: WHERE attempt_seq=?; standing_role: record_standing_receipt for committed engine_once) + desk_rulings.delivery_state + desk_seq_log -> COMMIT
    end
    D--)I: spawn detached oc-desk-ingest-<id> (non-blocking; 15-min timer backstop pulls updated_seq > l5_desk_seq)

    Note over C,I: Read paths — O(k + log N) forever, single WAL snapshot (Store.read_snapshot)
    C->>D: oc.sh desk cards --open
    D->>API: Store.read_snapshot() (trusted BEGIN DEFERRED, _READ_ONLY SQL):<br/>partial index desk_rulings_open_cards + bodies/notes join -> COMMIT
    C->>D: oc.sh desk settled --since 24h
    D->>API: Store.read_snapshot(): partial index desk_rulings_settled (written_at_ms >= cutoff) -> COMMIT
    C->>D: oc.sh mem ingest --levels 5
    I->>API: Store.read_snapshot(): verify (store_id, desk_seq_log[l5_seq].chain_hash) -> SELECT WHERE updated_seq > l5_desk_seq ORDER BY updated_seq LIMIT B
```
