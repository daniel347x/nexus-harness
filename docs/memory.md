# Manager memory and the Desk

The memory searches Dan's dated words across Manager Sessions and programs.
Six labelled levels keep his words distinct from Manager records, program records,
claims, Desk rulings and his named Anchor Docks. The Manager has no memory duty.

## Commands and permission

Use `bash scripts/oc.sh mem …` for search, show, walk, verify, status, ingest,
embeddings and claims; `bash scripts/oc.sh desk …` for the Desk, rulings, cards
and program modes. The complete command contract is spec [ap:UPUFQU] §10,
not duplicated here. The Desk's standing permission is [ap:9CZAZP].
The Slice Catalog topic is `opc-memory`.

Memory seats accept a registered quick `agent` as well as the existing Claude
`model` form. During a Claude crunch, `memory_seats` in
`config/claude-crunch.json` can choose a temporary agent for a seat; the user's
`~/.config/opencode-companion/memory.json` overlay wins. The first crunch chose Grok 4.7
for the Desk and proxy; it ended and its file was retired on 2026-12-13 (`8cd82b088`), so
the committed defaults in `config/memory.json` apply. During the December 16
crunch, the proxy, claim writer and Desk report writer use ordinary GPT-6.1 Sol
at xhigh, and company-sensitive claim helpers use Sol at medium. The Desk alone
uses native Neon xhigh, as Dan directed on December 16.
Removing temporary memory choices returns to these committed defaults, or set a seat's `agent` to `null` in
the user overlay to use its `model`. An explicit user `model` without an
`agent` also replaces the temporary agent choice. The superseded no-GPT Desk
and proxy check is removed for this freeze. The Neon background exclusion remains
except for the exact `memory.desk` launcher.

The December 16 `config/claude-crunch.json` selects ordinary Sol for the boom's
sealed account writer and question selector at xhigh, and its answer checker
at high. It uses the existing stateless OpenCode route; the allocator still
owns ladders and closures. There is no automatic restore after the reset.

On OpenCode, `memory.seats.start_seat` uses `oc_seat.start_quick` with the same
memory doctrine installed through the public instruction-entry API before its
first input. Native session and input ids, run metadata and the existing
first-input recovery record stay together. Proxy follow-ups use the existing
steer and cross-backend seat wait owners; caller authorization reads native
metadata and still limits a Desk to its own run. Previous claim runs and daily
passes use the shared `seat_turn` reader rather than a Claude-only status call.
The native Desk branch preserves the same doctrine, run labels and exact first
input while delegating launch, readiness and Send to the existing Antigravity
host owner. Its preallocated `agy-` identity and input UUID also drive offer
receipt recovery. The host's existing Neon start gate, account binding, quiet
check and drain apply; memory settings never switch a login.
CLI starts pick up pushed
code immediately. The resident engine needs `oc.sh engine restart` to load
OpenCode receipt reconciliation for an interrupted Desk offer.
For an isolated run, `OC_MEMORY_CONFIG=/absolute/overlay.json` selects another
user overlay for that caller only; it can name a scratch index, state directory
and Git repository without redirecting any other Desk run.

## Meaning search and historical questions

All levels use Perplexity's contextual 9B at its native 2,048 dimensions in
`pplx-ctx-2048`. Converted indexes store normalized four-bit coordinates,
1,024 bytes per vector instead of 4,096; this is lossy quantization, not a
different model or a smaller embedding width. The named space determines
the model and width for both documents and queries; equal widths alone never
make different models compatible. DECISION [ap:DDPHW7] supersedes the spec's
one-space and local-fallback wording.

The hosted space has no automatic local fallback. If its embedder is unavailable,
search still runs on keywords, level filters and evidence edges, and the footer
says `keyword only` with the reason. `scripts/memory/embed_local.py` remains a
standalone 0.6B runner in its separate 1,024-dimensional `pplx-local-ctx-1024`
space; it is never called automatically for the hosted space or padded into it.
Its microbatches bound padded token work, not just the sum of unpadded lengths.

When looking for what Dan said or decided before (a quotation, an old session,
or “I already told you”), also run `oc.sh mem search "…" --history` (a long question, or one carrying `$`, a backtick or a
quote, goes in by file: `--question-file F`, or `--question-file -` with a quoted heredoc). That removes
recency weighting so old words are not discounted. For what he wants now, keep
recency. This is guidance for choosing a search, not a change to search defaults.

Search reads the indexed source versions, **not the memory as of a past
moment**. There is no `mem search --until`, upper event-date filter or as-of
mode. The search lower selector is `--event-since 14d` (not `--since`):
it admits candidate hits whose known source `event_ts` is at or after that
instant. Undated notes remain included and labelled `date unknown`.
Dates and zone-less timestamps mean America/New_York; explicit offsets and
`Z` are honored. Relative values accept days, hours and weeks (`14d`, `6h`,
`2w`). This does not change the separate ingest and claim-writer `--since`.

An event date is not when the memory learned the text: L1 uses turn/note time,
L2/L6 page creation, L3 the source's creation or modification date, L4 `said_at`
and L5 `written.at`. An old-created page can contain later edits, and a later
claim can describe older words. Retrieval caps precede admission, so a short
answer is not proof that no matching events exist. Related context, evidence
links, `mem show` and `mem walk` remain current reads; live transcript
acquisition, validity and ages are not rewound. The focused `opc-memory-time`
slice and [time diagram](architecture/opc-memory-time.md) show these paths.

A historical replay needs its own explicit frozen-source contract, including
actual capture time, missing past versions and every live source it can read.
An index backup alone does not make live transcripts or History resolution
historical. Neither `--history` nor `--event-since` supplies that contract.

Ingest updates every document and its keywords immediately. Levels 1 and 2
embed on every run, as do first-seen documents. Levels 3 through 6 re-embed
at most once per `embed.reembed_interval_minutes` (default 60), even when a
record stops changing. An interrupted refresh can resume the same page; a newer
page waits for its interval. Byte-identical equally classified chunks at these
levels retain their previous meaning vectors; changed or removed text never
inherits them. Only contextual page cuts containing a changed target are sent
again. Receipts list selected and deferred pages, token estimates and the run bill.

`oc.sh mem embed` resumes pending chunks in the configured space. After a full
space conversion, `oc.sh mem embed --rebuild-cache` rebuilds all six derived
matrices once. `oc.sh mem embed --retire-space pplx-ctx-1024` removes the old
space's remaining rows and matrix files, compacts the derived index, and reports
the bytes reclaimed. Converted indexes keep their derived matrices packed too,
scoring packed coordinates directly via cached byte-pair lookup tables
(`codec.score_packed`) rather than writing or materializing a float copy.

## Words, replies and source context

Level 1 contains Dan's turn words and his own App-note spans. At each App Reply
separator, a section with a Reply header is split at `User says`: only the words
after it enter his turn. Plain words-only sections stay at level 1, whether
leading, between Reply sections or trailing, including several in one turn. A Reply's complete
header, opening excerpt, item key and generated summary become a level-3
`reply-context` document, labelled agent-written, not Dan. His turn links to
the context block and to the exact source message, using the source conversation's
identity; the block links to the message it summarizes.
Explicitly labelled Manager coordination stays out of level 1 even when the
transport stored it as a user message.
Neon (Antigravity) Manager conversations use History's shared `reduce_antigravity`
over committed Host conversation rows. Only explicit native user inputs and
planner prose reach the turn classifier; tool-result injections, system rows,
thinking and tool bodies do not. Positive script stamps, scripted openers,
Desk/Inbox messages and steer labels stay excluded from Dan's words. Exact
native row UUIDs and clocks survive live reading, archiving and quotation checks.

The Manager's assistant messages are also searchable at level 3 as
`assistant-turn`, author `manager`, one document per native History message.
Only prose is indexed, including prose on a turn that also made tool calls.
The independent History watermark is shown beside level 3's Git watermark.
These records do not meet the Desk's default level-1-and-2 bar.

Program record filing reads the node's own leading AP-ID's stored Program Core
kind first, mapped to the Desk's existing vocabulary. Missing or unreadable kinds,
`unknown` and pages outside programs use the title, tags and path instead.
Results, verdicts and FINAL accounts file as `result`, not `decision`, even
without the engine store.
The optional reader uses Program Core's `record(store, ap)` and the shared
own-AP reader. One `Store.reader()` handle is reused for the memory command's
lifetime and closed at exit; row answers are not cached, so deliberate retypes
remain visible. An open failure keeps the Workflowy fallback without retries.

A named Reply edge means what Dan replied to. An automatic predecessor edge
means only “the message before his”; it carries no relevance or evidence
weight. Named Reply and note links bring their related words into retrieval
and the climb as context, without upgrading the agent's text to Dan's.
`mem show` and `mem walk` keep that distinction.

The Desk grants level-1 authority only when the exact quoted span is located
in `said` words, never because a neighbouring reference is labelled `said`.
Legacy notes without a note date print `date unknown`, return a null JSON
date, and receive no recency discount or invented star date.

Reply backfill rechecks incoming quotations and rebuilds exact-copy links.
An unclear reference migration is reported in the ingest receipt; the safe
context and source-edge corrections still land without guessing a new target.
The Reply classification version triggers this backfill for unchanged archived
turns too; a classifier edit alone would not revisit an older History watermark.

## The Desk acts as the Manager

The Desk may do whatever the Manager may do, except what must go to Dan. Its
permission page holds his words and the doctrine; `agents/memory/desk.md`
carries the same doctrine into every run. Beside the proxy rulings that rest on
his words (`settled`, `going-ahead`), the Desk has two more outcomes and one flag:

- `decided`: the Desk's own call in the Manager's place. It needs no words of
  Dan's and its stamp says so. Its quotations are still checked, and it is
  refused when all three gate-1 answers are true.
- `to-manager`: a pass-up at the Desk's discretion. It goes at once to the
  current primary with a recommendation and stays open in `desk cards --open`
  until closed. Dan sees it either way. Delivery uses the existing steer queue;
  a Neon Manager receives it when its current turn ends, not an immediate busy
  refusal. Desk rulings to native Conductors use the same queue.
- `show_dan: true` on a ruling the Desk made itself puts it in the run's one
  finish notice to the primary.

The pass-up and every ruling in the finish notice carry the whole record Dan's
View card shows — title, program, outcome and state, times, question, ruling,
recommendation, what it rests on by level, bar, waiting, gate, fate and every
grill note — from one renderer (`desk_records.render_ruling_record`), each
ruling wrapped whole in its own `[desk:DR-…]` stamps so the memory reads it as
the Desk's, never as Dan's or the Manager's words. No routine overrule invitation
is added; the Desk's own ruling text and the existing View controls and CLI stay
unchanged. What it has already settled, decided or done reads as information,
never as something Dan must act on. The Desk-only `oc_steer.DESK_CAP` is 64,000
characters, granted by the Manager for whole ruling records (the measured B0311
notice needs 9,952). The inbox agent keeps its 8,000-character `INBOX_CAP` and
unchanged message construction. Over the Desk allowance a ruling is cut at a named
line that says so and where it reads whole, never silently.

Every run's first message names the Desk page beside the permission page
(`workflowy.desk_page` in `config/memory.json`, [ap:DGIFE2]): Dan's standing
instructions for now. The Desk reads both before it decides anything and applies
the Desk page to every item; where it differs from the permission page or
`desk.md`, the Desk page wins. The instructions change by editing that page
(Dan, or the Manager on his word), never this doctrine or the code; the next run
reads the change.

Every run's first message also carries Dan's recent conversation with the Manager as
text: his words and the Manager's replies, never tool calls; other messages
show only who sent them. It also carries the Manager's recent turns naming each
program in the batch. A copy is saved as `conversation.md` in the run folder.
`oc.sh desk conversation [--program "[ap:X]"] [--chars N] [--sessions N]
[--per-turn N] [--json]` reads more.

A failed finish-card notice can be retried with `desk finish --run RUN`.
Delivered, queued and logged notices are not sent again by that retry. An
uncertain native Send remains query-only against its exact receipt, not a resend.

The reader is `scripts/memory/manager_turns.py`. It reads History's archive,
a Claude Manager's newer live transcript, and committed Neon Manager rows without
waiting for History capture. Ordinary L1 ingest persists recent live Neon words,
so the existing quote verifier can resolve their exact refs immediately after
ingest. Claude live words retain their existing transient behavior. Its budgets default
to 60,000 characters over two conversations, and 12,000 per program (48,000 for
all programs); set `desk_feed` in the settings overlay to change them.

## Reports that explain a Desk card's question

Reports start automatically only for cards that ask Dan to decide (`to-dan`),
at a qualifying Desk run's finish. While `config/claude-crunch.json` says
`"desk_reports_auto": false` (Dan's Claude-less days, `scripts/claude_crunch.py`; no such
file since 2026-12-13, `8cd82b088`, so reports start automatically again),
that finish still enrolls the run but starts no writer, and the bare
`oc.sh desk explain --write-report` waits; nothing owed is dropped. Any other card can have one on demand:
**Generate report** in the App, or `oc.sh desk explain DR-… --write-report`. Plain
`oc.sh desk explain DR-…` without the flag only prints the stored ruling (the same
facts as `oc.sh desk history --id DR-…`) and starts nothing. They live in
the Desk decision reports Dock [ap:S1GYXQ]; the writer follows HTML REPORT
[ap:JMH50D] §11: background, user story and question first, the answer last.

The ruling's `report` field links the page and its writer. History adds
`writing`, `landed` or `not started`; it reads the lead from `lead.json`
beside `index.html`, not from the HTML. There is no completion poller:
the card changes on the next reading, with **↻** in the sheet or
`oc.sh desk history --id DR-… --json`.

Three separate activation facts:
- Automatic enrollment starts at the next qualifying Desk finish after
  `desk_reports.dock` in `config/memory.json` reaches `main`; it waits for
  no restart or reload. The user settings overlay can override that value.
- Loading the App's **Generate report** route needs one guarded pane-server
  restart (`transcription-pane/start.sh restart --max 1800`). Until the route
  is loaded, the card says “Generate report needs the pane server restarted once”.
- The App's icons, filter, explanation fold and report slot appear after that
  guarded pane-server restart and a page reload on the desktop and `/m` (never
  reload alone, because the App serves an immutable startup-pinned `origin/main`
  snapshot).

Automatic enrollment happens only at a qualifying finish, not retroactively
for older cards. Older reports without a lead show no explanation fold.
If a start is killed and retried before its external effect is visible,
recovery can leave a stray never-landed page or duplicate writer work;
it is not an exactly-once transaction across the services.

## Index storage and conversion

Fresh indexes use incremental auto-vacuum and external-content FTS5 views over
`chunks`: text is stored once, with headings and document titles still searchable.
Committing corrections returns freed pages incrementally. Opening an existing
index or running ingest does not convert it or rewrite all its vectors.

The explicit conversion is `bash scripts/oc.sh mem compact --json`, run by the
Conductor at a quiet moment the Manager picks, with no other memory callers.
Search is unavailable for those minutes. The command stops both memory timers,
drains the existing ingest lock, retains a complete SQLite backup including
committed WAL pages, and copies rows in batches into a new file with the new
schema and re-encoded vectors. It rebuilds FTS, runs `quick_check` and five fixed
level 1 keyword searches, then atomically replaces the index and restarts both
timers, with an integrity check and retained-original row count check after
the swap. It never uses `VACUUM INTO` or starts from the ingest timer.
Keep the reported `index.sqlite3.pre-compact-…` original until the next verified
good group M backup. A proof on a backup copy uses
`mem compact --copy INPUT --output OUTPUT --json`; it touches neither the
configured live index nor the timers.

Per-level retention windows live in `config/memory.json` under `retention_days`:
L1 none · L2 730 days (2 years) · L3 180 days · L4 none · L5 730 days (2 years) ·
L6 none. Level 1 (Dan's own words) is never windowed or dropped. Age is counted
from `docs.modified_ts` (falling back to `event_ts`; undated notes stay). Each
ingest run prunes aged-out documents whole (`docs`, `chunks`, `vec`, external FTS5,
`edges`, `embedding_docs`), refreshes affected `vectors/` matrices so aged-out rows
leave the search cache too, and skips re-admitting expired sources until a newer
source change arrives; `mem compact` applies the same windows and `mem status`
reports the active `retention_days`. Sources remain permanently in History,
Workflowy archives and `nexus-data`.

L2 ingest skips old program-cut Docks (`#sift-sessions--suppress` or
`· earlier record, cut at -NNN`). Removing the five historical program-cut Docks
already in L2 is a separate explicit operator act, never run by ingest:
`bash scripts/oc.sh mem prune-misfiled-l2 [--dry-run] [--copy INDEX] [--cache-dir DIR] [--json]`.
It deletes those documents whole, refreshes the L2 `vectors/` cache, and checks
`quick_check` and the five fixed level 1 searches before returning.

## Where things live

- Index and derived cache: `~/.cache/opencode-companion/memory/` (the index is `index.sqlite3`). Backup group M copies
  the index daily only at 05:15 by SQLite online backup and `quick_check`: one local copy and the newest three in
  `‹library_dir›/system-backup/memory/`. Restore steps: [backup](backup.md#what-is-copied-and-how-often). Other derived
  caches rebuild. Without an index copy, `oc.sh mem ingest` then `oc.sh mem embed` rebuilds it and pays for embeddings again.
- Small state, run folders, durable requests and logs: `~/.local/state/opencode-companion/memory/`.
- Claims, compiled `horizon.md`, rulings and `desk-modes.yaml`: `nexus-data/memory/`.
- Settings: `config/memory.json`, overlaid by `~/.config/opencode-companion/memory.json`.

The Desk, proxy, claim writer and engine daily seat use `memory.seats.start_seat`.
Only the `memory.desk` launcher is exempt from the Neon background exclusion.
Other memory seats and their helpers retain that exclusion through the shared
launch policy. Existing non-Neon model and quota rules are unchanged; embeddings
and sealed note classification retain their configured shared routes.
The Desk's automatic HTML writer is stamped `MGR_TOOL.desk_report`: it keeps report-writer fallback while
excluding Neon. Ordinary program HTML reports retain `RESEARCH.explain` and their existing model choices.

Only levels 4 and 5 live under `memory/`; the other four levels are indexed in
place. Its README describes the levels and who writes each file. Agent-written
claims and rulings are not Dan's words; their quotations are checked against his turns.

## Notes from the App

The normal ingest also reads the App's item notes (starred and retained after
unstar), saved-view notes, Recent-root notes and session notes. Their paths come
from `oc_history_settings`; their stores remain read-only. Coverage is by each
note's content hash, independently of History capture, so a new or changed note
enters at the next ingest without a manual run.

`memory.note_parts` classifies older or edited notes with one sealed Claude
Code call on Max, Opus 5.5 high, using the App note writer's route with no session
kept. The pass returns exact spans typed as Dan's words, summary or overview.
The script checks exact substrings and complete coverage before admitting any
own words. A failed partition is retried once; a second failure keeps the whole
note at L3 and names it in the ingest report. No words are guessed into L1.
The report includes notes classified, own spans admitted, agent parts and flags.

An independent sealed Opus 5.5 high call per note then reads the whole note and its
annotated message excerpt. It confirms each proposed own-word span and checks
short first-person or evaluative boundary asides, including quoted fragments.
Only confirmed exact substrings enter L1; all other text stays at L3, with each
decision and reason in the span metadata. Unchanged checksum-covered writer
labels still exempt Dan's labelled words. The check runs at ingest for new or
changed notes and reuses successful content-bound receipts; a failed call stays
at L3 until the next ingest retries it. Note rebuilds recheck incoming
quotations and revoke and report unmappable edges rather than retain old,
unconfirmed L1 words; History's existing migration behavior is unchanged.

Dan's spans use the existing L1 paragraph classes and quotation check, kind
`note`, author `dan`. Summaries and overviews are L3 `note-summary`, author
`program-agent`, visibly agent-written, not Dan. Both use the note's `noted`
date; a legacy note without it stays undated, never dated by its star.
Refs are `app-note:<item key>#dan` and `#summary`, with `view:<root key>` or
`session:<key>` for the other stores. Recent-root copies retain a `view:recent:`
identity because they and saved-view notes can change independently.
Both copies retain their store path and original root key in metadata, with
separate documents and annotation edges even when their words are identical.
`annotates` links his words to the source message, View root or session;
`note_summary` links his words to the agent part; `summarizes` links that part
back to the source.

New notes from the App's writer retain the visible labels **Dan's words:**,
**Topic summary:** and **Opening overview:**. A hidden checksum covers the
selected note, so an unchanged labelled note splits by script without a model
call; a later edit or unlabelled note goes through the pass. A guarded
pane-server restart (`transcription-pane/start.sh restart --max 1800`), then
reloading the desktop App and `/m`, activates the writer labels and the Desk's
`decided` and `to-manager` outcome filters (every Manager App change, including
browser-only assets, requires an App restart before reload).

## The two timers

Two system unit pairs call the installing checkout's `scripts/oc.sh` as the
installing user:

- `oc-mem-ingest.timer` / `.service`: every 15 minutes, at :13, :28, :43 and :58,
  three minutes after History capture. Ingest skips a run already in progress.
- `oc-mem-claims.timer` / `.service`: hourly at :30 UTC, running
  `mem claims run --no-wait` for one finished run a claims day (a day starts at
  12:30 UTC, 07:30 EST). Each firing exits at once when a run already finished
  that day; waits while the newest run's Claude session is alive and under an
  hour old; closes it through the host past one hour (Dan's cutoff), or finds it
  gone, marks that run failed, tells the Manager on duty once, and starts again.
  A refused start (the quota guard) exits 3, which the engine check tells the
  Manager, and the next hour tries again. The default window starts at the newest
  finished run, so a cut-off run's days are redone; its claims stay, and the new
  run reads them in `inventory.md` instead of writing them again. Both timers are
  persistent.

`oc.sh mem timers --install` writes changed units through `sudo -n` and reloads
systemd; it does not enable them. `--install --dry-run` prints all four rendered
units and what differs. `--on` enables and starts both; `--off` disables and stops
both; `--status` shows installed, enabled, active and matching bytes.
Piece F turns them on from the main checkout after the first fill (spec §12).
`oc.sh mem status` includes the same real unit states.

## A second nexus-data writer

The export still owns its program, Dock and report paths. The memory writes only
`memory/` (plus the agreed root README line), under the export's writer lock
through `memory.gitwriter.MemoryWriter` and `gitwriter.drain`. Callers persist a
durable request under `~/.local/state/opencode-companion/memory/requests/active/`
before waiting on `writer.lock`; `drain` stages exact paths from current `HEAD`,
commits as `nexus-data memory` with a `Request:` trailer, and never pushes.
See spec [ap:UPUFQU] §6, P4 §11c [ap:4DPUFC], and nexus-data's `memory/README.md`.
