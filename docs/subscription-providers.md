# Adding a subscription provider

> Destination 2 guide reconciled against joined Unit 6 (`A2`–`A6`, `F1`/`F3`) and `K2` (`9e5a8063d`) code at `d2/part2 @ c0d11e6e1`.

A new plan or second account joins the existing provider catalog, subscription registry, native authentication, usage reader and seat chooser. Do not build a private meter or a second pool-selection path. The operating entry is [ap:TT2OT8]; Unit 6 [ap:HC042L] and Database Design [ap:CQBBJZ] own the contract. Architecture: [provider billing](architecture/opc-provider-billing.md), [pool choice](architecture/opc-pool-choice.md) and [allocator](architecture/opc-allocator.md).

Run commands through `bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh`. `oc.sh provider_check PROVIDER` reads the declared config, routes, catalog, agents, registry and prices; `--live` adds native integration presence and proxy availability without printing a credential. `--all` and `--json` remain available.

## 1 · Declare the provider and model

Use OpenCode's declared v2 catalog, exact provider id, endpoint, package and model ids. A missing catalog answer is named; a stale local file is not a substitute. Register engine routes and model capabilities through `model_catalog`, and agents through `agent_catalog` and their declared configuration, rather than another Markdown frontmatter reader.

Provider policy belongs in `config/allocator-providers.json`, read by `allocator_providers.py`: maker family, subscription pool, allowed models, exact background-work classifications, refusal codes and published start gates. Transport routes belong in the proxy's `config/transport_routes.json`; OpenCode provider settings belong in `config/opencode.json`.

For proxy refusal handling, author the provider's actual codes and text rules under
`refusals.providers.<provider id>` in `config/allocator-providers.json`; the existing
`allocator_providers.proxy_refusal_kind` reads that table. The route's
`proxy_refusal_mode` selects `429_only`, `all_errors` or null in
`config/transport_routes.json`; the provider refusal row's `proxy_mode` supplies
the corresponding classification mode. Keep account-limit and risk-control stop
signs distinct from transient capacity. A route's `max_retries` and
`retry_budget_s` set its optional retry cap and time budget. A null retry cap uses
the shared cap; a null time budget adds no route-specific time limit.
Connection failures retain the shared retry count and are outside the route's
status-retry time budget.

The Manager loads published proxy changes with `proxy/oc_payload_proxy.sh reload`
for warm worker handoff; `restart` is a cold systemd restart. Inspect the reload
report and actual worker/source identity: source publication is not a
running-generation receipt. An unmatched path uses the route table's
`default_upstream`, with its original path unchanged; the current default is
Anthropic, not an implicit route for a newly added provider.

Catalog providers normally need settings; custom compatible providers declare their package, endpoint and model capabilities. OAuth uses the native login flow; API-key plans use the native credential store. A provider twin for concurrent accounts needs its own declared integration and routes. Public labels and registry references are not credentials.

An agent's model, context limits and effort must match its exact catalog entry. Context profiles live in the declared profile configuration; CAST [ap:DDXU5A] owns the supported helper order and choices. A provider hookup does not change that order.

## 2 · Add the usage reader

A provider reader returns only what that provider reports: windows, limits, resets, balances, plan metadata and capability facts. Use the existing `oc_usage_api` registration seam and one provider-specific parser. Store no guessed plan, account, reset or unused allowance. `list`, `check`, `snapshot`, `status` and ordinary usage reads do not renew or rewrite the registry.

| Provider family | Native evidence to retain |
|---|---|
| Go | Its rolling, weekly and monthly percentages, recognized status and reported resets. |
| Ollama Cloud | Its returned plan/window or included-dollar balances, with complete valid fields. |
| Command Code | Returned credit windows and billing-period facts; no cached-period skip. |
| Open Design | A usage answer bound to the OpenCode inference credential. Another control credential's workspace is not evidence that this pool can start. |
| Kimi and Z.ai | Their own usage/limit answers and exact model coverage. |
| Claude | The selected login's bound provider usage/profile answer and the engine's account/organization checks at the start act. |
| ChatGPT | Its meter separately from R11's actual on-wire work-account evidence. |
| Grok | Its live billing meter; explicit renewal below. |
| Neon | Live `agy usage --json` for the active native login; token history is separate. |

Register the adapter in `oc_subscriptions`, its schema/example entry and recorded secret-free fixtures. Real-reader failure remains `not known`; an older ledger estimate is not substituted as current pool capacity.

## 3 · Enroll the account

`oc.sh subscriptions enroll` is the registry's one explicit writing act. It locks the registry directory, reads and validates the current file, checks the observed digest, then publishes the whole new file atomically. Two conforming enrollments cannot replace one another's entries. Readers never repair the registry as a side effect.

`oc.sh subscriptions list` and `oc.sh subscriptions check` inspect the result. Account matching is exact; there is no automatic `main` label. Keep credential values in the engine's own credential store and put only references/public identity in the registry.

**Tolerated:** an editor saving between enrollment's final digest check and publication can lose that hand edit; do not edit the registry while enrollment runs. No extra registry-repair mechanism is needed.

## 4 · One chooser at a start

Helpers choose among the subscription pools **by room left** through `choose_seat` (b1), which reads each candidate pool's own provider usage answer at the start act. R5's one rule does the spread; prompts and callers cite it rather than implementing another ranking.

The chooser applies each program's temporary pool closures from `Room.allocator(program)` (`alloc_program_policy.closed_families`), `programs.excluded_families`, and the declared ladders (`alloc_ladders` / `alloc_ladder_rungs`). A failed or partial read is `not known` for that start, not free capacity. `sessions.pool` records the pool the start actually selected. Background admission uses `background_seat_policy` (`neon_allowed` / `check_launch`) as the sole home of Dan's Neon background ban, validating `config/allocator-providers.json`'s `background_work` table (`standing_roles`, `rows`, `launchers`) plus one-hop stored parent/fork-source `seat` and `row`, with zero dedicated database table.

Move on only for the chooser's named pre-effect refusal. A provider error after a session exists is not silently retried on a different pool. An explicit model choice still obeys the program's closures and admission.

Kimi's R17 gate counts running OpenCode rows (`Room.running_sessions`) for its pool **inside the start transaction**, against the provider entry's declared concurrency limit. Stopped rows leave that count and hold no slot; it is not a count of busy model turns. Resuming a stopped OpenCode session through `sessions.mark_running` rechecks the stored birth pool's gate without rewriting `pool` or `pool_read`. The Claude cap of 50, D5 quota admission and Manager fork limit of 12 remain the start owner's protections, read from `scripts/.oc_config.json` at the act, not copied into a prompt or chooser.

OpenRouter cash is closed at C7 under Dan's [ap:IS1M0D]. That is not a ban on a later authorized return. Company-facing exclusions come from their declared program facts, not an engine-name assumption.

## 5 · Switches and renewal

`oc_chatgpt_accounts.use_account` is the one ChatGPT switch act for CLI and App (R18 three-step act, with no synthetic verification turn under `[ap:95BZJ7]`): (1) observational `GET /api/integration` preflight (not engine CAS; last writer wins; refuses `conflict` or `not_known` with zero POST when `expected_active_id` mismatches or is unread), (2) `POST /api/credential/‹id›/activate` (zero auto-retry and zero rollback; a lost reply reports `not_known`), and (3) immediate live `GET /api/integration` readback, returning `phase: "switched"` and `verification: "switched_not_verified"`. The next real turn proves the saved login, with R11 `proxy_exchanges` supplying admitted on-wire account evidence.

A provider authentication error does not identify a saved login unless the owned causal binding proves it. An unbound refusal or uncertain result stays `not known`; switch-back is an explicit press, not an inferred repair. A lost native activation reply is likewise uncertain.

Grok refresh is explicit:

```text
oc.sh usage --provider grok --renew
```

`oc_usage_grok.refresh` dispatches one rowed OpenCode Grok session via `oc_seat.dispatch_two_tx` (`close_on_done=0`) and immediately reads the live Grok billing meter at that act. Ordinary meter reads and timers never start a model call. Other credential renewals use their owners' explicit native login acts.

## 6 · Prices, reports and proof

`load_catalog` reads the declared catalog once per build; `resolve_catalog_cost` uses exact provider/model equality, preserving variant suffixes. Published overrides retain their source. Missing prices stay unknown, not zero. API-equivalent dollars and plan-credit measurements are not subscription invoices or current room-left meters. [usage-db](usage-db.md) describes retained analytics.

Keep the provider's model calls, typed refusal facts and normalized usage answer in their existing test seams, with fixture paths and no live store. A targeted worktree test uses `bash scripts/run_tests.sh` with the relevant files or ids.

Publication is not activation. The Manager owns proxy/config loading and native login, with source readback through `oc.sh source status --json`. After controlled activation, prove the declared route on a rowed test session, inspect its native provider/model and usage, then close it through the stop/close act. Never delete a managed conversation directly to clean up a proof.
