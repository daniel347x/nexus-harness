# Allocator stability instrument

Read-only replay for [ap:F1DH6Q], built in [ap:2XLJQP]. It extends the frozen
reconstruction and pure chain from Leg 25, the fleet probe from Leg 26, and the
independent arithmetic from the demand break attempt. Their original scratch
files are untouched. A5's oracle was not implemented when this runner was built;
this tool does not pretend to call it.

## One rerun command

From the repository root, using the existing HiGHS environment:

```bash
PY=/mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/seat-allocator-MDQ6N8/g3/venv/bin/python
OUT=/mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/allocator-stability/audit-pin
$PY -B scripts/allocator_stability/run.py \
  --commit MAIN_OR_SHA --demand off --workers 8 --captured-control --out "$OUT"
```

Use a new output directory for a different experiment. `--repo` selects the
repository whose commit is pinned; it defaults to this runner's repository.
`--looks` defaults to the saved live looks directory, which is **only read**.
The inventory is frozen at launch, including records that predate the solver.
No historical solver absence is emulated: every look is tested on the requested
final code, with that commit's language and normal look budget.

The default variants are `meter_plus,meter_minus,clock_plus,clock_minus,spend_plus`.
That is **six chains per look including the original**, approved in [ap:GTLGCV].
Override `--variants` to choose a subset, or `--variants ''` for originals only.
`--only` takes complete comma-separated record stems for a targeted smoke run.
It is not used for the baseline.

`--captured-control`, approved in [ap:Q21V74], adds one separate raw solve per
original saved JSON. These are not extra perturbations or chronological-chain
counts. A saved `/2` problem is input data, not an already-built matrix:
`solve` rebuilds the plan and one-look matrices and executes the pin's
forced-activity yield code. This control tests the exact captured rule
requirements while the full chain tests newly computed rules with reconstructed
state. The pinned compiler's normal language and look budget replace the old
compiled language in both experiments. Control results live in `controls/`.

The fixed meter is `chatgpt:personal/weekly` when available, otherwise the most
frequently present numeric window, breaking ties by id. The fixed spend target
is the most frequently present critical program, otherwise the most frequent
program, breaking ties by presence and key. `--meter` and `--program` override
these choices. Every row records its actual delta; absent or zero-effect probes
are counted as ineffective rather than silently included in a flip denominator.

Originals carry state chronologically. Every perturbation starts with the same
original pre-look state and never changes the next original. Independent forks
run concurrently, with at most `--workers` chains. Native HiGHS already uses one
thread per solve. All fleet and held-login passes retain the allocator's own
shared look budget.

## Demand on

The demand-on experiment waits for A1–A3 and the static declarations. It uses the
**same command**, changing `--demand on` and adding
`--demand-bundle /absolute/path/to/frozen-demand.json`.

The bundle contains:

```json
{
  "compiled": {
    "PROGRAM_KEY": {"schema": "program-demand/1"}
  },
  "reports": {
    "COMPLETE_RECORD_STEM": {
      "PROGRAM_KEY": {}
    }
  }
}
```

Values under `compiled` are the **actual A3 compiled demand blocks**, not raw
YAML. Values under each report are the **actual frozen A1 `program_demand`
report**, using A0 §5.6's `prices["demand"]` format. The empty values above show
the envelope only; they are not usable demand estimates. The pinned
`build_problem` calls A2's one adapter. This runner never emulates the adapter,
invents a duty, reads a live usage database, or spends subscription quota.

Use demand-off saved inputs for both arms. Do not feed an already adapted
problem back as raw prices: that would apply duty twice. An absent adapter or a
missing A1 report is an execution error, never a clean demand-on measurement.
The bundle's hash is in the manifest. WO-7 is counted by native output status
and stage, not by the final greedy decider alone. Demand-on results are not part
of this leg.

## Evidence

- `manifest.json`: source commit and tree, runner file hashes, exact saved-record
  inventory and hashes, chosen targets, variant set and reconstruction limits.
- `runs/LOOK/VARIANT/`: state input and output, rebuilt problem, full native
  answers for every actual call, final record, cockpit and count receipt.
- `state/`: the chronological original lane's isolated state and previous
  record. This is not the allocator's state directory.
- `summary.json`: per-look and total counts, per-kind flip numerators and
  denominators, temporal eligibility, boundary candidates and reversals.
- `summary.md`: the human-readable counts. Proposed thresholds live in the
  instrument; the runner does not set them or switch the allocator on.
- `run-receipt.json`: time and manifest/report hashes.

Count tables can be regenerated from completed receipts without spending any
more solver time:

```bash
$PY -B scripts/allocator_stability/run.py --demand off --out "$OUT" --collect-only
```

The collector preserves the execution-time report as `summary.execution.*`,
records its own source pin and file hashes, and links its report hash to the
unchanged execution receipt. It can correct comparison and classification
logic, not missing state or native answers. Wait and binding-window flips are
reported separately from line, seat and login flips; changed program inventories
never create a flip numerator with a zero comparison denominator.

An API status of `infeasible` is not automatically a proof that the mathematical
seat problem is infeasible. Unstaged rejections, native errors, accepted
`best_found` calls and reported timeouts have separate counts, with native
details retained. A failed or missing requested captured-input control makes
the run incomplete, just as a missing chain does.

Independent limit counts distinguish the acted first period from the returned
future forecast, and report each check kind separately. A future joined
forecast exceeding its paced or physical allowance is not relabelled as an
immediate hard-cap violation, nor erased because a later look would replan it.
Line-or-seat sensitivity also has a per-program union count, so a program whose
line and seat both change is not counted twice in that rate.

## What is exact, and what is not

These are final-code experiments on recorded inputs, not exact reconstructions
of every historical action or a proof about acting feedback. Leg 25 already
documents that session identities, ledger call histories and some state-only
baselines were not saved.

The first captured total credit is post-debit, so it is not debited twice.
The same rule applies when a program first appears later in the inventory.
Its separate declared-cap accumulator still receives that look's observed
debit. A declared-cap wait remains a mass/critical-pause event when applicable,
but is excluded from false-pause candidate counts.
Later credits, pool counters, login stands, prior allocation and simulated
notice memory are carried. Captured observations are refreshed each look;
proposed lines or login moves are never treated as completed actions. Recorded
per-window debit, Conductor add-back and cap-debit fields survive the joins.
Initial line-credit/change baselines and notice/pool memory remain controlled.
Recorded aggregate cap occupancy is preserved without inventing session
identities; occupancy in older looks that did not record it remains unknown.

The native checker recomputes spend from seat-hours and native cells, nested
p90, dated/rolling/first-use physical limits, admitted seats and role overrides,
and standing-aware concurrency increases. Multi-account ChatGPT is checked
against its **physical** 95% bound, not the superseded account-local paced line.
Reset-local fleet funding and policy buckets are explicitly not an independent
physical check. Existing native helpers supply only the external standing
residue and model-family identities; no solver matrix row is used.

A greedy answer without forecasts is unchecked, not clean. Missing prices and
standing previews carry coverage gaps. If the wrapper changes a native
placement, its old forecasts cannot certify the final rows: that final check is
UNDECIDED. The Leg 26 open-route probe is a candidate generator, not an exhaustive
ranked feasibility proof. A zero count of confirmed fundable-seat pauses is
therefore **not** evidence that every wait is necessary.

## Targeted tests

```bash
bash scripts/run_tests.sh scripts/allocator_stability/test_stability.py \
  --junitxml=/absolute/scratch/path/runner-tests.xml
```

Run in the background. These test only the runner and its oracle, including a
tiny real native chain and negative controls. The allocator's broad test set is
not this tool's gate.
