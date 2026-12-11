# Workflowy archiving: the freeze, the cut, the daily run and its schedule

**Beacon tags:** `opc-archive` (this page), with `opc-workflowy-size` for the nightly
size check the schedule starts ([diagram](opc-workflowy-size.md)) and `opc-history`
for the conversation side of a seal ([diagram](opc-host-store.md), *Retention and
permanent copies*).
**Scope:** how a program's finished Workflowy records leave the live document today:
the `#frozen` / `#pinned` marks, the freeze sweep, the cut of a running full program,
the seal-and-archive of whole programs, `carry_forward` for old Manager Sessions, and
the daily system timer that runs them. The NEXUS daemon (separate repository) owns
the freeze register, the activity journal, `node.export`, `node.delete`'s
`verified_export` check and the archive files it loads into memory; this page shows
only the companion side and the daemon verbs it calls.

Procedure and rules for people: the Engine Room's archiving pages (*Archiving a live
program*; *Release, Keep and Seal*). Numbers live in `config/session-history.json`
(the work-day window, the release grace, the day zone) and in the code (`--min-mib`
1 MiB per cut, two quiet days before a done quick program seals itself).

## The daily run, end to end

```mermaid
flowchart TD
    Timer["oc-archive-daily.timer (system unit)<br/>19:00 UTC, installed only by<br/>archive_schedule --install (Dan's switch)"]
    Slot["oc_archive_schedule.scheduled_run<br/>claims one UTC slot in slot.json;<br/>missed slots are reported, never caught up"]
    Size["start_size_check → oc.sh wfsize --scheduled<br/>separate child, never waited on<br/>(see opc-workflowy-size.md)"]
    Daily["oc.sh archive_daily --apply --sweep-apply --json<br/>(run_archive → oc_archive_daily.main,<br/>under the cut lock oc_archive_cut.lock)"]
    Discover["discover: unsealed full programs<br/>(oc_seal_status.unsealed)"]
    One["one_program, per full program"]
    Batch["oc_archive_sealed.archive_batch<br/>seal quiet done quick programs,<br/>stage sealed program roots"]
    Export["export_pending<br/>export → refresh → freeze.verify → delete"]
    Receipt["daily-‹UTC›.json receipt<br/>+ cuts.jsonl ledger"]
    Notice["report_issues / standing_holds<br/>notice to the Manager through Mail.send<br/>(deliver_notice behind Mail.require_live);<br/>clean runs stay silent"]

    Timer --> Slot
    Slot --> Size
    Slot --> Daily
    Daily --> Discover --> One
    One --> Batch
    Batch --> Export
    Export --> Receipt --> Notice
```

`archive_daily` without `--apply` is a dry run that moves nothing; `--apply` never
implies `--sweep-apply`; the scheduled slot passes both. `oc.sh archive_schedule
--status` (`oc_archive_alerts.status`) reads the timer, the last slot and the held
programs from local files only.

## One full program: plan, cut, then sweep

```mermaid
flowchart TD
    Read["oc_archive_cut.read_program<br/>one complete tab-free scry of the subtree<br/>+ the Conductor registry (naming only)"]
    Quick{"quick program?"}
    QuickOut["never cut or swept:<br/>it leaves whole when sealed"]
    Facts["oc_archive_cut.read_facts<br/>oc_freeze.program_facts: freeze.status register,<br/>activity journal → work_days, release;<br/>live_sessions → live_sockets; freeze.verify"]
    Plan["oc_archive_cut.plan_cut (pure)<br/>frozen roots without a frozen ancestor;<br/>ripeness per root"]
    Hold{"a fact unreadable?"}
    Held["program held: named in the notice<br/>(nothing moves)"]
    Ripe["ripe: frozen, uncontested, W work days<br/>(or a release past its grace), verify equal,<br/>no pin inside, no live socket at, in or above"]
    Apply["oc_archive_cut.apply_cut<br/>per root: read_move_evidence recheck,<br/>then one node.move into the<br/>'earlier record' Dock beside the root"]
    Ledger["cuts.jsonl 'cut' event<br/>(pending until exported and deleted)"]
    Sweep["run_sweep → oc_freeze_sweep.sweep<br/>rules S1–S5 over the same inventory;<br/>gate() holds pins, control records,<br/>live sockets, the work-day window"]
    Freeze["node.freeze of ungated outermost matches<br/>(only with --sweep-apply)"]

    Read --> Quick
    Quick -- yes --> QuickOut
    Quick -- no --> Facts --> Plan --> Hold
    Hold -- yes --> Held --> Sweep
    Hold -- no --> Ripe --> Apply --> Ledger --> Sweep
    Sweep --> Freeze
```

The cut reads facts only (the register, the journal, the live sessions, the
inventory); it never reads a note or a title to decide what may leave. The sweep runs
after the cut so this run's new freezes are never seen by this run's plan: nothing
frozen today can ripen today. A page is frozen in three other ways besides the sweep:
the act that finishes it (an acceptance, a recorded steer or Q&A through
`oc_freeze.mark_quietly`, a closed Conductor-sessions part), `oc.sh freeze`, or Dan
typing the tag.

The cut, the daily run's inventory and the freeze sweep ask one module what a Dock is:
`scripts/nexus_vocab.py` reads the configured `config/nexus_vocab.toml` snapshot and
classifies a trailing tag as Dock identity only when it is a bare base or an active
`--local`/`--fav` variant — `--deprecated` and unknown postfixes are not Dock identity —
with zero per-node NEXUS RPCs.

## The archive step: export, witness, verify, delete

```mermaid
sequenceDiagram
    participant D as archive_daily.export_pending
    participant S as archive_sealed (stage / commit_staged)
    participant W as NEXUS daemon
    participant G as nexus-data (oc_export.checkpoint)
    participant L as ManagerLibrary\workflowy\
    S->>W: node.export sealed program root (private temp file, then os.link)
    W->>L: verified JSON file (records compared with the pre-export read)
    D->>W: system.cache.refresh (only when a cut Dock holds frozen roots)
    D->>W: node.export earlier-record Dock (output_file)
    W->>L: verified JSON file (node_count checked against the ledger)
    D->>W: system.cache.refresh (the one witness refresh of the batch)
    D->>W: node.freeze.verify every frozen root (check_frozen)
    S->>W: re-read subtree, compare with the export, check_sealed, check_frozen
    D->>G: oc_freeze.archive_delete → checkpoint commits what is leaving
    D->>W: node.delete (verified_export = the file, when frozen roots inside)
    W-->>D: deleted, or refused (export_mismatch / frozen_target): nothing deleted
    D->>W: system.archives.list (file state: dormant, then active)
```

A changed or unknown verify answer, a refresh that joined an earlier download, a short
export or a failed Git checkpoint keeps the material live and is reported; a kept
verified export is never overwritten (the next try writes `-retry-N`).

## Whole programs and old Manager Sessions

```mermaid
flowchart LR
    Seal["oc.sh seal / the App's Seal<br/>(oc_seal: Program Seal note + seal ledger)"]
    SelfSeal["archive_batch: done quick program,<br/>quiet 2 days, no Keep, not paused<br/>→ self_seal"]
    Stage["stage: export the sealed root<br/>to the Library"]
    Commit["commit_staged after the witness refresh:<br/>verify, then archive_delete"]
    Carry["oc.sh carry_forward (by hand)<br/>Planner → move_forward live work<br/>→ archive_block → archive_delete"]
    Archive["ManagerLibrary\workflowy\*.json<br/>loaded into the daemon's memory"]

    Seal --> Stage
    SelfSeal --> Stage --> Commit --> Archive
    Carry --> Archive
```

A quick program is never cut: it leaves whole once sealed. A full program's root stays
live while its ripe frozen pages leave; it leaves whole only when sealed.
`carry_forward` is not in the timer: a Manager runs it, dry run first, to move live work
out of old Manager Session Docks and archive the rest into one verified file.

## What grows, and what is unbounded today

- The live Workflowy tree shrinks only by these paths; a program whose facts cannot be
  read (for example a live session's socket that resolves to no node) is held whole.
- Every archive file stays loaded in the daemon's memory (the warm tier); nothing here
  moves old files to a cold tier.
- The local receipts (`cuts.jsonl`, `daily/daily-*.json`, `daily/schedule/`) are kept;
  no code in this area thins them.
