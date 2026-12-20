# The WSL backup

> Destination 2 guide reconciled against joined `O7`/`O8` (`scripts/backup/*`, `scripts/oc_backup.py`), `J2` (`f01791884`), F5/F8 and `[ap:95BZJ7]` at `d2/part2 @ c0d11e6e1`.

`oc.sh backup` versions the declared WSL home data, selected Windows files and local Git work in `E:\WSL-Backup\`, outside the home. A separate daily set goes to the Manager Library. Off-machine copying is the user's own system. Code lives in `scripts/backup/{catalog,decisions,vault,health,engine}.py`, behind `scripts/oc_backup.py`; `config/backup.json` is the Asset Catalog.

Read first:

```text
oc.sh backup status --json
oc.sh history status
oc.sh backup unaccounted --json
oc.sh backup units
```

Run through `bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh`. Architecture: [opc-backup](architecture/opc-backup.md). [Delete guard](delete-guard.md) and [tripwire](tripwire.md) are separate layers. Database Design [ap:CQBBJZ] and Unit 8 [ap:22G3A3] own the operational contracts.

## Catalog groups and schedules

Each asset has a declared kind, criticality, retention domain and shrink policy. Active allowlist decisions are merged by `backup.catalog.load_catalog`; critical trees use explicit sources rather than a catch-all home or configuration root.

| Group | Contents | Schedule |
|---|---|---|
| A | Explicit configuration and small operational-state allowlist, including `.config/antigravity`; credentials stay local unless the Library policy admits them. | 15 minutes and daily |
| N | `engine/engine.sqlite3`, its own online SQLite group and retention domain. | 15 minutes and daily; also Library |
| B | OpenCode's `opencode.db`. | 15 minutes and daily |
| C | Claude transcripts and catalog-admitted host run files. Raw Antigravity native conversation/brain/annotation folders and `hooks.bin` streams are excluded. | 15-minute deltas and daily bases |
| D | Reduced History, `history/archive.sqlite3`, including Neon's reduced conversations. | 15 minutes and daily |
| E | `usage.sqlite`. | Every 6 hours |
| F | `host.sqlite3`, the host's restart store. | Every 6 hours |
| G | The manifest-named NEXUS nodes snapshot. | Hourly |
| H | NEXUS archive settings, token and pre-delete exports, under the catalog's local/Library policy. | Daily |
| I | Rebuild manifests, package/unit lists, declared system pieces and working overlays. | Daily |
| J | Claude versions and known-good runtime binaries, including Antigravity's rollback binary. | Daily when changed |
| K | Declared local Git stores and working changes. | Daily |
| L | The Engine Room's Library folder, not recursively copied into its own Library set. | Daily |
| M | Memory's `index.sqlite3`, including paid embeddings. | Daily |
| P | Durable memory claims, quotes, program links, claim-writer runs and the render ledger in `memory/claims.sqlite3`. | Every 6 hours and daily |
| S | Declared durable companion state, captured as a delta tree. | Daily |

The catalog, not this overview, names every current member. Group C's one `asset_admits_member` predicate also filters new Library sets made from older full snapshots; out-of-scope files cannot re-enter through a copy shortcut. Existing copies are not rewritten. A changed catalog fingerprint starts a clean delta base and uses the existing baseline-reset behavior.

The six system timer pairs keep their schedules: `wsl-backup-15m` at :00/:15/:30/:45; `wsl-backup-1h` at :05 with Library catch-up; `wsl-backup-6h` at 00/06/12/18:20; daily at 05:15; Library at 05:35; weekly verify on Sunday at 09:30. Each watched run has its literal systemd deadline and stop report. The one timer registry classifies backups as `pause`; their services have no tripwire pre-run dependency.

Lock admission is separate from those schedules. The `15m` tier makes one non-blocking `run.lock` attempt and skips a busy holder. `oc.sh backup run --tier 1h --library-catch-up` first runs the hourly tier with its blocking lock, releases the tier lock, then makes a non-blocking Library lock attempt if catch-up is due. Standalone `oc.sh backup library` waits for the lock. Kernel `flock` has no internal wait deadline or polling loop here: a systemd `TimeoutStartSec=` bounds the whole service, while a manual CLI has no containing unit deadline.

SQLite groups use the online backup API and `quick_check`, never a raw live database/WAL copy. Incidental SQLite in tree groups is staged privately when hot-journal recovery is needed; source bytes are not changed. Git capture produces self-contained object packs plus the recorded overlays. Symlinks are stored, not followed.

## Copies, retention and verification

Local snapshots live under `E:\WSL-Backup\snapshots\`, with manifests, checksums and `receipt.json`. Library sets live under `‹library_dir›/system-backup/`; `library_credentials: "none"` omits known credential files and masks known secrets on staged copies, best effort. The separate nexus-data capsule retains Git bytes for recovery.

`config/backup.json.retention_domains` owns every retention count and removal cap. Local ladder, engine, usage, host, nodes, Git, memory and state select newest 1 plus the first clean capture on each of the three newest represented local dates; the shared ladder's daily band uses actual daily captures. M and P count separately. Claude binaries keep newest 2 distinct captured versions. Other cadence bands are disabled. Recorded C/S bases, D holders and every group incidentally carried in a shared folder consume the dependency-inclusive normal budget of 5; an optional point is admitted only with its whole closure.

Library daily sets keep newest 3 clean sets; weekly host and transcripts keep newest 2 each; memory and nexus-data capsules keep newest 3. Monthly firsts end. Daily C either contains its full target tree (`items.C.library_base: null`) or a cumulative delta against the exact named weekly transcript full, with a compatible captured scope fingerprint. It never depends on an intermediate daily. The target manifest excludes deleted names; reconstruction must not blindly overlay the base. Local source provenance remains in manifest `base` and item `from`. No usable published weekly full means an ordinary full C item inside the daily set, not a capture refusal.

Existing daily C sets have unrecorded dependencies. The planner protects their entire available daily/weekly transcript cohort while clean new-format coverage fills the configured daily target. It then selects no legacy daily recovery identity and drains expired physical folders through the existing guarded delete. No chain is inferred or old receipt rewritten. Plans report `normal_keep`, `protected_keep`, dependency counts, expired/deferred inventory and errors separately. Alarms, unreadable receipts, Last-Good Pins, publication peaks and the transition can leave physical inventory above the normal target. Removal remains at most 4 per domain per run; host and transcript weekly removals share one cap. Exports do not rotate.

Historical planning arithmetic suggested roughly 100–115 GB after initial thinning, then 50–75 GB at unchanged source sizes after old-scope C expires. The conditional end-of-2027 estimate is roughly 145–280 GB plus recent C payload, centrally 210–230 GB; post-change B/C and Git growth remain uncertain. These are not applied measurements or a byte guarantee. The historical local backlog suggested about 22 successful fifteen-minute cycles (5½ hours); Library normally first needs three successful new daily captures, then about five successful drain runs. Failures, pins and alarms can extend either estimate. Groups, sources, History, permanent originals and monthly images, Workflowy exports, nexus-data source policy, SyncBack and Backblaze are unchanged.

```text
oc.sh backup list
oc.sh backup verify
oc.sh backup prune --dry-run --json
oc.sh backup prune --apply --json
oc.sh backup ack DOMAIN
```

Verification reads packed checksums, delta dependencies, tar/JSON/SQLite integrity, Git connectivity and delete receipts. Full verification checks every normal or genuinely protected new daily C point by set identity, using the sole `_library_c_base` reader: the exact full must have complete coverage, and the daily must carry every changed/new target member with no unexpected regular members. Same-size edits with a changed mtime are included; the existing size/mtime source-change model is unchanged. Missing bases or required members fail, even with valid surviving checksums. Legacy absence is reported as unrecorded, never certified reconstruction. There is no new Library restore CLI.

An alarm is scoped to its domain; acknowledging an active alarm is an explicit act, not a repair guessed from a newer timestamp. Retiring a group via explicit empty `tiers: []` (for any kind) or ending a `tree`/`sqlite` `required` obligation reconciles and archives superseded alarms to `receipts/alarm-<STAMP>-<domain>-superseded.json` under `run.lock` and drops retired carried notices and pins while keeping old snapshots restorable and verifiable while retained; active Git (`K`) `missing_required` alarms (missing roots or vanished repositories) stay fail-closed latched until explicit `oc.sh backup ack git` or genuine group retirement.

## Health, deadlines and the App

`receipts/health.json` carries the backup owner's published verdict, `ok`, `degraded` or `red`, and its recorded facts. `backup status --json` reads those facts and live unit answers. `tool_commit` (and snapshot/Library `receipt.json["commit"]`) attests the running published snapshot commit from `.published-source.json` via `published_source.identity_from_file`, failing closed red on a corrupt manifest and falling back to `git rev-parse` only outside a published snapshot. A failed read is named; it is not an empty result. `last_good_at` is displayed, not compared with the clock to invent a new health verdict.

Installed routes enter `oc.sh`, whose publication prelude selects the materialized local `origin/main` tree; code and Catalog configuration load from that tree together. A push is not scheduled-runtime evidence: check a subsequent scheduled owner receipt and its commit ancestry. No unit reinstall or resident restart is required. An already loaded process is not upgraded by a push; rollback to the old thinner after new-format publication is not certified.

Red means a recorded failed/alarm run, strict latched alarm, consecutive Git misses, failed unit, failed verification/Library result, corrupt decision or failed read. Degraded notices keep their existing meaning and Last-Good Pins. A busy run is systemd's `activating` or `active` answer. Its per-run deadline, not a second age rule, handles a hung job.

Successful runs publish their durable vault receipt first, then write each configured `backup-due` ring through Mail. Room reads the current ring beside the vault's own newest good receipt. A passed ring says **no renewal of this deadline was recorded**, not that no successful backup exists. `oc.sh backup due --first` is the primary's explicit initialization for configured keys that have no ring.

The Manager App reads live `backup status --json` and `history status` per request. Its five-minute display grace is stateless over native onset timestamps:

- a passed due ring's `passed_at`;
- the failed run, verify or Library receipt's `finished_at`;
- a strict alarm's `raised_at`;
- systemd's `ExecMainExitTimestamp`, exposed as `units[u].exited_at`, never the unit's start time;
- History's recorded failure time, or its capture-staleness onset.

A timestamp-less red problem appears immediately, as does a distinct status-read error. `degraded` and an unaccounted count alone stay quiet; History `capture_state == 'never'` is not a warning popup. No browser-held onset is reconstructed after reload.

The hourly Windows `wsl-backup-watchdog` reads Windows' own WSL-running answer, the vault verdict, unit results and Room-backed passed backup deadlines. Task Scheduler enforces Dan's approved one-hour (`3600 s`, `PT1H`) run limit [ap:53D8V2]; a trigger while that slot is occupied is ignored. Its Last Result records a killed run. This limit does not apply to `oc-tripwire-e`.

## Unrecognized paths and approved deletes

`backup unaccounted` shows the catalog's unrecognized items with disk witnesses and live-holder evidence. The shared ledger is `~/.local/state/opencode-companion/backup/decisions/`. Its actions are delete, ignore and allowlist. A Desk decision uses `oc.sh backup decide` under its own I-3 identity, with the reason in a file; do not supply a made-up Manager actor.

```text
oc.sh backup decide --action delete --by-role ROLE --by-ref REF --reason-file F --apply PATH
oc.sh backup apply-decisions DECISION_ID
```

ROLE and REF identify the actual decision authority, and F contains its reason. The product-code delete and the shell guard share `load_active` and `verify_and_admit_for_guard`. A changed witness, live holder, corrupt decision or unknown OS read is reported and held. Successful execution records the delete receipt and shrink credit; approved shell execution reconciles through the same owner. The [delete-guard guide](delete-guard.md) explains the review path.

All headless-browser work uses `scripts/headless_chrome.sh`, with a private profile and configuration/cache roots; it must not leave a browser profile in the real home.

## Restore

`oc.sh backup restore GROUP --from SNAPSHOT --to SIDE_FOLDER` restores a checked copy without replacing the live owner. Use the catalog's group and snapshot names; delta restores include their bases.

For an in-place database restore, `restore GROUP --from SNAPSHOT --in-place` reports the owners that must be stopped; it does not stop them itself. The restore takes the store's exclusive maintenance lock while every ordinary opener takes its shared lock. A missing store is not recreated by a reader.

In-place restore does not stop or start units. It refuses while an owner is running and prints that group's restore.stop hint; the result's start_again is restore.start. restore.units names the units that own that database. Each name's manager, system or user, is that unit's row in config/field_ownership.toml [[units]], read through oc_tripwire.load_unit_registry. An undeclared or unreadable registry is not known, not a guess. This guide does not copy the commands.

For Group N, the restore opens the **staged** store through `Store`, commits `messages.mark_restored` so every restored waiting/passing message is already `not known` with its notice, checkpoints, closes and checks it, then publishes under the exclusive lock. The old main file and sidecars stay aside as the pre-restore copy. No later store opener performs that restore operation.

While an in-place Group N publication runs, the restore act writes its own `‹store›.restore.json` record (restore id, staged path and move list: main file, `-wal`, `-shm`) and deletes it once publication completes. While that record exists, a new restore refuses `restore_in_progress` naming the listed files; nothing else reads it (the separate `--finish` recovery ritual was removed under `[ap:95BZJ7]`). Group P retains its own claims-restore marker.

The Library nexus-data capsule is verified against its receipt and reconstructed into a new directory. For current copy locations and receipts, use `backup list` and `status`, not an old example date.

## Installation

The Manager's explicit setup is `oc.sh backup init`, `oc.sh backup units --install` (which validates all six backup timers against `config/field_ownership.toml` via `oc_tripwire.check_timer_registry_for_enable`), and the Windows watchdog's `-Install` registration. The installer no longer installs History units as a side effect; History's installer owns those. `backup units` without the install flag is read-only. Root-only catalog reads use the narrow backup sudo rule.
