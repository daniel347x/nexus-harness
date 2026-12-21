# Where the tokens go

> Destination 2 guide reconciled against joined `O4` (`N-5 meter_builds`, `config/usage.json`), `J2` (`f7fca0c0a`), Unit 9 (`U9-P8`/`U9-P11`), Unit 6 (`A3`/`A4`), `H3` (`proxy_exchanges`), and `F4` (`refusals_events`) code at `d2/part2 @ c0d11e6e1`.

`oc.sh usage_db` keeps incremental model-call and tool/turn analytics in `~/.local/state/opencode-companion/usage.sqlite`. It is an accounting store, not the program/session state owner. `oc.sh usage` reads provider meters; `oc.sh room` reads managed state. No amount of recorded token traffic proves that a session is alive, idle or done.

Architecture: [opc-usage-store](architecture/opc-usage-store.md), [provider billing](architecture/opc-provider-billing.md) and [Neon usage](architecture/opc-neon-usage.md). Contracts: Unit 9 [ap:NDZTU4], Unit 6 [ap:HC042L] and Database Design [ap:CQBBJZ].

## Commands

Use `bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh`.

```text
oc.sh usage_db build --since 48h --json
oc.sh usage_db report --since 48h
oc.sh usage_db report --program "[ap:P]" --json
oc.sh usage_db report --role implementer --model MODEL --summary
oc.sh usage_db speed --since 14d --json
oc.sh usage_db rates --since 14d --json
oc.sh usage_db sample
oc.sh usage_db query --file F
oc.sh usage_db timers
oc.sh usage_db backup
oc.sh view --usage --since 6h
```

Reports retain program, role, provider, account, model and thinking-level selection, structured JSON and file output. A report's `--provider` is a stored provider id, not necessarily the meter's short name. `--db PATH` explicitly selects a test or analysis database; there is no ambient store-path override.

The declared ledger schema is `user_version` 9. At coordinated activation, `oc.sh usage_db migrate [--db PATH]` runs the explicit one-shot `usage_db_store.migrate_v9`; `--db PATH` is optional and selects that ledger instead of the default. The migration reopens historical `close_and_gone` rows unless Room records the session as purged, preserving finalized calls and incremental read marks while marking the current generation read through. Older ledgers first take the retained version 8 layout migration. Normal opens check the declared version and do not silently migrate an existing mismatched ledger.

`--since` accepts a duration or a zoned timestamp, with exclusive `--until`. It is not a retention cutoff: after commit, builds call `retire_tap_files` for fully consumed closed-day tap files and `usage_db_horizon.run_daily` for the due daily detail fold and reading / meter-build retention. Counts and coverage remain visible when a price, account or clock is unknown; unknown is SQL NULL, not zero.

## What a build reads

The ledger discovers births through bounded `Room.sessions_born(since, until)` and commits its discovery mark with the newly discovered sessions. Its own `ingest_sessions` then names the unsettled work. A timer gap widens the next birth read; the builder does not scan every native session or a transcript root.

| Source | One reader and facts |
|---|---|
| Claude | `claude_records` at Room's recorded `transcript_path`, including that session's own subagent files. Answer counts use `message.id`; text uses record UUID; tools use `tool_use_id`. |
| OpenCode | `opencode_records.read_usage_delta`, paging the native message route and refreshing open assistant, compaction, shell and tool records. It owns accounting and tool/turn read order together. |
| Neon | `usage_db_neon.py` extracts per-answer counts through pure `agy_records` at the recorded `transcript_full.jsonl` path. |
| ChatGPT login evidence | `usage_db_login.py` reads R11's proxy exchanges and OpenCode's typed `provider.auth` errors. |
| Refusals | `usage_db_refusals.py` reads structured `refusals_events` rows through `Room.refusals`, written by the refusing act (30-day retention). |
| Provider meters | `usage_db_quota.sample` records the provider's own normalized answer and observation clock. |

Each source advances its own read mark only in the transaction that writes the covered rows. Native completion/finality, not a time window or a session title, decides what is final. The exact rules belong to the readers and their locked contract.

Neon planner output includes thinking, so reasoning remains null rather than being charged twice. Checkpoints keep their distinct kind and null model. Per-session and per-program counts remain available; the account a Neon answer billed is `not known`. Its live quota is the separate `agy usage --json` provider read, not a reconstruction from transcript dollars.

Tool analytics retain the native input, own start/end facts, status, background identity, completion notice, edited paths and available exit facts. An unfinished shell/tool remains unfinished in detail until its owner records an end or purge. Metrics can lag until the next build; no elapsed silence fabricates completion.

## Billing and login evidence

The payload proxy writes one R11 `proxy_exchanges` row per forwarded request, recording the session, requested model, account identity actually put on the wire and provider result. Room is its read path. A non-ChatGPT route's `wire_account_id` is null, honestly not recorded; the current selected login never labels an earlier call.

`usage_db_login.py` folds those facts into ChatGPT observations. A typed OpenCode `provider.auth` failure before a request reached the provider reads **credential not known**. Its categories come from the engine's typed fields, not error prose or a nearby success. A meter reading and a successful model request prove different things.

Where the exact response id is available, the OpenAI usage observation joins by that id. An unmatched observation remains unjoined, never assigned by timestamp proximity. Out-of-band title/generate usage without an owned numeric source stays `not known`; it is not inferred by subtracting message totals.

The explicit ChatGPT switch is Unit 6's `oc_chatgpt_accounts.use_account` (three-step observational preflight, activation POST and live `GET /api/integration` readback — `switched_not_verified`, with no synthetic verification turn under `[ap:95BZJ7]`; the next real turn supplies R11 `proxy_exchanges` wire-account evidence). Grok renewal is `oc.sh usage --provider grok --renew` (`oc_usage_grok.refresh`), which dispatches one rowed OpenCode Grok turn and reads the live meter at that act. An unbound refusal stays `not known`; it does not justify automatic account attribution or switch-back.

## Prices and meter comparisons

Each build reads the declared OpenCode catalog once through `load_catalog` and passes that snapshot down. `resolve_catalog_cost` uses the exact provider/model id: no suffix stripping, family substitute or stale catalog file. Published overrides retain their declared source. A failed catalog price step is named and leaves counts with unknown cost.

API-equivalent prices are analytical proxies, not subscription invoices. Native source charges, plan credits, token counts and provider allowance percentages are distinct units. Do not add them as though they were one balance. Missing per-call prices and unattributed accounts are coverage gaps, not free usage.

Quota samples preserve the provider's use, reset, original observation time and units. Display-only `usage_db pace` uses the latest stored quota reading per provider/account/window, not a new provider request. Its optional `--aim` sets the display target; missing percentage/reset data leaves pace not known. A stored sample or its display arithmetic never selects a new seat. Pool selection is the one `choose_seat` contract described in [subscription providers](subscription-providers.md).

The report's existing rate and calibration views remain analytical summaries of recorded cohorts. Rates require available clocks; unknown durations do not become zero. Effective output speed counts reasoning once, according to the engine's token schema. Role, program and segment association use Room's recorded facts and message provenance rather than title or command-text guesses.

## Querying and retention

`calls`, `turns`, `tool_calls`, `quota_readings`, `prices`, `refusals` and the detail views remain queryable. `usage_db query --file F` executes and commits the supplied SQL against this independent ledger: it can write the ledger and is not a SELECT-only reader. It is not permission to read the managed store directly. Build receipts name source failures and their unchanged marks.

`usage_db_horizon.run_daily` folds final, order-closed detail older than 30 days into daily totals, one transaction per session, and thins quota history older than 45 days to six-hour cells. Totals remain. The engine's read position and the OpenCode fold anchor prevent re-admitting folded history; no per-row identity archive is kept beside it.

**Tolerated under [ap:H72OHQ]:** an unseen unmatched transcript replacement or deep revert can skip the interval before the next build, visibly named in its receipt/notice, while future analytics continue. No manual reset subsystem is required.

## Timers, notices and backup

These are system units with the configured user:

| Unit | Work | Halt class |
|---|---|---|
| `usage-db-build` | Every 15 minutes: gap-complete ingest, meter/coverage work, own-store retention and the N-5 `meter_builds` row (`config/usage.json` `meter_build_retention_days: 30`). | `pause` |
| `usage-db-sample` | Every 5 minutes: provider meter samples. | `run` |
| `usage-db-backup` | Daily backup through SQLite's online backup API. | `pause` |

Each watched job has its declared literal systemd run deadline (`TimeoutStartSec=3600` / `TimeoutStopSec=3600`) and stop report. `usage_db timers --install` is the explicit installer, not a read-time side effect: it validates all three timers against `config/field_ownership.toml` via `oc_tripwire.check_timer_registry_for_enable` and renders from static `scripts/systemd/usage-db-*.{service,timer}` templates. Read logs with system `journalctl -u usage-db-build -u usage-db-sample -u usage-db-backup`.

`oc.sh meter_check --json` reads coverage; the builder's admitted notice uses keyed Mail, not a private notification queue. `job:usage-db-build` reports what it did or failed to read. A notice's delivery state is Room's fact.

Group E of the WSL backup copies the ledger every six hours; the daily `usage_db backup` also keeps its configured Library copies. Restore into a side folder for inspection or use the [backup restore](backup.md#restore) door after stopping the owners it names. A restored ledger can reload only still-retained source data; removed native history cannot be manufactured.
