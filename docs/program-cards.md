# Program cards: v1 shared contract

`scripts/program_cards.py` owns the note grammar, local projection and grouping
rule. `scripts/oc_pins.py` remains the **one** star store. The CLI and pane consume
these owners; neither implements a second parser, group rule or pin store.

## Card and ownership

One **plain node** is the program root's first child. New cards pass
`ap_id: 'auto'` and `record_kind: 'card'` at creation; existing AP-less cards remain usable. The ordinary title is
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
tag is the complete list). A report landed again keeps its known creation order; undated legacy
reports keep their relative order after dated reports (a new undated line still leads the undated
ones). A line Dan edits by hand is kept as he wrote it. Existing folded counts are retained, not
expanded by a historical scan; later report writes can fill the ten available slots. `oc.sh card`
has no flag that adds a line. A Result ends with one line
when its call names a report or says why there is none: `HTML report → ‹name› · [ap:‹ID›] ·
‹address›` (with ` (being written)` until the report lands; the landing removes the mark and
leaves the Result's stamp) or `HTML report: none — ‹why›`. An older reader (a process that
loaded this module before Reports existed) reads the block as the last lines of the Result's
text, which is harmless: that is why the part sits between Result and Owed.

Seal is the program's typed request that the Manager seal it (R8 of [ap:R8L9XH]), written by
`oc.sh card --seal-request-file W` (one line under the shared limits; `none` withdraws it) and
never as an Owed line: Owed keeps the program's enduring obligations, and no code reads a seal
request out of Owed prose. A seal fulfils the request by derivation (Program Core's
`engine.meta.rules.lifecycle`: sealed now, or a seal recorded at or after the request), so nothing
is written at or after the seal and an archived card reads right too. It sits after Result for
the same reason Reports does: a reader older than it reads it as the Result's last lines.

Instead of `none`, Owed contains `- Dan: …` / `- Manager: …` lines. A writer warns
above **700** characters and refuses above **1,400**, per supplied part. Reading
never rejects a long/informal hand edit for that reason. Short paragraphs are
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
card = await cards.write(wf, '[ap:ABC123]', by='forklift of Manager-Session-232',
                         purpose='…', owed=['Dan: try the result.'], kind='quick')
card = await cards.write(wf, '[ap:ABC123]', by='Conductor -001', result='…', owed='none')
card = await cards.write(wf, '[ap:ABC123]', by='Conductor -002',
                         purpose='…', why='discovery')
card = await cards.write(wf, '[ap:ABC123]', by='Conductor -001',
                         result='…', state='halted', owed=['Dan: choose …'])  # full program
card = await cards.write(wf, '[ap:ABC123]', by='Conductor -001',
                         result='…', state='running')  # full program, still going
card = await cards.write(wf, '[ap:ABC123]', by='Conductor -001',
                         progress='~40% · Leg 3 of 5')  # at a worker return
card = await cards.write(wf, '[ap:ABC123]', by='Conductor -001', state='done',
                         result='The full account of what came out and what it means for Dan.',
                         progress='100% · done — The local defect was fixed on desktop and phone.',
                         report='[ap:K7M2QF]')  # or no_report='why this stop has none'
card = await cards.write(wf, '[ap:ABC123]', by='oc.sh html',  # the HTML report door only
                         report_add={'id': 'K7M2QF', 'name': '…', 'since': '18:02'})  # address='…' once landed
card = await cards.write(wf, '[ap:ABC123]', by='Conductor -004',
                         seal_request='done and nothing owed: please seal')  # 'none' withdraws it

cached = cards.load('ABC123')  # local only, deep copy or None
selected = cards.all(['ABC123', 'DEF456'])  # core -> card; local only
card = await cards.sync(wf, '[ap:ABC123]', source='fresh')  # a single open
card = await cards.sync(wf, '[ap:ABC123]')  # starred --sync
cards.resume('ABC123')  # accepted resume/relaunch; local only, absent card: no-op
cards.resume('ABC123', halted_only=True)  # confirmed Conductor steer; current halt checked under the same lock
from engine.meta import rules  # Program Core: the lifecycle is its one reading
life = rules.lifecycle(oc_seal_ledger.read().get('ABC123'), request=(card or {}).get('seal_request'))
key, reason = group(card, live=True, quiet_since=None, sealed=life, mark=None,
                    pause=pauses(['ABC123']).get('ABC123'))  # Program Core's pause, or None
```

`wf` is the existing async Workflowy client (`call`, `read_note`), not a second
transport. `write`/`sync` accept root UUIDs too; local-only operations take a CORE
or `[ap:CORE]`. Public pure helpers: `parse_note`, `render_note`, `replace_parts`, `display_card`,
`find_card`, `core_of`, `program_title`, `report_line` (one Reports item as its line). `parse_note` internally retains
`purpose.why` so changing another part preserves the revision reason; it is
prose-only and is deliberately not added to the locked local schema.

**Omission choices:** `None` means leave a part alone (so `progress=None` leaves
Progress, except alongside a done Result). `owed='none'` or `[]` explicitly clears
it. A bare Result infers quick_state's `done|halted`; a
still-running quick program is not inferred into a Result. Full programs
provide `state`: `done`, `halted`, or `running`. `running` is current progress,
not a stop, and does not prefill a halt question. A halt with a quick_state
question pre-fills
`Dan: answer — ‹question›` unless Owed was supplied. Otherwise Result preserves
seeded Owed, or writes `none` if Owed has never existed. A new card needs Purpose.
The reason defaults to `revised` when the caller has no more specific word;
this keeps `oc.sh card ROOT --purpose T` sufficient, as approved. A birth can
pass `kind='quick'` before oc_quick writes the root policy. Subsequent sync reads
policy through the existing `oc_common.quick_policy`; promotion changes kind to
full without moving/replacing the card.

Before a card write makes a root discoverable, the shared root reader checks its
`program_interface`. A missing or malformed identity block warns with the program
handle and a `records_check` command. The card remains writable for legacy roots;
the check neither invents a seed nor adds an authorization requirement.

**HTML reports:** `report_add={id, name, address | since, created_at?}` (the door's only; `since` is
the Eastern `HH:MM` it was opened, epoch seconds are formatted so) puts that report first
in Reports, replacing a line with the same identifier; a program with no card is refused
as a new card without Purpose is. `report='[ap:ID]'` (a report on this card, landed or
being written) or `no_report='‹why›'` (one line, at most 200 characters), each only with
`result` and never both, ends the Result's text with its line; the length limits count the
caller's own text. **The done rule:** while `DONE_NEEDS_REPORT` is true, a done Result with
neither is refused before any write, with a message naming the newest report on the card,
how to start one and the flag that says why there is none; halted and running Results need
neither and may carry either. It ships `False` and is switched on by one line at the release.

## Local projection

`‹app-marks›/program-cards/‹CORE›.json`, exactly:

```text
{schemaVersion: 1, core, root, card, title, kind: quick|full,
 purpose: {text, at, by, rev},
 progress: {text, at, by} | null,
 result: {text, at, by, state: done|halted|running} | null,
 seal_request: {why, at, by} | null,
  reports: {items: [{id, name, address, created_at?} | {id, name, since, created_at?} | {earlier: N} | {text}], at, by} | null,
 owed: {items, at, by} | null,
 state_seen: {value, question, at} | null,
 resumed_at, resumed_how?: delivery|accepted,
 stop?: {since, stops, last_at, anchor, identity, ended},
 waits?: [{id, decision, source: typed, ref, words: null, since, anchor, ended, from}],
 milestones?: [{name, on, at, record, by, source: typed, revision}],
 workflowy_modified, written_at, source: write|sync|fresh}
```

`root` is `[ap:CORE]`; `card` is its full UUID. `title` is the whole unprefixed
program title, not cropped. All JSON times are **epoch seconds** (`at` preserves
sub-second precision on scripted writes); unknown/absent times are null. The
first Purpose has rev 1. `items: []` is Owed none. `state_seen` is an observation
of quick_state, not another owner of its state or a second Owed record.
Its `updated` stamp may be minute-, second- or ISO-precision (including a YAML
datetime); the recorded precision is retained, not rounded to the minute.

`resumed_how`, `stop`, `waits` and `milestones` (optional) are the record's **typed sections** (U04, spec
[ap:06TT8A] §6.1, §6.5). No part of the Workflowy note renders them (`render_note` is byte-identical with or without
them), so losing the local record loses them: nothing heals them back from Workflowy. A record that never had one
keeps its schema; nothing backfills them, and reading an old record writes nothing (without `stop`, no stop is
recorded). Their one writer is `ProgramCards`, local only (below): `resume` stamps `resumed_how`; `stop`, called only
by the engine watch at a Conductor's stop on open waits, keeps the current halt episode (`since` when it began, null
when unknown; `stops` and `last_at`; `anchor`, the epoch second of the stop that opened it; `identity`, its open wait
ids; `ended`); `typed_wait` and `milestone` keep a decision's typed wait (its id exactly as the Docket issued it,
never a `w:` key) and a milestone's evidence (one item per `name, on, record, at, revision`), for the Docket's future
verbs, with no production caller yet. `write`, `sync` and `resume` carry all four from the previous record exactly as
written. Program Core reads them (`engine.meta.rules.program_records`) and never writes them. An episode ends only
when each of its waits has a positive ending (applied, withdrawn, resumed, superseded, finished), never on a wake,
the program's `running` status, a card rewrite that leaves its Result halted, an Owed rewording or a delivery stamp.
Program Core keeps an ending it has read until the next stop closes the episode, so a later halt opens a new one: a
full program's later running or done Result or accepted resume, and a quick program's `quick_state` running or done
once it no longer names that question (an answer clears it); a quick program back at work while its `quick_state`
still names the question has not left that halt.
What losing or restoring this record means for the watch's one telling of a halt: [REFERENCE](REFERENCE.md) § *The
inbox agent*, *Watches*.

`resumed_how` says how the `resumed_at` stamp came: `delivery` from `resume(…, halted_only=True)`, a steer delivered
to the Conductor (stamped only over a current halt), and `accepted` from `resume()`: `oc.sh launch --resume` or a
ruling's `follow-up [ap:F]:` line. It describes the stamp `resumed_at` holds, so an older stamp never relabels a
newer one. A delivery never ends a wait, and an accepted resume at or after a full program's halted Result ends its
card wait; a stamp there without `resumed_how` (made before U04) cannot say which, so Program Core reads that card's
waits `unknown`. A Claude host restart of an ended process is transport, never an accepted resume: without the
`follow-up` line the steer stamps only a halted card, as `delivery`, while the allocator still counts the restart as
a resume and lifts a `release: resume` hold as before ([REFERENCE](REFERENCE.md) § *The allocator overlay*). The
hold's release and the card's resume kind are separate facts.

`created_at` is optional report creation metadata in epoch seconds, from that report Anchor
Point's own `createdAt`, never the opener/reuse clock, publication, file mtime, the Reports stamp
or the time-of-day `since`. The HTML door reads it once from the existing cache when updating
cards, including reports opened under another page. Card writes and syncs also heal it from the
direct report children already loaded by `_terrain`, retaining known prior values by ID when
the node is not a direct child. It survives replacing `since` with a landed address. Creation
metadata alone does not alter the Reports part's precise clock.
The note grammar stays unchanged for older readers. Losing the local projection can therefore
lose this metadata until the next heal (direct children) or report publication (other placements);
the App says **Creation time unavailable** meanwhile. No date is guessed, no folded report is
restored automatically, and there is no second inventory.

Writes hold `‹lock_dir›/program-cards/CORE.lock` in WSL (fcntl flock; separate stable file, never
the replaced JSON inode), read the live note before editing, then write the
Library file **only after Workflowy succeeds**. Publication is atomic with
read-back; E: mode bits are not asserted. Locks are 0600 in 0700 WSL folders.
A crash between Workflowy and local storage is healable, not a
reason to repeat a create blindly. Resume and the typed sections' writers
(`stop`, `typed_wait`, `milestone`) are the specified local-only exceptions:
each holds the same lock, reads the previous record strictly, publishes
atomically, preserves text/provenance and never writes Workflowy or stars.

`sync` re-reads the daemon cache and saves the healed projection under the same
lock. Older Workflowy versions never overwrite a newer file; equal modifiedAt
also heals, because Workflowy stamps can share a second. Unchanged part headers
keep their precise local `at` rather than being rounded to display minutes.
Changed parts in the node's modification minute use that same-snapshot clock
to recover ordering after an acknowledged write whose local save failed.
Otherwise a completely absent local copy has only the note's recorded minute.
`sync` also updates observed quick_state/kind when the card itself did not change.
A missing card or failed fresh read does not erase the last usable local file.
Readers cache by mtime/size/inode, never age-expire or hide an older card.
The shared `display_card` view presents older or absent Progress with the same
done-line excerpt, stamped like its done Result, unless `resumed_at` supersedes
that Result. A bare `100% · done` also gets the excerpt in the display copy, keeping
its own time and writer. Equal/newer Progress with any other words remains explicit.
`load` and returned write/sync/resume cards
use this view; strict preservation reads and stored JSON keep the raw parts.
Thus previously finished cards read as done in the App and `oc.sh view` without
rewriting history or needing a sync.
The pane/CLI owns observer deadlines and fail-soft presentation; the store adds
no polling, process management, liveness probe or independent timeout.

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
3. Owed has items: needs_you, even after a seal.
4. Mark keep: needs_you / kept.
5. Done with explicit Owed none, or a completed seal: forgettable. Done with Owed none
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
confirmation dialog or stale-cache refusal.

- `GET /api/program-cards`:
  `{schemaVersion, as_of, groups: [{key, programs: [{core, title, kind, group,
  reason, live, sealed, mark, purpose, progress, result, reports, owed, card, root,
  from_workflowy_at}]}], reports: {CORE: [items]}, pauses: {CORE: {since, by, via, why,
  underlying}}}`. All favorites, including tucked-away
  ones; the report index includes all loaded local cards, starred or not; local-only. `pauses`
  holds each pause in force, Program Core's answer (`underlying`: the status it would read
  unpaused); the rows, the Running strip and the phone read their ⏸ marker and ⋯ from it and
  decide nothing themselves.
- `GET /api/program-cards/progress?cores=A,B,…`: the listed programs' progress
  lines from local cards, `{schemaVersion: 1, as_of, progress: {CORE: {text, at,
  by}}, reports: {CORE: [items]}}`; each map omits a missing part. At most 64 cores; a bad
  core or any other query key is refused with 400. Local-only, never Workflowy.
- `GET /api/program-cards?core=CORE[&fresh=1]`: one program, starred or not;
  single fresh daemon re-read/heal. Never refresh every favorite from Workflowy
  on the sidebar cycle. `from_workflowy_at` projects `workflowy_modified`.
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
oc.sh card "[ap:ROOT]" [--progress T|--progress-file F] [--seal-request WHY|none|--seal-request-file W] [--purpose T|--purpose-file F | --result T|--result-file F [--report "[ap:ID]" | --no-report WHY|--no-report-file W] [--owed T…|none|--owed-file O…] [--done|--halted|--running]] [--show] [--json]
oc.sh starred [--clear [CORE…]] [--keep CORE… | --unkeep CORE…] [--sync] [--json]
```

Births require `--purpose` or `--purpose-file` before any write; optional `--owed` seeds the
same card. The Manager may update Owed on Dan's word through this same door.
`--owed` is repeatable, and `--owed-file` is its file twin (repeatable, one file per item). Every
prose flag also takes a `--X-file PATH` twin (`-` reads stdin): `--purpose-file`, `--result-file`,
`--progress-file`, `--owed-file`, `--seal-request-file`, `--no-report-file` and `--why-file`; the file
is read whole and goes through the same collapse, limits and `none` sentinels as inline text.
`--by T` sets the writer stamp (otherwise the caller's
session environment, or `oc.sh card`); `--why T`/`--why-file F` names a Purpose revision's reason
(default `revised`). Without a supplied part, the command opens/heals the card;
`--show` prints it after a write and `--json` prints the shared projection.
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
Resume/steer lifecycle hooks call `resume`; no Workflowy write is needed.
`starred` asks the pane for groups when available, otherwise uses the existing
running inventory as liveness input and `pauses` for Program Core's pause. `--clear` with no
cores selects only forgettable, so never a paused program; explicit cores clear those stars. `--sync` heals all favorites in
the caller's bounded throwaway process. Neither CLI duplicates this rule.
