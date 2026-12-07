# nexus-data's export and its one writer lock

**Beacon tags:** `opc-export` (this page), with `opc-memory` for the memory's writer that shares the lock
([diagram](opc-memory.md)), the Desk's paths that wait on it ([diagram](opc-desk.md)) and `opc-html-report` for the
report landing.
**Drawn from:** `main` at `5d6ad841`. This is the architecture as it is, faults included; it draws no planned fix.
**Scope:** every Git committer of the nexus-data repository (`/mnt/e/__daniel347x/__Dan_Root/__repos/nexus-data`, on the
Windows disk through WSL's 9P bridge), the one lock they share, what runs while it is held, who waits for it and how,
and what a writer that cannot get it does. Layout, commit format and commands: `docs/nexus-data.md`.

## The one lock and who takes it

`oc_export_git.Repo.lock` is an exclusive `flock` on `.git/nexus-export/writer.lock`. There is no other
serialization: no queue, no turn, no priority. Every Git committer tries the same `flock`; only the export's timer
run takes it with no wait at all.

**Outside the lock, by design or not:** files written into the working copy without it. `Exporter.folder_for`
(`oc.sh export dir`, `oc_html.open_report`) only creates a folder; report and artifact authors write their files
there with no lock; `oc_html.land_report` writes or removes `lead.json` through `Repo.write` before it calls
`acquire`; the Desk's and memory's local state (run folders, `counters.json`, the index) is outside the repository.
A concurrent export can stage an eligible artifact file mid-write. The export's own `state.json` and render scratch
are written under the lock.

```mermaid
flowchart LR
    L[("writer.lock<br/>.git/nexus-export/<br/>one flock, exclusive")]
    RUN["oc_export.cmd_run<br/>timer tick, every minute<br/>non-blocking try"]
    NOW["oc_export.checkpoint and cmd_now<br/>before an archive delete, or by hand<br/>acquire: try every 2 s, up to 600 s"]
    HTML["oc_html.land_report<br/>acquire: try every 2 s, up to 120 s"]
    MW["memory.gitwriter.MemoryWriter._lock<br/>Desk rule, fate, finish, explain, mode,<br/>claims, horizon, README seed<br/>try every 2 s, up to 900 s"]
    RUN -->|"held for the WHOLE run:<br/>tick, every ripe unit, the sweep, git gc"| L
    NOW -->|"held for the whole checkpoint:<br/>every unit at, above or beneath the handle"| L
    HTML -->|"held for commit_artifact only:<br/>one folder, one commit"| L
    MW -->|"held for recover, prepare,<br/>write, add, commit"| L
    RUN -.->|"held by someone else:<br/>prints 'this tick skips', exit 0"| SKIP["nothing exported this minute,<br/>the cursor stays: the next run repeats"]
    NOW -.->|"600 s spent: Busy"| FAILC["ExportFailed or Busy:<br/>the archive delete fails closed"]
    HTML -.->|"120 s spent: Busy"| WARN["'run land again to commit it':<br/>the page may still be marked landed"]
    MW -.->|"900 s spent: Busy"| DROP["the command exits 1 'FAILED: nexus-data busy'<br/>nothing was persisted before the wait"]
```

## What runs inside one export run

`oc-export.timer` fires every minute (`OnCalendar=*:*:00`) and starts the oneshot `oc-export.service`
(`oc.sh export run`, `RuntimeMaxSec=6h`, `Nice=10`). The unit's own comment says a running
oneshot is never overlapped, and the RECON's journal shows none overlapping. **Observed, not explained:** on 12-07
three runs went back to back, 07:25:00 to 07:28:23Z (the second and third starting in the second the previous ended),
committing nine programs. Which systemd activation produced that timing is not established here; nothing in this
repository guarantees either a gap or an immediate follow-on.

```mermaid
sequenceDiagram
    autonumber
    participant T as oc-export.timer
    participant R as cmd_run
    participant G as Repo and writer.lock
    participant D as Workflowy daemon, cache
    participant X as Exporter
    participant E as nexus-data working copy, Windows disk via 9P
    T->>R: start, every minute
    R->>G: lock, non-blocking
    Note over R,G: from here to the end the lock is held
    R->>D: connect, Workflowy()
    R->>X: tick()
    X->>X: read the activity journal from the cursor, mark units quiet 120 s or waiting 900 s
    loop every ripe unit, oldest first
        X->>D: Source.records, node.export of the program
        X->>D: Source.render, the composer's render to a file
        X->>E: write each file beside, then rename
        X->>E: git add, git rm of exact paths
        X->>E: git diff --cached, git commit with Journal-Through
    end
    X->>E: save_state, the cursor in .git/nexus-export/state.json
    opt first run at or after 3 am Eastern, or run --sweep
        X->>D: discover every live program, one read_root per known core
        loop every live program and exported Dock
            X->>D: records and render in full
            X->>E: write, add, commit when changed
        end
        X->>E: STARRED.md, one commit
        X->>E: git gc --auto in the foreground, timeout 3600 s
        X->>E: save_state, the cursor and last_sweep
    end
    R->>G: unlock
```

Inside the lock, in that order: the Workflowy connection, the journal read, **every ripe unit's daemon reads and
renders**, its file writes on E:, its staging and its commit, the cursor; and once a night every live program
rendered again and Git's housekeeping. The cursor is written once, at the end of the tick (and again after a sweep);
`Exporter.cursor` resumes from the later of HEAD's `Journal-Through` and `state.json`. A unit that fails has its
staging reset (`reset_index`; files already written stay in the working tree, not a rollback) and keeps the local
cursor before its first write. **One exception, source-derived:** a promotion (`promote`) commits the move out of
`quick/` first, with the `Journal-Through` computed for that unit, which excludes the unit's own first write; when a
later step of the same unit then fails, that commit stays, and if it is HEAD its trailer can be later than the
unit's uncommitted changes, so `cursor` (the later of the two) passes them until the nightly sweep renders the
program in full.

## Who waits on it, and how

```mermaid
sequenceDiagram
    autonumber
    participant DK as oc.sh desk close, cmd_fate
    participant MW as MemoryWriter._lock
    participant G as writer.lock
    participant X as export runs, back to back
    X->>G: run 1 takes the lock
    DK->>DK: read_rulings(ruling_id=…), one day folder and one file at HEAD
    DK->>MW: commit(prepare)
    loop every 2 s, up to 900 s
        MW->>G: flock, non-blocking
        G-->>MW: Busy
    end
    X->>G: run 1 ends, run 2 starts at once and takes the lock
    Note over MW,G: the gap between runs is under a second, the 2 s poll misses it
    X->>G: run 3 ends, no run follows
    MW->>G: flock succeeds
    MW->>MW: recover git-intent.json, reset staging, prepare from HEAD
    MW->>G: write, add, commit, unlock
    Note over DK,X: on 12-07 the close took 2 min 38 s and committed 8 s after the last export commit
```

| Writer | Takes the lock | Holds it for | Cadence | When it cannot get it |
|---|---|---|---|---|
| `cmd_run` (export tick) | non-blocking | the whole run: connection, journal, every ripe unit's reads, renders, writes and commits; the sweep and `git gc` | every minute; the sweep once a night | skips the tick, exit 0; the cursor stays, so the next run repeats |
| `checkpoint`, `cmd_now` | `acquire`: every 2 s, up to 600 s (`NOW_LOCK_WAIT`) | every unit at, above or beneath the handle, rendered in full, plus earlier-record Docks | before each scripted archive delete; by hand | `Busy`: the archive delete fails closed, the next archive run retries |
| `oc_html.land_report` | `acquire`: every 2 s, up to 120 s | `commit_artifact`: one folder, one commit | each report landing | warns "run land again"; the page can still be marked landed with no commit |
| `MemoryWriter` (Desk, claims, horizon, mode, README seed) | `_lock`: every 2 s, up to 900 s | `recover`, staging reset, `prepare` from HEAD, write, add, commit | each Desk ruling, fate, finish and explain; claims daily at 12:30 UTC | `Busy` reaches the command as an exception: exit 1, `FAILED: nexus-data busy: 900 s`; its intent file was never written |
| `open_repo` → `Repo.init` | no lock | creation only | once | the one exception, first setup only |

Readers take no lock: `memory.l3_nexus.GitRead` and `memory.l45_files` pin one commit and read blobs; the Desk's
`read_rulings` reads one ruling by `ruling_id`, a run's own paths in one `cat-file --batch`, or committed rulings via its
rebuildable `HEAD:memory/rulings` blob-SHA cache (`desk-rulings.sqlite3`) with batched `cat-file --batch` fallback; the
phone-links server and the group K backup read files.

## Where it is fragile today

- **The lock spans the bulk work, not the write.** A run holds `writer.lock` while it reads and renders from the
  Workflowy daemon and, at night, while `git gc` runs (up to 3,600 s). A one-file foreground commit waits for all of
  that.
- **The foreground has no turn.** Every waiter polls a non-blocking `flock` every 2 s; nothing tells the export that
  a foreground writer is waiting, and back-to-back runs leave gaps the poll does not land in. On 12-07 a one-line
  Desk close waited 2 min 38 s.
- **A wait ends in a drop, not a queue.** `MemoryWriter` writes its `git-intent.json` only after it holds the lock,
  so a command that times out (900 s) or is killed by its caller while waiting leaves nothing behind to finish it.
- **The working copy is on E: behind 9P.** Each Git call and file write is slow there (scratch copies: a small
  commit 2.55 s median on E: against 0.012 s on Linux ext4), so every span above is longer than its work.
- **Run-folder scans still grow with history:** `oc_desk.main` reads every run folder before each write
  ([diagram](opc-desk.md)).

Code: `scripts/oc_export.py` (`cmd_run`, `acquire`, `acquire_async`, `checkpoint`, `Exporter.tick`, `Exporter.sweep`,
`Exporter.export_unit`, `Exporter.commit_artifact`), `scripts/oc_export_git.py` (`Repo`, `Repo.lock`,
`Repo.housekeeping`), `scripts/memory/gitwriter.py` (`MemoryWriter`), `scripts/oc_html.py` (`land_report`), units
`scripts/systemd/oc-export.{timer,service}`.
