# Adding a subscription provider

The recipe for wiring a newly bought plan (or a second account) into the harness, so the hookup is a short
mechanical job and its pool shows in `oc.sh usage`, in the normalized `subscriptions` snapshot and so to the
quota watch and the seat allocator. The procedure in brief, with Dan's part and the decisions, is the Workflowy
page [ap:TT2OT8]; this file is every file and line to touch.

**Check first and last:** `bash scripts/oc.sh provider_check ‹OpenCode provider id›` reads the config, the proxy
routes, the agent files, the context profiles, the local model catalog, the registry file and the usage database,
and prints one row per piece below (`✅` in place, `⚠️` worth a look, `❌` missing). `--live` adds the saved
credential (OpenCode's public integration list, never a credential value) and whether the proxy answers; `--all`
checks every provider in the config or an agent file; `--json` for agents. Exit 1 when a required piece is missing.
It changes nothing.

## 0 · Before anything: the provider's shape

Look the provider up in OpenCode 2.3's v2 catalog (`https://models.opencode.ai/experimental/v2.0/api.json`, or
`opencode models | grep ‹name›` on the live service): its id, package, endpoint and models. The old
`~/.cache/opencode/models.json` is only a fallback, with a warning. The shared reader keeps a six-hour snapshot
at `~/.cache/opencode-companion/models-v2.json`.

| Shape | Examples | Config entry | Credential |
|---|---|---|---|
| Catalog provider, plan endpoint | `opencode-go` (`https://opencode.ai/zen/go/v1`), `ollama-cloud` (`https://ollama.com/v1`), `commandcode` (`https://api.commandcode.ai/provider/v1`), `stepfun-ai-step-plan`, `synthetic`; today `kimi-code-plan-global`, `zai-coding-plan` | `settings` only, plus model-scoped headers where needed | API key: `opencode auth login ‹id›` |
| Custom OpenAI/Anthropic-compatible | Open Design (`opendesign`, `https://amr-link.open-design.ai/v1`, Chat Completions), CheapestInference (`https://api.cheapestinference.com/v1`) | `package` (`@ai-sdk/openai-compatible` or `@ai-sdk/anthropic`), `name`, `settings`, `models` (each with `limit`, `cost`, `capabilities`; OpenCode 2.3's `capabilities.tools` is a Boolean) | After activation, OpenCode adds a "Manually enter API Key" method for the configured id; Dan runs `opencode auth login ‹id›` |
| OAuth login | `github-copilot` (device code); today `openai` (ChatGPT plan), `xai` (Grok) | `settings` only | `/connect` or `opencode auth login`, Dan's browser |
| CLI-only product | Command Code headless, Claude Code on StepFun's Anthropic endpoint | none: not an OpenCode provider | — |
| Second account, used concurrently | a second GLM Max | `"‹id›-2": {"canonical": "‹id›", "models": {…}, "settings": {…}}` (OpenCode 2.2 `Config.Provider.Info`) | its own integration `‹id›-2` |

A catalog provider that OpenCode serves through a provider plugin can discover its own models (the local Ollama
plugin calls `/api/tags` and `/api/show` under the base URL); the cloud `ollama-cloud` id is a plain catalog entry.

## 1 · Proxy route

`ROUTES` in `proxy/oc_payload_proxy.py`: add `"‹prefix›": "https://‹upstream origin›"` (origin only; the path stays in
the config's `baseURL`), and name the provider in the module docstring's wire-up paragraph. If the provider has a stop
sign of its own (a risk-control 429, quota codes that must reach the fallback at once), add its codes and any fallback
markers to `refusals.providers` in `config/allocator-providers.json` (shared with `scripts/usage_db_refusals.py`
through `scripts/allocator_providers.py`), register its route wrapper in `ROUTE_429_KIND` or `ROUTE_ERROR_KIND`, give
it `route_max_retries` in `RETRY_DEFAULTS`, and test it in `scripts/test_oc_payload_proxy.py`. Every other route retries 408/429/5xx for about 25 minutes. A provider
whose transient refusals arrive under another status registers in `ROUTE_ERROR_KIND` instead, whose classifier reads
every error body: OpenCode Go's (`go_refusal_kind`) retries its "cell is at capacity" HTTP 400 like a 429, honouring
its "retry shortly (after N s)", within `route_retry_budget_s` (150 s from the request's arrival), then passes the
refusal with `x-should-retry: false` so the helper's fallback takes over; a used-up Go window (`GoUsageLimitError`)
passes at once.
Ollama Cloud (`ollama`), Command Code (`cmdcode`) and Open Design (`opendesign`) use the same
`ROUTE_ERROR_KIND` seam, 6 retries and a 150-second budget. Account limits pass at once; capacity retries,
including Open Design's `tier_limit_exceeded` HTTP 400. Open Design's `resets ‹ISO›` hint supplies the wait.

The proxy runs from this repository: the new route takes effect at its next restart
(`proxy/oc_payload_proxy.sh restart`, a warm handoff), which must come **before** the config goes live, because a
path no route matches is forwarded to Anthropic with the provider's headers.

## 2 · OpenCode config

`config/opencode.json` → `providers.‹id›`:

```json
"opencode-go": {
  "settings": {
    "baseURL": "http://127.0.0.1:4097/go/zen/go/v1",
    "headerTimeout": 3600000,
    "chunkTimeout": 3600000
  }
}
```

`baseURL` is `http://127.0.0.1:4097/‹prefix›` + the plan's own path (z.ai's plan is `/api/coding/paas/v4`, not the
metered `/api/paas/v4`). Both timeouts stay at one hour, above the proxy's backoff. Add `models.‹id›.limit` where the
catalog's window is wrong for the plan (as for the ChatGPT plan's 872K), and per-model `body` options where a model
needs them (OpenRouter's upstream order, GLM's pinned effort).

Command Code's `x-cmd-zdr: 1` is a model header on `deepseek/deepseek-v4.1-flash` only, never `-fast`.
Open Design uses `@ai-sdk/openai-compatible` on `/opendesign/v1`, not CC Switch, with context 1,048,000.
The selected December 14 build, `deepseek-v4.1-flash-1214`, has the provider's 32,000-token output limit;
the retained older model entry has output 65,536. The proxy adds no output clamp.

The DeepSeek cast and quick agents pin Ollama's `deepseek-v4.1-flash:1214` and OpenRouter's
`deepseek/deepseek-v4.1-flash-1214`. Go and Command Code retain their existing rolling ids, which their
provider catalogs identify as the December 14 build. OpenRouter prefers Together and Modal, keeps
fallbacks enabled and still ignores Fireworks.

Then:

- `bash scripts/restart_oc_server.sh --check` loads the candidate config and every repo agent on a throwaway server.
- Commit and push. Going live is the Manager's: proxy restart, then `restart_oc_server.sh --activate`. A changed
  `opencode.json` reloads OpenCode (2.3 keeps shells; 2.2 ended shells in rebuilt folders, with the strand sweep
  waking their owners), so the Manager chooses a quiet moment. Agent files alone hot-load.

## 3 · Agent files, CAST and the helper order

One file per model and level in `agents/agent/`, copied from the nearest sibling: `description` (model · route ·
window · price · intended use · fallback · the company-facing exclusion for a Chinese model), `mode: subagent`,
`model: ‹id›/‹model›#‹level›`, the same four-denial `permissions` block and body. A quick agent (`quick-…`) carries the
quick-worker body. Name files for model and route (`ds41go-flash`, `quick-ds41go-flash`).

- **Context profile:** `CONTEXT_PROFILES` in `plugins/context-status.ts` matches on the model name, so a model we
  already run through another provider needs no row (`deepseek-v4\.1`, GLM-5.3 and Kimi rows match any provider);
  `provider_check` fails a model that only reaches the fallback row, and so does `scripts/test_context_profiles.py`.
- **CAST** [ap:DDXU5A]: its table, the count, and its ➕ recipe steps 4–7 (check, commit, restart, prove).
- **Helper default and fallbacks:** changed only on Dan's word; then CAST's helper paragraph and
  `quick-worker/AGENTS.md` §6 (the quick-worker repository), then the copies in `scripts/oc_seat.py`,
  `scripts/claude_headless/manager.py`, `scripts/claude_headless/quick_agent.py`, agent descriptions and their
  maintained docs. Regenerate `agents/agent/manager-quick.md` with `scripts/build_manager_quick_agent.py`.
  Helpers choose among Go, Ollama, Command Code and Open Design by room left at start: coldest open posture band
  first, with ladder order breaking ties. OpenRouter and CAST's later steps stay outage and refusal fallbacks.
  An agent name alone no longer pins a pool: fixed-pool starts, including live proofs and tests, pass `--model`,
  or a program's allocator line closes the other DeepSeek families.
  Relay step-down defaults live in the Workflowy templates,
  not in `scripts/oc_relay.py`.
- **Company-facing programs** (rule:no_chinese): no Chinese model on any provider.

## 4 · The `oc.sh usage` reader

### a · Provider with a usage endpoint: a reader module

1. `scripts/oc_usage_‹name›.py`, modelled on `oc_usage_zai.py`: `parse_‹name›(body)` → `{"windows", "balances",
   "plan", "provider_data", "notes"}` (the window fields of `oc_usage_api._window`), `render_‹name›(reading)`, a
   beaconed `‹name›_usage(**kwargs)` calling `api.read_provider("‹name›", **kwargs)`, and one `api.register_provider({...})`
   with `id`, `integration_id` (the OpenCode integration), `url`, `headers(key)`, `parse`, `render`, `source`, `cache`
   and `capabilities` (`quota_kind`, `at_limit`, `concurrency_limit`, `model_families: ["‹integration›/"]`). A composite
   read uses `fetch`; an OAuth credential its own `read` (as `oc_usage_grok.py`) and, if its meter can go stale, a
   `wake` (4c).
2. One import line in `scripts/oc_usage.py`.
3. `scripts/oc_subscriptions.py`: the name in `PROVIDERS`, `SOURCE`, `ALLOWED_PROVIDER_DATA`; its family in
   `_static_capabilities`; a branch in `_read_new_raw`; an `Adapter(...)` in `ADAPTERS` (credential kind `opencode`, the
   integration id, its settings defaults); a reason in `UNSUPPORTED_SWITCH_REASONS`.
4. `config/subscriptions.schema.json` (the provider enum and its credential definition) and
   `config/subscriptions.example.json`; the pinned lists in `scripts/test_oc_subscriptions.py`; a test file of its own
   with recorded (secret-free) response bodies.
5. The account in Dan's `~/.config/opencode-companion/subscriptions.json` (credential reference only).

Normally read the response shape live with the account before freezing fixtures. The Ollama hookup is the explicit
no-key exception: fixtures use the documented `GET https://ollama.com/api/balance` shape, and live proof is deferred
to the Manager. `ollama:main` follows the saved `ollama-cloud` credential; with none saved it reports
"no credential saved" without failing the other pools. Included monthly dollars, `period.until`, purchased credits
and legacy session/weekly percentages have separate fields.
`opendesign:main` instead uses `credentials: [{"kind": "vela"}]`: the official
`@powerformer/vela-cli` saves `profiles.prod.controlKey` in WSL `~/.amr/config.json`.
Install it with `npm install -g @powerformer/vela-cli@0.1.10`, then sign in once with
`AMR_HOME="$HOME/.amr" VELA_PROFILE=prod "$HOME/.local/node-v22.23.2-linux-x64/bin/vela" login`
and approve its browser device code on the account that owns Max. The binary is not on PATH here.
The reader never copies that credential into OpenCode or writes it. It discovers
`GET /api/v1/workspaces/current`, reads that workspace's
`billing/funding-check?modelId=deepseek-v4.1-flash`, and splits the separate account wallet with
`GET /api/v1/billing/summary`, all on `https://amr-api.open-design.ai` with Bearer auth.
Only returned windows are Coding Plan meters, in their native credits with the provider's reset;
the current Max response has one anchored 7-day window and no 5-hour or monthly counter.
Its unqualified period window is account capacity in posture even though model-scope metadata
records Coding Plan coverage; qualified model sublimits such as `weekly:fable` remain excluded.
Subscription and recharge wallet balances remain separate, never added to the window limit.
The saved Cloud API key still receives 401 on the workspace funding route.
A rejected control login reports STALE or an auth-needed line with the full sign-in command above;
transient failures use the ordinary read-only meter wake, never a model call or automatic sign-in.
Claude's model-scoped windows retain `allowance_percent_of_weekly` and
`used_percent_of_weekly` when the provider reports them; their own `percent_used`
still measures that model's allowance. Banked reset targets use the matching
normalized window ids, including `weekly:fable`.

OpenCode Go uses `scripts/oc_usage_go.py` and the `opencode-go` adapter. Its saved
inference key reads `GET https://opencode.ai/inference/go/v1/usage` with Bearer
authentication: `usage.rolling`, `weekly` and `monthly` report whole percentages,
status and ISO `resetsAt`. They become the ordinary `5h`, `weekly` and `monthly`
windows, with one-point resolution and the provider's exact resets. Before first
use, Go's rolling reset is five hours from now, not evidence that a window opened.
The response does not report the plan, Extra Usage setting or cash balance.
Configure `opencode-go:go` with the existing OpenCode credential reference and
disable `ledger:go`; its old settings and samples remain history, not a second
live meter. The five-minute sampler needs no change. Go's real windows replace
the estimate even when the call ledger has missing allowances or prices.

Command Code uses `scripts/oc_usage_cmdcode.py` and the `commandcode` adapter, with the
existing OpenCode credential reference (`commandcode:main`). Its saved key reads
`GET https://api.commandcode.ai/v1/billing/credits`: `windowLimits.fiveHour` and `.weekly`
(`used`, `cap`, `exceeded`, `resetAt` in epoch milliseconds) become the `5h` and `weekly`
windows in plan credits with their exact resets, and `credits.monthlyCredits` is the month's
remaining. `GET /v1/usage/summary` (`totalMonthlyCredits`, the period's used) makes the `monthly`
window, its allowance being that used plus the remaining from the same read, never a constant.
`GET /v1/billing/subscriptions` (`data.currentPeriodEnd`) gives it a reset, read again only
once the last good period end has passed. A failed later read leaves its own window unknown
with a note and the earlier windows fresh; a 429 on any route hands the reader to the seam's
usual backoff. The edge refuses library-default User-Agents (Cloudflare 1010), so the reader
sends a descriptive one, as every reader does. Disable `ledger:commandcode` as `ledger:go` is:
the estimate read 2x high on the windows (peak-rate prices) and about 7x low on the month,
because most of that period's credits were spent outside this harness ([ap:JGXWNA]).

### b · No usage endpoint: a `ledger` account, no code

`scripts/oc_usage_ledger.py` estimates a plan's windows from the usage database: for each window it sums
`api_proxy_usd` of this machine's calls on the named OpenCode providers and divides by the plan's allowance. Add one
account to `~/.config/opencode-companion/subscriptions.json` (this shortened historical
Go example illustrates per-model allowances; current Go uses its real reader above):

```json
{
  "provider": "ledger",
  "label": "go",
  "plan": "Go Plus",
  "credentials": [{"kind": "ledger"}],
  "settings": {
    "providers": ["opencode-go"],
    "limits": {"deepseek-v4.1-flash": 200, "glm-5.3-flash": 180, "mimo-v2.6-flash": 120},
    "windows": [
      {"id": "5h", "seconds": 18000, "reset": "first_use", "share": 0.2},
      {"id": "weekly", "seconds": 604800, "reset": "weekly_utc", "share": 0.5},
      {"id": "monthly", "anchor": "2026-11-10T00:00:00-05:00", "share": 1}
    ]
  }
}
```

- `providers`: OpenCode provider ids (the database's `calls.provider`).
- `limits`: list-price dollars of each model (`calls.model`) one billing period allows; `"*"` for every other model.
  A one-pool dollar plan can use `{"*": 300}`; Ollama Max instead uses its real balance reader. A pool with per-model allowances lists each
  (OpenCode Go, Command Code). Calls on a model with no limit are named in a note, not counted.
  The call loader checks this coverage automatically every 15 minutes and alerts the Manager on duty once
  for a new or materially grown gap (`oc.sh meter_check --json`; see `usage-db.md`, *Missing meter coverage*).
- `windows`: `seconds` for a rolling window, or `anchor` (the purchase time) for the billing month, which restarts on
  that day each month at that time and UTC offset; `share` is the fraction of a period's limits the window allows
  (Go: 5 h 0.2, week 0.5). Optional `reset: "first_use"` opens a fixed-duration window on the first allowance-bearing
  call after its predecessor ends; `reset: "weekly_utc"` requires 604800 seconds and resets Monday at 00:00 UTC.
  Omitting `reset` keeps the rolling lookback and its unknown reset. First-use boundaries are reconstructed from
  retained calls, so outside use or missing history can shift the estimate. Go's published rules are first-use 5 h,
  Monday UTC weekly, and monthly at each new paid period ([Go documentation](https://opencode.ai/docs/console/go/)).
- `concurrency`: requests in flight, when the plan publishes it (it becomes `capabilities.concurrency_limit`).

The reading is honest about what it is: its source says estimate; it is stale when the database has not loaded calls
for 45 minutes (`oc.sh usage_db timers`), and a stale reading wakes one call load by itself (4c); unpriced calls are
counted as zero and named; it misses use outside this
machine; a window past its allowance reads 100% with a note. The five-minute quota sampler stores ledger windows
as estimates in `quota_readings`, keeping the source call-load clock and provider ids in `raw`; they are pacing
history, never independent calibration meters. Failed reads retain unknown configured windows, not zero use.
`capabilities.model_families` is `["‹provider›/"]` for each provider named. When the provider later adds a
  usage endpoint, a reader module (4a) replaces the ledger account.

Command Code's `ledger:commandcode` (Flash $100 and Fast $60 monthly limits, first-use 5-hour 20% and weekly
50% windows, purchase anchor `2026-11-18T04:30:00-05:00`) is disabled since the real reader
above replaced it; its settings and samples remain history. `/alpha/billing/credits` is the
meter's deprecated predecessor (sunset 2027-01-31). Per-call usage needs nothing from the
meter: every Command Code stream ends with `usage`.
Open Design's `ledger:opendesign`
retains only Flash's estimated $600 billing-month allowance because the real endpoint has no monthly
Coding Plan counter. Its anchor follows the provider's reported subscription period start, not a guessed
purchase clock. Its weekly estimate is removed; the separate $300 subscription wallet and recharge balance
come from the real reader.
Posture recognizes Go's and Command Code's real windows and Ollama's monthly meter as separate
families (`go`, `ollama`, `cmdcode`). While an enabled Go, Open Design or Command Code reader is
configured, that provider's retained ledger rows never feed an allocator band. Removing or disabling the real reader
restores the ledger source. The worst-window formulas and allocator policy data are unchanged.
The normalized live usage snapshot keeps schema version 1 and honestly labelled sources.

### c · A meter that can go stale: declare its wake

A reading goes stale when the credential it borrows lapses and nothing renews it (Grok's OpenCode OAuth, while no
Grok seat runs). Give the provider's `register_provider` spec a `wake`: `what` (one line), `due(reading, now)` (the
reason, or None when a wake cannot help: an inactive credential, a provider that is down), `run(target)` returning
`{"ok", "detail"}` (a tiny model call through OpenCode on the provider's route, a native CLI call, a unit start or a
token refresh; never rotate a token OpenCode owns), `ttl`, `cooldown`, and `scope: "provider"` when every account
shares one renewal (the ledger's call load). `scripts/oc_usage_wake.py` does the rest: every ordinary read hands its
reading to the hook, one claimed detached worker runs it (in its own systemd unit under the sampler), the reading
says "meter wake in flight; retry about HH:MM", a failed wake leaves it STALE with its reason, and the normalized
`capabilities.renew` reads `background`. `oc.sh usage --wake ‹provider›[:‹label›]` runs it by hand. A meter that
must stay on a conservative background cadence can declare an **explicit-only** wake whose `due(reading, now)` always
returns `None` (so passive 5-minute sampling never auto-wakes it and `capabilities.renew` stays `none`), while
`oc.sh usage --wake ‹provider›[:‹label›]` still runs its governed `run(target)` on demand (Neon: one host `quota_read`
for the active login behind a 4-minute anti-storm floor, immediately synced to `usage.sqlite`). Test it with a
fake spawn and a fake OpenCode client, as `scripts/test_oc_usage_wake.py` does. A saved API key that does not lapse
(Kimi, z.ai, Ollama Cloud, OpenRouter) needs no wake.

## 5 · Usage-database prices

`seed_prices` in `scripts/usage_db_prices.py` takes each observed `(provider, model)`'s price from the models.dev
v2 catalog (the old v1 file only as a warned fallback); a subscription route the catalog prices at $0, or a model it lacks, gets no USD price, so its calls carry no
`api_proxy_usd` and a ledger estimate counts them as zero. Add the plan's published list prices (USD per million;
`input`, `cache_read`, `cache_write`, `output`) to `LIST_PRICES`, with the source URL. The next `oc.sh usage_db build`
applies them. The table keeps one price per model: off-peak discounts (Ollama, Command Code) count at the full rate,
so an estimate errs high. OpenCode Go's DeepSeek is the exception: its row is the off-peak price, and `price_calls`
doubles each call made in DeepSeek's peak (01:00–04:00 and 06:00–10:00 UTC on weekdays, `is_go_peak`), as GLM's peak
is applied. `provider_check` warns for every agent model without a price.
The automatic coverage check also catches observed ledger calls without a price. Unknown usage on a failed
call is reported separately, not mistaken for proof that the model needs a price row.
Ollama and Command Code rows use their full published rates until per-provider peak pricing is added; off-peak
calls therefore read high. Open Design's row is its 0.5-times Coding Plan drain rate, not the sticker price in the
OpenCode config, so the ledger compares directly with its $600 credit allowance. No allocator peak policy changes
are part of this hookup.

The peak clocks, the models either peak doubles, the unified provider refusal table (shared by `proxy/oc_payload_proxy.py`,
`scripts/usage_db_refusals.py`, `scripts/usage_db_sources.py`, `scripts/usage_db_login.py` and `scripts/oc_subscriptions.py`),
and every other provider-policy value (the maker families and their real model spellings, display labels, model variants
and twins, Claude subscription plan tokens, the allocator's no-Chinese rule and standing seat caps, its daily reserves,
landing aim, hard cap and documented conversions) are data, in `config/allocator-providers.json` (schema
`allocator-providers/1`), read by `scripts/allocator_providers.py`. Change policy there, never in the scripts;
`scripts/test_allocator_providers.py` holds the shape.

## 6 · The Rate Card

Add the row to 💱 THE RATE CARD [ap:I7KY90] from the research's proposed row, marked unmeasured; refit it from
`quota_readings` (a reader) or the ledger and `call_details` once a few days of use exist.

## 7 · A second account at a provider we already use

- **Neon on the official native CLI.** Use the existing registry with
  `oc.sh subscriptions enroll neon:LABEL --identity person@example.invalid` (public metadata, never a credential).
  After draining active Neon seats, Dan signs in himself using `agy acp --login`, then the Manager opens the start
  gate with `oc.sh neon_switch gate open --account neon:LABEL` (which runs the governed first `quota_read` and
  surfaces any `VALIDATION_REQUIRED` link) **before** checking `oc.sh usage --provider neon`. Ordinary usage,
  posture and the App show that account's persisted last observation with its time and `native_verified` attribution;
  for an on-demand governed refresh of the active login, use `oc.sh usage --wake neon[:LABEL]` (explicit-only,
  4-minute floor, immediately persisted to `usage.sqlite`). The native usage command has
  no supported non-active selector: the one global hourly read uses only the current login;
  other observations persist. Unknown accounts are not free capacity, and the separate pooled
  token estimate is not copied into them. Full source, fallback and timing details:
  [usage-db.md](usage-db.md#neon-account-quota-and-the-hourly-native-read).
- **One at a time.** Dan saves the second credential on the same integration. `oc.sh subscriptions list` prints a
  ready registry entry for an unreferenced credential; add it (a second account with that credential's `id`), and both
  readings appear. Running sessions follow the active credential; switch with `opencode auth switch ‹integration›
  ‹label›` or the `/api/credential/‹id›/activate` route (CAST's Grok paragraph). `oc.sh subscriptions use` refuses these
  providers until one `SWITCHES` entry is written and proved: one model call on the new login and a verified
  switch-back on failure, as `_switch_chatgpt` does.
- **Both at once.** A twin provider id with `canonical` (table in §0), listing its models, on the same proxy route
  (the key travels in the header), with its own agent files. The registry accepts an `opencode` credential only on its
  adapter's own integration, so a twin account needs a small change before it reads: in `oc_subscriptions.py`, accept
  an integration that is the adapter's or a `canonical` twin of it in `_validate_file`, pass the account's integration
  through `_read_new_raw`, derive `model_families` per account in `_static_capabilities`, and use the account's
  integration in `_active_opencode` and `_unreferenced_credentials`; in the readers, an `integration_id` override on
  `read_provider` / `active_api_key` (and Grok's `read`). Until then, read the twin with a ledger account.

## 8 · Proof

After the Manager's activation, before any program depends on it: one turn on the new agent (CAST's ➕ step 7) and
the stored message's provider, model and variant; `bash proxy/oc_payload_proxy.sh log 5` shows the call on the new
route with OpenCode's own user agent; a second turn in the same session shows cache reads (OpenCode's per-message
counts, or `cache_read` after the next `oc.sh usage_db build`); `oc.sh usage --account ‹provider›:‹label›` moves. Delete
the scratch session. A ledger account moves after the next database build.
