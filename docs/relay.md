the series relay; not the proxy's relay marker (`oc_relay_marker`)

# The series relay

`bash scripts/oc.sh relay` is opt-in and uses explicit Conductor stage steps.
`start` arms the series and prepares its first leg; `step` starts or evaluates
the recorded leg, piece check or audit stage. Cheap implementation legs share one
standing prompt, with landing checks, stronger-seat hand-ups, a scripted
pre-screen and a split audit. The intended autonomous whole-series progression remains required;
arming or recording a completion ring does not provide it.
Existing seat commands and ordinary programs are unchanged.

The operating instructions are LEG IN A SERIES [ap:J2F2IV], the Brief Template
[ap:L3WEGW], and the Conductor guidance [ap:24ZVP5]. The design record is the
locked plan [ap:YKP154]; this page describes the command, not the audit bar.

## Commands

Run from the product worktree, through the launcher:

```text
bash scripts/oc.sh relay start --series "[ap:SERIES]" --program "[ap:PROG]" \
  --agent cheap-one,cheap-two [--step-up-agent gpt-one,gpt-two|none] \
  [--implementer-agent frontier] [--legs 16] \
  (--audit "[ap:AUDIT]" --finder-agent finder --adjudicator-agent adjudicator \
    [--lump first | --lump-with "[ap:PREVIOUS]"] [--overlap] | --round) \
  [--piece-check-ruling "[ap:DECISION]" --piece-check-agent checker-one,checker-two] \
  [--records compact] \
  [--worktree PATH] [--scratch PATH] [--then "The next action"|--then-file F]

bash scripts/oc.sh relay step [--series "[ap:SERIES]"] [--json]
bash scripts/oc.sh relay wait --series "[ap:SERIES]" [--json]
bash scripts/oc.sh relay status [--series "[ap:SERIES]"] [--json]
bash scripts/oc.sh ring --on M-<n> [--note-file F] [--key K] [--json]
bash scripts/oc.sh relay resume --series "[ap:SERIES]" \
  [--agent LIST] [--step-up-agent LIST|none] [--piece-check-agent LIST|none] \
  [--finder-agent AGENT] [--adjudicator-agent AGENT] \
  [--ruling "[ap:DECISION]"] [--audit-deferred] \
  [--reopen P1 --check "[ap:CHECK]" [--step-up-reason "why"|--step-up-reason-file W]] \
  [--step-up P2 --step-up-reason "why"|--step-up-reason-file W] [--acceptance-changed PATH]
bash scripts/oc.sh relay cancel --series "[ap:SERIES]"
bash scripts/oc.sh relay seats --series "[ap:SERIES]" \
  [--agent LIST] [--step-up-agent LIST|none] [--implementer-agent AGENT] \
  [--piece-check-agent LIST|none] \
  [--finder-agent AGENT] [--adjudicator-agent AGENT]
bash scripts/oc.sh relay prescreen --series "[ap:SERIES]" [--base COMMIT] [--head COMMIT]
bash scripts/oc.sh relay evidence --locator 'COMPLETE_LOCATOR_JSON'
bash scripts/oc.sh relay artifacts [--program "[ap:PROG]"] [--series "[ap:SERIES]"] [--json]

bash scripts/oc.sh relay land --series "[ap:SERIES]" --leg N \
  --landing next|continues|blocked|done --confidence high|medium|low --head COMMIT \
  [--pieces-done P1,P2] [--piece-open Pk] [--flag none|question|contract|scope|failure] \
  [--stale-line 'S‹n›=‹detail›' …] [--departure 'P‹k›=‹detail›' …] [--next-step-file F] \
  [--step-up Pk] [--doubts TEXT|--doubts-file F] [--flag-detail TEXT|--flag-detail-file F] [--json]
bash scripts/oc.sh relay piece-check submit --series "[ap:SERIES]" --check-id ID \
  --verdict 'accept|repair: cheap|repair: frontier|contract' [--note-file F] [--json]
bash scripts/oc.sh relay audit finder-complete --series "[ap:SERIES]" --audit-id ID [--json]
bash scripts/oc.sh relay audit verdict --series "[ap:SERIES]" --audit-id ID \
  --verdict GO|AMEND|NO-GO --confidence high|med|low [--work-order-json F] [--json]
```

The series' one record is `engine.sqlite3`: the sixteen physical `relay_*` tables (schema v2,
carrying `attempt_num`, `m1_message_id`, and `back_message_id` on `relay_legs`,
`relay_piece_checks`, and `relay_audits`, with no legacy cutover metadata, owner, or wait/stall
columns) — written only by `RelayStore` in literal `"relay"` transactions with a compare-and-set
`version` (`RelayConflict`). There is no background daemon (`--owner`), no polling wait loop, no legacy JSON
state file, and no cutover gate. Every stage start, ring check, single keyed BACK steer, and
release is driven explicitly by the series' Conductor seat (`program:[ap:P]`) via
`oc.sh relay step`. `start`, `step`, `resume`, `seats` and `cancel` take their facts from that
record; the Workflowy sockets, pages and report stay one-way mirrors. The four structured verbs
are how a worker, checker or auditor writes its own verdict: `land` commits an authored hand-up
(landing, confidence, flag, head, pieces done, the open piece, authored `step_up`, `doubts` and
`flag_detail`, typed stale-line and departure refs) and leaves it **held** — `step` alone credits
it; `piece-check submit` records the checker's one verdict; `audit finder-complete` records a
finished finder; `audit verdict` records the adjudicator's verdict, its confidence (`med` is read
as `medium`) and its typed Work Order items. Each prints one JSON answer (`--json` makes it one
compact line).

`start` validates the prepared first socket, standing prompt, agents and audit slots, writes the
format-3 series row (`RelayStore.create_series`) and prints the first `oc.sh relay step` command
(it starts no background owner daemon). Exactly one of `--audit` and `--round` is required. P0 and
`route: frontier` require `--implementer-agent`. It prints one warning if `series.tests.run`
already names a test path or glob: each appended selection then reruns that lane. The warning does
not stop arming. `--legs` is 1–16 (16 when omitted). The ordered `--agent` list is only for
step-down fallback. Step-up legs try their own ordered list of GPT agents; neither they nor
auditors fall back to the step-down list. A ladder name such as `opus55-max` may be used when its
exact `quick-` twin is registered and agrees with any bare agent's model, effort and backend pin.

`--piece-check-ruling` and `--piece-check-agent` arm the relay's own delegated
piece check, and must be given together or not at all. The ruling names the
standing DECISION whose `piece_check_delegation` block selects, per piece, the
contract windows and binding standing lines the checker reads; `start` resolves
and retains those selections in the series state. With them, explicit `relay step`
calls handle a landing held only by C14a (a planned or doubted piece with undone
dependants): the script records one check per held piece in plan order, captures
its scoped packet socket and starts a fresh checker using the declared check
candidates and shared chooser. The intended findings-row selection and separation
from the series finder remain policy. After the passed input ring, the script
consumes the committed typed verdict from `relay piece-check submit`, not a line
parsed from the socket. Under the standing DECISION, `accept` releases only that
hold; a first `repair: cheap` uses the same admitted reopen transition as
`relay resume --reopen`. The repair runs alone on its own seat and gets a second
check before dependants start. These plain applications need no new DECISION,
but they still require explicit stage steps.

A frontier or contract verdict, or a second check that does not accept, stops for
the Conductor. If the passed ring has no committed verdict, the current path sends
one keyed BACK to an eligible existing checker; a missing verdict after that BACK,
or an unavailable session, stops the check phase. The intended disposition of an
unclear line after one follow-up and a checker that fails twice remains required:
those one-follow-up and two-failed-attempt limits are not proof of an implemented
prose parser or automatic replacement attempt. The intended no-extra-wake
progression remains required. Each plain action is recorded in a
`Piece check application · SERIES · Pk · N` Anchor Point under the series, and
applications, repairs, attempts and unresolved causes appear in the series report
and the pre-screen. Without the two flags, every held stop keeps its Conductor
stop unchanged.

The checker's socket holds a scoped packet, not an instruction to load whole
pages: the purpose, the piece's own paragraph, start state, exclusions, complete
piece entry and done-when items, its prerequisites, the selected binding lines
and contract windows, the building leg's addendum and departures, the evaluation's
check lines and red or unknown items, the diff range and worktree, and on a
second check the first check's findings and reproductions. Its fixed selection
line:

> The selection is complete. Read this packet, the named source diff and the cited governing clauses. Do not read the whole standing prompt, piece plan or leg Result. If a cited governing clause is needed, read that clause by window.

A selected span that is absent, ambiguous or unreadable makes no packet: the
series stops for the Conductor naming that span. The check's sources, attempts
and applications stay in the series state (`piece_checks`).

New series use format 3 only (`--records compact`, the default); explicit
`--records legacy` is refused with `legacy_format`. Terminal historical
format-1 and format-2 series remain readable in `status`, while `step` and
`resume` refuse them with `legacy_format`. Nothing is migrated or rewritten.
A lumped close can still reference a historical predecessor without upgrading it.

The read-only `evidence` command prints the exact value named by a file locator:
strings as decoded UTF-8, other values as canonical JSON, with no added newline.
It exits 0 when the selected value's `bytes` and `sha256` match. Missing files or
paths and size or hash differences are reported on stderr with a non-zero exit;
an available value is still printed on a mismatch. It writes nothing and starts
nothing. The selected file may be large; only the requested value is printed.

Every new arming refuses a scratch root inside a Git work tree before saving or
running anything. It registers `SCRATCH/relay/CORE/` via `oc.sh dev_artifacts add`
(read back through `Room.dev_roots`) with release at seal. At that point the typed
series and first leg are already committed. The registration subprocess raises a
relay error on a nonzero reply; the command does not simply print a failed-write
row and continue. Reconcile the actual Room series and root registration before
an authorized continuation: an arming error does not establish that no series
exists. Complete failed-registration accounting and recoverable arming remain
required. Artifact removal is a separate owned act; the relay adds no retention
timer or deletion service.

`relay artifacts` reads `Room.dev_roots` for relay programs (filterable by
`--program` or `--series`) and reports each retained root with its program
lifecycle and byte status. It writes and deletes nothing.

Advance the series with `oc.sh relay step --series "[ap:SERIES]"` after its actual
stage completion input. While a stage is in flight, retain its existing canonical
ring on the actual `m1_message_id` or `back_message_id` and end the turn with
waiting coverage, not a whole-program done stop. `oc.sh relay wait --series
"[ap:SERIES]"` reports an existing return or records or reuses that stage's ring
and exits immediately; it does not advance the series. Start and keyed BACK paths
already arm their canonical rings, so add no duplicate or custom-key ring.
`seats` changes the next start, not a running seat. `cancel` records cancellation
and calls `Runtime.close_stage_session` through the supported close owner for
active leg, piece-check and audit sessions. It does not merely wait for a leg to
land. A command receipt is not proof that every process is gone or every item of
work is settled; reconcile its actual Room session and message facts. `status` reads
the series snapshot plus `Room.{session,message,rings,program}` read-only and
shows the current leg, session process state, active stage message state,
active rings, last check, and outcome.

`resume` admits a call in this order:

1. The series is stopped (and format 3). After the legs are over, no orders are
   accepted. Resume only an unfinished close, or use `--audit-deferred` for a
   deferred pair. After `audit_partial`, resume the same auditor in place first.
2. Give `--ruling` after a stop on a landing, or with `--reopen` or
   `--acceptance-changed`. One decision covers all the stop's cause lines.
3. The refreshed plan keeps every done and re-opened piece ID.
4. Without `--acceptance-changed`, the acceptance list stays fixed and its
   committed bytes match the last landing (the baseline if that landing is
   absent, lacks git facts or failed a BACK again). With it, only the named
   paths may differ from the baseline, in the list or the bytes. Listed files
   must be committed at the head and unmodified; repeat the flag per path.
5. After an acceptance change, or a change to a done item's `run` or `expect`,
   every done piece's `test` items must pass at the clean head unless that
   piece is re-opened on the call.
6. `--reopen` names a done piece; repeat the group with its own `--check`
   (a piece check or the ruling itself) and optional `--step-up-reason` (or
   `--step-up-reason-file W` for anything long or carrying a quote).
   `--step-up` with `--step-up-reason` (or `--step-up-reason-file`) names an undone piece not re-opened.

An admitted working resume installs the refreshed plan and prompt hash through
one `RelayStore.apply_resume` compare-and-set transaction. The same transaction
commits leg re-entry metadata (including agent position, `resumed_after`, paired
destructive ruling and the interrupted evaluation to abandon), clears the
explicit completed-reopen markers and, when requested, clears the delegated
piece-check phase. Clearing a reopen marker preserves the piece state, historical
orders, flags and both heads. A caller interrupted before commit leaves none of
the transition; one interrupted after commit leaves the complete transition for
its successor. The unfinished-close audit continuation remains a separate path.
The working resume
advances a fully evaluated landing, or advances without credit after a BACK
that failed again or could not be sent. A ruled `destructive` stop runs the
table again with C2 ruled. A stop with no landing normally needs no ruling;
the next explicit step retries its start or evaluates the recorded landing.

With no usable step-up seat, independent pieces run first, excluding every
direct or transitive dependent of the handed-up piece. Then `step_up_wait`
waits for `seats --step-up-agent …` and `resume`. A refused start is recorded
without consuming a leg number or cap slot.

`--lump first` defers only a clean series. `--lump-with` requires a deferred
first series and includes both records from its base. Completion records the
combined verdict and a `covered_by` pointer in the first series' state;
`status` and `step` show that coverage without rewriting its deferral report.
If no second series follows, `resume --audit-deferred` runs the first series'
own pair and supersedes its earlier report with one appended pointer line.
The Conductor owns the placement rules; the relay adds no next-series gate.

`--overlap` publishes a clean `audit_running` report before the pair. One
return read consumes that interim return atomically; later calls observe the
final outcome. An unclean series gets no interim return. `--round` still builds
the pre-screen and report, but leaves the audit to the chain's focused recheck.

## Exits and state

| Exit | Meaning |
|---|---|
| 0 | `series_done`, `waiting` (ring armed; step again on wake), or the once-only interim `audit_running` return |
| 1 | Usage, refusal (`legacy_format`, `no_active_stage`, CAS conflict), or internal error |
| 3 | Escalation; the reason is printed first |

Escalation reasons are `crashed`, `stalled`, `blocked`, `low_confidence`,
`stale_binding`, `check_due`, `spill_limit`, `cap_reached`, `step_up_wait`, `start_refused`,
`cancelled`, and `check_failed: …` with `addendum`, `prompt_changed`,
`destructive`, `binding`, `acceptance`, `git`, `diff_outside`, `not_run`,
`claim`, `unnamed_red`, `audit_slots` or `audit_partial`.
The guidance assigns the Conductor's action for each. The escalation table is unchanged
by delegated piece checks: a plain accept or a first cheap repair is applied by the
owner and is not an exit; every other check outcome stops with these reasons.
When a later check of the same landing stops, the owner first applies that
landing's earlier cheap repair (or records it as not applied), and the stop's
detail lists every check of the landing.

The landing table finishes before taking a held stop. Its detail has one line
per cause, `‹row› · ‹reason› · ‹detail›`, in table order; the first held cause
gives the reason. A BACK and C2 `destructive` stop early. A `destructive` or
terminal BACK stop still names any causes already held. C17 `cap_reached`
overrides the held causes when pieces remain, sends their details to the audit,
and starts no further leg. Completing the done set at the cap is `series_done`.

Only a full evaluation with no BACK credits a landing's `pieces_done`, hand-ups,
spill count and head. The next diff begins at that credited head. Only a
`--reopen` removes a piece from the done set. The next run starts only when its
transitive prerequisites are done or earlier in its run. A repair runs alone;
its note names the check in `Re-opened:`. After an uncredited landing, the next
note says `Not credited:` before the carried addenda.

State is the sixteen physical `relay_*` tables (schema v2) in `engine.sqlite3`
(no `CORE.json`, no `CORE.lock`, no state journal, no legacy cutover table, and no
detached owner daemon). A short compare-and-set update on one series lets
`seats` change future agents cleanly, and any writer that reads a moved version
gets `RelayConflict`, never a lost update. Each active leg, piece check, and
audit slot records its `attempt_num`, `m1_message_id`, and `back_message_id`,
so crash-traced `oc.sh relay step` checks keyed Mail rows (`Room.message_by_key`)
before starting a seat or sending a single keyed BACK steer, arms seat-addressed
rings (`covered:<n>`) for `program:[ap:P]` via `oc_ring.ring_on`, and recovers a
journaled check by its id and socket without ever starting a duplicate.
The record retains each leg's attempts, addendum, evaluations, pending hand-ups,
the closing phase and each auditor's session, and, when piece checks are armed,
every check record and the delegated check phase.
Readers are Room's one-way projections and snapshots (`oc.sh room relay …`:
`Room.relay_roots`, `Room.relay_series`, `Room.relay_status`, `Room.relay_legs`,
`Room.relay_audit`, `Room.relay_pieces`, `Room.relay_standing_lines`,
`Room.relay_handups`, `Room.relay_evaluations`, `Room.relay_piece_checks`,
`Room.relay_test_runs`, `Room.relay_snapshot`). The `relay-leg-guard` plugin
walks the session's nearest-first `parentID` chain through `ctx.session.get`,
then makes one `oc.sh room relay roots --chain ‹ids› --json` call.
The CLI uses `Room.session_chain` to select the recorded `relay-leg` session
and `Room.relay_roots` to read its exact `{worktree, scratch}` roots;
`scratch` is nullable. Scope read failures follow the guard's existing refusal path.

## Forms and evidence

YAML forms are extracted from fences and parsed with `yaml.safe_load`: a series' **input** is
authored YAML (the standing prompt's piece block and standing lines, and the leg header). A leg's
**hand-up is typed, not parsed**: `relay land` commits it into `relay_leg_handups` and its
`relay_leg_refs`, and the addendum fence in the leg's `## Result` is rendered back from that row.
The full authoring forms are on the operating pages above.

- **Piece block:** top-level `pieces` and `series`; each piece has `id`, `risk`,
  `route`, `after`, `touches`, `tests`, `size` and typed `done_when` items.
  Optional `check` is `null` (the default) or `after` for a piece with a
  dependant. A run ends after a planned check. With undone dependants, C14a
  holds a planned or repaired piece, or a doubted high-risk piece, as `check_due`.
  The detail is `P‹k› · planned` or `P‹k› · doubt: ‹the signals›`. A repair can
  land with no diff and still be held for its second check.
  `series` supplies `allowed_paths`, `acceptance_files`, `tests: {paths, run}`
  and `push`. `expect` accepts `exit`, `stdout_contains` and `stdout_equals`.
  Every `acceptance_files` path must be committed at the base and unmodified
  when `start` runs; with no P0 piece the C4 baseline is the base commit's bytes.
  P0 is the exception: it establishes its own baseline when credited.
- **Leg header:** top-level `session_role` matches `series_leg.role`.
  `series_leg` carries `program`, `unit`, `series`, `leg`, `role`, `pieces`,
  `standing_prompt: {ap, sha256}`, `clause`, `step_up` and `ruling`.
  Step-up sockets have only their handed-up piece. Hashes cover the exact
  UTF-8 note returned by Workflowy, with no whitespace normalization.
- **Hand-up:** committed by `relay land`, one row per attempt. Its columns are
  `landing`, `confidence`, `flag`, `flag_detail` (the authored detail of that flag),
  `head`, `base`, `pieces_done`, `piece_open`, `next_step`, `step_up` (the planned
  piece asking for a stronger seat, `none` when none), `doubts` (the authored
  doubts that support the hand-up) and the evidence path and digest; its refs are
  typed `stale_line`, `departure`, `done_when_unsure`, `new_fact` and `dead_end`
  rows, and `--stale-line 'S‹n›=‹detail›'` / `--departure 'P‹k›=‹detail›'` are
  the authored spelling. `pieces_done` must be a prefix of the header's `pieces`.
  A committed hand-up is **held**: only the owner's evaluation credits it.
  The leg's `## Result` carries the rendered `addendum` fence (one per leg, not a
  carried earlier one), with `landing`, `pieces_done`, `piece_open`, `next_step`,
  `new_facts`, `dead_ends`, `stale`, `confidence`, `doubts`, `done_when_unsure`,
  `departures`, `step_up`, `flag`, `flag_detail` and `submission_attempt`; it is a
  mirror, so a hand-edited fence is never read as the submission.
  `step_up` is nullable (`none` is stored as SQL NULL); `doubts` and `flag_detail`
  are authored text columns with empty-string defaults. The addendum and
  stronger-seat consumers read those columns directly, never an evaluation
  overlay or a note fallback. The inline and file flags above write the same
  columns; file text retains its line breaks.
- **Facts:** one immutable `facts` fence per evaluation, written after the
  ordered checks finish. It records `leg`, `evaluation`, `ledger`, `git`,
  `receipts`, `sessions`, `totals`, `tests`, `last_errors`, `claims`, `attempts`,
  `refreshed_at` and `checks`. BACK gets another evaluation, not another leg.
  Missing-by-construction input is `n/a`; a failed read is `unknown` and FLAGs.
  In stored format 2 the leg receives only a short `facts:` summary: leg and
  evaluation identity, the evidence handle, base/head/tree, a one-line diff
  stat, session and token totals, one-line check rows with their locators,
  done-when counts, and every red or unknown item with its exact command,
  expected value, counts and closing excerpt. The complete payload — raw
  stdout/stderr, claims, git, receipts, ledger — is one immutable evidence
  item in the series' one `🧾 Evidence · S‹n›` LOCAL dock, found by its
  `relay_evidence` identity, never a title match. C8's run list and C10's
  integrity are canonical there (`facts.claims`, `facts.git.value.integrity`);
  published checks refer to them instead of repeating them. Evidence is never
  a child of a leg, either pre-screen summary or the report, so no ordinary
  delivery of those pages carries it. Format 3 retains that report layout but
  keeps the complete canonical body in a file: check and actionable-item rows
  carry exact file locators, no output tails, and counts distinguish green,
  red, unknown and not-reached observations. The evidence Dock holds only the
  small stable entry points.
- **Pre-screen:** its note opens with the fixed block below, then the done-when
  trace, base tests, test integrity and acceptance baseline recordings, what
  ran after edits, departures, and process and effort evidence.
  Process and effort rows project retained evaluation evidence, not a fresh process scan.
  New evaluations mark the retired session-telemetry input `n/a`; missing retained
  rows and failed reads keep their explicit unavailable status.
  Complete timing, attribution and observation coverage remains required.
  The cap's held causes go to the audit in the pre-screen. Review items are left to the
  auditor. Commands have no relay-added timeout. In stored format 2 the
  pre-screen is two sibling notes. The blind summary (where the
  `‹relay:prescreen›` token lands) opens with the `paths:` block, then the
  complete done-when trace, the base tests, compact test integrity (findings,
  counts, names added or removed, ruled corrections with their digests, the
  exact method) and worktree availability; its note names the open companion,
  labeled Phase 2, after the blind-test commit. The open companion holds the
  gate at the cap with every held cause, what ran, the final departures — one
  row per leg, from its final own addendum — and process and effort, with
  pointers. Their blind and open evidence is in the evidence dock. Raw
  stdout/stderr channels up to 18,000 characters stay exact; larger channels
  carry exact runner totals (up to 512 characters), failing names (up to 4,000
  characters) and diagnostic lines (up to 512 characters), plus the first line and last two lines, each
  up to 160 characters. Clipped selections are marked separately. Original
  line/character/UTF-8 byte counts, sha256 and an absolute staged-manifest path
  plus JSON key path lead to the complete string. No reader is capped.
  Neither summary holds bulk children, and
  reading the blind note whole delivers no open material. Evaluation evidence
  and the summaries' own closing-excerpt rule are unchanged for that format.
  Format 3 instead stages physically separate blind and open artifacts and
  publishes report-shaped summaries: status counts per piece, actionable items
  by stable identity, held causes, open check applications and attempts, final
  authored Departures and exact collection and item locators. Complete green
  row sets, inventories and all channel text stay in files. Repeated receipt
  unavailability is reported once per leg, with its affected count, not pasted
  onto every test event; unknown stays unknown. Phase 1 reads the blind summary
  whole and the blind artifact by locator, never the mixed recovery manifest
  or open artifact. The blind-test commit still separates the phases.

```yaml
paths:
  open_worktree: "/absolute/scratch/relay/CORE/prescreen/RUN/open"
  blind_worktree: "/absolute/scratch/relay/CORE/prescreen/RUN/blind"
  source_diff: "/absolute/scratch/relay/CORE/prescreen/RUN/source.diff"
```

Each run gets a fresh directory. Both worktrees start detached at the pinned
head. The blind tree restores changed test files to base bytes and removes
added tests; a local, never-pushed commit gives the finder a clean Phase 1
start. `source.diff` excludes test paths. The standalone command reads a state
snapshot, writes no relay state and starts no seat.
A compact standalone run also stages its complete manifest in scratch.
It prints both summary handles (blind and open in a compact series) and the
paths. For a close short — a stopped series that will not resume — pass the
branch's current head explicitly: `relay prescreen --series "[ap:SERIES]"
--head ‹commit›`; then record the close-short decision and run the audit on
what exists, never resuming discarded legs to make the record.

The owner fills only `‹relay:base›`, `‹relay:head›` and `‹relay:prescreen›` in
both prepared audit sockets. In a compact series `‹relay:prescreen›` receives
the blind summary's handle; that note names its open companion. There is no
fourth token. The prepared audit prompts read the pre-screen summary first and
consult the done-when trace by item, a legacy one-note pre-screen by its heading
windows (PROMPT AUTHOR [ap:IULRU4] §5); the stored shapes are the ones described
above. The finder finishes by committing `relay audit finder-complete`; the
adjudicator commits `relay audit verdict` with its verdict, confidence and typed
Work Order items (`--work-order-json`, an array of
`{item_id, piece_id?, severity, summary}`). Both are rows in `relay_audits` and
`relay_work_order_items`; the finder's page and the adjudicator's title
(`⚖️ GO|AMEND … conf: …`) are one-way mirrors of them. The relay never judges a
finding and never infers a verdict or a Work Order count from a title, a numbered
line or a heading: an absent committed answer is `unknown`, not a new gate.

**Series report:** one `series_report` fence with `series`, `cast`, `legs`,
`pieces`, `totals`, `judgment`, `prescreen`, `clean`, `audit`, `exit`,
`series_result` and `then`. `audit` has `verdict`, `confidence`,
`work_order_items` and `socket`; verdict is `GO`, `AMEND`, `NO-GO`, `deferred`,
`running` or `none`. The report lists `check_due` stops (including a hold under
another reason), re-opens with their checks, ordered and pending hand-ups,
unstarted step-up attempts, and acceptance recordings with old and new digests
and the ruling. Combined rows retain their source series. A `next → done`
conversion records `series_result: missing` when no series result was left.
Clean means no STOP, no FLAG, no low confidence and every pre-screen test and
check item green; `n/a` is not a FLAG, and `unknown` is not clean.
In a compact series the report is decision first: `exit`, `audit`, `clean`,
`then`, `series_result`, held checks and their causes, the pieces and
judgment, series/cast metadata and the pre-screen blind/open pointers, then
one logical row per leg — socket, seat/session, landing/credit, head,
confidence/flag, measured totals, reached-check statuses — with locators to
every evaluation's evidence. The complete backing detail (attempts, switches,
helpers, report-level git totals, pre-evaluation checks) is a canonical
report evidence item keyed by the retained payload's digest; identical
payloads adopt the same item after a lost acknowledgement, different payloads
stay distinct. In format 3 that detail is a file, histories become counts with
exact locators, and current actionable check rows and held causes remain in
the report. Integrity inventories embedded in flags stay in the file too;
the report names their cause once rather than copying the inventory.
The Conductor reads the compact report whole on its one wake and consults
evidence by item.

## Writes and lifetime

Format-3 evaluation artifacts live at
`SCRATCH/relay/CORE/evidence/evaluation/leg-M-evaluation-E.json`.
The canonical JSON object contains `relay_record`, complete `facts` and the
evaluation's `addendum_snapshot`. C8 and C10 refer to their canonical facts
sections instead of repeating them. Files use UTF-8 canonical JSON (sorted keys,
no separator spaces, non-ASCII preserved) and one final newline. The file is
written, hashed and then committed to its `relay_evaluations` row — its path,
byte count and SHA-256 — before any Workflowy entry point or leg summary is
rendered. Recovery adopts identical bytes; a same-key different
file, entry point or summary is a publication conflict, never an overwrite.

Two locators are kept apart. The **recovery** locator is the row's
`evidence_file`, `evidence_json_path`, `evidence_bytes` and `evidence_sha256`
(with the ledger body's own path and digest beside it): an owner recovering an
interrupted series reads it and verifies the digest before reusing the facts. The
**published** locator is what a page presents,
`{handle, key, file, json_path, bytes, sha256}`. The handle
still names the small citable Workflowy entry point; `file` is absolute and
`json_path` selects object keys and array indices. Size and digest cover the
selected value: decoded UTF-8 for a string, canonical JSON otherwise. An entry
point's `artifact: {file, bytes, sha256}` instead identifies the whole file,
including its final newline. Entry points contain identity, that artifact entry,
a small section index and the receiving program's seal as the release event,
never raw payload. After release the locators honestly report missing files.

Other format-3 files under `SCRATCH/relay/CORE/`:

| File | Complete retained value |
|---|---|
| `prescreen/run-RUN.json` | Private mixed recovery manifest, unchanged |
| `prescreen/run-RUN.blind.json` | Paths, pins, full trace and base runs, aggregate integrity and worktree availability; no open material |
| `prescreen/run-RUN.open.json` | What ran, process, final Departures, piece checks, cap causes and evaluation references |
| `evidence/report/PAYLOAD_DIGEST.json` | Report detail, referencing canonical evaluation bodies |

Both phase files are persisted and hashed before their entry points, then the
open summary, then the blind summary. The three audit tokens are unchanged.
No published format-3 locator points into the mixed manifest. Evaluation files
recover from pending facts; phase files recover from the staged manifest without
running commands. The report stays a Workflowy note, so supersession still
appends its one pointer line. Mixed-format pointers keep a predecessor's original
home. Format-3 writers never use the multipart helpers.

The relay creates leg sockets, pre-screens and reports only in the series dock
(a compact series: the evidence dock and its items, and the two pre-screen
summaries). It appends the compact `facts:` summary (legacy: the full facts
block) and BACK instructions to leg sockets, replaces only the three audit
tokens, and appends only the one `Superseded by [ap:REPORT]` line to its own
deferred report. The paired completion update is one CAS update on the first
series' `relay_series` row (`covered_by`), nothing else. It never edits a standing
prompt, addendum or leg code.

Publication is append-only and recovers by identity: evidence publishes before
the summary that points at it; after a lost capture acknowledgement the same
key and exact staged body is adopted, never duplicated or overwritten (a
same-key different body is a reported publication error). An owner close
journals one pending pre-screen run id and stages the run's complete command
results before publication, so a recovery reuses them instead of re-executing
the trace. Stored format-2 pre-screen evidence and summaries larger than one write
are captured in parts with no separator. Recovery completes an exact prefix
in the same node when its run key matches; a same-run non-prefix is a
publication error. A summary without a readable run key is left untouched:
publication prints its handle in a warning and creates a fresh summary. Titles
alone never identify a run.

The series record is `engine.sqlite3`'s `relay_*` rows, not a state root: there
is no `~/.local/state/opencode-companion/relay/CORE.json`, no `.lock` and no
journal, and no legacy file is written under that folder. Under
`--scratch` (default `/tmp/opencode/PROGRAM_CORE`) the relay writes the pinned
pre-screen worktrees, staged runs and format-3 artifact files. Files never enter
Git or nexus-data. Keep the worktrees until the applicable verdict is recorded
(a lumped pair's included): remove released worktrees, not referenced run
manifests or their artifact entries. Keep manifests and evidence through the
receiving program's seal, including publication recovery. The existing seal's
account reports development artifacts as listed only, not removed by seal. The
current seal door returns `already_sealed` on a repeated act rather than retrying
artifact cleanup. Actual removal and its recorded outcome remain with the
authorized artifact owner under the root's release condition; `at seal` releases
retention but is not permission to repeat a refused removal. Complete cleanup
and accounting remain required. Older series still need their actual retained
roots listed; `relay artifacts` reports registered roots and lifecycle for the
selected programs, paging each program's roots. Without a program or series
filter, it selects programs from at most 500 series rows. This is not a census
of every unregistered folder or proof of deletion. A series record itself never
moves out of `engine.sqlite3`.

Workflowy reports, entry points, pins, counts, hashes and the retention statement
remain after release; raw-file locators then stop resolving. A `/tmp` scratch can
also disappear on WSL restart: the reader reports missing files honestly.
