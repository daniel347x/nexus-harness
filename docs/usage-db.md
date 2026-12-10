# Where the tokens go

`oc.sh usage_db` keeps a permanent, incremental SQLite ledger of model responses
from OpenCode, native Claude Code and Neon on Antigravity. It does not replace `oc.sh usage`, which
reads subscription meters. It never changes source databases, transcripts,
accounts or runtime configuration, and makes no model calls. After a call build,
its coverage check can send a diagnostic notice to the Manager on duty.

The default database is `~/.local/state/opencode-companion/usage.sqlite`, outside
git. Override it with `OC_USAGE_DB` or `--db PATH`. Run through the launcher:

```bash
bash scripts/oc.sh usage_db build --since 48h
bash scripts/oc.sh usage_db build --since 48h --json
bash scripts/oc.sh usage_db report --since 48h
bash scripts/oc.sh usage_db report --program '[ap:ZN65YR]' --json
bash scripts/oc.sh usage_db report --role implementer --model glm --hours-per-week 40
bash scripts/oc.sh usage_db report --provider openai --level xhigh --summary
bash scripts/oc.sh usage_db speed --since 14d
bash scripts/oc.sh usage_db speed --since 14d --running --json
bash scripts/oc.sh usage_db rates --since 14d
bash scripts/oc.sh usage_db rates --since 14d --json
bash scripts/oc.sh usage_db pace
bash scripts/oc.sh usage_db pace --json --aim 95
bash scripts/oc.sh usage_db sample
bash scripts/oc.sh usage_db sample --import-file /absolute/usage-receipt.json
```

A successful build or sample is quiet unless `--json` is supplied. Each build
also records a current `oc.sh usage --json` snapshot. Repeating a build never
duplicates a call. A build's `--program` is a recorded focus, not an ingestion
exclusion: the shared ledger stays complete; `report --program` selects it.
`--since` accepts durations such as `48h` or an ISO timestamp with a timezone;
`--until` is exclusive and defaults to now. A narrower build never deletes older
data.

## Burn per program

`bash scripts/oc.sh view --usage --since 6h` reads recorded burn by program and provider, with no model, agent or
live service call. Use a duration back from `--until`, or a zoned ISO start; `--until` is exclusive and defaults to
now. `--program '[ap:6MU3WV]'` adds that program's role split without changing the window totals. `--json` emits
`oc-view-usage/1`; `OC_USAGE_DB` or `--db PATH` selects a ledger. The report gives the newest call in the window
and in the ledger, plus the build frontier. Reading never forces a build.

The view applies Posture's six-hour family conversion at the window's end to the selected calls. GLM carries
credits, not API dollars: the primary weekly meter's credit limit converts them to points when known. Families
without a usable point rate show their API value (or GLM credits if the limit is missing). Rows sort by total
estimated points, then API dollars without points; the units are not added to each other. These are estimates, not
per-seat quota debits or a bill. The ledger cannot show unrecorded traffic, including sealed Claude calls. Missing
prices stay counted, not priced at zero. Programs use saved boom titles and the ledger; forklifts join by exact
Conductor launch metadata or stamped launch sender. Without a unique link, they stay in **Forks and forklifts**.

## Detailed report

`usage_db report` takes the same window flags. `--program`, `--role`, `--model`,
`--level`, `--provider` and `--account` select the rows; `--hours-per-week`
(default 168) is the workload target for seats-per-quota figures;
`--weekly-glm-credits` (default 140,000, the GLM Coding Plan Max week) is the
allotment the GLM Flash seat budgets are drawn against; `--summary` omits the
full matrix from Markdown (JSON always keeps it); `--json` prints the structured
report; `--output PATH` writes either form to a file instead of stdout.
`--provider` takes the provider id stored on each call (`anthropic`, `openai`,
`xai`, `kimi-code-plan-global`, `zai-coding-plan`, `openrouter`), not
`oc.sh usage`'s names (`kimi`, `zai`, `grok` …): an id no call carries gives
empty tables. `--account` takes the stored label (`personal`, `main`, a credential ID)
or the registry form (`chatgpt:personal`, `grok:main`, `ledger:go`), which also
selects that subscription's provider. Native transcript cursors and the OpenAI tap's byte offset are durable.
OpenCode uses its creation-time index, revisits unsettled calls, and extracts
scalar usage and tool names in SQL before Python receives any row.
Both native loaders continue their last successful interval across timer gaps;
an old pending OpenCode call is revisited even after the current lookback passes
its start. An explicitly earlier `--since` still backfills retained history.

## Keeping it filled and backed up

Calls are loaded from every session's own records, one row per model round trip,
so nothing is sampled on that side. Subscription meters are different: a provider
reports its percentage only as of now, so the meter history exists only if it is
read regularly. Three systemd user timers do both, plus a daily backup:

```bash
bash scripts/oc.sh usage_db timers --install     # once per machine; safe to rerun
bash scripts/oc.sh usage_db timers               # status
bash scripts/oc.sh usage_db timers --uninstall   # stop and remove; data and backups stay
```

| Timer | Runs | Does |
|---|---|---|
| `usage-db-sample` | every 5 minutes | `usage_db sample`: one reading of every subscription meter into `quota_readings` |
| `usage-db-build` | every 15 minutes | `usage_db build --since 2h`: every new call from OpenCode, native Claude, Neon and the OpenAI tap |
| `usage-db-backup` | daily at 04:30, caught up after a missed day | `usage_db backup` |

Go's real meter is sampled as provider `opencode-go`, account `go`, with `5h`,
`weekly` and `monthly` percent windows and Go's reported resets. `ledger:go` is
disabled; its old rows remain history. Configured real Go coverage excludes
those estimates from the allocator, and the Tokens pane joins the estimate to
the same subscription rather than drawing a second account.

Neon uses `usage_db_neon.py` in the ordinary build. Each build backfills every
recoverable completed planner call before its exclusive `until`, including calls
older than the requested lookback. Errored `PLANNER_RESPONSE` / `MODEL` calls on
known Neon models with valid token counts are retained and priced as completed
debits, marked `finish='error'` and `error_code='native_error'` (with no native
error text copied), and counted in `errored_calls` on the build receipt;
tokenless `ERROR_MESSAGE` / `SYSTEM` rows are ignored, while token-bearing ones
and any other unknown status, model or row type stay unknown. Stable call IDs are native conversation plus
step; `session_id` is the separate `agy-` host execution. Completed checkpoint
token records are retained separately with `finish='checkpoint'`, unknown model
and effort, and unknown price, never a zero-dollar charge. The build receipt
separates planner calls from checkpoint records. Checkpoints never enter the
posture meter's API value or its calibration ([ap:4WA4LT]).
Program, parent, socket,
agent and launch stamps join the existing shared session classifier, not a second
ownership rule. The route is `antigravity`, model `gemini-4-neon`, with effort
separate. Fresh input, cache read and output are native counts; output includes
thinking, so reasoning remains unknown and is never added again. Request and
stream clocks, tools and message history are not supplied by this token-only path.

The ingester and pooled diagnostic share `oc_usage_neon.py`: exact transcript
paths recorded by our host's hooks, corroborated by retained invocation rows.
Only token scalars are cached by path, size and modification time. Missing files
can still yield recoverable host rows in the ledger, with explicit partial-coverage
diagnostics; conflicting calls are skipped, never silently chosen. This token-ingestion path uses no native
directory search, credential read, quota command, backend request, polling loop,
host change or transcript-content import is involved. Unrecorded conversations
and removed source history cannot be recovered by this path. The existing views,
reports and Tokens pane read these ordinary ledger rows on their next refresh.
`oc.sh usage_neon [--json]` retains the pooled diagnostic. Ordinary `oc.sh usage`
and `--provider neon` now include Neon through the existing subscription registry.

### Neon account quota and the hourly native read

The same module reads the official `agy usage --json` command exclusively through
the host verb `antigravity quota_read` (under `Runtime.spawn_lock`; CLI scripts
never spawn `agy` directly), at most once per hour in steady state (`NATIVE_INTERVAL = 3600`),
shared by every account and caller. The private `api-key-usage/neon-native-quota.json`
reserves `last_attempt_at` and `next_read_at` before invocation, under the existing
file lock. Real spawns, failures, `validation_required` responses, and interrupted
reads still consume that hour so nothing can tight-loop. When the host refuses a
read because the Neon start gate is closed (`neon_gate_closed`, zero `agy` subprocess
spawned), the reader restores the prior `next_read_at` and `last_attempt_at` (if
still matching its reservation) so routine 5-minute sampling during a drain or switch
never burns an hour. The existing sampler and App cache may check more often, but no
new background polling schedule is installed. Only Gemini Models quota fields and
public attribution metadata are retained.

For an on-demand governed refresh of the active signed-in login — for example before
tightening on a Neon spike or verifying after a switch — run the explicit-only wake:
`bash scripts/oc.sh usage --wake neon[:<label>]`. Neon's `oc_usage_wake` hook returns
`None` from `due()` so passive 5-minute sampler reads and ordinary `oc.sh usage` calls
stay strictly hourly. Explicit `--wake` enforces a 4-minute anti-storm floor
(`MIN_WAKE_INTERVAL = 240` s), routes 100% through host `antigravity quota_read`,
refuses cleanly without spawning `agy` on signed-out accounts, `neon:host`,
`neon:unattributed`, unknown logins, or a closed gate, pushes the next automatic
hourly tick a full hour past `observed_at` on success, and best-effort persists the
fresh reading immediately into `usage.sqlite` (`quota_readings`).

The installed native usage help exposes no non-active account selector. The
reader therefore uses the current native login only, preserving other accounts'
last observations and original times. It never signs in, copies a credential or
rotates accounts. During a manual account switch, open the Neon start gate (which
performs the governed verification read) **before** checking `oc.sh usage --provider neon`:

```bash
bash scripts/oc.sh subscriptions enroll neon:home --identity person@example.invalid
# Dan runs this himself at his keyboard, choosing the intended account:
agy acp --login
bash scripts/oc.sh neon_switch gate open --account neon:home
bash scripts/oc.sh usage --provider neon
```

An optional `enroll ... --identity person@example.invalid` is public metadata,
not a credential. `use` without `--mode record` only prints the native sign-in
instructions. The declaration changes no authentication, carries its own clock,
and applies only to future quota observations. It is labelled
`operator_declared`, never native identity verification. With no declaration
or returned native identity, a reading stays unattributed. No account count or
balance is manufactured from an expectation of two or three subscriptions.

Native and hand observations keep their original `observed_at`; local cache
evaluation does not refresh it. Native observations become historical after the
hourly interval, hand observations after 15 minutes. Passed resets make current
room unknown while original `observed_windows` remain available as dated
history. Posture lists each enrolled account, its attribution and room; absent
burn stays null rather than becoming zero or a cold band. Once named account
evidence exists, pooled history is not another allowance in the family sum.
The App's desktop Usage group and phone Context use the same normalized evidence.

This cadence is an operator-configured interval, not vendor policy
([ap:QCMBFC], [ap:RE9YZV]). The November 11 forum answer listed quota polling among
several behaviours that “need checking” under docs; the November 23 answer called
wrapped read-only commands “not supported”. Those authors were not staff-flagged,
and both answers precede the December 1 official FAQ rewrite permitting the
unmodified CLI from another harness. Exact quotations and source distinctions:
[ap:V1A2ZX]. One active account at a time is a local rule, not vendor guidance text

### Pooled token diagnostic and hand fallback

The separate host-history fallback is labelled **estimated**. Without a manual
calibration, the provisional Ultra $200 allowances are $330 API value per five hours
and $1,139 weekly, with $3 fresh input,
$0.15 cache read and $15 output per million tokens ([ap:XFNFQR]). First-use anchors
are reconstructed from retained completed calls and reset times are assumed, not
reported by Google. Existing posture pacing and worst-window weighting are unchanged.
Account identity is unknown: outside-host use can make the estimate read low;
manual switches pool accounts and can make it read high. Native compaction
records are not counted as planner calls; their debit is not calibrated. Errored
`PLANNER_RESPONSE` / `MODEL` invocations on known Neon models with valid token
counts count as completed debits (erring high rather than toward free room), and
tokenless `ERROR_MESSAGE` / `SYSTEM` records are admitted; token-bearing
`ERROR_MESSAGE` rows and every other unknown status, model or row type stay
unknown. Missing
history, unreadable files, malformed complete records or conflicting counts yield
unknown, never cold or an old number relabelled fresh. An unfinished trailing line,
or a call stamped within 300 seconds after the reading's clock (such as one
completing during a live posture run), is pending and excluded until the next read;
timestamps further in the future still yield unknown. The native transcript format is undocumented, so format changes
must fail visibly. A sanctioned account quota fraction, reset and matching token
interval would replace these provisional allowances and anchors. Details and the
later audit handoff: [ap:NVRZK6].

Import a reading taken **by hand** with
`oc.sh usage_neon --import-reading /absolute/reading.json [--json]`. This command
only reads the supplied local file and known token history; it never runs
`agy usage`, and no schedule or poller is enrolled. The input names the Gemini
Models bucket, remaining fractions, exact resets, time taken and taker:

For an enrolled named account, use
`bash scripts/oc.sh usage_neon --account neon:home --import-reading /absolute/reading.json --json`.
This preserves an independent hand observation rather than fitting it against
pooled history. A full remaining fraction is valid for a named observation.

```json
{
  "bucket": "Gemini Models",
  "taken_at": "2026-12-05T13:50:23Z",
  "taken_by": "Manager-Session-362, by hand for Dan",
  "source_record": "[ap:VTIDRM]",
  "windows": {
    "weekly": {"remaining_fraction": 0.97424, "resets_at": "2026-12-11T15:53:06Z"},
    "5h": {"remaining_fraction": 0.93150, "resets_at": "2026-12-05T14:44:07Z"}
  }
}
```

The saved private `api-key-usage/neon-manual-calibration.json` records a one-point
fit: known API value in each reported window divided by that window's used
fraction. It replaces the provisional allowances and uses the reported resets.
Weekly cadence or first observed use after those resets is labelled inferred,
not another exact reading. The manual fraction keeps its original clock and is
marked stale after 15 minutes; the current local estimate is never represented
as a freshly read Google fraction. Outside-host traffic makes the fitted
allowance read low, manual switches can mix accounts, and missing call-completion
clocks limit membership at the observation boundary. The separate unused Claude
and GPT bucket is not imported. The first anchor and its limits: [ap:VTIDRM].

`oc.sh neon_statusline` is an unused passive recorder for the documented native
`statusLine` stdin payload. It atomically writes only quota bucket fields,
email, plan tier and callback receipt metadata to
`~/.local/state/opencode-companion/neon-statusline.json` (private permissions);
malformed callbacks write an explicit unknown snapshot. It emits no display text
and performs no native command, provider request or credential read. The receipt
clock is separate from `provider_observed_at`, which remains unknown because the
documented payload supplies no provider observation timestamp. This command does
not install itself. The gated headless proof found that it did not fire, and its
native settings entry was removed. It is not a working source and this build
does not revive it; deferred retirement remains on [ap:6Q8CDF].

All three are quiet on success; `journalctl --user -u usage-db-sample -u usage-db-build -u usage-db-backup`
shows their runs. The meter readings exist only here, and old calls cannot be
rebuilt once their sessions are trimmed, so the backup matters. `usage_db backup`
takes an online, consistent copy through SQLite's backup API (never a raw copy of
the live file), gzips it into the Manager Library's `usage-db/` folder
(`library_dir` from the History settings: `E:\__daniel347x\__Files\ManagerLibrary\usage-db`,
the folder Dan backs up), and keeps the newest 14 days plus the first copy of
each month. `--dest` and `--keep-days` override them. The WSL backup also copies it
every 6 hours into `E:\WSL-Backup\` (group E): `oc.sh backup restore E --from SNAPSHOT --in-place`
refuses while these timers run, moves the live files aside and checks the copy
([`backup.md`](backup.md) § *Restore*); the `build --since` step below applies to it too.
To restore a daily copy by hand, stop the timers, move the live database aside (never
delete it: it may hold calls the copy lacks), unpack the copy and check it:

```bash
bash scripts/oc.sh usage_db timers --uninstall
D=~/.local/state/opencode-companion
mkdir -p "$D/usage-db-aside"
mv "$D"/usage.sqlite "$D"/usage.sqlite-wal "$D"/usage.sqlite-shm "$D/usage-db-aside/" 2>/dev/null
gunzip -c /mnt/e/__daniel347x/__Files/ManagerLibrary/usage-db/usage-YYYY-MM-DD.sqlite.gz > "$D/usage.sqlite"
python3 -c 'import sqlite3,sys; print(sqlite3.connect(sys.argv[1]).execute("PRAGMA quick_check").fetchone()[0])' "$D/usage.sqlite"   # must print ok
bash scripts/oc.sh usage_db timers --install
bash scripts/oc.sh usage_db build --since 13h   # reach back to the copy's time
```

A restored copy lacks only what came after its date. The timer's build looks
back only 2 hours, so run one build whose `--since` reaches back to the copy's
time (a 04:30 copy restored at 16:15 needs about `13h`); it reloads the calls
whose sessions still exist. Calls whose sessions are gone stay missing.

### Missing meter coverage

After each committed build, `oc.sh meter_check --notify` compares the last 14 days of
calls with the existing subscription registry. `oc.sh meter_check --json` reads
the same report without sending anything; exit 1 means a gap or uncertainty,
exit 2 a failed check. The check opens the ledger read-only and changes no prices,
allowances, accounts or allocator decisions.

A real reader covers its account without requiring per-call dollar prices. A ledger
covers only its configured providers, models with a limit (or `"*"`) and priced calls.
Findings distinguish missing allowances, recorded usage without a price, unknown
usage (often a failed call), absent routes, unmatched billing identities, disabled
meters and ambiguous account attribution. A call whose step is still open at its
source (no finish, completion or error yet: OpenCode writes a step's usage when it
closes) is none of these; the next build reads its usage. One left open longer than
a day has lost its process mid-step and is counted again. Credential references
reuse the billing hook's mapping; the active login is never used to guess an old
call's account.
Provider-wide ledgers ignore billing identity, exactly as their existing meter does.
A singleton reader with an unlabelled call proves route coverage only. This is a
check of declared coverage, not of live reader health, correct prices or outside use.

New findings are batched through the existing Manager-on-duty steer route: the
covering inbox agent, otherwise the current primary. No new timer or service is
needed. Growth means new calls since the last notice reach `max(100, previous
notice's call count)`, or new priced dollars reach `max($5, previous notice's
priced dollars)`; rolling counts shrinking do not reset that growth clock.
Resolved findings rearm if they return. Counts of different gap kinds can overlap.

The small outbox is `~/.local/state/opencode-companion/meter-check.json` (a
database-specific filename for a nondefault ledger; `--state PATH` overrides it).
It retains the last notice and exact native delivery receipt. Unsent notices
retry at the next build. A lost send reply is reconciled by its native message
ID, never blindly resent. `sending` or `confirmation outstanding` means that
confirmation is still outstanding; an uncertain old batch does not block new
findings. The ordinary CLI reports it. A broken registry or incomplete native
discovery is an explicit finding, never an apparently clean empty account list.

## Query it later

`programs`, `sessions`, `calls`, `turns`, `tool_calls`, `quota_readings`, `prices` and `refusals` are ordinary tables.
`call_details` joins calls to their program, seat role, socket and session metadata;
`refusal_details` joins refusals to the same. Clocks are UTC epoch seconds; durations are
milliseconds. The `builds` table keeps compact extraction receipts. Unknown fields remain SQL
`NULL`.

```bash
bash scripts/oc.sh usage_db query --file /absolute/question.sql
bash scripts/oc.sh usage_db query 'SELECT program_root, seat_role, model, thinking_level, count(*) AS trips, sum(cache_read) AS cache_read FROM call_details GROUP BY 1,2,3,4 ORDER BY cache_read DESC'
bash scripts/oc.sh usage_db query 'SELECT session_id, max(timestamp) AS latest, max(context_tokens) AS largest_context, count(*) AS trips FROM calls WHERE timestamp >= unixepoch()-3000 GROUP BY session_id'
```

The query command runs SQL against this independent ledger, not a source store.
Direct SQLite access is also available for new questions and analysis. Reports support program, role, provider, model substring,
thinking level and billing-account filters, `--json`, and `--output PATH`.

## Turns, tool calls and launch stamps

The launch-stamp program ([ap:WAMFAU], contract [ap:CLOD2S]) keeps what each session is and what woke it
(`scripts/usage_db_turns.py`):

- **`sessions.stamp_*`** (`stamp_v`, `stamp_row`, `stamp_row_by`, `stamp_launcher`, `stamp_program`,
  `stamp_socket`): the launch stamp from the host record's labels or OpenCode's session metadata
  (`oc_stamp.read_launch_stamp`); NULL for a session launched before stamping.
- **`calls.model_start` / `model_end`**: each round trip's request start and stream end (Claude from the
  host's call-timing sidecar; OpenCode created and streamed). `calls.timestamp` is unchanged.
- **`turns`**, one row per input a session received: `kind` (`launch`, `follow-up`, `steer`, `relay`,
  `question`, `recovery`, `restart`, `quota`, `human`, `notice`, else `unknown`) with `kind_source`
  (`stamp` · `receipt` · `runtime` · `wording`), `sender`, `sender_kind`, `absorbed` (`first` · `mid-turn` ·
  `after-turn`), `leg` with `leg_source` and, in a stamped session, `leg_check` (`agree` · `stamp-only` ·
  `wording-only`). Legs are `calls.segment_id`'s, united with stamped starts, so never fewer.
- **`tool_calls`**, one row per tool call: the whole input as JSON (a shell command whole; another string
  value over 8,000 characters keeps its head and tail), `started_at` / `ended_at`, `background`, `run_id`,
  `notice_at` (its completion notice), `class` with the rules that classed it (`class_rules`, tt0.5 today:
  tt0.4's classes with `waiting` split into `waiting_agent`, idle, and a process wait classed by the work its
  own text names, else `waiting_process`; vendored as `scripts/usage_db_tooltime_tt05.yaml`, tt0.4 beside it), `waits_on_kind` / `waits_on` (what a wait waits on,
  only as the command names it: `session` id or socket, `pid`, a polled `path`, `tmux` target, ssh `host`;
  NULL otherwise), `edited_paths`, `exit_status`, `exit_code`, and `call_row` (the `calls.id` that issued it).

Every row's `source` says where it came from (`live`, `original`, `history`). Each build rebuilds the rows
of every session whose live source changed (`turns_ingest_state` keeps the signature); a source older than
the window waits for the one-time backfill, run in the background:

```bash
bash scripts/oc.sh usage_db backfill --json   # live sources, then full originals, then History; idempotent
```

Unknown values are stored as given and counted in the build receipt's `turns.warnings`.

**Past and future rows in one query.** `session_rows_read` holds the taxonomy's reading of past sessions
(codebook `t3`: every `session_rows_t3` column as `t3_‹name›`, plus `code`, its family · sub-row in
`oc_stamp`'s `FAMILY.sub` form, with `code_basis` `exact` · `family` · `unmapped`). It is imported once,
idempotently, and never touches a launch stamp:

```bash
bash scripts/oc.sh usage_db import_rows --from /path/to/taxonomy/out/taxonomy.sqlite --json
```

The view **`session_rows`** gives every session's row: `row_code` is the launch stamp's row when there is one,
else the read row, and `row_source` says which (`stamp` · `read` · NULL); the stamp and read columns stand
beside it.

**Swapping the tool-time rules** (tt0.5 after tt0.4): vendor the new file beside the old one, add it to
`TOOLTIME_RULES` in `scripts/usage_db_turns.py` and point `TT_VERSION` at it (the one place). A class is a
pure function of a row's stored tool name and input, so no schema changes: each build re-derives up to
20,000 stored rows after a swap, or `oc.sh usage_db reclass` does all at once. `waits_on` is derived the same
way under its own `WAITS_VERSION`; bumping it re-derives every stored row. History's copy
keeps the class it was archived with; the ledger re-classes it on load.

## Refusals

`refusals` is one row per refusal event: a pool saying no — a used-up window, a concurrency cap
nobody published, a risk control, a full cell — with the time, provider, pool account, route,
HTTP status, the provider's own code (`provider_code`), a `kind` (`window_used_up`,
`concurrency`, `risk_control`, `capacity`, `auth`, `claude_guard`, `other`), the session, the
proxy's retry evidence (`retried`, `retry_attempts`, `retry_wait_s`) and `seat_failed`. The
build loads it from three sources, each with its own cursor:

- the payload proxy's request log (`--proxy-log`, `requests.jsonl` and its one rotated copy):
  every 429/402/401/403 on any route and every body-read refusal on the kimi, zai and go routes,
  whether the proxy recovered by retrying or passed the refusal through (its final attempt's
  first refusal status is the row's). Its lines carry the body's own code or typed marker in
  `refusal_code` from the proxy build that logs it; earlier lines keep the coarse kind only.
- OpenCode's stored error parts (the errors behind `calls.error_code`): the refusals that
  reached OpenCode, with the provider's code read from the stored response body. Transport
  failures, aborts, invalid requests and plain 5xx are not refusals.
- `oc_backend.quota_guard`'s journal (`--guard-journal`,
  `~/.local/state/opencode-companion/seat-refusals.jsonl`): a Claude launch refused for Max
  quota (exit 6) or the seat cap (exit 7), one `claude_guard` row with the captured account.
  Launches the guard refused before the journal existed are gone: the guard printed and left no
  trace.

A refusal two sources saw is one row (matched by session, provider and ten seconds): the
second source folds in, keeping the proxy's retry evidence and the error part's code.
`seat_failed` is re-derived on every build: 1 when the session made no further call (a call
within five seconds of the refusal is the refused call itself), 0 when it did, NULL when the
session is unknown to the retained sources — it is derived from retained calls, not logged.
Kinds follow the provider's own code where one is known (the CAST's stop signs included);
a refusal the sources cannot classify further is `other`, never a guess. `report` prints a
refusals section by pool, kind and UTC hour (the last 24 hours in Markdown, all in JSON);
`query` reads the table like any other.

### ChatGPT work login evidence

`bash scripts/oc.sh chatgpt_accounts status --json` adds `login_evidence` beside
the existing catalog verdict. The catalog still does not probe a login and its
fields and exit status are unchanged. The new block is passive and local: it
does not check quota, refresh a grant, make a provider request, or select a login.
Codex still supplies the meter; even a fresh Codex reading does not prove this
OpenCode login. The OpenCode grant's usability at the meter was not established.

The block's `state` is `available` after an evidence aware build, or `unavailable`
if the projection is missing or cannot be read. `through` is the newest
completed build's exclusive input cutoff, not the clock of a provider observation
or a guarantee that every source has arrived. `mapping` is `configured`,
`missing`, or `invalid`. `accounts` contains the configured labels when known.
`active` is the public selector match, or `null` when unknown; it is not proof.
An account is `unknown` without a usable build and current exact saved OAuth
row, `unverified` with that row but no qualifying success, `recent_success`
within 24 hours of qualifying work, and `stale` at or after 24 hours. A new
credential ID does not inherit evidence when the operator reuses a label.
The sources do not expose a grant revision within a single saved row.

Each observation has a UTC `at` timestamp and whole `age_seconds` as of the
status read, plus its `source`, `category`, and a supported model name or `null`.
`last_success` is dated to the native assistant completion, with positive native
usage and a `stop` or `tool-calls` finish without an error. Its source,
`opencode_completion_with_billing_sample`, means there was one usable OAuth
sample for the same session and model in the step's billing window, within
five seconds of its start, with no observed overlap or nearby unsettled earlier
step in that session. Duplicate samples do not add proof. A competing attempt can invalidate
a provisional success on a later build. The sample is a read of the active
connection, not the credential captured by the request. A hidden selection
change or missing hook record can limit its reliability. Use this as dated
evidence of work, not a current health guarantee or sign-in deadline.

`unattributed_failures` holds the latest observed OpenAI assistant error per
recognized category. Its source, `opencode_native`, dates it to the assistant
failure, not a nearby proxy record. Explicit grant, auth and entitlement
rejections use known codes from the structured provider response, not a status
alone. `http_401` and `http_403` mean no stronger recognized evidence. `quota`,
`cancelled`, and `transport` do not identify a bad login.
`authorization_without_http` is the native auth type with no HTTP status,
consistent with a refresh failure but not unique to it.
`unscoped_authorization` is the latest corresponding failed execution with no
provider or model on its native record (`opencode_execution`); a refresh can
fail before any assistant step exists. This record is not necessarily ChatGPT
and can also reflect the terminal outcome of an already reported step.
Missing or empty fields mean nothing was observed from that source, not that
nothing failed. Proxy only errors remain in the separate refusal ledger.

`last_confirmed_auth_failure` and `warning` are reserved for exact saved row
evidence. A named warning requires a confirmed auth or grant failure bound to
that exact row, younger than 24 hours, and strictly newer than its last
qualifying success if there is one. A later success clears it; an older failure
is history. The current sources cannot supply that binding, so these fields are
always `null` and `false`. Do not use unattributed errors to flash an account.

Status uses indexed lookups in the existing local ledger; it does not rescan
calls or change schema. It may be roughly one 15 minute build interval plus
build time behind durable source data. The cutoff age exposes longer gaps;
missing, late, or pruned native rows and hook lines can delay or omit evidence.
Repeated builds do not change the date of a completion or failure. A later pane
should keep the work login and meter warnings separate. For renewal, the private OpenCode
browser callback needs the PC; the separate Codex login can use its supported
phone flow. Neither flow is part of status.

Synthetic `login_evidence` example (only the added field's value):

```json
{
  "state": "available",
  "mapping": "configured",
  "through": {"at": "2026-11-06T21:20:30.000Z", "age_seconds": 30},
  "accounts": [
    {"label": "personal", "active": false, "state": "unverified", "last_success": null,
     "last_confirmed_auth_failure": null, "warning": false},
    {"label": "work", "active": true, "state": "recent_success",
     "last_success": {"at": "2026-11-06T21:20:02.200Z", "age_seconds": 57, "category": "success",
                      "model": "gpt-6.2-sol", "source": "opencode_completion_with_billing_sample"},
     "last_confirmed_auth_failure": null, "warning": false}
  ],
  "unattributed_failures": [],
  "unscoped_authorization": null
}
```

## Counting and rates

- **One round trip** is one native OpenCode logical response, or one native
  Claude provider message id. Parallel tools attach to that response as a count
  and names; they do not each reread the cache. Exact OpenCode fork-copy ids are
  excluded. Claude reuses `oc_claude_usage`'s fork boundary and maximum-counter
  merge rules, so copied base history stays with the base.
- OpenCode buckets are disjoint: fresh input, cache read, cache write, visible
  output and reasoning. Context size is fresh plus read plus write at that call.
  Native Claude reports output **including thinking** but no reasoning-token
  split; its reasoning column remains unknown and is never added twice.
- **Clocks of an OpenCode call:** `timestamp` is the request start;
  `first_output_ms` the time to its first output (the first reasoning, tool or
  text item's stored start, as `telemetry --phases` measures it; NULL when that
  item has no start, usually text); `streamed_duration_ms` the end of the
  provider stream; `duration_ms` the step's completion, after its tools.
- **Clocks of a native Claude call** come from the Claude host's call-timing
  log (`claude-headless/call-timings/<UTC date>.jsonl` beside `host.sqlite3`,
  one line per primary call at its `message_stop`, matched by provider message
  id; [host doc](claude-headless-host.md#call-timings-for-the-usage-ledger)).
  They count from the host's arrival of the CLI's `requesting` frame, else
  `message_start` less the CLI's own `ttft_ms`: `first_output_ms` to the first
  content block, `streamed_duration_ms` to `message_stop`, and `duration_ms`
  the same, since tools run between calls. `timestamp` stays the transcript's
  time for the response, not the request start. Calls before the host carried
  the log, native Agent subagents' calls and calls the host read late (after a
  restart or a storage rewind) stay NULL.
- Rows loaded before a column existed stay NULL until a build reaches their
  still-retained source. Any rate built on the clocks excludes NULLs.
- Missing usage is not a zero-token success. Failed/refused native responses
  retain their error code. Internal retry attempts without separately persisted
  usage cannot be recovered as distinct calls. Retained native sources do not
  cover every direct diagnostic API call, Refine call or external client. The
  OpenAI tap supplements usage-bearing direct responses absent from native
  sessions; unavailable program ownership stays in a separate unattributed
  group. These responses can have unknown tool names or thinking level.
- Session ownership reuses Meta's ownership ladder (`engine/meta/rules.py`:
  `ViewEntries` / `RunningOwners`, and `session_of`, the shared native host
  projection) and its title role parsers. Metadata and title evidence,
  conflicts and unknown roles remain visible. Manager conversations, native
  children, Manager-direct jobs and helpers are included. A seat labelled
  `pre_pass`, or forked by other (non-quick) seats with no role of its own, is
  `pre-pass / base`, whatever role its dispatch named; a fork whose socket names
  no role is `pre-pass fork` (`fork_parent` names its base). A Manager's quick
  forks are `fork / forklift`, whatever their task words. The standing agents
  are `allocator` and `inbox agent`, by their launch row (`MGR_TOOL.allocator`,
  `MGR_TOOL.inbox`), else their `Allocator-NNN` / `Inbox-NNN` name, not
  `quick worker`. A title's role word
  counts in the launcher's own role slot (`… ▸ kind · [ap:S] · ROLE · detail`)
  before the rest of the title; `QUICK` or `WORKER` in that slot means the
  socket named no role, and a quick job's free-text title never names one, so a
  task word such as "recon" does not make a session a RECON. `oc_seat` fills the
  slot from the socket's dispatch, else from the role manual the socket cites.
- **Seat hours** sum each observed leg's first-to-last call span, including
  waits and idle gaps, plus its recorded final call duration. They are neither
  busy-only hours nor CPU time. A single call without a duration has no rate.
  Reports also give trips per whole observation-window hour. Context-growth
  bins and the last 50 minutes' callers are included in JSON.

## Speed: tokens a second

`oc.sh usage_db speed` reports **effective tokens a second**: output plus reasoning
tokens over stream time after the first output, `(output + reasoning) * 1000 /
(streamed_duration_ms - first_output_ms)` summed over the window's calls (a NULL
`first_output_ms` streams from the request start). Calls whose rows carry no
stream timing (native Claude today) are excluded from every rate and counted.

```bash
bash scripts/oc.sh usage_db speed --since 14d
bash scripts/oc.sh usage_db speed --since 14d --running --json
```

The default view is provider × model × thinking level × context band (under 100K,
100–250K, over 250K context tokens; unknown when not recorded): calls, tokens a
second, the median and 90th-percentile wait to first output, and calls per seat
hour. `--by-hour` also splits by three-hour blocks in America/New_York local
time, weekday against weekend, so a fast variant can be compared with its
ordinary twin by time of day. Sol and Sol Fast are told apart by model id
(`gpt-6.1-sol`, `gpt-6.1-sol-fast`); `service_tier` does not distinguish them.
`--running` lists every session with a call in the window's last hour — program,
seat role, agent, context band, that hour's tokens a second and wait, minutes
since its last call, and its speed against the median **per-call** tokens a
second of its model and context band over the window, flagged `slow_today` under
half of it. Sessions without timing (native Claude today) show calls and idle
minutes only.
### The seat rate table

`usage_db rates` defaults to 14 days and groups sessions by agent, seat role and
context band: under 150K, 150–300K, or over 300K, assigned by the session's
median call context. It shows session p25 / median / p75 costs per seat-hour and
per busy hour. Busy hours are the union of call-in-flight intervals, marked as
a lower bound when some durations are missing; busy-hour cost distributions use
complete-duration sessions and both cost columns show their session n. Calls
without recorded clocks (including older native Claude rows) have unknown busy
rates and relative speed rather than zero. Token and call rates are totals per
seat-hour. Relative speed is the
agent's median `(output + reasoning) / (stream end - first output)` divided by
the median of the known agent medians in that seat role, or 1.0 when unknown;
a missing first-output clock times the stream from its request start.

GLM uses the exact per-call plan credits; OpenCode Go uses its list-price dollar
proxy and OpenRouter its recorded source charge. Claude, ChatGPT, Kimi and Grok
use the report's general weekly/monthly meter fit for each call's known account,
with interval counts and RMSE beside the row. A session with any priced call
that cannot be converted stays out of the point-cost distribution. With no
fitted sessions a row shows API-proxy dollars only; those rows are omitted from
`--json`, which is exactly the solver's pool-unit `rates` list and never mixes
API dollars into a point rate (`--json --detail` prints the whole report, rows
with their seat hours, for `oc.sh allocator pools`). Unknown agents, seats and median contexts are
reported as coverage, not guessed.

The Markdown adds a separate Conductor table for calls since the 2026-11-10
preload rewrite, for rows with at least three sessions. Thinking-level and
context-band comparisons remain observational cohort effects, not causes.

## Pace: line, burn and projection per window

`oc.sh usage_db pace [--aim PERCENT] [--json]` prints one row per window and balance
with readings: the meter's current percent, the pace that lands the window on the
aim (95% of the allotment by default, from `defaults.landing_aim` in
`config/allocator-providers.json`, shared with the allocator), the burn over the last 1, 6 and 24 hours,
where each burn lands at the reset, and a state — `cold` (projection under 70),
`on_line`, `hot` (projection over 95, or the one-hour burn above twice the line)
or `dry` (at 95 or above). The burn is reset-aware: a reading that falls, a reset
anchor that moves or expires, or a banked reset consumed starts a new period, and
a period younger than a lookback reports the interval its rate was measured over
(whole-point meters included). Every row also carries the pool's peak clock.

The same pace travels in `oc.sh usage`: every window of every account in the
normalized readings (`subscriptions.accounts[].windows[].pace`, and `balance.pace`
for OpenRouter's dollars a day over the last 1 and 7 days) gains `burn_per_hour`,
`hours_left`, `line_per_hour`, `projected_percent_at_reset`, `state` and
`estimated`; each reading gains `peak` (`{now, next_start, next_end, multiplier}`
for z.ai's and OpenCode Go's DeepSeek clocks, from the one peak table in
`config/allocator-providers.json`, `null` otherwise). A meter that cannot be read
(Grok's goes stale while Grok sits idle) gets `pace.estimated: true` and an
estimate from our own calls since its last good reading, at about 15.6M tokens a
point. Ledger-derived windows also keep `pace.estimated: true`: a current call
database does not turn an estimate into a provider meter. Pace fields are additive:
`null` when the database is missing, and a reading never fails for lack of pace.
`OC_USAGE_PACE=0` omits them.

Repeated pace reads on the Tokens worker's open connection reuse the same quota
series in memory until the database changes. Sliding clocks and historical cuts
still recompute their exact projections from those readings; no new cache file,
table or sampler is involved. One-shot readers and connections that write keep
ordinary SQL reads.

## Prices and targeting

GLM plan rates are credits per 10,000 tokens: plain GLM-5.3 uses 6.9 fresh,
1.7 cached and 24 completion; Flash uses 2.3, 0.56 and 8. Reasoning is charged
once as completion. Weekday 14:00–18:00 in `Asia/Singapore` is peak; all other
times cost half. These are the published rates reconciled in [ap:JJS65Y].
The weekly Max allowance is 140,000 credits.

Flash targets **reprice an observed role/model/level cohort at Flash rates**.
The arithmetic is exact for those tokens and that cadence, not a claim that
Flash works at another model's speed or produces identical work. The report says
which source model was observed. A fractional parallel-seat result is a duty
cycle, not a restriction. Choose the actual weekly hours with `--hours-per-week`;
the default is 168. Peak and off-peak are separate counterfactuals, not a promised
schedule. Thinking-level cohorts are observational, not controlled comparisons.

Other providers' public token-class list prices are stored as **dollar proxies**,
not subscription bills. Catalog prices come from the local OpenCode model catalog;
a `LIST_PRICES` row in `scripts/usage_db_prices.py` (GPT-6.2 Sol/Astra, Kimi, Go DeepSeek, exact
OpenRouter DeepSeek `-1017`, and Claude Haiku/Sonnet 5.5 today) wins over it, which is where a new subscription's published prices go when the
catalog lacks the model or prices the plan route at $0 (docs/subscription-providers.md).
OpenCode Go's DeepSeek calls made in DeepSeek's peak (01:00–04:00 and 06:00–10:00 UTC on
weekdays) are priced at double the stored off-peak row.
They also drive the registry's `ledger` estimate for plans with no usage endpoint;
the quota sampler never stores a ledger reading as a meter reading. The proxy omits the API
long-context surcharge for older subscription comparisons. GPT-6.2 API-equivalent prices include the published
long-context schedule; that does not assert a subscription surcharge. Claude's default cache-write
TTL price may understate a one-hour write; older GPT priority uses the supplied 2.5×
subscription-use approximation. GPT-6.2 Fast uses the published 2× API multiplier, not a measured subscription
multiplier. Neither assumption is a fitted quota formula.
These proxies are not invoices: `source_cost_usd` retains the charge recorded by
OpenCode, and OpenRouter seat rates use that charge. An advertised model listing
can differ from the endpoint that served the call. Catalog `prices.observed_at`
is the local seed time, not a fresh vendor verification; reviewed overrides name
their review date in `source`.

GPT-6.2 Standard API USD per million tokens, from [OpenAI pricing](https://developers.openai.com/api/docs/pricing)
(reviewed 2026-11-19):

| Model | Input ≤272K | Cached input ≤272K | Output ≤272K | Input >272K | Cached input >272K | Output >272K |
|---|---:|---:|---:|---:|---:|---:|
| GPT-6.2 Sol | 2 | 0.10 | 10 | 4 | 0.20 | 15 |
| GPT-6.2 Astra | 8 | 0.40 | 40 | 16 | 0.80 | 60 |

Thirty-minute cache writes cost $2.50 / $5 for Sol and $10 / $20 for Astra, short / long; 12-hour writes cost twice
those rates. Fast API doubles every rate. Current GPT-6.1 Sol prices match 6.2 Sol, including cache reads;
the $0.20 / $0.40 cache comparison is GPT-6 Sol, not GPT-6.1 Sol. The allocator bootstrap carries both schedules
and applies them to observed short/long token mixes; new-model point estimates remain unmeasured priors.

## Meter calibration

Quota readings keep their source, account, observation clock, sample clock,
age, reset, units and original normalized window. Builds import retained meter
receipts and known sourced manual points, then append a fresh snapshot. Repeated
underlying observations are not treated as independent samples.

The report pairs increasing readings inside one reset period with attributable
call traffic, then fits a **single slope through the origin against the fixed
public-price proxy**. It reports intervals and residual error. It does not pretend
that correlated fresh/cache/output traffic independently identifies every token
weight. Declining/reset intervals and Kimi's rolling five-hour expiry are explicit
non-calibration cases. Monthly Kimi readings can support a non-rolling fit.

OpenCode keeps no credential on its message rows. For `openai`, `xai`,
`opencode-go` and `openrouter` the `billing-identity.ts` plugin records, on each
request, the credential ID active for that integration (never a value, label or
email) in `~/.local/state/opencode-companion/billing-identity/‹UTC day›.jsonl`
(30 days kept). Each build gives a call the record of its own step: same
session, the latest request at or before the step's start and after the
session's previous step (OpenCode stamps the start after the hook, again on a
retry). `billing_account` is the credential's registry label without its
provider (`personal`, `work`, `main`, `go`, as quota readings store it), the
credential ID when no registry account names it (the metered xAI key), or
`env:‹NAME›`; `billing_evidence` names the credential and registry account. A
written account is never rewritten. Calls before the plugin was active, or
without a record, stay unknown; today's selected account is never assigned
backwards. Native Claude's ledger and `oc.sh claude_usage --confirmed-only`
count both the stored monthly Max login and the host's admitted annual OAuth
for an enrolled account. The annual CLI need not name the plan: the host
records the account, captured credential revision, first-party no-key preflight
and accepted native initialization. A resumed conversation's earlier calls
can retain their own account and epoch via the old launch snapshot and native
initialization, not the new generation's login. Meter reads still use the
monthly login when available. Option B recovery evidence: [ap:5HKPZ7].
Unknown account traffic prevents an account fit rather than silently
mixing pools. GLM and Kimi's single Coding Plan routes identify their own `main` pool.

Monthly meter budgets are prorated to a week using a 30.4375-day average month;
a report never spends the whole monthly pool every week. Continuous GLM calendar
weeks also have a mixed-price figure in JSON: 20 peak hours and 148 off-peak hours
in Singapore. Neither arithmetic supplies an assumption about Dan's work schedule.

For useful Claude/GPT/Kimi fits, collect a reading about every five minutes for
hours across varied workloads. Whole-point rounding, stale meters, outside
client traffic and missing account provenance limit precision. `usage_db sample`
is a one-shot building block; no timer or cron entry is installed by this command.

## Phase and activity

Every build stamps the calls it loaded. `usage_db phases` restamps every loaded
call (or a `--since` window). A normal run is quiet.

`calls.phase` is the job phase already reached. It only moves forward: once a
segment is in phase 3, a later read is still phase 3. `calls.phase_n` is 1–4,
the same position in every role that has a reading, so phase 2 can be compared
across roles. `calls.activity` is what that call did (source read, edit,
Workflowy read, test, report writing, helper, prose, …). `calls.segment_id` is
`session_id#n`; a follow-up job in the same session is its own segment.

For implementer phases, a valid launch row (`IMPL` or a registered `IMPL.*`)
wins over `sessions.seat_role`, including for quick workers and forks. Only
unstamped sessions fall back to the legacy implementer role. Other phase
families still use `seat_role`. Where no boundary is found, calls stay in
the last phase reached; sessions without a phase reading keep NULL.

| Role | 1 | 2 | 3 | 4 |
|---|---|---|---|---|
| implementer | loading | recon (first source read) | implementation (first edit) | finalization (first own-socket write after the last edit) |
| findings auditor, adjudicator | loading | reading the target | judging | verdict |
| RECON, pre-pass / base, spec author, prompt author, pre-pass fork | loading | reading | writing | report |
| Conductor | loading | active (first ACT) | wrap-up | post-handoff |
| helper, Manager, and every other role | activity only | | | |

Implementer boundaries are telemetry's own. Reads of source and edits of
source or docs count in a Git checkout or worktree just as in a primary
checkout. The classifier uses recorded working directories, literal `cd`,
the session's Git commands or named socket worktree, standard worktree paths,
and a `.git` file or directory on disk. It does not treat entire scratch areas
as repositories; checkout-local scratch and test receipts stay excluded.
For the other readings, phase 2
starts at the first source, doc or Workflowy read that is not the worker's own
socket; phase 3 at the first non-report write; phase 4 at the first report after
that write, or at the first report if there is no other write. An opaque command
is not used as a read boundary.

A Conductor's loading ends at its first ACT: a Workflowy mutation (except a note
edit of its own program root), a launch (`oc_seat` / `oc_self_resume` /
`oc_map_refresh` / `oc.sh launch|quick|seal`), a steer or ask, or a git
commit, push, merge, rebase or cherry-pick. `--help` and `--dry-run` are not
acts. With no ACT, loading ends at the first end-of-turn call; with neither,
the whole session stays loading and `sessions.phase_flag` is `loading_unfinished`.
Wrap-up starts at the first later read of [ap:USCX03], capture tagged
`prog-report--expand`, or a closing command: `oc_self_resume.sh`, `oc.sh handoff`
or direct `oc_handoff.py`. Post-handoff is every call after
the end of that turn. `sessions.loaded_context` is the context at the boundary
call and `sessions.act_kind` is which rule fired, so a later query can multiply
the loaded context by the calls that carry it.

```sql
SELECT phase_n, phase, count(*) AS calls, sum(cache_read) AS cache_read
FROM call_details WHERE seat_role='implementer'
GROUP BY phase_n, phase ORDER BY phase_n;

SELECT phase_n, phase, count(*) AS calls, sum(cache_read) AS cache_read
FROM call_details WHERE seat_role='findings auditor'
GROUP BY phase_n, phase ORDER BY phase_n;

SELECT segment_id, phase, activity, count(*) AS calls, sum(cache_read) AS cache_read
FROM calls WHERE session_id='ses_…'
GROUP BY 1, 2, 3 ORDER BY 1, min(timestamp);

SELECT s.id, s.act_kind, s.loaded_context,
       sum(c.phase='loading') AS loading_calls,
       s.loaded_context * sum(c.phase!='loading') AS carried
FROM sessions s JOIN calls c ON c.session_id=s.id
WHERE s.seat_role='Conductor' GROUP BY s.id ORDER BY carried DESC;
```

`usage_db report` prints the same cut: calls, cache read, share of that role's
reads, wall hours and context growth per phase. Wall hours are the span of the
phase's calls inside each segment, including gaps, not CPU time.

It also prints **Conductor loading**, and `--json` carries the same fields under
`conductor_loading`. The rows are input tokens (`context_tokens`: fresh + cache
read + cache write) for Conductor sessions that have a `loaded_context`, per
backend and in total. The report's filters apply to the rows and to the three
denominators. Subscription-only input is every call whose provider is not
`openrouter`. The base is the session's first call, even when that call is
outside the window.

| Row | What it counts |
|---|---|
| Loading calls' own | Input of the calls that build the load, from call 0 up to but not including the first ACT. The base is inside this number. |
| Base inside them | Call 0's context (system prompt, tool schemas, ignition) re-sent by each loading call. It would be there with no loading. |
| Load above the base | Loading calls' own input minus that base. The load being read while it is still being built. |
| Base carry | Call 0's context re-sent by every call after loading. Not caused by loading. |
| Loaded-above-base carry | `(loaded context - base)` re-sent by every later call, split into active, wrap-up and post-handoff. The re-reading after the load is built. |
| Growth after loading | What later calls hold beyond the loaded context. Not loading. A call with no recorded context is omitted here and still counted in the carry. |
| Loading, both aspects, above the base | Load above the base, plus the loaded-above-base carry. Its share of Conductor, fleet and subscription-only input is the figure. |
| Re-reads per loaded token | Those two parts, each divided by the loaded tokens counted once per session. How many times one loaded token is sent before the session ends. |

## Lines and components

Each build relabels every session into `session_lines` (`scripts/usage_db_lines.py`, rules `l1`), from the ledger
and each session's line as Meta answers it (`oc_meta.lines`: one batch read of Meta's index; Meta unreadable, none),
so the same ledger and index give the same labels. `usage_db lines` does it by hand and prints what each rule placed
(`--program '[ap:X]'`: that program's lines and components with their first and last round trip; `--dry-run`
computes without storing; `--json`):

```bash
bash scripts/oc.sh usage_db lines
bash scripts/oc.sh usage_db lines --program '[ap:6MU3WV]'
```

- `program_shape`: `quick` (launched as a quick program and still small: at most 6 non-helper workers, or first to
  last call within 12 hours), `full` (a quick program past both bounds too, with `launched_quick` 1), `job`,
  `manager`, `session`, `unattributed`, `none`.
- `line`: a quick program still small, a job or a conversation is one line, the program itself. In a full program
  (a quick one that grew included) the Conductor serves the whole program (`*`); a session whose start stamped its
  line (`--line`, else its socket's title at the start) takes Meta's line for it (a later follow-up's), else that
  stamp; a helper takes its parent's line; a pre-pass base serves the whole program; any other session takes the
  unit its launch title names (`U18`, `W2-U03`) when some non-helper session of the program names that unit alone
  (never in a program launched quick: its titles name other programs' units); several such units give `+`, listed in
  `serves`; else Meta's line (its socket's title); otherwise NULL (unplaced). Each turn row keeps the `socket` and
  `line` its send stamp names, so a session resumed onto another socket keeps where each leg went.
- `kind`: conductor · spec · implementation · audit · remediation · consolidation · authoring · research · prose ·
  sidecar · experiment · manager · helper · other · unknown, from the row (stamp, else read row), else the seat role,
  else a role-less title's Toolkit words; the launcher's `REMEDIATION` marker makes building and auditing remediation.
  A helper takes its parent's kind.
- `component`: the piece its title names, leftmost first (`Chain 1 · r1`, `Fidelity audit 1`, `Audit 2`,
  `Readiness 2`, `FINAL`, `PREFIX`), else for building and support work `Leg 3` or `stage 0`; NULL when none.

Each label keeps its basis (`line_basis`, `kind_basis`, `component_basis`). Units and components are socket-naming
conventions, not structure: a program that names its lines otherwise (`G1`, `line A`, `Step 3`) is placed by Meta's
reading of its sockets' titles, or stamps its lines at each start; the basis says which. Coverage on real programs and the token telemetry pane's data contract: [ap:DX7RTO].
