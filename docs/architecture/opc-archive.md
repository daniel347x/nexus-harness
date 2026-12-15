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

Every reader and writer here is on the two locked W7 seams: **Seam 2** (`Room`, the
read-only control-plane API: `programs`, `program`, `policy`, `sessions`, `session`,
`tenures`, `holder`, `marks`, `closes`, `health`) and **Seam 1** (`Mail.send`, the one
durable mailbox). No archiving path reads `quick_policy`, `.oc_config.json`,
`SessionPins` or a private runtime list, and no notice writes a `.admitted`,
`.dispatched` or `.seen` sidecar.

> **Committed Before vs. unimplemented After (`d2/part2` `b39b91edf`, tree `42aef8e7a5ab37686349bfc4be84aaceb4177b3e`):**
> The four Mermaid diagrams below accurately describe the **existing legacy Workflowy archiving implementation**
> (`oc_archive_schedule`, `oc_archive_daily`, `oc_archive_cut`, `oc_archive_sealed`, `oc_carry_forward`,
> `oc_freeze`, `oc_freeze.socket_overlap`, and `oc_freeze_sweep`), alongside Unit 7 7a's read-only storage and cache
> census `oc.sh archive measure` (`scripts/oc_archive.py`: `measure`, `measure_trimming`, `main`) and cleaned
> `scripts/oc_archive_inventory.py`. Keep marks read by `oc_archive_sealed.keep_marks` and
> `oc_carry_forward._room_marks` come from `Room.marks` (whose committed Keep/Star/Undo write seam is drawn in
> [data map](opc-data-map.md) §1a). **F8's proposed archive tables (`archive_operations`, `archived_programs`, etc.)
> and core hooks `X16` (archive fence) / `X17` (post-archive reopen gate) are NOT built at `b39b91edf`** and are kept
> strictly distinct as unimplemented After; see [data map](opc-data-map.md) for the committed `Store`,
> `engine.state`, and `CoreExtensions` Before.

## The daily run, end to end

```mermaid
flowchart TD
    Timer["oc-archive-daily.timer (system unit)<br/>19:00 UTC, installed only by<br/>archive_schedule --install (Dan's switch)"]
    Retry["retry_pending_notices(folder)<br/>every --apply tick, whatever the slot says:<br/>a still-owed archive-notice/1 commits to Mail.send"]
    Slot["oc_archive_schedule.scheduled_run<br/>claims one UTC slot in slot.json;<br/>missed slots are reported, never caught up"]
    Size["start_size_check → oc.sh wfsize --scheduled<br/>separate child, never waited on<br/>(see opc-workflowy-size.md)"]
    Daily["oc.sh archive_daily --apply --sweep-apply --json<br/>(run_archive → oc_archive_daily.main,<br/>under the cut lock oc_archive_cut.lock;<br/>W6-Ops-IPC --receipt-file preserved)"]
    Discover["discover: Room.programs(include_sealed=False, limit=500)<br/>never a kind filter; only valid quick programs skip"]
    One["one_program, per full program:<br/>Room.policy(fresh=True) + Room.program (Dan's pause)"]
    Batch["oc_archive_sealed.archive_batch<br/>seal quiet done quick programs (Room.marks kind='keep'),<br/>stage sealed program roots"]
    Export["export_pending<br/>export → refresh → freeze.verify → delete"]
    Receipt["archive-daily-receipt/1<br/>+ cuts.jsonl ledger"]
    Notice["report_issues / standing_holds<br/>one archive-notice/1 under the permanent<br/>notices/.notices.lock, committed through commit_notice_to_mail<br/>→ Mail.send (sender='archive', author_kind='system_notice');<br/>clean runs stay silent"]

    Timer --> Retry --> Slot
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
programs from local files plus the notice's embedded `delivery` state only.

## One full program: plan, cut, then sweep

```mermaid
flowchart TD
    Read["oc_archive_cut.read_program<br/>one complete tab-free scry of the subtree<br/>+ the Conductor registry (naming only)"]
    Quick{"Room.policy says quick?"}
    QuickOut["never cut or swept:<br/>it leaves whole when sealed"]
    Facts["oc_archive_cut.read_facts<br/>oc_freeze.program_facts on Room: freeze.status register,<br/>activity journal → work_days, release;<br/>live_sessions → live_sockets + typed hold_codes; freeze.verify"]
    Plan["oc_archive_cut.plan_cut (pure)<br/>frozen roots without a frozen ancestor;<br/>ripeness per root, typed HoldCode records"]
    Hold{"a fact unreadable or held?"}
    Held["program held: named in the notice<br/>(nothing moves; recheck_kept_codes kept)"]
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
inventory); it never reads a note or a title to decide what may leave. `read_facts`
goes through `Room` only: `oc_freeze.live_sessions` reads all three runtimes' sessions
and assessments from `Room`, keeps the typed `host_unreachable` / `live_sessions_unclear`
hold codes, and applies the unconditional `CF-20` durability cut-holds (including
`incident_unpersisted`, projected into `assessment.diagnostics.codes` by
`card_writer.claude_card`) before any `ended`/`gone` verdict. `oc_archive_inventory`
decodes the daemon snapshot exclusively through `nexus_adapter` (`parse_inventory_snapshot`
for a pre-W7 `--inventory-out`, `parse_snapshot_v1` for the live cache), and
`record_kinds.program_root_tag()` supplies the program-root tag. The sweep runs after the
cut so this run's new freezes are never seen by this run's plan: nothing frozen today
can ripen today. A page is frozen in three other ways besides the sweep: the act that
finishes it (an acceptance, a recorded steer or Q&A through `oc_freeze.mark_quietly`, a
closed Conductor-sessions part), `oc.sh freeze`, or Dan typing the tag.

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
verified export is never overwritten (the next try writes `-retry-N`). Every verified
archive file is decoded through `nexus_adapter.read_archive_export` (strict
`{archive, nodes}` shape, unique string ids, UTF-8 BOM tolerated), never by a local
whole-document parser.

## Whole programs and old Manager Sessions

```mermaid
flowchart LR
    Seal["oc.sh seal / the App's Seal<br/>(oc_seal: Program Seal note + seal ledger)"]
    SelfSeal["archive_batch: done quick program,<br/>quiet 2 days, no Room Keep mark, not paused<br/>→ self_seal"]
    Stage["stage: export the sealed root<br/>to the Library (nexus_adapter.decode)"]
    Commit["commit_staged after the witness refresh:<br/>verify, then archive_delete"]
    Carry["oc.sh carry_forward (by hand)<br/>Room.holder('primary') + Room.tenures('primary')<br/>→ Planner → move_forward live work<br/>→ archive_block → archive_delete"]
    Archive["ManagerLibrary\workflowy\*.json<br/>loaded into the daemon's memory"]

    Seal --> Stage
    SelfSeal --> Stage --> Commit --> Archive
    Carry --> Archive
```

A quick program is never cut: it leaves whole once sealed. A full program's root stays
live while its ripe frozen pages leave; it leaves whole only when sealed. A Keep is read
strictly from `Room.marks(kind="keep")` — never from `oc_pins.SessionPins` — and an
unreadable or unmigrated store fails closed instead of sealing around a Keep it cannot
see. `carry_forward` is not in the timer: a Manager runs it, dry run first. It names the
current primary's record Dock through `Room.holder("primary")` and
`Room.tenures("primary")`, takes each root's live blockers from
`oc_freeze.live_sessions` on `Room`, and decodes the block's witness export through
`nexus_adapter`; it moves live work into one container and archives the rest into one
verified file.

## What grows, and what is unbounded today

- The live Workflowy tree shrinks only by these paths; a program whose facts cannot be
  read (for example a live session's socket that resolves to no node) is held whole.
- Every archive file stays loaded in the daemon's memory (the warm tier); nothing here
  moves old files to a cold tier.
- The local receipts (`cuts.jsonl`, `daily/daily-*.json`, `daily/schedule/`, the
  `archive-notice/1` files and their evidence) are kept; no code in this area thins them.
