# nexus-data's export and its writer lock

**Beacon tags:** `opc-export` (this page), with `opc-memory` for the memory's writer that shares the lock
([diagram](opc-memory.md)), the Desk's paths that queue through it ([diagram](opc-desk.md)) and `opc-html-report` for
the report landing.
**Drawn from:** `main` after P4 S10.1–S10.4 and S10.6 (working copy still on E: until S10.5). This is the architecture
as it is, faults included; it draws no planned fix.
**Scope:** every Git committer of the nexus-data repository (`/mnt/e/__daniel347x/__Dan_Root/__repos/nexus-data`, on the
Windows disk through WSL's 9P bridge until S10.5), the two locks (`run.lock` and `writer.lock`) and waiting mark they
share, what runs outside vs. inside `writer.lock`, how foreground requests persist before waiting, and what a writer
that cannot get the lock does. Layout, commit format and commands: `docs/nexus-data.md`.

## Two locks, the waiting mark, and who takes them

`oc_export_git.Repo` splits serialization into two distinct `flock` locks plus one waiting mark:

- **`run.lock` (`.git/nexus-export/run.lock`):** exclusive `flock` taken only by bulk export runs (`cmd_run`,
  `cmd_now`, `checkpoint`), one bulk run at a time. Foreground writers never touch `run.lock`.
- **`writer.lock` (`.git/nexus-export/writer.lock`):** exclusive `flock` held only for Git apply + commit + state
  save + pending-request drain (never for Workflowy daemon reads, renders, or `git gc`).
- **Waiting mark (`.git/nexus-export/waiting/<pid>-<token>`):** created by `Repo.foreground()` before blocking on
  `writer.lock` and removed after acquiring (or on exit). `Repo.bulk()` checks for live marks (reaping dead PIDs) and
  stands back while a foreground waiter stands, so a foreground commit waits for at most one apply in flight.
- **Strict lock order:** `run.lock → writer.lock → requests.lock` (and `<run_dir>/run.lock` is never held across
  `writer.lock` or `requests.lock`).

**Outside the lock, by design:** report and artifact authors write their files into their artifact folder with no lock
(as today); `oc_html.land_report` no longer writes `lead.json` before the lock — `lead.json`'s new bytes (or removal)
ride a durable `artifact` request and are written/removed only under `writer.lock`. `git gc --auto` runs as an
idle-priority detached child (`ionice -c 3 nice -n 19`) holding neither `writer.lock` nor `run.lock`. Every repo open
enforces `core.filesRefLockTimeout=3000` and `core.packedRefsTimeout=3000`.

```mermaid
flowchart LR
    subgraph RUN["export run: run.lock, one at a time"]
        TICK["oc-export.timer: Exporter.tick, the nightly sweep"]
        PREP["prepare, no writer: Source.records and render;<br/>a unit's files, removals and message in its render scratch"]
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
    W --> APPLY["reconcile with HEAD, exact paths, commit by the one trailer rule, cursor;<br/>gitwriter.drain of pending requests"]
    APPLY --> HOT[("nexus-data working copy<br/>(E: via 9P; ext4 after S10.5)")]
    GC["git gc: idle priority, no writer, no run.lock"] -.-> HOT
    AUTH["artifact authors: files written with no lock, as today"] -.-> HOT
    READS["Desk reads: one named ruling; windows by day folder;<br/>open-cards.json; one cat-file --batch"] --> HOT
    DESK -.->|"level-5 ingest in a detached child"| IDX[("memory index")]
```

## What runs inside one export run

`oc-export.timer` fires every minute (`OnCalendar=*:*:00`) and starts the oneshot `oc-export.service`
(`oc.sh export run`, `RuntimeMaxSec=6h`, `Nice=10`). `cmd_run` takes `run.lock` non-blocking; if another export run
holds it, the tick skips cleanly (`exit 0`). Inside `run.lock`, the run first runs the one-time legacy Desk receipt
migration (`migrate_unsynced_runs_once`) and drains any standing requests if `requests/active/` has pending work, then
prepares each ripe unit outside `writer.lock` (Workflowy `Source.records` and `Source.render`, writing the unit's
planned files, removals and message to its render scratch), takes `writer.lock` through `Repo.bulk()` for apply +
commit + cursor save + `gitwriter.drain` (yielding if a foreground waiting mark arrives), and releases `writer.lock`
between units. At the end of the run it writes `~/.local/state/opencode-companion/export/status.json` (lock waits,
commit/run durations, churn, request counts), releases `run.lock`, and if housekeeping is due spawns `git gc --auto`
detached at idle I/O and CPU priority.

```mermaid
sequenceDiagram
    autonumber
    participant T as oc-export.timer
    participant R as cmd_run
    participant RL as run.lock
    participant D as Workflowy daemon, cache
    participant X as Exporter
    participant W as writer.lock, through Repo.bulk
    participant E as nexus-data working copy, ext4 after S10.5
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
        X->>E: commit, a promotion's rename first, each Journal-Through by the one trailer rule
        X->>E: save_state, then gitwriter.drain of pending requests
        X->>W: release before the next unit
    end
    opt first run at or after 3 am Eastern, or run --sweep
        X->>D: every live program, prepared and applied unit by unit, the same way
        X->>E: STARRED.md as a unit
    end
    R->>E: write export/status.json
    R->>RL: unlock
    R-->>E: git gc as an idle-priority child, with no writer and no run lock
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
| `MemoryWriter` (Desk, claims, horizon, mode, README/open-cards seed) | `MemoryWriter.submit(...)` + `Repo.foreground()` (900 s default) | `drain`: legacy `recover`, `confirm_offer` (offered rules), ancestry check, pure applier from HEAD, commit with `Request:` trailer | each Desk ruling, fate, finish, explain, mode; claims daily at 12:30 UTC | prints `queued · <identity>`, exit 4; request stands durably in `requests/active/` for the next drain |
| `open_repo` → `Repo.init` | no lock | creation only | once | first setup only |

Readers take no lock: `memory.l3_nexus.GitRead` and `memory.l45_files` pin one commit and read blobs; `oc_desk` reads
one ruling by `ruling_id`, open cards via `memory/rulings/open-cards.json`, windows by day folder, or a run's own
rulings, each in one `git cat-file --batch` (falling back to the `desk-rulings.sqlite3` blob cache where applicable);
the phone-links server and the group K backup read files.

## Where it is fragile today

- **The working copy is still on E: behind 9P (until S10.5).** Each Git call and file write is still slow across 9P
  (scratch copies: a small commit 2.55 s median on E: against 0.012 s on Linux ext4), so every per-unit apply is longer
  than its Linux ext4 time until `oc.sh export relocate --to ~/nexus-data` lands in S10.5.
- **Legacy `git-intent.json` recovery remains until S10.5.** `gitwriter.recover` still runs at the top of `drain()`
  solely to finish any pre-S10 leftover `git-intent.json` during rollout; no new `git-intent.json` is ever written, and
  `recover` is deleted in S10.5.

Code: `scripts/oc_export.py` (`cmd_run`, `cmd_now`, `checkpoint`, `Exporter.tick`, `Exporter.sweep`,
`Exporter.prepare_unit`, `Exporter.apply_unit`, `Exporter.export_unit`, `Exporter.commit_artifact`,
`Exporter.drain_pending`, `write_status`), `scripts/oc_export_git.py` (`Repo`, `Repo.run_lock`, `Repo.foreground`,
`Repo.bulk`, `Repo.has_live_waiters`, `Repo.ensure_ref_lock_timeouts`, `Repo.find_request_commit`,
`Repo.housekeeping_detached`), `scripts/memory/gitwriter.py` (`MemoryWriter`, `drain`, `claim_delivery`,
`reconcile_delivery`, `resolve_delivery`, `advance_active`, `migrate_unsynced_runs_once`), `scripts/oc_html.py`
(`land_report`), units `scripts/systemd/oc-export.{timer,service}`.
