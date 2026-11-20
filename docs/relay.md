the series relay; not the proxy's relay marker (`oc_relay_marker`)

# The series relay

`bash scripts/oc.sh relay` is opt-in. It runs cheap implementation legs on one
standing prompt, checks their landings, hands unfinished pieces to the stronger
seat, and closes the series with a scripted pre-screen and a split audit.
Existing seat commands and ordinary programs are unchanged.

The operating instructions are LEG IN A SERIES [ap:J2F2IV], the Brief Template
[ap:L3WEGW], and the Conductor guidance [ap:24ZVP5]. The design record is the
locked plan [ap:YKP154]; this page describes the command, not the audit bar.

## Commands

Run from the product worktree, through the launcher:

```text
bash scripts/oc.sh relay start --series "[ap:SERIES]" --program "[ap:PROG]" \
  --agent cheap-one,cheap-two [--step-up-agent gpt-one,gpt-two|none] \
  [--implementer-agent frontier] [--legs 4] \
  (--audit "[ap:AUDIT]" --finder-agent finder --adjudicator-agent adjudicator \
    [--lump first | --lump-with "[ap:PREVIOUS]"] [--overlap] | --round) \
  [--worktree PATH] [--scratch PATH] [--then "The next action"] \
  [--stall-minutes 20] [--unknown-minutes 30]

bash scripts/oc.sh relay wait --series "[ap:SERIES]" [--max 6900]
bash scripts/oc.sh relay status [--series "[ap:SERIES]"] [--json]
bash scripts/oc.sh relay resume --series "[ap:SERIES]" \
  [--agent LIST] [--step-up-agent LIST|none] \
  [--finder-agent AGENT] [--adjudicator-agent AGENT] \
  [--ruling "[ap:DECISION]"] [--audit-deferred]
bash scripts/oc.sh relay cancel --series "[ap:SERIES]"
bash scripts/oc.sh relay seats --series "[ap:SERIES]" \
  [--agent LIST] [--step-up-agent LIST|none] [--implementer-agent AGENT] \
  [--finder-agent AGENT] [--adjudicator-agent AGENT]
bash scripts/oc.sh relay prescreen --series "[ap:SERIES]" [--base COMMIT] [--head COMMIT]
```

`start` validates the prepared first socket, standing prompt, agents and audit
slots before starting, then detaches one owner. Exactly one of `--audit` and
`--round` is required. P0 and `route: frontier` require `--implementer-agent`.
`--legs` is 1–4. The ordered `--agent` list is only for step-down fallback.
Step-up legs try their own ordered list of GPT agents; neither they nor
auditors fall back to the step-down list.

Arm `wait` in the background. Exit 2 means re-arm the same command. `seats`
changes the next start, not a running seat. `cancel` lets a running leg land and
processes its landing before stopping further starts. `resume` refreshes the
standing prompt hash and continues from state without redoing landed work.
After `audit_partial`, resume the same auditor in place, then run `relay resume`.

With no usable step-up seat, independent pieces run first, excluding every
direct or transitive dependent of the handed-up piece. Then `step_up_wait`
waits for `seats --step-up-agent …` and `resume`. A refused start is recorded
without consuming a leg number or cap slot.

`--lump first` defers only a clean series. `--lump-with` requires a deferred
first series and includes both records from its base. Completion records the
combined verdict and a `covered_by` pointer in the first series' state;
`status` and `wait` show that coverage without rewriting its deferral report.
If no second series follows, `resume --audit-deferred` runs the first series'
own pair and supersedes its earlier report with one appended pointer line.
The Conductor owns the placement rules; the relay adds no next-series gate.

`--overlap` publishes a clean `audit_running` report before the pair. One
`wait` consumes that return, atomically; later waits observe the final outcome.
An unclean series gets no interim return. `--round` still builds the pre-screen
and report, but leaves the audit to the chain's focused recheck.

## Exits and state

| Exit | Meaning |
|---|---|
| 0 | `series_done`, or the once-only interim `audit_running` return |
| 1 | Usage or internal error |
| 2 | Still running at `wait --max`; re-arm |
| 3 | Escalation; the reason is printed first |

Escalation reasons are `crashed`, `stalled`, `blocked`, `low_confidence`,
`stale_binding`, `spill_limit`, `cap_reached`, `step_up_wait`, `start_refused`,
`cancelled`, and `check_failed: …` with `addendum`, `prompt_changed`,
`destructive`, `binding`, `acceptance`, `git`, `diff_outside`, `not_run`,
`claim`, `unnamed_red`, `audit_slots` or `audit_partial`.
The guidance assigns the Conductor's action for each.

State is `~/.local/state/opencode-companion/relay/CORE.json`, beside `CORE.lock`.
The lock also journals the state; short locked updates let observers change
future seats without holding a lock throughout a model wait. State retains
each leg's attempts, addendum, evaluations, raw F session rows and projected
facts, pending hand-ups, the closing phase and each auditor's session. A
successor re-attaches with `wait`; a dead owner is continued with `resume`.
An audit wait uses the existing seat waiter and row W: 5 is an observation gap,
not done or an immediate crash. It has no separate audit stall deadline.

## Forms and evidence

YAML forms are extracted from fences and parsed with `yaml.safe_load`.
The full authoring forms are on the operating pages above.

- **Piece block:** top-level `pieces` and `series`; each piece has `id`, `risk`,
  `route`, `after`, `touches`, `tests`, `size` and typed `done_when` items.
  `series` supplies `allowed_paths`, `acceptance_files`, `tests: {paths, run}`
  and `push`. `expect` accepts `exit`, `stdout_contains` and `stdout_equals`.
  Every `acceptance_files` path must be committed at the base and unmodified
  when `start` runs; with no P0 piece the C4 baseline is the base commit's bytes.
  A P0 leg still establishes its own baseline when it lands.
- **Leg header:** top-level `session_role` matches `series_leg.role`.
  `series_leg` carries `program`, `unit`, `series`, `leg`, `role`, `pieces`,
  `standing_prompt: {ap, sha256}`, `clause`, `step_up` and `ruling`.
  Step-up sockets have only their handed-up piece. Hashes cover the exact
  UTF-8 note returned by Workflowy, with no whitespace normalization.
- **Addendum:** the leg's newest `## Result` contains one capped `addendum`
  fence, not a carried earlier addendum. Its keys are `landing`, `pieces_done`,
  `piece_open`, `next_step`, `new_facts`, `dead_ends`, `stale`, `confidence`,
  `doubts`, `done_when_unsure`, `departures`, `step_up`, `flag` and `flag_detail`.
  The whole fence is at most 1,500 characters. Id-bearing prose starts with
  its id token. `Departures` lines remain the leg's own text.
- **Facts:** one immutable `facts` fence per evaluation, written after the
  ordered checks finish. It records `leg`, `evaluation`, `ledger`, `git`,
  `receipts`, `sessions`, `totals`, `tests`, `last_errors`, `claims`, `attempts`,
  `refreshed_at` and `checks`. BACK gets another evaluation, not another leg.
  Missing-by-construction input is `n/a`; a failed read is `unknown` and FLAGs.
- **Pre-screen:** its note opens with the fixed block below, then the done-when
  trace, base tests, test integrity and acceptance baselines, what ran after
  edits, departures, and process and effort evidence. Review items are left
  to the auditor. Commands have no relay-added timeout.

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
snapshot, writes no state and starts no seat, including beside a live owner.
It prints the pre-screen handle and paths for the close-short route.

The owner fills only `‹relay:base›`, `‹relay:head›` and `‹relay:prescreen›` in
both prepared audit sockets. The finder must finish with `## Findings` and
`## Coverage` and no later PARTIAL marker before the adjudicator starts.
The relay reads the audit dock's child titles for `⚖️ GO|AMEND … conf: …`,
never judges a finding. It mechanically counts WorkOrder child items, numbered
entries or item headings; an unreadable count is `unknown`, not a new gate.

**Series report:** one `series_report` fence with `series`, `cast`, `legs`,
`pieces`, `totals`, `judgment`, `prescreen`, `clean`, `audit`, `exit`,
`series_result` and `then`. `audit` has `verdict`, `confidence`,
`work_order_items` and `socket`; verdict is `GO`, `AMEND`, `deferred`,
`running` or `none`. The report also lists pending hand-ups and unstarted
step-up attempts. Combined rows retain their source series. A `next → done`
conversion records `series_result: missing` when no series result was left.
Clean means no STOP, no FLAG, no low confidence and every pre-screen test and
check item green; `n/a` is not a FLAG, and `unknown` is not clean.

## Writes and lifetime

The relay creates leg sockets, pre-screens and reports only in the series dock.
It appends facts and BACK instructions to leg sockets, replaces only the three
audit tokens, and appends only the one `Superseded by [ap:REPORT]` line to its
own deferred report. The paired completion update touches only the first
series' state and lock. It never edits a standing prompt, addendum or leg code.

On disk it writes state, the lock and pre-screen evidence under `--scratch`
(default `/tmp/opencode/PROGRAM_CORE`). Keep every pre-screen directory and both
worktrees until the verdict is recorded; the Conductor lists them in
Development artifacts and removes them then. The relay never deletes them.
