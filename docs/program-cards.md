# Program cards: v1 shared contract

`scripts/program_cards.py` owns the card note grammar, the Room-backed display
projection and the grouping rule. The facts are SQLite's: `CardsStore`
(`engine.prog.cards`) is the **one** writer of `prog_cards`, `prog_owed` and
`prog_owed_owners`; `ReportsStore` (`engine.prog.reports`) the **one** writer of
`prog_reports`, `prog_report_links` and `prog_report_briefs`; and `ProgRecords`
(`prog_records`) keeps the card's local sections. The card's Workflowy note and the
local JSON file are one-way mirrors: they are typed rows rendered for a reader,
never a source of truth, so a hand edit heals nothing. `scripts/oc_pins.py`
remains the **one** star store. The CLI and pane consume these owners; neither
implements a second parser, group rule or pin store.

## Card and ownership

One **plain node** is the program root's first child. New cards pass
`ap_id: 'auto'` at creation, with `prog-card` supplied through the tags parameter and no kind argument sent to NEXUS; existing AP-less cards remain usable. The ordinary title is
`📇 Card · ‹root title without ⚡ QUICK PROGRAM · or PROGRAM ·›`, with `prog-card`
passed through the **tags parameter**. Discovery checks exact trailing tags on
all direct children, including completed/suppressed children. With duplicates,
the first in document order wins and a warning names it; no duplicate is created.
New cards are born first or moved to `top`.

All scripted text writes go through `oc.sh card`. The launcher writes Purpose at
birth. Afterwards the **Manager or Conductor**, with very high confidence that
the purpose changed (a steer/discovery), may rewrite it through that same door.
Rewrites increment `rev N · ‹why›`. No owner/role gate is imposed in the module:
high confidence is a judgement the role makes. Result and Owed belong to the
Conductor at every stop, or the Manager on Dan's word.

Every write is typed first, mirrored second: the part commits to `engine.sqlite3`
in compare-and-set transactions (a stale expected version is `ProgConflict`, nothing
written), and only then is the note re-rendered. A commit whose mirror fails keeps the
committed fact and leaves that note behind until the program's next write; `sync`
rebuilds only the local JSON cache and writes Workflowy not at all. The mirror never
rolls a fact back. An engine
that has not run the cards migration refuses at the door — `oc.sh card` exits
**75** (`cards_migration_pending`) with nothing written, no note, no file. The
check precedes every Workflowy call, including UUID discovery.

The note's exact order and grammar (Progress, Result, Seal, Reports and Owed absent until first written):

```markdown
**Purpose** · YYYY-MM-DD HH:MM · writer[ · rev N · why]

One paragraph, two at most.

**Progress** · YYYY-MM-DD HH:MM · writer

~40% · Leg 3 of 5: the App rows

**Result** · YYYY-MM-DD HH:MM · writer · done|halted|running

What came out and what it means for Dan.

HTML report → ‹name› · [ap:‹ID›] · ‹address›

**Seal** · YYYY-MM-DD HH:MM · writer · requested

Why the program asks the Manager to seal it, in a line.

**Reports** · YYYY-MM-DD HH:MM · oc.sh html

- ‹name› · [ap:‹ID›] · https://workstation1.tailnet42a.ts.net:8505/r/‹ID›/
- ‹name› · [ap:‹ID›] · being written since HH:MM
- +N earlier, tagged #prog-html under this program

**Owed** · YYYY-MM-DD HH:MM · writer

none

Kept by oc.sh card · a hand edit shows the next time the card is opened.
```

The footer is the module's fixed legacy text (`FOOTER`), kept so older readers and fixtures
still match; it is no longer true: a hand edit never shows, it is overwritten by the next typed
write. Every part above is rendered from rows by `render_note`; nothing parses it back.

Progress is the Conductor's rough estimate, written at worker returns: one line
(whitespace, newlines included, collapses to single spaces) under the same 700/1,400
limits. It is never cleared, and an unchanged line is not rewritten. A done Result
automatically writes `100% · done — ‹Result's opening sentence›` with the Result's
time and writer unless the same write supplies Progress explicitly. The first-class
done line is `100% · done — ‹the Conductor's one-sentence account of the outcome›`;
the automatic excerpt is the best-effort fallback, not a composed or classified status.
It collapses whitespace, ends at the first sentence-ending punctuation followed by
whitespace or the end (including closing quotes/brackets), and shortens at a word
boundary to 240 characters with an ellipsis. Dots inside versions and decimals do
not end a sentence. With no excerpt that fits, the line is just `100% · done`.
The excerpt budget does not limit explicit Progress. Halted and running Results
leave an omitted Progress alone.

Reports lists the program's HTML reports and is written only by their door, `oc.sh html`:
newest creation first, at most `REPORT_LINES` (10) report lines, the ones that leave counted on one
closing line (each report keeps its page, its folder in Git and its address; the `#prog-html`
tag is the complete list). The lines are a projection of `prog_reports` rows, never a
record: `oc.sh html` commits the report row, its briefs and its links through
`ReportsStore` first and then asks the card for its mirror (`report_add`), so the
part shows what SQLite holds and a hand-edited line is simply overwritten on the
next report write. A reused report still displays its newest brief's opening clock
(`since`) while its creation time stays the row's `created_at`. A report landed
again keeps its known creation order; undated legacy reports keep their relative
order after dated reports (a new undated line still leads the undated ones). Existing
folded counts are retained, not expanded by a historical scan; later report writes
can fill the ten available slots. `oc.sh card` has no flag that adds a line. A Result
ends with one line when its call names a report or says why there is none:
`HTML report → ‹name› · [ap:‹ID›] · ‹address›` (with ` (being written)` until the
report lands; the landing removes the mark and leaves the Result's stamp) or
`HTML report: none — ‹why›`. The Result stores the caller's own text and, beside it,
the typed `result_report_ap` (or `result_no_report_reason`); the rendered line is
never parsed back into a field. An older reader (a process that loaded this module
before Reports existed) reads the block as the last lines of the Result's text,
which is harmless: that is why the part sits between Result and Owed.

Seal is the program's typed request that the Manager seal it (R8 of [ap:R8L9XH]), written by
`oc.sh card --seal-request-file W` (one line under the shared limits; `none` withdraws it) and
never as an Owed line: Owed keeps the program's enduring obligations, and no code reads a seal
request out of Owed prose. It is one all-or-none group on the card row —
`seal_request_why`, `seal_request_at`, `seal_request_by` — with a CHECK that refuses a partial
triple, and it is **passive**: it is never a Seal Queue entry in `prog_records` and never an
operational item anyone has to work off. `CardsStore.project_card` attaches the group without SQL.
A seal fulfils the request by derivation (Program Core's `engine.meta.rules.lifecycle`: sealed
now, or a seal recorded at or after the request), so nothing is written at or after the seal and
an archived card reads right too. It sits after Result for the same reason Reports does: a reader
older than it reads it as the Result's last lines.

Instead of `none`, Owed renders one `- ‹owners›: ‹text›` line per open item (`- Dan: …`,
`- Manager: …`, `- Manager + Conductor: …` for joint ownership). Each item is a typed row with a
stable `owed_id`, one `action_kind` (`seal_only`, `decision`, `review`, `action`, `other`), one
`state` (`open`, `done`, `withdrawn`), one `urgency` (`immediate`, `batch`), its `owners` and an
optional `source_ref` and `version`; owners come from the actors vocabulary and are never parsed
out of prose. Only `open` items render, and an item is closed, never rewritten as prose. A writer
warns above **700** characters and refuses above **1,400**, per supplied part. Reading
never rejects a long/informal legacy note for that reason. Short paragraphs are
the writing instruction, not a new paragraph-count gate. Stamps are **Eastern**.
The reader excludes the footer even when Dan appends a reminder below it and
accepts `Done`/`Halted`/`Running` case variants. A part with damaged stamp syntax can be
repaired by explicitly replacing that part through the door; no hand repair of
the node is required, and its other well-formed parts are retained. The grammar
is still the contract: arbitrary replacement of headings/stamps is not inferred
into a new program verdict.

## Module usage

```python
from program_cards import ProgramCards, group, pauses, GROUPS, GROUP_TITLES

cards = ProgramCards()  # defaults from oc_history_settings.load(): mark_path('cards'), mark_lock('cards')
# Optional folder/lock_dir override those defaults; clock/warn are injectable.
tip = {'owed_id': 'try-the-result', 'text': 'try the result',
       'owners': ['dan'], 'action_kind': 'action', 'urgency': 'batch'}
card = await cards.write(wf, '[ap:ABC123]', by='forklift of Manager-Session-232',
                         purpose='…', owed=[tip], kind='quick')      # one typed item, Dan owns it
card = await cards.write(wf, '[ap:ABC123]', by='Conductor -001', result='…', owed='none')
card = await cards.write(wf, '[ap:ABC123]', by='Conductor -002',
                         purpose='…', why='discovery')
card = await cards.write(wf, '[ap:ABC123]', by='Conductor -001',        # full program
                         result='…', state='halted', owed=[tip])      # omit owed to preserve it
card = await cards.write(wf, '[ap:ABC123]', by='Conductor -001',
                         result='…', state='running')  # full program, still going
card = await cards.write(wf, '[ap:ABC123]', by='Conductor -001',
                         progress='~40% · Leg 3 of 5')  # at a worker return
card = await cards.write(wf, '[ap:ABC123]', by='Conductor -001', state='done',
                         result='The full account of what came out and what it means for Dan.',
                         progress='100% · done — The local defect was fixed on desktop and phone.',
                         report='[ap:K7M2QF]')  # or no_report='why this stop has none'
card = await cards.write(wf, '[ap:ABC123]', by='Conductor -001',
                         owed_close=['try-the-result'])  # close it, never rewrite it as prose
card = await cards.write(wf, '[ap:ABC123]', by='oc.sh html',  # the HTML report door only
                         report_add={'id': 'K7M2QF', 'name': '…', 'since': '18:02'})  # address='…' once landed
card = await cards.write(wf, '[ap:ABC123]', by='Conductor -004',
                         seal_request='done and nothing owed: please seal')  # 'none' withdraws it

cached = cards.load('ABC123')  # typed Room read, deep copy or None (CardsNotMigrated before the cutover)
selected = cards.all(['ABC123', 'DEF456'])  # core -> card; fixed-count Room batches, local only
card = await cards.sync(wf, '[ap:ABC123]', source='fresh')  # read-only: no Workflowy write, no JSON import
card = await cards.sync(wf, '[ap:ABC123]')  # starred --sync
cards.resume('ABC123')  # accepted resume/relaunch; one prog_records transaction, absent card: no-op
cards.resume('ABC123', halted_only=True)  # confirmed Conductor steer; current halt checked first
from engine.meta import rules  # Program Core: the lifecycle is its one reading
life = rules.lifecycle(oc_seal_ledger.read().get('ABC123'), request=(card or {}).get('seal_request'))
key, reason = group(card, live=True, quiet_since=None, sealed=life, mark=None,
                    pause=pauses(['ABC123']).get('ABC123'))  # Program Core's pause, or None
```

`wf` is the existing async Workflowy client (`call`, `read_note`), not a second
transport: it resolves a root UUID for `write` and `sync`, and only `write` also
uses it to render the note and move/capture the card node. Every other operation
takes a CORE or `[ap:CORE]` and reads through Room (`Room.card`, `Room.owed`,
`Room.reports`; `all` asks the batched readers once, never one query per
programme). Public pure helpers: `render_note`,
`replace_parts`, `display_card`, `dan_owed` (open items that carry a `dan` owner),
`find_card`, `core_of`, `program_title`, `report_line` (one Reports item as its line),
`structured_owed` and `owed_line`. `parse_note` remains for the one-time importer
only: it is prose-only, retains `purpose.why`, and is deliberately not added to the
locked local schema or called on a live card.

**Omission choices:** `None` means leave a part alone (so `progress=None` leaves
Progress, except alongside a done Result), and an omitted Owed closes nothing.
`owed='none'` or `[]` explicitly clears it, closing every open item as `withdrawn`
in the same write; `owed=[…]` upserts exactly the named items; `owed_close=['‹id›']`
closes those as `done`. Prose `Dan:` / `Manager:` strings are refused — owners,
kinds and urgency are flags or fields. A bare Result infers quick_state's
`done|halted`; a still-running quick program is not inferred into a Result.
Full programs provide `state`: `done`, `halted`, or `running`. `running` is current
progress, not a stop, and does not prefill a halt question. A halt with a
quick_state question pre-fills `Dan: answer — ‹question›` as an open typed item
unless Owed was supplied. Otherwise Result preserves
seeded Owed, or writes `none` if Owed has never existed. A new card needs Purpose.
The reason defaults to `revised` when the caller has no more specific word;
this keeps `oc.sh card ROOT --purpose T` sufficient, as approved. A birth can
pass `kind='quick'` before oc_quick writes the root policy. Later reads take the
kind from Room's program index; promotion changes kind to
full without moving/replacing the card.

Before a card write makes a root discoverable, the shared root reader checks its
`program_interface`. A missing or malformed identity block warns with the program
handle and a `records_check` command. The card remains writable for legacy roots;
the check neither invents a seed nor adds an authorization requirement.

**HTML reports:** `report_add={id, name, address | since, created_at?}` is the door's
notification of facts `ReportsStore` has already committed; it renders that report's line,
replacing the line with the same identifier, and it never writes or resurrects a report row.
`since` is the Eastern `HH:MM` of the newest brief's opening, epoch seconds are formatted so;
`created_at` is the row's own `created_at`, and the lines sort by it. A program with no card is
refused as a new card without Purpose is. `report='[ap:ID]'` (a report on this card, landed or
being written) or `no_report='‹why›'` (one line, at most 200 characters), each only with
`result` and never both, ends the Result's text with its line and stores the typed
`result_report_ap` or `result_no_report_reason`; the length limits count the
caller's own text. **The done rule:** while `DONE_NEEDS_REPORT` is true, a done Result with
neither is refused before any write, with a message naming the newest report on the card,
how to start one and the flag that says why there is none; halted and running Results need
neither and may carry either. It ships `False` and is switched on by one line at the release.

## Local projection

`‹app-marks›/program-cards/‹CORE›.json` is a **rebuildable mirror cache** of the typed rows,
never their home. `write` publishes it only after the SQLite transaction commits; `sync` rebuilds
it from Room and writes nothing anywhere. Its shape:

```text
{schemaVersion: 1, core, root, card, title, kind: quick|full,
 purpose: {text, at, by, rev, why},
 progress: {text, at, by} | null,
 result: {text, at, by, state: done|halted|running, report_ap?, no_report_reason?} | null,
 seal_request: {why, at, by} | null,
  reports: {items: [{id, name, address, created_at?} | {id, name, since, created_at?} | {earlier: N} | {text}], at, by} | null,
 owed: {items: [{owed_id, action_kind, text, state, owners, urgency, source_ref?, version?}], at, by} | null,
 workflowy_modified, written_at, source: write|sync|fresh}
```

`root` is `[ap:CORE]`; `card` is the card node's AP-ID, null until a mirror exists. `title` is
whatever the card row carries, normally null: a reader that needs a display name takes Room's
canonical program name (`Room.program(...)`, the pane's `pane_program_cards` does), and only a
card-authored title wins over it. All JSON times are **epoch seconds** (`at` preserves
sub-second precision on scripted writes); unknown/absent times are null. The first Purpose has
rev 1 and `why` is one of `initial`, `steered`, `discovery`, `backfill`. `items: []` is Owed none.

`resumed_at`, `resumed_how`, `stop`, `waits` and `milestones` are **not in this file**: their one
home is `prog_records`, written by `ProgRecords` in one `"prog"` transaction and read back by
`ProgramCards` (`ProgRecords.card_locals`, `card_locals_many`) — spec [ap:06TT8A] §6.1, §6.5.
No part of the Workflowy note renders them (`render_note` is byte-identical with or without
them), so nothing heals them back from Workflowy, and losing the JSON file loses none of them. A
program that never had one keeps its schema; nothing backfills them, and reading writes nothing
(without `stop`, no stop is recorded). Their one writer is `ProgramCards`, local only: `resume`
stamps `resumed_how`; `stop`, called only
by the engine watch at a Conductor's stop on open waits, keeps the current halt episode (`since` when it began, null
when unknown; `stops` and `last_at`; `anchor`, the epoch second of the stop that opened it; `identity`, its open wait
ids; `ended`); `typed_wait` and `milestone` keep a decision's typed wait (its id exactly as the Docket issued it,
never a `w:` key) and a milestone's evidence (one item per `name, on, record, at, revision`), for the Docket's future
verbs, with no production caller yet. Program Core reads them (`engine.meta.rules.program_records`) and never writes them. An episode ends only
when each of its waits has a positive ending (applied, withdrawn, resumed, superseded, finished), never on a wake,
the program's `running` status, a card rewrite that leaves its Result halted, an Owed rewording or a delivery stamp.
Program Core keeps an ending it has read until the next stop closes the episode, so a later halt opens a new one: a
full program's later running or done Result or accepted resume, and a quick program's `quick_state` running or done
once it no longer names that question (an answer clears it); a quick program back at work while its `quick_state`
still names the question has not left that halt.
What losing this record means for the watch's one telling of a halt: [REFERENCE](REFERENCE.md) § *The
inbox agent*, *Watches*.

`state_seen` is gone from a typed card: it was an observation of the note's quick_state, and a
mirror is not evidence. The pane reads Room's canonical program answer instead (its `status`,
`name` and `kind`), and uses that one typed fact for the old quick-done grouping rule — a quick
program Room already reads done, with no Result, falls to unjudged instead of running or stuck.
Nothing else about a card comes from Workflowy.

`resumed_how` says how the `resumed_at` stamp came: `delivery` from `resume(…, halted_only=True)`, a steer delivered
to the Conductor (stamped only over a current halt), and `accepted` from `resume()`: `oc.sh launch --resume` or a
ruling's `follow-up [ap:F]:` line. It describes the stamp `resumed_at` holds, so an older stamp never relabels a
newer one. A delivery never ends a wait, and an accepted resume at or after a full program's halted Result ends its
card wait; a stamp there without `resumed_how` (made before U04) cannot say which, so Program Core reads that card's
waits `unknown`. A Claude host restart of an ended process is transport, never an accepted resume: without the
`follow-up` line the steer stamps only a halted card, as `delivery`, while the allocator still counts the restart as
a resume and lifts a `release: resume` hold as before ([REFERENCE](REFERENCE.md) § *The allocator overlay*). The
hold's release and the card's resume kind are separate facts.

`created_at` is the report row's creation time in epoch seconds — `ReportsStore` stamps it once
when the report is opened, and the one-time importer takes it from the report Anchor Point's own
`createdAt` — never the opener/reuse clock of a later brief, publication, file mtime, the Reports
stamp or the time-of-day `since`. A reused report keeps its `created_at` and displays its newest
brief's `opened_at` as `since`. The note grammar stays unchanged for older readers, and a card
whose reports lack the metadata says **Creation time unavailable**; no date is guessed, no folded
report is restored automatically, and there is no second inventory.

Writes hold `‹lock_dir›/program-cards/CORE.lock` in WSL (fcntl flock; separate stable file, never
the replaced JSON inode) and commit the typed rows before anything is mirrored. The JSON file is
published after the commit, atomically with read-back; E: mode bits are not asserted. Locks are
0600 in 0700 WSL folders. A crash between the commit and the mirror is healable and never a
reason to repeat a create blindly. Resume and the other local-only writers (`stop`, `typed_wait`,
`milestone`) hold the same lock, write one `prog_records` transaction and never write Workflowy,
stars or the JSON mirror.

`sync` re-reads typed truth through Room and rebuilds the cache under that lock; it never imports
the note and never writes Workflowy or SQLite. A missing card or a failed read does not erase the
last usable local file. Unchanged part headers keep their precise local `at` rather than being
rounded to display minutes.
The shared `display_card` view presents older or absent Progress with the same
done-line excerpt, stamped like its done Result, unless `resumed_at` supersedes
that Result. A bare `100% · done` also gets the excerpt in the display copy, keeping
its own time and writer. Equal/newer Progress with any other words remains explicit.
`load` and returned write/sync/resume cards
use this view; strict preservation reads and stored JSON keep the raw parts.
Thus previously finished cards read as done in the App and `oc.sh view` without
rewriting history or needing a sync.
The pane/CLI owns observer deadlines and fail-soft presentation; the store adds
no polling, process management, liveness probe or independent timeout. The pane's
one projection (`pane_program_cards.SnapshotBuilder`) publishes immutable, revisioned pages from
fixed-count Room batches — never one query per program, and never a note read.

## One group rule

`group(card, *, live, quiet_since, sealed, mark, pause=None) -> (group, reason)`.
Stable keys, in display order: **needs_you · running · paused · forgettable · unjudged**.
Titles: **Needs you · Running · Paused · Finished and forgettable · Not yet judged**.
`sealed` is the program's lifecycle, Program Core's one reading (`engine.meta.rules.lifecycle`
over the seal index line and the card's Seal part); a bare outcome (`completed`, `stopped`, None)
still reads, with no request. The card's current Result is Program Core's `result_now` (a resume
after it supersedes it), never a copy here.

`pause` is Dan's ⏸ as Program Core answers it (`meta.program(p).pause`), never read from the root
note; every caller passes it (the pane's cards answer, `oc.sh starred`, NOW and find), from
`pauses(cores)`: one read of Program Core's index (`overview()`), then `program(p)` for the programs
it reads paused; Program Core unreadable gives `{}`, so no pause is shown. A pause in force puts the
program in **paused**, reason `paused since Dec 5` (while its card's current Result is a halt,
` · halted · ‹question›`: the question waits on its card and is back in Needs you at the unpause),
whatever its card, liveness, Owed or Keep say; only a seal, stopped or completed, outranks it. A
pause Program Core cannot read (`{'unknown': why}`) is never read paused or unpaused: unjudged.
Without a pause the rule below is unchanged.

No card and a synced quick `done` without a Result (unless resumed after that
done observation) fall back to unjudged after applicable Owed/Keep/seal rules.
Thus a cardless completed seal is forgettable, unless kept; a completed quick
program missing its Result can still owe Dan something. Otherwise, in order:

1. No Result, or Result older than `resumed_at`: running while live or during
   the quiet grace; **needs_you / stuck** after **600 seconds** known not live.
   `quiet_since` is epoch seconds from the caller's evidence; None/unknown is
   not evidence of a death. A superseded Result never supplies the old question.
   A completed seal skips this step: liveness after a seal is moot, so the
   program goes on to steps 2–5 and is never read as running or stuck (R8).
2. Current Result halted: needs_you (with the observed halt question, if any).
3. Owed has an open item a `dan` owner carries (`dan_owed`, or `CardsStore.needs_you_owed`):
   needs_you, even after a seal. A Manager-only or Conductor-only open item is a valid obligation
   and stays on the card, but on its own it never moves a program into Needs you — the count is
   Dan's work, not the card's size. Closed (`done`, `withdrawn`) items count for nothing.
4. Mark keep: needs_you / kept.
5. Done with no open Dan item, or a completed seal: forgettable. Done owing Dan nothing
   while its Seal request waits for a seal reads **forgettable / done; seal requested**:
   the seal is the Manager's act (or Dan's 🔒 press), never Dan's obligation.
6. Current Result `running`: **running** (current progress, not a stop). Owed,
   Keep and a completed seal still outrank it. A Result older than `resumed_at`
   is still step 1. Like no current Result, it becomes needs_you / stuck once
   the program is quiet past the grace.
7. Otherwise unjudged.

Liveness cannot overrule a current done/halted Result. A completed seal is the
lifecycle's outcome over the local seal ledger's line. A seal does not
short-circuit the no-current-Result/resume rule, Owed, halt or Keep. Progress
never changes the group.

## Star store

Every mutation in `SessionPins` uses its in-process lock **and** the WSL fcntl
lock from `mark_lock('stars')`, with a fresh read inside, then atomically publishes
the Library file from `mark_path('stars')` with read-back, without asserting E: mode bits.
Active entries live in `pins`; unstar and Clear move whole **program** entries
to `retained` in that same document (`{schemaVersion: 1, pins, retained?, lineage?}`).
Every write carries `lineage` unchanged. Ordinary
re-star restores the exact `pinned_at`, Keep and every other field; a never-starred
program gets a new timestamp. Repeated stars preserve the active entry unchanged.
`get`/`all` expose only active stars: retained records confer no live-list inclusion
or history-trim protection and have no cap or expiry. Legacy files without
`retained` and unknown schema versions remain readable. Session pins still delete
outright, and the independent visual 📌 Showcase store opts out of retention.
`mark(key, 'keep'|None)` changes/removes only an active star's mark; a missing star,
including a retained program, returns False without writing; otherwise True.

`remove_many(keys)` atomically removes those keys and returns their full
entries keyed by pin key. `restore(entries)` atomically restores them, keeping
original timestamps/fields. If a star already exists (a deliberate new action
after Clear), its current fields win; restored entries leave `retained`. These are storage helpers, not a second
user-facing clearing policy; the pane/CLI selects with the shared group rule.
Cards and `oc.sh starred` (pane-backed or offline) order each group by original
`pinned_at`, with the pin key breaking equal-time ties independently of reinsertion.
Card text and execution are untouched; real work, seals and liveness can still
change the derived group/colour during an unstarred interval.

Activation requires the guarded pane-server restart, not a page reload; open tabs
resync themselves, and no browser assets change for this store fix. Fresh CLI
processes use the new code after integration. Before that restart the old pane
still destroys entries on unstar and drops `retained` on **any** star-store write;
its reader never mistakes retained records for active stars.

## Locked pane API (implemented by piece C)

Use the existing `/m` same-origin policy; no new authentication, rate limit,
confirmation dialog or stale-cache refusal. Every read first proves the records cutover
(`prog_meta['records_migrated_at']`); before it the route answers HTTP **503**
`prog_migration_pending` with `Retry-After: 5` and never an empty page.

- `GET /api/program-cards[?rev=…][&after=CORE][&limit=N]`: one immutable, revisioned page
  (`limit` caps at 100) of
  `{schemaVersion, revision, as_of, card_cores, reports: {CORE: [items]}, pauses: {CORE: {since,
  by, via, why, underlying}}, seals: {sealed: {CORE: …}, reopened: […], queue: …|null,
  scan_as_of}, groups: [{key, programs: [{core, title, kind, group, reason, live, sealed,
  seal_outcome, sealed_at, mark, starred, purpose, progress, result, reports, owed, card, root,
  from_workflowy_at}]}], nextAfter}`. A `rev` that is still current with no `after` answers
  `{schemaVersion, revision, unchanged: true}`. Starred program rows only, in group order; the
  report index covers the page's cores. `pauses` holds each pause in force, Program Core's answer
  (`underlying`: the status it would read unpaused); the rows, the Running strip and the phone
  read their ⏸ marker and ⋯ from it and decide nothing themselves. Local only: the page is built
  on the builder thread from Room and the local stores, never per request, and never reads a note.
- `GET /api/program-cards/progress?cores=A,B,…`: the listed programs' progress
  lines and report items in one batched Room read, `{schemaVersion: 1, as_of, progress: {CORE:
  {text, at, by}}, reports: {CORE: [items]}}`; each map omits a missing part. At most 64 cores; a
  bad core or any other query key is refused with 400. Local-only, never Workflowy.
- `GET /api/program-cards?core=CORE[&fresh=1]`: one program, starred or not, as `program` beside
  the same side blocks; a missing card row is an honest `unjudged` program, never a failed route.
  `fresh=1` asks one bounded fresh read through the Workflowy cache and wakes the builder; the
  sidebar cycle never refreshes every favorite. `from_workflowy_at` projects
  `workflowy_modified` of the last mirrored note, null when none was read.
- `POST /api/program-cards/clear`:
  `{schemaVersion: 1, group: "forgettable"}` or `{schemaVersion: 1, cores: […]}`;
  returns `{cleared: [{core, pinned_at, …all original pin fields}], pins}`.
- `POST /api/program-cards/restore`: takes that same cleared list back, restoring
  the original entry, including `pinned_at` (not now) and Keep, only if not active.
  Clear → ordinary ★ on restores that same retained entry without needing Undo.
- `POST /api/pins`: retain existing set/unset shape; add
  `{schemaVersion: 1, key, mark: "keep"|null}`.

Keep/Clear/Clear all have no confirmation; Undo is the safety. Clearing never
seals. The popup reads on the existing sidebar's ten-second cycle.

## Locked CLI (implemented by piece B)

```text
oc.sh card "[ap:ROOT]" [--progress T|--progress-file F] [--seal-request WHY|none|--seal-request-file W]
  [--purpose T|--purpose-file F | --result T|--result-file F [--report "[ap:ID]" | --no-report WHY|--no-report-file W]
   [--owed-none | --owed-item T|--owed-item-file F … | --owed-json JSON|--owed-json-file F]
   [--owed-owners dan,manager] [--owed-kind seal_only|decision|review|action|other]
   [--owed-urgency immediate|batch] [--owed-close ID …] [--done|--halted|--running] [--pin HANDLE …]]
  [--by T] [--why T|--why-file F] [--show] [--json]
oc.sh card wait "[ap:ROOT]" (--until ISO-UTC | --clear) [--why T|--why-file F] [--by T] [--json]
oc.sh starred [--clear [CORE…]] [--keep CORE… | --unkeep CORE…] [--sync] [--json]
```

Births require `--purpose` or `--purpose-file` before any write. The Manager may update Owed
on Dan's word through this same door. Every prose flag also takes a `--X-file PATH` twin
(`-` reads stdin): `--purpose-file`, `--result-file`, `--progress-file`, `--owed-item-file`,
`--owed-json-file`, `--seal-request-file`, `--no-report-file`, `--why-file` and `--owed-file`; the
file is read whole and goes through the same collapse, limits and `none` sentinels as inline text.
One stdin source per command.

**Owed is typed.** `--owed-item TEXT` adds one open item and takes its owners, kind and urgency
from `--owed-owners` (default `dan`), `--owed-kind` (default `action`) and `--owed-urgency`
(default `batch`). `--owed-json` takes one item object or an array of them, with any of `owed_id`,
`action_kind`, `text`, `state`, `owners`, `urgency`, `source_ref` and `version`; an item without an
id gets one generated once for the call, and a supplied id, state and version are kept, so a
failed write is repaired by re-running the same structured call, never by prose. `--owed-close ID`
closes that item as `done`; an omitted Owed flag closes or changes nothing. `--owed` survives only
as an explicit `--owed`/`--owed-file` **`none`**, which clears Owed by closing every open item as
`withdrawn`; any other text there is refused, and `Dan:` / `Manager:` prefixes are never parsed.
Invalid values (an unknown owner, kind, urgency or state, a duplicate or empty id, a non-object
`--owed-json` member) are refused before any write.

`--by T` sets the writer stamp (otherwise the caller's
session environment, or `oc.sh card`); `--why T`/`--why-file F` names a Purpose revision's reason
(default `revised`). Without a supplied part, the command opens the card (a read-only typed read;
it no longer heals it from Workflowy); `--show` prints it after a write and `--json` prints the
shared projection. Every write exits **75** (`cards_migration_pending`) before any note or file
when the engine has not migrated; `card wait` does the same on a store or mailbox that is not live.
Quick Result state is inferred (`done|halted` only). Full Result uses
`--done`, `--halted` or `--running`; `--running` publishes a Result that is not
yet a stop. `--progress` writes the Conductor's one-line rough estimate, alone
or beside another part, and reports an unchanged line without rewriting it.
A done Result supplies the opening-sentence fallback itself unless that call
includes `--progress`; an authored `100% · done — ‹one sentence›` wins.
`--seal-request-file W` writes the Seal part, the program's typed request that the Manager
seal it, alone or beside another part (`none` withdraws it); it is never an Owed line.
`--report "[ap:ID]"` or `--no-report-file W` (one of them, only with `--result`) ends the
Result with its HTML report's line; with the done rule on, a done Result with neither is
refused (exit 1, nothing written) with the teaching message.
Resume/steer lifecycle hooks call `resume`; no Workflowy write is needed. `card wait` schedules
or clears the program's one-shot wait, the wait row and its wake in one `("prog","msg")`
transaction (an unlive mailbox or unmigrated store exits 75, nothing written).
`starred` asks the pane for groups when available, otherwise uses the existing
running inventory as liveness input and `pauses` for Program Core's pause. `--clear` with no
cores selects only forgettable, so never a paused program; explicit cores clear those stars. `--sync` rebuilds the
favorite cards from typed truth in the caller's bounded throwaway process and writes nothing else. Neither CLI
duplicates this rule.
