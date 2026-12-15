# nexus-data's export and its writer lock

**Beacon tags:** `opc-export` (this page), with `opc-memory` for the memory's writer that shares the lock
([diagram](opc-memory.md)), the Desk's paths that queue through it ([diagram](opc-desk.md)) and `opc-html-report` for
the report landing.
**Drawn from:** `main` after P4 S10 (S10.1–S10.6 landed; live relocation runs via `oc.sh export relocate --apply`),
with H05+H16's one record-kind map and Dock vocabulary and W6-Archive-Export's `nexus-export-unit/1` /
`nexus-export-index/1` manifests (`scripts/oc_export_manifest.py`). This is the architecture as it is, faults
included; it draws no planned fix.
**Scope:** every Git committer of the nexus-data repository (`~/nexus-data` on WSL ext4 once relocated via S10.5, with
`/mnt/e/__daniel347x/__Dan_Root/__repos/nexus-data` as its read-only fast-forwarded E: view and group K / Library
backup source), the two locks (`run.lock` and `writer.lock`) and waiting mark they share, what runs outside vs. inside
`writer.lock`, how foreground requests persist before waiting, how `publish_view` and `cmd_relocate` manage the E:
clone, and what a writer that cannot get the lock does. Layout, commit format and commands: `docs/nexus-data.md`.

## Two locks, the waiting mark, and who takes them

`oc_export_git.Repo` splits serialization into two distinct `flock` locks in a dedicated lock directory
(`.git/nexus-export-locks/`, outside `.git/nexus-export/` so WSL drvfs directory retirement never hits open-fd
`EACCES`) plus one waiting mark:

- **`run.lock` (`.git/nexus-export-locks/run.lock`):** exclusive `flock` taken only by bulk export runs (`cmd_run`,
  `cmd_now`, `checkpoint`), one bulk run at a time. Foreground writers never touch `run.lock`.
- **`writer.lock` (`.git/nexus-export-locks/writer.lock`):** exclusive `flock` held only for Git apply + commit + state
  save + pending-request drain (never for Workflowy daemon reads, renders, or `git gc`).
- **Waiting mark (`.git/nexus-export/waiting/<pid>-<token>`):** created by `Repo.foreground()` before blocking on
  `writer.lock` and removed after acquiring (or on exit). `Repo.bulk()` checks for live marks (reaping dead PIDs) and
  stands back while a foreground waiter stands, so a foreground commit waits for at most one apply in flight.
- **Strict lock order:** `run.lock → writer.lock → requests.lock` (and `<run_dir>/run.lock` is never held across
  `writer.lock` or `requests.lock`).

**Outside the lock, by design:** report and artifact authors write their files into their artifact folder with no lock
(as today); `oc_html.land_report` no longer writes `lead.json` before the lock — `lead.json`'s new bytes (or removal)
ride a durable `artifact` request and are written/removed only under `writer.lock`. `git gc --auto` runs as an
idle-priority detached child (`ionice -c 3 nice -n 19`) holding neither `writer.lock` nor `run.lock`; the same nightly
step spawns plain `git gc --quiet` for the configured E: view clone, leaving its stored `gc.auto=0` unchanged. Every repo open
enforces `core.filesRefLockTimeout=3000` and `core.packedRefsTimeout=3000`.

```mermaid
flowchart LR
    subgraph RUN["export run: run.lock, one at a time"]
        TICK["oc-export.timer: Exporter.tick, the nightly sweep"]
        PREP["prepare, no writer: Source.records and render (Windows-visible scratch);<br/>a unit's files, removals and message staged under .git/nexus-export/render/"]
        TICK --> PREP
    end
    subgraph FG["foreground: Dan waits"]
        DESK["oc.sh desk rule, fate, finish with its receipts; claims;<br/>oc.sh html land with its lead.json"]
        REQ["request file, persisted first:<br/>the memory state folder's requests/active/"]
        MARK["waiting mark: .git/nexus-export/waiting"]
        DESK --> REQ --> MARK
    end
    W{"writer.lock: apply only"}
    PREP -->|"only when no waiting mark stands"| W
    MARK -->|"blocking flock: at most one apply ahead"| W
    W --> APPLY["reconcile with HEAD, exact paths, write beside and rename each unit's and the root manifest.json in the same commit;<br/>the one trailer rule, cursor; gitwriter.drain of pending requests"]
    APPLY --> HOT[("~/nexus-data on ext4: the one writable copy<br/>(E: until live relocate --apply)")]
    GC["git gc: idle priority, no writer, no run.lock<br/>--auto for Linux, plain gc for the E: view"] -.-> HOT
    AUTH["artifact authors: files written with no lock, as today"] -.-> HOT
    READS["Desk reads: one named ruling; windows by day folder;<br/>open-cards.json; one cat-file --batch;<br/>a program's card_path from the root manifest.json"] --> HOT
    HOT -->|"publish_view pull --ff-only after each export run: about a minute behind"| EV[("E: nexus-data: Dan's read-only view,<br/>group K, the Library capsule")]
    GC -.-> EV
    DESK -.->|"level-5 ingest in a detached child"| IDX[("memory index")]
```

## What runs inside one export run

`oc-export.timer` fires every minute (`OnCalendar=*:*:00`) and starts the oneshot `oc-export.service`
(`oc.sh export run`, `RuntimeMaxSec=6h`, `Nice=10`). `cmd_run` takes `run.lock` non-blocking; if another export run
holds it, the tick skips cleanly (`exit 0`). Inside `run.lock`, the run first runs the one-time legacy Desk receipt
migration (`migrate_unsynced_runs_once`) and drains any standing requests if `requests/active/` has pending work, then
prepares each ripe unit outside `writer.lock` (Workflowy `Source.records` and `Source.render` pass Windows-visible
`output_file` paths from `render_scratch_dir` — `/mnt/c/tmp/oc-export-render` on WSL when the repo lives on Linux ext4,
or `OC_EXPORT_RENDER_DIR`, or `.git/nexus-export/render` when already under `/mnt/<drive>/` or non-WSL — with per-PID
`records-<pid>.json` / `render-<pid>.md` files unlinked in `finally:`, while the unit's planned files, removals and
message stage locally under `.git/nexus-export/render/`), takes `writer.lock` through `Repo.bulk()` for apply +
commit + cursor save + `gitwriter.drain` (yielding if a foreground waiting mark arrives), and releases `writer.lock`
between units. At the end of the run it publishes the read-only E: clone via `publish_view` when configured (fast-forward
only, no lock on Linux, raising/clearing `nexus:view` if blocked), writes
`~/.local/state/opencode-companion/export/status.json` (lock waits, commit/run durations, churn, request counts, and
`view_*` fields), releases `run.lock`, and if housekeeping is due spawns `git gc --auto` detached at idle I/O and CPU
priority.

The layout it writes is `scripts/oc_export_layout.py`: it asks `scripts/nexus_vocab.py` (`config/nexus_vocab.toml`)
what is a Dock and `scripts/record_kinds.py` (`config/record_kinds.toml`) for `ROOT_TAG`/`CARD_TAG`, so the folder
rule and the two record marker tags have one source each.

Machine-read identity and structure live in manifests written by `scripts/oc_export_manifest.py`: a
`nexus-export-unit/1` `<unit>/manifest.json` per program or Dock (identity, profile, layout, folder, card/book/index
paths, records with `record_kind` and `export_state`, docks, artifacts) and a `nexus-export-index/1` root
`manifest.json` (units and artifacts), both validated through `record_kinds.is_known_record_kind`,
`nexus_vocab` and `anchor_ids`, and both committed in the same `writer.lock` commit as the change that made them.
`oc.sh export manifest-backfill [--dry-run]` builds them once for a pre-manifest history, idempotently, reading
committed HEAD only; it is the sole permitted live `oc_export_layout.parse_header` caller (the one-time backfill).
The live path decoders are retired with it: `is_quick_folder`, `git grep "node: "`, `parts[3] == "quick"`,
`git ls-files ... CARD.md` and the L3 `--AP--` folder regex are gone, while every human-browsable folder and
Markdown path stays exactly as it was.

```mermaid
sequenceDiagram
    autonumber
    participant T as oc-export.timer
    participant R as cmd_run
    participant RL as run.lock
    participant D as Workflowy daemon, cache
    participant X as Exporter
    participant W as writer.lock, through Repo.bulk
    participant E as nexus-data working copy (~/nexus-data on ext4 after live relocate)
    T->>R: start, every minute
    R->>RL: lock, non-blocking, one run at a time
    R->>W: drain pending requests, only if one stands
    R->>D: connect, Workflowy()
    R->>X: tick()
    X->>X: read the activity journal from the cursor, mark the ripe units
    loop every ripe unit, oldest first
        X->>D: prepare, no writer held: Source.records and Source.render
        X->>X: the unit's files as bytes, removals, a promotion's move and the message, in its render scratch
        X->>W: bulk(), take the writer, giving way to a waiting mark first
        X->>E: apply: reconcile with HEAD, write beside then rename, add and remove exact paths
        X->>E: write the unit's manifest.json and the root manifest.json beside, rename both in the same commit
        X->>E: commit, a promotion's rename first, each Journal-Through by the one trailer rule
        X->>E: save_state, then gitwriter.drain of pending requests
        X->>W: release before the next unit
    end
    opt first run at or after 3 am Eastern, or run --sweep
        X->>D: every live program, prepared and applied unit by unit, the same way
        X->>E: STARRED.md as a unit
    end
    R->>E: publish_view E: by pull --ff-only (when configured), then write export/status.json
    R->>RL: unlock
    R-->>E: git gc as idle-priority children for Linux (--auto) and the configured E: view (plain gc), with no writer and no run lock
```

**One trailer rule (S10.1):** every commit carries a `Journal-Through` trailer ONLY when it has committed every change
through that point. A `promote` rename commit omits `Journal-Through` (the unit's content commit carries it); a
`checkpoint` / `now` commit carries no `Journal-Through` (so a targeted checkpoint never advances `Exporter.cursor()`
past other ripe units); and a `Request: <id>` memory/artifact commit carries `Request: <id>` without advancing
`Journal-Through`.

## Who waits on it, and how

```mermaid
sequenceDiagram
    autonumber
    participant DK as oc.sh desk close, cmd_fate
    participant RQ as request file, memory state folder
    participant MK as waiting mark
    participant W as writer.lock
    participant X as an export run, mid-apply
    DK->>DK: read the one named ruling, one day folder and one file
    DK->>RQ: submit, the request persisted before any wait
    DK->>MK: Repo.foreground() writes the mark
    DK->>W: flock, blocking
    X->>W: the apply in flight ends, release
    X->>MK: bulk() sees the mark and stands back
    W-->>DK: granted after at most that one apply
    DK->>MK: remove the mark
    DK->>W: drain: apply from HEAD and the payload, commit with a Request trailer, release
    DK->>RQ: done, moved atomically to requests/done/ (non-delivering kinds finish at commit)
    Note over DK,X: a command killed while waiting leaves its request, and the next drain commits it exactly once
```

| Writer | Takes which lock | Holds `writer.lock` for | Cadence | When it cannot get it |
|---|---|---|---|---|
| `cmd_run` (export tick) | `run.lock` non-blocking; `Repo.bulk()` per unit | apply + commit + `save_state` + `gitwriter.drain` (yields to waiting marks) | every minute; sweep once a night | if `run.lock` is held: skips the tick, exit 0; cursor stays for next run |
| `checkpoint`, `cmd_now` | `run.lock` (up to 600 s `NOW_LOCK_WAIT`); `Repo.foreground()` per unit | apply + commit + `gitwriter.drain` for each prepared unit | before each scripted archive delete; by hand | `Busy`: archive delete fails closed, next archive run retries |
| `oc_html.land_report` | `MemoryWriter.submit("artifact")` + `Repo.foreground()` (120 s) | `drain`: writes/removes `lead.json` under lock, `commit_artifact` with `Request:` trailer | each report landing | prints `queued · <ident>`, exit 4; request stays `pending` in `requests/active/` and `lead.json` was not written yet |
| `MemoryWriter` (Desk, claims, horizon, mode, README/open-cards seed) | `MemoryWriter.submit(...)` + `Repo.foreground()` (900 s default) | `drain`: `confirm_offer` (offered rules), ancestry check, pure applier from HEAD, commit with `Request:` trailer | each Desk ruling, fate, finish, explain, mode; claims once a claims day, from 12:30 UTC (hourly retry) | prints `queued · <identity>`, exit 4; request stands durably in `requests/active/` for the next drain |
| `open_repo` → `Repo.init` | no lock | creation only | once | first setup only |

Readers take no lock: `memory.l3_nexus.GitRead` and `memory.l45_files` pin one commit and read blobs; `oc_desk` reads
one ruling by `ruling_id`, open cards via `memory/rulings/open-cards.json`, windows by day folder, or a run's own
rulings, each in one `git cat-file --batch` (falling back to the `desk-rulings.sqlite3` blob cache where applicable);
the phone-links server and the group K backup read files. `oc_desk.proxy_context` resolves a program's `CARD.md`
through the root `manifest.json` (`units[core].card_path`, zero `git ls-files`), and `memory.l3_nexus` reads the root
and `<unit>/manifest.json` at the pinned commit, failing closed with `ManifestMissingError` when the root is absent,
never indexing `manifest.json` blobs, and no longer decoding `--AP--` folder names (`program_of` retired).

## Where it is fragile today

- **The live working copy stays on E: behind 9P until the Manager runs `oc.sh export relocate --to ~/nexus-data --apply`.**
  All S10.5 relocation, read-only E: fast-forward publication (`publish_view`), and `nexus:view` watch code is landed on
  `main` (and `gitwriter.recover` / `git-intent.json` recovery is deleted); `publish_view` remains dormant
  (`view_*: null`) until that one quiet-moment move completes.

Code: `scripts/oc_export.py` (`Source`, `render_scratch_dir`, `cmd_run`, `cmd_now`, `checkpoint`, `Exporter.tick`, `Exporter.sweep`,
`Exporter.prepare_unit`, `Exporter.apply_unit`, `Exporter.export_unit`, `Exporter.promote`,
`Exporter.journaled_removals`, `Exporter.write_starred`, `Exporter.commit_artifact`, `Exporter.drain_pending`,
`artifact_dir`, `write_status`, `publish_view`, `cmd_relocate`), `scripts/oc_export_manifest.py`
(`load_index_manifest`, `load_unit_manifest`, `backfill_from_git`, `validate_unit_manifest`,
`validate_index_manifest`, `ManifestMissingError`), `scripts/oc_export_relocate.py`
(`relocate`, `publish_view`, `cmd_relocate`), `scripts/oc_export_git.py` (`Repo`, `Repo.run_lock`, `Repo.foreground`,
`Repo.bulk`, `Repo.has_live_waiters`, `Repo.ensure_ref_lock_timeouts`, `Repo.find_request_commit`,
`Repo.housekeeping_detached`), `scripts/memory/gitwriter.py` (`MemoryWriter`, `drain`, `claim_delivery`,
`reconcile_delivery`, `resolve_delivery`, `advance_active`, `migrate_unsynced_runs_once`), `scripts/oc_html.py`
(`land_report`), `scripts/phone_links_server.py` (`serve`), `scripts/oc_export_layout.py` (`is_dock`,
`is_unit_root`, `holds_unit`, `place`, `ROOT_TAG`, `CARD_TAG`, one-time `parse_header`), units
`scripts/systemd/oc-export.{timer,service}`.
