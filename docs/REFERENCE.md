# Operator reference

The working technical reference for this repository (formerly its README; the front page is now [`README.md`](../README.md)):
the Manager CLI, the seat machinery, the OpenCode layer and the Claude Code host, as they run day to day.
**Canonical documentation lives in Workflowy:** the OPENCODE-COMPANION Project Map
(`ba1ea3f1`) and the 🔥🔥🔥 OpenCode Deployment/Usage Instructions Dock (`6e3035ea`).

## What lives here

Exit codes in this command inventory describe the non-Manager protocol. Proven Manager notifications instead end
cleanly for still running, handed over and a question deferred by an open turn; their first line gives the outcome
and re-arm. Context/target refusals, missing answers, genuine attention and UNKNOWN remain non-zero.

| Dir | What lives here |
|---|---|
| `scripts/` | The **Manager CLI** (`oc_*.py` behind `scripts/oc.sh`, across OpenCode `ses_…`, Claude Code `cc-…` and Antigravity/Neon `agy-…`): one store (`engine.sqlite3`) and sole managed-state reader `oc_room` (`oc.sh room`, including `oc.sh room answer M-‹n› --file F`), wakes and deadlines `oc_ring` (`oc.sh ring`, `oc.sh checkin`), page-blind keyed dispatch `oc_step` (`oc.sh step`), seats `oc_seat` (`oc_seat.sh` / `oc.sh seat`), cards and stop verb `oc_card` (`oc.sh card`), `oc_seal`, `oc_pause`, `oc_html` (`oc.sh html open \| land`), `oc_export` (`nexus-data`), `oc_history` (`archive.sqlite3`), `oc_usage` / `oc_usage_db` / `oc_subscriptions` / `oc_chatgpt_accounts` / `oc_provider_check`, `oc_desk` / `oc_mem` ([memory](memory.md)), `oc_vitals`, `oc_native`, `oc_conductor_loads`, plus operational client commands (`oc_view`, `oc_steer`, `oc_ask`, `oc_managers`, `oc_launch`, `oc_quick`, `oc_standing`, `oc_backup`, `oc_tripwire`, `oc_delete_guard`, `oc_relay`, `oc_optimizer` — remaining `O1`–`O12` / `H4` / `M2`–`M3` / `A2`–`A4` / `C0`–`C2` CLI surfaces finalize in `10d`). The **restart and upgrade scripts** (`restart_oc_server.sh` → `opencode_server.py`, `oc_upgrade.sh`). Live checks: `oc_cache_check.py` and `oc_mcp_silence_test.py`. Tests: `scripts/test_*.py` (run via `bash scripts/run_tests.sh`). |
| `proxy/` | The **payload proxy** in front of API-key providers (Anthropic, OpenRouter, Moonshot; xAI goes direct, on Dan's Grok subscription OAuth) and the ChatGPT plan's installed OpenAI route: unchanged cache/effort handling, pre-byte 429/5xx backoff, request log and R11 `proxy_exchanges` wire-account recording. Its sole response relay publishes exact ending facts immediately; `stream_observation.py` parses already-forwarded bytes and writes Responses usage off-path. |
| `plugins/` | **OpenCode plugins:** the tool-output guard (`tool-output-stub.ts`: guards foreground tool results via `execute.after` and oversized background shell completions via `session.context`/`compaction`/`generate` at 51,200 bytes), `context_status` (`context-status.ts`: measured occupancy, advisory targets and the current UTC/New York clock), the MCP fetch timeout and [Workflowy invocation identity](workflowy-invocation.md) (`mcp-fetch-timeout.ts`), the metadata-only OpenAI observer (`openai-usage-tap.ts`), the [readable-prose rule](readable-prose.md) (`readable-prose.ts`), the Anthropic proxy role header (`anthropic-cache-role.ts`), the delete guard (`delete-guard.ts`), command memory cap (`command-memory-cap.ts`), relay-leg guard (`relay-leg-guard.ts`), and the optional [Workflowy run-on safeguard](runon-safeguard.md) (`runon-safeguard.ts`: GPT-6.1 Sol cleanup and Manager alerts). |
| `agents/` | **Prompt bodies** (`agents/prompts/**`) and standing-role doctrine (`agents/memory/*.md`). The cast registration is `config/agents.toml`, read by `agent_catalog`; supported OpenCode agent Markdown is rendered from that catalog, not another editable registration. File editing and web search/fetch are allowed for every role. (The Manager's native subagent route is retired per Dan `[ap:U2PV19]`; `oc.sh seat quick --fork-self` and `oc.sh seat quick --agent …` stay.) |
| `config/` | Master and policy configs: `opencode.json`, `field_ownership.toml`, `seat_roles.toml`, `allocator-providers.json`, `native_surface.toml`, `backup.json`, `delete-guard.json`, `session-history.json`, `memory.json`, `prompt_slots.toml`, `conductor_loads.json`. |

OpenCode `oc.sh steer` sends and delivery checks share a 60 s wall-clock cap by default, including blocked HTTP
reads and history pagination. The normal quick delivery check stays 4 s; explicit `--deliver-wait SECONDS` sets
its observation window instead (the send remains capped at 60 s). An accepted message whose check expires reads
`pending`, exit 0; no send receipt reads `NOT confirmed`, exit 1, with acceptance unknown. Neither means delivered
or causes a resend. Claude and Antigravity retain their existing waits.

Allocator steers use `oc.sh steer "[ap:ROOT]" --allocator --writes --file F`: the fixed label is
`Seat allocator writes: ‹text› (from Seat allocator, not Dan)`, regardless of the calling session.
There is no reply route, and `--allocator --rules` is refused. Its send stamp names sender `allocator`
and sender kind `allocator`; calls without `--allocator` keep their existing labels.
The sentinel tripwire's trip message uses `oc.sh steer --manager --tripwire --asks --file F`: `Sentinel tripwire
writes: … (from Sentinel tripwire, not Dan)`, straight to the current primary, up to 8,000 characters ([tripwire](tripwire.md)).

## How it runs

- **OpenCode runs as its own background service in WSL:** 127.0.0.1:4096, managed with `opencode service …`,
  Basic auth (user `opencode`, password in `~/.config/opencode/service.json`). Plain `opencode` attaches to it.
- **Install this repo's config, prompt, plugins and agents, and restart:**
  `wsl bash -lc "bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/restart_oc_server.sh"`
  (`--check` checks the candidate config only). What it does: `docs/server-lifecycle.md`.
- **Upgrade OpenCode:** `scripts/oc_upgrade.sh --check`, then without `--check` (`--rollback` undoes the last one).
  Afterward, run `bash scripts/oc.sh prose_probe` to check the GPT writing rule and reminder on the wire without a login.
- **Wakes and restarts:** session supervision and rings live in `engine.sqlite3` (`oc.sh room`, `oc.sh ring`; retired strand sweeping is gone). OpenCode restart lifecycle (`H4` stop-gated client) finalizes in `10d` under `docs/server-lifecycle.md`.
- **The Manager CLI runs through one launcher**, from any folder: `bash scripts/oc.sh ‹name› …` (`oc.sh view "[ap:PROG]"`
  is the boom; from a Windows shell, put `wsl` in front). The conductor's wrappers run in WSL. Every edit is committed and pushed.
- **Native Neon Managers:** `oc.sh managers` discovers stored `role: Manager` executions by the Host's role selector,
  with typed Manager-Session stamps, not display titles. `steer --manager primary|NNN|agy-UUID` uses the existing
  native idle-only sender and resumes a proved-ended execution in place; `--queue` waits out an open own turn and
  retries a typed, definitely unsent busy refusal. Inbox reply readback and the engine's shared Door use the exact
  input UUID. An old-generation receipt stays queryable after resume; uncertain input is never replayed. Inbound
  `oc.sh ask` still never asks a Manager. Native worker forks remain workers with scoped relay identity, not Managers.
- **Words never go inside a command's quotes:** anything longer than a short phrase, or carrying `$`, a backtick or a
  quote, goes in by file or a quoted heredoc. Short uncomplicated one-line argv values remain allowed. Every other free-text
  flag has a `-file` twin (`--purpose`/`--purpose-file`, `--reason`/`--reason-file`, `--note`/`--note-file`, …): the file is
  read whole as UTF-8, `-` reads stdin, and the same limits and `none` sentinels apply. `--owed-file` is repeatable, one
  file per item (never lines split from one file). One stdin source per command: a second prose input uses its own file.
  Existing file-only inputs keep their names (`oc.sh ask --file`, `oc.sh steer --file`, `oc.sh room answer M-‹n› --file`,
  `oc.sh seal --account`, `oc.sh html --brief-file`, `oc.sh claude --prompt-file`, `oc.sh view --hint-file`).
  Exactly two named exceptions stay inline: the Manager self-fork's `seat quick --fork-self --title` and the
  Conductor's `seat fork --self --note`. Keep them short and one line, in single quotes; write an apostrophe as
  `'\''`, for example `--title 'Dan'\''s $58'`. They have no file or heredoc form: the unchanged caller proofs
  compare the literal shell words with received argv and refuse if Bash expanded them. This is Desk-031's
  decision under [ap:9CZAZP], ruling [ap:X0ML97], not Dan's direct ruling.

  ```bash
  # A holds Dan's words; choose the actual exclusions and use the returned root for the card
  oc.sh quick --parent "[ap:SESS]" --title "Seat cost check" --job job.md --route scouted --row CODE --exclusions EXCLUSIONS --authority-file A
  oc.sh card "[ap:ROOT]" --purpose-file - <<'EOF'
  Dan, Manager-Session-342, 2026-12-03 — "Why did the big seat cost $0.19 a call? Run `oc.sh usage`, and don't lose his words."
  EOF
  ```
- **ChatGPT accounts:** `bash scripts/oc.sh chatgpt_accounts use LABEL` selects a label mapped in
  `~/.config/opencode-companion/chatgpt-accounts.json`. It reads `GET /api/integration`, activates the saved
  credential and reads the live selection back, with no verification turn and no automatic retry or rollback.
  Optional `--expected-active ID` checks the observed preflight selection, not an engine compare-and-swap;
  `--model` is context only, and `--json` prints the result. A lost reply stays not known.
  `status --json` separates live selection from recorded Room proxy exchanges; neither proves present model access.
  `list --json` shows configured bindings and live active selection. No restart or fleet halt is required.
  Details: [account switching](claude-headless-manager.md#one-weekly-watch-every-subscription).
- **Usage account readings:** `bash scripts/oc.sh usage` summarizes enrolled Claude, ChatGPT and Neon
  account rows and active registered-provider readings. Default `--json` returns `observed_at`, `claude_accounts`,
  `chatgpt`, `chatgpt_accounts`, `neon_accounts` and `providers`, with no top-level `claude` or `subscriptions`.
  A focused read uses `--account P:LABEL`, or `--provider P --account LABEL`, and returns the raw provider key;
  it does not add `subscription`. Without `--provider`, a bare `--account LABEL` means Claude.
  Claude's bound profile/usage network path shares a locked 60 s memo per exact token, including failures;
  native authentication is separate, and another CLI read need not make a new provider request.
  `bash scripts/oc.sh subscriptions snapshot [--provider P] [--all]` is the separate concise normalized-account
  JSON command (`--all` includes disabled accounts). The private `~/.config/opencode-companion/subscriptions.json` holds labels, order, settings and
  credential references only; `oc.sh subscriptions list` and `check` inspect it without reading quota.
- **Kimi Code and z.ai:** the plain output includes Kimi's five-hour/monthly windows and z.ai's five-hour/weekly
  credit windows, read with the account's saved OpenCode credential in memory. Focus one with `--provider kimi`
  or `--provider zai`; focused JSON uses `kimi` or `zai`, while default JSON uses `providers.kimi`
  and `providers.zai`.
- **Grok subscription quota:** the plain output shows the account-wide weekly pool, or focus it with `--provider grok`.
  The meter uses whole points, rounded up, and resets at the billing period end; above 100% it reads 100 used / 0 left
  with an exhaustion note. At 100% Grok refuses (overage off); no overage balance is shown. The reader uses the saved
  xAI subscription OAuth, not the metered API key. When that key is active, the sole subscription is still readable and
  marked inactive. Expired or rejected tokens show an auth-needed or stale reading; explicit renewal uses
  `oc.sh usage --provider grok --renew` (`oc_usage_grok.refresh`, dispatching one rowed OpenCode Grok turn and reading
  the live meter at that act). Ordinary reads and timers never refresh, rotate or activate a credential. This replaces
  the scratch `grok-sub/grok_check.py billing` reader.
- **OpenRouter prepaid credit:** the plain output shows the lifetime balance remaining of total credit and current-key
  usage, or use `oc.sh usage --provider openrouter`. The balance is `total_credits - total_usage`, never resets, and
  warns below the registry's `warn_below_usd` (default $50); a configured key limit is separate. A `/credits` 403 leaves
  that balance unknown rather than zero while `/key` usage still shows.
- **A plan with no usage endpoint** (StepFun, Copilot; OpenCode Go and Command Code have real readers): a `ledger` account in the registry
  (`--account ledger:LABEL`) estimates its windows from the usage database, our own calls at list prices against the
  plan's per-model allowance; it says it is an estimate, names unpriced calls, and is stale when calls have not loaded
  for 45 minutes.
- **Adding a provider or a second account:** `docs/subscription-providers.md` (Workflowy [ap:TT2OT8]).
  `bash scripts/oc.sh provider_check ID` checks a hookup from the files (proxy route, config entry and timeouts, agent
  files, context profiles, reader or ledger account, list prices); `--all` every provider, `--live` the saved
  credential and the proxy, exit 1 when a required piece is missing. It changes nothing.
- **Missing Workflowy tab:** a Manager may run `oc.sh workflowy_tab` when the daemon has zero Workflowy endpoints.
  It reads Chrome's profile inventory and extension registrations, excludes `sample.example`, and opens one plain
  `https://workflowy.com/` tab in the unique enabled NEXUS profile, explicitly selecting its user-data root and profile.
  It rechecks for existing endpoints before launch and waits up to three minutes for registration; a failed attempt is
  never retried automatically. `oc.sh workflowy_tab --check` is read-only. Workers and helpers never launch it without
  `--check`, and nobody substitutes a bare URL or a guessed Chrome profile. No daemon restart is needed.
- **Workflowy daemon restarts:** the SDK and stdlib script clients negotiate invocation receipts during initialize.
  Refused requests retry automatically; a lost keyed reply is recovered under the same key, not executed again.
  Safe reads and job polls reopen their sessions. Older daemons remain usable without keys, including a fallback
  if they reject `_nexus`; an ambiguous unkeyed write instead reports `upstream_outcome_unknown` for read-back.
  A reply past the SDK clients' 16 MiB SSE event limit is not a lost reply: it fails at once with `ReplyTooLarge`
  (the stdlib `WorkflowyHTTP` client has no such limit). Socket timeouts are unchanged. `map_refresh` prints its invocation key before launch and its job id afterwards,
  then follows that same job through reconnects; never re-fire it after an unknown launch. `steer --record` recovers
  only the record, never delivery. `card` recovers its Workflowy write and heals a failed local projection separately.
  A confirmed-active detached refresh at its observer budget reports “refresh still running” and exits 0 only for a
  proven Manager; poll that job, never re-fire. Internal and Conductor callers retain exit 5. Unknown launch,
  readiness and transport observations stay non-zero.
  Quick-start MCP admission repairs a failed first Workflowy connection on the same folder with a bodyless connect
  POST, then holds the existing five-second settle inside `max_s` and re-observes before creating and prompting the
  one worker session. It never substitutes a new folder/session or restarts OpenCode to heal the connection.
- **Response observation:** `/_proxy/status[?session=ses_…]` adds exact `streams` and qualified `observation`
  coverage beside the legacy `sessions` retry projection. Provider return resolves relay authority, not native
  step closure. Separate content-free `step_unresolved` display evidence survives ordinary row pruning and warm
  proxy restarts until that exact step ends or its native generation retires. The lean surfaces condense these
  facts (`scripts/oc_relay_marker.py`): current running and Boom view callers use a display-only marker such as
  `⚠ proxy final reply ended 3m ago (unresolved)`. The formatter has no duration threshold: it selects the newest
  ended stream only when its reported `unresolved` or `step_unresolved` flag is set, and says nothing while a
  non-retried stream is in flight. Age uses the supplied proxy clock; without one it is omitted. A bad relay phase
  is named from the payload, not classified as a hang. Exact facts remain at `/_proxy/status?session=SID` on the
  configured proxy. The library's `info_lines(..., full=True)` can render `oc_stream_status.status_lines`, but
  the current `seat info` command is a separate `Room.session` projection and does not call that helper.
  A marker is not a completion or hang verdict, a Mail input receipt, an exit-code policy or an early wake.
  Missing proxy/native coverage remains explicit; nothing acts on these display facts. The readers retain
  `OC_PROXY_URL` for an explicitly configured proxy.
  Numerical accounting stays in `~/.local/state/opencode-companion/openai-usage.jsonl`, now written by the proxy
  independently of `log_summary`. Schema 2 cites exact call/exchange/upstream-attempt identities, typed terminals
  and missing/unknown usage; it has no legacy cancel annotation or body head. Fingerprints are stamped
  `sha256-python-json-sort-keys-utf8-v1` (sorted compact Python JSON, UTF-8, full SHA-256), not comparable to legacy
  JS JSON.stringify/SHA-1 digests. The existing `per-tool` switch stays in that folder. Direct/bypassing provider
  calls still work without proxy accounting. Native scalar files live under `stream-native/<epoch>/<generation>.jsonl`;
  each proxy epoch persists its original unresolved facts in `opencode-payload-proxy/stream-epochs/<proxy_epoch>.json`;
  the legacy `stream-unresolved.json` remains readable. Foreign rows stay with their original authority; exact typed
  resolution proofs survive until acknowledgement, never re-owning stale rows or replaying work. Snapshots use
  epoch-unique temporary files and short off-path I/O transactions, not a lifetime handoff lock. Shutdown drains the
  finite own FIFO before an honest final snapshot, with no arbitrary worker-join cutoff. Retirement stops adding
  foreign completion obligations; unfinished earlier recovery transfers without holding exit behind successor traffic.
  The staged tap shares one process-native observer across plugin locations/module instances. Each location keeps
  its own metadata hook; headers identify the actual shared observer generation/hash/state. Disposing its subscriber
  context transfers the scoped subscription with shared session/step/gap state, not a second writer. Scalar intake
  continues while off-path identity lookups wait; cleanup consumes an exact private ephemeral bus marker after the
  old subscription's received backlog before returning its iterator. It waits for neither lookup nor writer. Only the last
  attachment retires that generation. A new module can still attach to an older active observer; installing the file
  alone does not prove old loaded subscriptions disappeared (see the lifecycle installation boundary).
  During overlap, each original process also serves its current immutable relay/retry cells on a separate local
  observation socket. Successors poll all living original epochs off-path, outside snapshot transactions; ordinary
  status/formatters keep every drainer's exact current upstream attempt and backoff. This channel is not a second
  durable authority and never reads a model response. Rolling IPC supports the original send-first server/passive
  reader as well as revision requests: unnamed passive readers receive a full reply without a request wait, while
  updated peers explicitly declare request framing and reuse unchanged stream revisions without projection.
  Progress and safe failure facts stay fresh on an unchanged reply. Complete valid original JSON remains usable
  through a legacy close reset; partial, malformed, wrong-incarnation or unavailable replies retain qualified last
  facts, never healthy emptiness. Compatibility does not certify an old FIFO or reconstruct missing enrichment.
  The original worker publishes its endpoint identity before
  semantic/native startup, without advancing a native cursor or making the listener/status wait for that write.
  Known competing typed provider witnesses across the complete
  authority union remain explicitly ambiguous, just as within one epoch; distinct witnesses still bind exactly and
  an independent positive execution end can resolve ambiguous endings without resurrecting them on reload.
  Checkpoints retain sufficient typed wire-competition scalars for pending/unresolved decisions even after a
  competitor's resolved display row is pruned or its original retires; these dependencies own no foreign stream.
  New admissions revisit their known competition scope. Retiring owners still transfer needed wire scalars for
  later observed pending peers, without taking on their recovery/completion work or certifying their coverage.
  A positive resolution of a live-discovered ending stays durable until its original source explicitly acknowledges
  that exact proof (or dead-owner compaction does so); an older empty snapshot may predate the admission, not resolve it.
  A failed observer stops accepting enrichment offers and releases its queued request/response bytes; relay writes,
  endings and status publication remain independent, including an ending after actual worker death while unrelated
  old calls still drain. Failure status (`observation.worker_failure`, or source-attributed `observation.sources`
  through a successor) and one proxy-log
  JSON line name only the exception type, fixed worker location and failure clock, never an exception message,
  traceback, body or event. A legacy failure without these facts has an unknown cause, not a recoverable traceback.
  Recoverable per-job errors instead publish `observation.job_failure` (type, fixed job location, clock and cumulative
  count), without killing the worker or controlling work. `observation.progress` reports queued jobs/entity bytes,
  in-flight kind, oldest pending clock/age, offered/consumed counts and the last-consumed clock; `native_catchup` and
  `recovering_needs` distinguish native/recovery backlog from caught-up operation. Unparsed Responses say semantic
  `pending`, never outside-route coverage. These scalars drive no automatic action or latency threshold.
  An unavailable live observation channel retains qualified last facts, not a healthy-empty view; durable final
  original authorities and positive acknowledgements supersede cached live projections. Quiet after a failed
  observer is not healthy-observer evidence. Healthy new work after a proxy restart prints no
  observation line; retained unresolved rows keep their restart/evidence qualification, and genuine unavailability
  still prints. Native file anomalies qualify their source generation, not every new session. Vanished source
  cursors/codes clear, but facts relying on lost evidence stay qualified. A checkpointed chained SHA-256 witness
  advances with each consumed metadata line. An EOF mtime change verifies that prefix instead of declaring
  replacement; ordinary appends do not rehash history. Legacy unwitnessed prefixes are reconstructed once, with
  schema, identity, sequence and retained-fact checks. A positive revalidation durably supersedes the same source's
  legacy replacement latch even when an older checkpoint returns; confirmed replacement, shrink, changed prefixes,
  invalid records and gaps remain qualified. Checkpoint v3 carries these byte witnesses, separate passive step
  display records and their need-scoped exact closure facts, plus source qualifications and needed-key/witness
  certificates. Closure masks release only after no current row, live peer or durable snapshot can still supply
  the open display they mask; an unknown or changed source keeps its mask. An atomic own-snapshot replacement
  can remove the last source, and lifecycle compaction corrects only dead sources. No history, age or count cap
  expires an open display or a still-needed closure mask.
  Display records never become unresolved authorities, recovery obligations or model controls.
  Immutable birth descriptors freeze the local primary tail before
  forwarding; new foreign needs never rewind it. Exact usable certificates seed scoped recovery, while uncertified
  old living peers recover actual durable evidence without waiting for their next checkpoint. Cooperative native/
  recovery slices alternate with FIFO consumption; a packed ephemeral session-byte index scans skipped uncertified
  prefixes once and rereads only needed session evidence, not unrelated history. `native_checkpoint.recovering`
  carries unfinished bounds and explicit unavailability separately from certified `needs`; a primary EOF alone is
  not their witness certificate. Changed-key/native-scope reduction and change-aware reconciliation avoid per-job
  whole-history work; unchanged durable state skips checkpoint construction and serialization. Legacy unscoped byte
  codes still require a qualified read, not global sticky coverage.
  Native retention runs **only immediately before `oc_payload_proxy.sh restart` starts its replacement**, never on
  an observer tick, ordinary start or stop: whole epochs older than seven days need dead native process owners,
  matching durable EOF coverage for every live consuming proxy epoch, and exclusive native-read exclusion. Unknown
  legacy readers/PID ownership retain evidence; a restart beginning does not prove a process/epoch finished.
  Epochs overlapping **2026-11-05T00:00Z through 2026-11-07T00:00Z** are pinned for the unresolved evidence night,
  even after seven days; long-lived epochs spanning it are kept whole. Unresolved relay facts and needed scalar
  witnesses survive eligible native-file collection. Collection requires matching need/witness certificates for the
  current coherent original needs, not an unrelated EOF predating their discovery. An uncertified newly final need
  retains the raw candidate until off-path recovery/certification permits eligible deletion. Dead snapshot compaction
  durably applies positive resolutions before releasing proof carriers and releases obsolete wire dependencies when
  no current original need requires their scope. Active snapshot files are untouched and missing files are not resolution. Normal collection is silent;
  unproved eligibility reports fixed observation-only codes without refusing restart. This is not a hard disk cap or
  retention for usage/request logs. After one explicit installing `legacy stop/start`, proxy-only `restart` hands the
  same kernel listener/accept queue to the successor and drains old streams/backoffs without a deadline; status adds
  answering `pid` and stable `listener_inode`. Legacy replacement waits for the whole exact old task group and its
  captured listener, not leader cmdline disappearance, then verifies positive newcomer readiness. If replacement
  fails after that stop, the shell reports DOWN after stopping the old PID, not “existing processes were not replaced”;
  an initial failed bind/capability leaves the healthy old owner untouched. Until Manager installation, old live behavior is unchanged.
- `oc.sh session ledgers` shows each Ledger's held items as groups (name and count; an item joins a group with ` · group=‹name›` on its Curation line) and every open item still needing a fate; `items` lists a group's items by condition, `curate` appends fates or groups for chosen items or whole groups, `bundle` promotes any chosen items into one new AP. `--full` prints whole notes; repeatable `--program "[ap:X]"` scopes any of them. Details: `oc.sh session ledgers --help`.
  Ledger content, discovery and stamp checks read the daemon's existing in-memory cache, not the Workflowy API.
  For a multi-command pass, `oc.sh session ledgers batch --file curations.json --session 227` takes a JSON array of
  argument arrays, e.g. `[["curate", "--program", "[ap:P]", "--ids", "CF-01", "--fate", "forgotten · done"]]`.
  It shares one daemon connection and one invocation-local read set (never a persistent cache), runs in file order,
  updates later selections after its own successful appends, and stops at the first unsuccessful command. Existing
  single-command forms and their output are unchanged.
- **Tests (all in WSL):** run targeted files in the background with `bash scripts/run_tests.sh scripts/test_example.py`.
  One-time setup: `bash scripts/run_tests.sh --setup` creates or updates
  `~/.local/share/opencode-companion/test-venv` with `scripts/requirements-test.txt`, including the MCP SDKs,
  HiGHS / NumPy and the historical replay's OR-Tools dependency. Setup modifies only this test venv, building in
  a temporary folder and renaming it into place, so a call that starts during the setup never picks up a
  half-built venv.
  An explicit `OC_PY` wins; otherwise the launcher prefers the test venv, then the existing NEXUS WSL venv, then
  `python3`, using the first with every dependency. If none is complete, it runs the first with pytest and names
  missing packages on one stderr line, rather than silently skipping solver or SDK coverage. A complete run adds
  no launcher output. Pytest always receives `-rs`, so every skip and its reason appears in the summary, and
  always one `-q`; a caller's extra `-q` or `--quiet` is dropped with one stderr warning, since `-qq` would drop
  pytest's final count line.
  The launcher disables bytecode and pytest's cache, uses a short private ext4 temp root, and removes that root
  on exit. For another WSL venv, install the same requirements and set `OC_PY` to its Python.
  Only when assigned, the broad run is `bash scripts/run_tests.sh scripts --ignore=scripts/test_opencode_server.py
  --ignore=scripts/oc_mcp_silence_test.py` (about an hour serially), then `bash scripts/run_tests.sh scripts/test_opencode_server.py`.
  `oc_mcp_silence_test.py` is a live check, not a suite test. Windows cannot collect the suite (`os.getuid` and `fcntl`).
  **`--parallel N` (opt-in; needs the pinned `pytest-xdist`):** pass 1 runs everything not marked `exclusive` in N
  processes, a whole file each (`--dist loadfile`), each with its own basetemp and `TMPDIR`; pass 2 then runs the
  exclusive group alone and serially: the files and tests in `EXCLUSIVE` (`scripts/conftest.py`, each with its reason:
  wall-clock bounds of 2 s or less, performance budgets, loop lag, real-process proofs, ids that change per collection)
  and any test marked `@pytest.mark.exclusive`; `test_run_tests.py` fails on an entry that names nothing. A caller's
  `-m` narrows both passes; each pass prints its own summary, the runner a last stderr line with both exits, and the
  exit is the first failing pass's. Test ids must be the same in every collection, or xdist refuses the whole parallel
  pass and names the difference: give the parametrize fixed ids, or list the test. A new tight timing assertion goes
  in the exclusive group too. Without the flag the run is serial.
- **No version gates:** `scripts/test_no_version_gates.py` fails when non-test code anywhere in the repository
  compares against, or allowlists, an exact version of an external tool (Claude Code, OpenCode, CodeNomad): a tool
  update must never silently switch a feature off. Check the capability the code relies on instead, failing closed
  per record or process, or keep working with a visible warning.

## The codebook row of a seat (`--row`)

A start can record the codebook row the session fills (`sessions.row` in `engine.sqlite3`). The closed code list is
`config/allocator-providers.json` `background_work.rows`; run `oc.sh seat rows` (`--json` for JSON) to print every
declared code and its foreground/background flag. Optional `--row CODE` on `oc_seat quick | dispatch | fork`,
`quick --fork-self` and `oc_quick` sets it explicitly (e.g. `--row RESEARCH.measure`); an unknown code is refused
before anything starts. `oc.sh room` (`Room.session`) reads the stored row and role across OpenCode, Claude and
Antigravity.

## Program and socket attribution

A worker start names its actual program and socket. An optional codebook row classifies the work;
`oc.sh room session SID --json` reads those recorded facts. A follow-up message does not reassign
the recorded socket. The current seat CLI offers no per-seat work-line writer; a separate work-line
feature must not be inferred from the program, row or prose in an instruction.

## Read once, independent seat jobs

Use an ordinary lead seat whose socket assigns the reading and its result home. Choose the actual registered
agent for that work; the reading role is an instruction, not a special parser mode:

```bash
bash scripts/oc.sh seat dispatch --agent AGENT --lead \
  --socket '[ap:READING]' --program '[ap:PROG]' --no-wait
bash scripts/oc.sh ring --on M-‹m1_id›
bash scripts/oc_seat.sh fork --base RETURNED_BASE_ID --socket '[ap:JOB1]' --no-wait
bash scripts/oc_seat.sh fork --base RETURNED_BASE_ID --socket '[ap:JOB2]' --variant high --no-wait
# F is an actual authorized reading amendment, with its result home
bash scripts/oc.sh steer --sid BASE_ID --writes --file F
# ring on that send's actual M number before using the extended reading
bash scripts/oc.sh ring --on M-‹n›
```

Copy every returned id. The reading socket assigns background reading and a stop, not author work. Fork the
**completed base directly for each independent job**, never the previous author. Each job has its own authoritative
socket; the inherited conversation, including settled tool results, is already-read background, not permission to
continue the base's task or write its socket. A job's socket may still require current/additional reads.
Additional reading needs an explicit assignment and write authority. Steering sends that input but
does not reassign the recorded socket. There is no pre-pass-specific extension act or extension receipt
that enforces a reading-only role. Verify the actual input's completion before another fork: later forks
inherit completed reading; earlier jobs do not change. A new reading seat is another explicit choice.
Manifest bases use the actual returned base session id too: the Manifest AP is the input page, not the native session id.
A fork's supported thinking-level request is described below; it is not a cache-hit certificate.

Native Claude forks keep their base's login and monthly/annual credential route through the existing
parent-affinity rule, not the allocator's new-work default. Fresh work keeps that default.

**Owned Claude base warmth.** `oc.sh base_warm` reads `Room.warm_bases`, Claude program-seat holders and
their waiting rings. An open Claude session is retained by an active horizon or waiting rings on its held
program seat, unless released or its program is sealed. A close request also stops retention; only a sealed program
stops it through the program-lifecycle check, not done or halted stance. The default explicit horizon is eight hours.
When due, the warmer sends one keyed queued Mail notice as `job:oc-base-warm`, not a direct native call.
It skips an existing waiting/passing warm notice, a warm notice created within 50 minutes, or a completed-call
`context_at` within 50 minutes; null `context_at` does not skip. `oc.sh base_warm release SESSION` stays off
until explicit `oc.sh base_warm arm SESSION --max-age SECONDS`. `status [--all] [--json]` reads the recorded
retention and due facts; `install` and `disable` manage the timer through the unit registry without enrolling old sessions
or clearing retention rows. This is a Claude-only mechanism, not OpenCode warming. A queued notice is not completed
cache maintenance or proof of the required work-aware quiet settlement and coverage. Full operation:
`claude-headless-host.md`, *Companion Claude CLIs*.

**Cache evidence.** `oc.sh seat info ID` reads declared Room session fields; `--tail N` is display-only,
not a generated cache-hit account. Use actual native assistant-call usage for the first **NEW model call**
(tools allowed), against the last completed call in that fork's copied history. The authored comparison in
[ap:MCC7MG] uses raw input/read/write/full-input, **new-input cached %** and **base-input coverage %**.
Coverage is approximate and can exceed 100%. Its OpenCode convention is ≥90% coverage HIT, <10% MISS,
otherwise PARTIAL; the separate Claude convention is 95%. This is not an automatic CLI report.
Missing evidence stays PENDING/UNAVAILABLE with a reason. A MISS changes cost, never permission or inherited reading;
recall alone is not a HIT, and a HIT does not prove socket obedience. Level/date/runtime/provider retention can make a
fork cold; no TTL or universal warmth is promised. Follow-up spend and text remain follow-up-only; a retained original
fork comparison is not evidence of follow-up warmth.

`oc.sh cache_check` keeps its simple-turn diagnostic; its opt-in feature smoke is for explicitly owned scratch
inputs and real post-merge proof, not something ordinary dispatch/wait runs automatically. Upgrade `--check`
reports schema/SOURCE compatibility, not provider-cache retention or candidate-binary execution. Script-only seat
changes need no service restart; installed plugin/config changes still use the existing activation procedure.

## Seat bases, follow-ups and live model preflight

- **Manifest seat bases (`create`, `fork --base`, `list`):** `oc.sh seat create` reads from the
  `## Manifest` heading through the end of the conductor's input note and sends that section as literal text
  in the base's first Mail input. It records `role: base`, the program and the Manifest page as its socket,
  retains the session after a done stop, and prints the actual session id. Each invocation makes a new create key,
  not content-addressed reuse. The command does not parse or render the resource grammar: the assigned map,
  SkyView and material order and the base's actual reading Result remain distinct. Full automatic rendering and
  item-error parity remain required features, not effects of a successful create ([ap:MCC7MG], [ap:QBMHEQ]).
  Use `oc.sh seat list --program "[ap:PROG]" --role base` for the open Room inventory.
  `fork --base ACTUAL_BASE_SESSION_ID --socket "[ap:S]"` assigns a new job to the copied conversation; its
  first input names the base, role, job socket and recorded program, not the full job briefing. The socket supplies
  that authority. Add `--keep-open` when later assignments to the fork are intended. Read the base's Result before
  claiming its material was loaded, and reconcile actual Room session and Mail facts after an uncertain start
  before choosing a continuation or replacement. Provider retention and a cache hit are not promised.
- **Thinking level (`--variant`):** fresh `create` and `dispatch` use the selected request from the chooser.
  Agent model/effort defaults come from `config/agents.toml` through `agent_catalog`, not generated Markdown.
  A selected ladder candidate can supply its effort; an explicit `--variant` takes precedence there.
  OpenCode `fork --base` inherits the recorded requested model and effort, with a separate `--variant` request
  when changing the child's effort; it does not accept an explicit `--model`. This is distinct from the
  Manager/Conductor self-fork paths. Generation resume is described separately below: it sends no assignment.
  The requested choice, native effective model and observed cache usage are separate facts.
- **Follow-up input:** write the authorized instruction in F and send it with
  `oc.sh steer --sid SID --writes --file F` for a work amendment. Choose the actual kind for other messages
  (`--rules`, `--writes` or `--asks`); a question requires its correlated answer, not a scraped turn.
  Read `oc.sh room session SID --json` for current facts. Missing model, context, timestamp or target stays
  not known. The worker's own `context_status` and reported capacity also inform continuation.
  A message naming a new job note does not update the stored socket.
- **Generation resume:** `oc.sh seat resume SID [--model MODEL] [--variant LEVEL] [--follow-up] [--json]`
  starts the next open Claude or Neon generation with NO input. OpenCode has no generation resume.
  `--follow-up` declares admission mode; it does not send a prompt or return a first-input M number.
  Model and effort choices go through the actual resume owner; no default is inferred from an old example.
  A live in-generation `apply_effort` does not rewrite `sessions.effort` (core amendment D-3).
- **First-input idempotency & live model preflight (OpenCode):** ordinary `quick` dispatch creates the session
  and commits its first Mail input in separate transactions through `oc_seat.dispatch_two_tx`.
  Its pre-start `Room.message_by_key` read returns an already committed M1 for the same key without another start.
  That is not an atomic native-start-and-input act: an unknown result still needs the actual Room session and Mail
  facts reconciled before a retry. A committed input or keyed reply is not a native delivery guarantee or a completed
  worker Result. On OpenCode, `/api/model` catalog reads remain fail-closed without
  falling back to a default model.

## Unattended execution readiness

The separate native Claude transport foundation is `scripts/claude_host.sh` / `claude_host.py`:
a persistent private local host on the official Linux CLI/Max login, with exact send receipts,
raw replay and allow-by-default logged stdio permissions. It is independent of the pane and
OpenCode; supervision, verified native controls and guarded Manager pane Send are implemented,
but production activation and the whole-Workflowy-result check remain operator gates. Start/client/state
contracts: [Claude headless host](claude-headless-host.md); launch, activation, receipt/incident
review and daily-driver checklist: [Claude Manager](claude-headless-manager.md). Its maintained
per-run profile is `config/claude-headless-settings.json`; global Claude settings/login stay unchanged.

`bash scripts/oc.sh permission_preflight` checks actual Location policies, MCP readiness and pending
native permissions/MCP Forms without approving or activating anything. Execution certification
requires fresh stored native/SSH sentinel tool receipts; a clear queue alone is not PASS.
See [the no-click preflight and rollout guide](unattended-execution.md) for the scratch-only
payload, route matrix, held activation and rollback. Repository policy edits remain **prepared**
until the normal idle-only restart, then need post-activation certification.

## Conductor step and handoff

- **`oc.sh step "[ap:P]" --return "[ap:R]" --jobs-file F [--dry-run] [--json]`** (`scripts/oc_step.py`, U2-P11 /
  Design §10.1): a small, page-blind, journal-free keyed dispatch act. It validates caller identity (`I-3`) and the
  `program:[ap:P]` seat hold, never reads `--return` (or any Workflowy page), writes no journal/continuation/page/stop,
  and waits for nothing. Each job entry is deduplicated by its M1 key `step:[ap:R]:‹key›` via `Room.message_by_key` and
  dispatched via `oc_seat.dispatch_two_tx` (`ring_to="program:[ap:P]"`, `no_wait=True`, `return_ap` in M1's body),
  returning the started `message_id`, `session` and `ring_id`. See [conductor-return-loop.md](conductor-return-loop.md)
  and [conductor-loads.md](conductor-loads.md).
- **`oc.sh handoff`** (`M2`/`C1` operational handoff client): seats the successor Conductor and sends its first input
  in one store act; final client flags reconcile in `10d`.

## Conductor sessions (`oc.sh room`)

Managed program and session state lives exclusively in `engine.sqlite3` (`programs`, `sessions`, `messages`), read
through `oc.sh room` (`Room` / `I-4`). The old Workflowy root session registry and archived session-part notes are
retired. `oc.sh seat close ‹S›` and `oc.sh room close ‹S›` close sessions explicitly; `oc.sh seal "[ap:P]"` records
program lifecycle and closes its exact cohort returned by the seal transaction.

## Steering: `oc.sh steer`

> Operational `oc.sh steer` / `oc.sh ask` client edges (`M2`) reconcile in `10d`. Dan's cut `[ap:U2PV19]` permanently removed `steer --offer` (`oc.sh ask` offers and Desk `oc.sh desk run --offer-token` stay).

`oc.sh steer` commits one Mail message addressed by the caller's explicit program, standing-seat or session
operand. A body label is not delivery, handling or proof of ruling authority.

- **Targets:** a positional `[ap:P]` or `program:[ap:P]` names the program recipient; `--sid ID` selects an
  exact recorded session id, not a unique-prefix lookup or a socket-to-session resolver. With `--sid`, an optional
  positional AP does not choose the recipient. Do not combine `--manager` with a positional program or `--sid`.
  The bare `--manager`, `current` and `inbox` address `role:inbox`; `--manager desk` addresses `role:desk`;
  `--manager primary` addresses `role:primary`. Selection follows those operands, not watch coverage or a page tag.
  `--manager NNN` reads the recorded primary-seat number; `NNN-x` reads that primary's recorded `manager_sub`
  children and exact label, with pagination. `--manager ID` reads the exact session row. Manager-target admission
  requires the actual primary holder: current or former primary holders and `manager_sub` callers are Managers;
  `manager_fork` alone is non-Manager. A non-Manager may send `--asks` only to the current primary or an admitted
  open sub-session, with a 1,500-character body cap. Missing facts and closed targets are reported, not inferred.
  Intended inbox fallback, complete coverage and notice integration remain required, not effects of this decoder.
- **Message kinds & sender labels:** `--file FILE` reads UTF-8 text (`-` = stdin). Choose exactly one of
  `--rules`, `--writes` or `--asks`; `--asks` commits kind `ask`, while the other two commit kind `steer`.
  Preserve the actual ruling grant: a Manager relays Dan's actual words or its delegation, a Conductor redirects
  its own program, and a worker or lead seat redirects its own helper. Admission and labels do not certify that
  complete authority or ownership policy. The composer uses recorded primary-seat metadata and an integer seat
  number for `Manager-Session-NNN`; `--rules` without `--under` uses `Dan rules:` and the relay suffix.
  With `--under`, that Manager speaks under the named delegation; other ordinary callers use `session ID`.
  I-3 missing session identity is refused, not treated as Dan's terminal. Truthful Dan-origin labeling and
  complete role-specific label projection remain required. `--adds-file F` appends the caller's reading separately;
  the labelled `Manager-Session-NNN adds (its reading, not Dan's):` prefix belongs to the relayed-Dan composition.
  Only one file input may use stdin. Named senders end `(from SENDER, not Dan)` without a shell reply command;
  older `reply with` and role labels remain display/history recognition, not current emission.
  `--allocator` requires the held allocator seat; `--desk NNN` requires the held Desk seat and matching number.
  `--tripwire` requires attested `job:oc-tripwire`, `--asks`, the current primary target and at most 8,000 characters:
  use `--manager primary`, not the inbox route. Speaker flags do not replace the actual ruling grant.
- **Recording & worker steers:** Workflowy capture requires explicit `--record`, independently of sender label
  or Manager admission. `--socket` chooses the parent; otherwise an exact-session target needs the target's recorded
  socket, a standing-seat target needs the caller's recorded socket, and a program target needs the program's recorded
  `notes_ap`. There is no root or ConductorState fallback. Capture precedes Mail commit, and freeze follows it:
  a post-commit freeze failure does not undo the committed message. A keyed retry can return the existing receipt
  before capture; required filing is not supplied by an admission check or a `Dan rules:` label.
  The CLI has no current worker-reminder injection: `--no-reminder` is parsed, but `_compose_body` supplies no
  reminder to `compose`. The direct-steer reminder remains required. Direct-session context handling uses
  `--force-context`, not an idle-worker override; it sends on unknown context and can refuse at a known land-by line.
  A pre-commit refusal commits no new message; read the actual reason and any supplied remedy. A complete
  replacement command is not guaranteed.
- **Delivery, queueing, disposition & dry run:** asks and steers default to the next supported native pause between tool calls.
  Explicit `--queue` holds the message until the current turn ends; it does not change an ask's correlation.
  Post-commit and keyed-retry receipts read `Room.recipient_disposition` (the single delivery-aware evaluator shared with
  `MailWorker.check_claim_predicates`) to warn honestly on `holder_closed`, `no_holder`, `program_sealed`, `target_closed`,
  explicit `--queue` Neon turn-boundary holds, and `not known`/`passing` holds without dropping rulings or issuing false
  holds on ordinary steering; open `program:` targets also print an advisory-only context note without refusing.
  `--wait --max SECONDS` and `--deliver-wait SECONDS` observe committed Mail state read-only; neither chooses
  a different delivery path or resends the message. `--dry-run` validates and previews without sending.
  Allocator queue inputs are separate typed writes through `oc.sh allocator_queue`;
  see *The allocator overlay* below. Sending a steer does not itself prove a hold was released.

## The boom

> Reconciled against joined `O3` (`scripts/oc_boom.py`, `config/boom.json`, `scripts/engine/prog/boom.py` schema `prog.boom` v3, `oc-boom.{service,timer}` with D-782 `TimeoutStartSec=21540` / `TimeoutStopSec=21540`) and Dan's `[ap:CDRNX9]` Cut 1 at `d2/part2 @ c0d11e6e1`; `oc_view.py` retains a Unit 9 Cut-1 answer-checker CLI flag cleanup seam for the final changed-dependency check.

For burn rather than status, `oc.sh view --usage --since 6h` reads the SQLite ledger in seconds without a model
or agent. It splits provider spend by named program and Manager lane, gives the window and ledger freshness,
and takes `--program '[ap:PROG]'` for a role split or `--json` for the same data. See [Burn per program](usage-db.md#commands).

`oc.sh view` alone is the NOW view (`scripts/oc_view_now.py`) over the collected Room inventory in the selected
window, default 48 hours (`--since 6h`, `2d`, `90m`), plus observed busy sessions outside it. It sorts paused
programs first, then running, needs-you and finished. Needs-you means a halted card or recorded attention when
the program is not paused, sealed or busy. Needs-you, paused and finished rows show the first open Owed item
when present; a running row shows the open Owed count. Compact selection keeps the ten newest finished
programs and collapses idle jobs/sessions into omission counts; `--all` lifts display caps within the selected window,
not all history. Starred programs needing attention beyond the window get a separate line.

Session inventory comes through `Room.open_sessions` and paged `Room.sessions_born`, with explicit recorded
session lookups and program-seat reads when needed. `Room.programs` / `Room.program`, `ProgramCards.load`
and `Room.marks` supply program lifecycle, canonical card/Owed/report and star facts. History supplies labelled
archived program units, including eligible fully trimmed rows marked `📦 trimmed (in History)`. This is not a
native-process census. Selected verbose messages use `oc_view_reports.report_messages`, which chooses the
native reader from the recorded Room engine; busy OpenCode relay markers use proxy status.

Text rows show program kind and observed Eastern activity range. JSON `agentCount` is the larger of the
collected program member count and History's recorded conversation count, not an exact lifetime union across
three engines. Text does not print that agent count. JSON also keeps `updatedAt`, `firstAt`, `programKind`,
`lastAt` (milliseconds), `firstAtEt` and `lastAtEt`. Session display tokens come from Room's recorded `shows`,
not a shell-registry scan or quiet-grace timer. Unknown remains unknown; read failures stay visible rather than
certifying idle or completion.

`--records` requests Room pointer lines from `Room.program`, `Room.seat` and `Room.reports`, not a Workflowy
root-note read. `--no-workflowy` suppresses this branch despite its Room-only implementation; it is not an
account-generation switch. `-v` expands all needs-you programs plus enough newest running programs to reach
ten blocks, retaining at least three running programs when available; `--all` expands every collected program.
All-program text uses compact cards, the current Conductor's newest two selected messages, latest observed
tool call and up to four other busy sessions. A named `oc.sh view "[ap:PROG]" -v`, whatever its age, uses the
whole recorded card projection, records pointers, selected current and previous Conductor texts, latest tool
and up to eight other busy sessions. With generation enabled it also requests the **standing account**
(`scripts/oc_view_summary.py`), written by the sealed writer from
the program's records: two or three plain opening sentences (where the program stands, whether anything is
blocked, what Dan or the Manager must decide, or that nothing needs him, so *what needs my decision?* needs no
question), then **FOR → THE STORY SO FAR → STATUS**. The journey and
substantial remaining work precede the leading edge;
length and Markdown structure grow with relevant developments, not Conductor count or a word quota. Units and
waves are named by what they mean. The writing habits fit any program, technical or not: the few consequential
developments told as situations, routine grouped without hiding a gap (approval, an unchecked claim, evidence, an
unweighed risk), each consequential claim or number with its record and a measured result with its comparison;
human, Navigator and earlier model-written accounts are commentary (a program's own drafts and deliverables are
the work); a program that delivers somewhere Dan or others read says when it last did and what is not there yet.
Newer reports, decisions and messages, and the whole Ledger's later
Curation/dispositions, take precedence over stale card/state/status cells. The stages the work actually reached
stay distinct (code: implemented, tested, reviewed, accepted, activated; a document or message: drafted, checked,
reviewed, approved, sent). `--no-summary` leaves the account out: none is shown or built and no
model or agent runs, a question or tool mode included (every other account option yields to it), while
`-v` still shows the rest of each block at once; `--summary-model MODEL[:EFFORT]` or `OC_VIEW_SUMMARY_MODEL` selects the standing account's sealed
writer (default `claude-opus-5-5:high`, an unsuffixed model retains medium; refused beside a question). Explicit flags
and their environment overrides win over defaults. During Claude-less days, an enabled `crunch_overlay:boom` ladder in
`engine.sqlite3` (`oc.sh room allocator ladders --scope crunch_overlay:boom`) replaces the boom gatherer/answerer
ladders without any crunch JSON file. `sealed_opencode` (OpenCode's public `experimental.generate.text` stopgap: one
stateless combined prompt, explicit model and effort, no tools, MCP or session history, no automatic retry or Claude
fallback) stays opt-in only.

`--research-agent AGENT` explicitly requests a gatherer; `choose_boom_seat` routes the request through the
declared stage ladder and current seat-choice owner. A refused or unknown choice is an actual result, not a
promise to substitute a default agent. Program-scoped builds read `Room.program(P).excluded_families`, and
`read_stage_exclusions` reads that policy again before a stage starts. A missing declaration gives
`exclusions_not_recorded`; only the authorized caller supplies its actual value through
`oc.sh room program-meta set "[ap:P]" --exclusions FAMILIES`.

Scope must resolve to an actual recorded Boom program or a recorded session/socket's program, or be explicitly
declared with `--programless --exclusions FAMILIES`. The latter list is caller-supplied, not a program-policy
override or an inference from the title. An unknown target is not implicitly programless. These scope and seat
facts do not prove a program-filtered App cast, finder policy inheritance or automatic model recovery; those
intended features remain unresolved where their current owner is absent. A running or expanded program's Conductors are
read whatever their age, so bare `-v` and named `-v` share the program account, not two caches. A
recurring check-in that needs what moved runs `oc.sh view -v --since 1h --no-summary`: the same NOW selection
and compact all-program blocks without account display or generation. Add `--records` for their Room pointer
lines. A named `oc.sh view "[ap:PROG]" -v --no-summary` uses the whole recorded card projection from
`ProgramCards.load` and `render_note`, selected current/previous messages and busy-session lines. The card
retains Purpose, Progress, Result, open Owed, Seal and Reports when recorded; a missing card is explicit.
Its Workflowy page is a one-way rendering, not the card source. Keep authored prose short: the main prose
fields and rendered Owed text warn past 700 characters and refuse past 1,400 at write time
(`program_cards.WARN_CHARS`/`MAX_CHARS`), with Progress normalized to one line. These limits do not bound
the whole rendered card.

Named blocks keep the current Conductor's newest five selected assistant texts plus its newest observed
round's texts, and the previous Conductor's selected closing turn with at least its last three texts when
available. Messages keep 350 characters at each end (`TEXT_CROP`), or 700 and 900 for the previous final
(`FINAL_CROP`); short messages remain whole. All-program text shows the current Conductor's newest two
selected messages, cropped further to 160 characters at the start and 100 at the end, and up to four other
busy sessions instead of eight. Read gaps remain visible. There is no fixed time or token-size guarantee,
complete-history certificate or new account build on this disabled-summary branch; it pushes no Markdown
modal. JSON keeps the same collected detail with `summary.status: disabled`.

`--no-summary` belongs to NOW: the compact list already calls no model, while a named program needs
`-v --no-summary`; the non-verbose named selector rejects this option. Three routes stay distinct: `-v`
requests the standing account, a question goes to tool mode, and `-v --no-summary` returns selected observed
material without an account build.

**Finding a program: `oc.sh view --find-file F`** reads the actual question file (`-` reads stdin).
The finder builds a fresh index from Room programs, cards, live sessions and recorded fork results, with
labelled History program and fork-date reads. `--since 30d` selects the requested window. It does not depend
on a six-hour Workflowy title cache. Results identify actual programs or recorded fork results with their
match reasons; read the returned source and status rather than infer a match from a title.

`--find-agent AGENT` is an explicit request; there is no environment override. The current finder run is
programless and initializes `exclusions` to an empty list. There is no automatic exclusion-policy inheritance
from the programs being searched. That policy gap remains unresolved, not permission to infer an exclusion
list, add an unsupported flag or treat the search as a policy-filtered route.

Every new question starts a fresh run with no one-hour answer cache. `--wait-on find-…` observes the actual
named run; it sends no new question. Read ready, failed, cancelled or still-searching output as reported.
A Manager runs the search in the background and keeps answering Dan. `prune_runs` retains the newest
KEEP_RUNS finished receipts (currently 200) by recorded finishedAt; nonterminal runs and missing completion
timestamps are not removed by that selection. It removes only the selected run's recorded scratch when its
path matches that run. This is count-based receipt retention, not a seven-day sweep.

**One verbose boom, look or ask.** `-v` with no question shows the program's **standing account** (the empty
question): the latest stored account plus live context. A look checks its records for eligible changes; nothing
rebuilds on a schedule. `--hint-file F` asks one
named program a question (`--hint "…"` for a short one), and every question is a tool question (*Tool mode*, below: agents with tools dig,
about 15 minutes), with its own cached answer (one per program × question) built from the program's records,
never on the standing account or another answer; a question with no program named, or several, refuses (*a
question goes to one program: name it; with no question, -v shows every program's standing account*). The answer
keeps the boom's account rules, a brief earlier trajectory, material contrary evidence, current obligations and
source gaps included. Agents pass the question on stdin with a quoted heredoc. **A Manager runs every verbose or
question boom, `--find` and any `--wait`/`--wait-on` in the background** (Claude Code: Bash `run_in_background: true`, `timeout: 3600000`;
OpenCode: the shell tool's `background: true`) and answers Dan meanwhile: the command's end is its doorbell. Only a
compact `oc.sh view` (no `-v`) stays in the foreground; it returns in seconds. A fork boom may wait in its own
foreground (`--wait 540`): it blocks nobody. **What each reader receives, stage by stage** (the packet, the
always-read frame, the references block, the table of contents, each threshold, how the gatherer's list becomes the
writer's or the answering agent's prompt) is set out for Dan in the Manager App's ❓ Help, *The boom, stage by stage*
(`transcription-pane/static/help-content.js`, section `boom-stages`); the paragraphs below are the operator's detail.

```bash
oc.sh view "[ap:PROG]" -v --hint-file - --wait 3000 <<'EOF'
Why did unit 3 change its approach, and what does the code do now?
EOF
```

`--hint TEXT`, `--hint-file PATH` and `--hint-file -` are mutually exclusive and normalized identically (line
endings become LF, trailing newlines go), so the same words make one key (with the same earlier questions
attached, below); whitespace-only is the standing
account; case, internal spaces and Unicode separators are preserved. Model/effort/policy are compatibility
properties, not key fields. `--wait SECONDS` waits for the standing account's freshness check and any eligible
replacement, even on a cache hit. A stored tool answer within its hour returns without waiting; past it `--wait`
waits for its check and any delta (*A question asked again*, below).
If the receipt is still pending, it shows the known view and exits 2 (0 for proven Manager text) with one
`--wait-on RUN` line: run it again (`oc.sh view --wait-on RUN --wait 540`; a Manager, `--wait 3000` in the
background), never resending the question. A Manager's own foreground wait stops at 30 s (`oc_view_now.manager_call`
finds its call in its Claude transcript or OpenCode history; any other caller waits as asked), and its line says to
wait again in the background. A waiting call creates no Workflowy marker. A Manager's **fork boom** is optional: the same call from a fork, its
final LF UTF-8 output appended once, byte-exact (`node.append_note text_file`), to the fork's Result.

**Follow-ups.** Before a question's key is computed, one sealed call in the foreground (`oc_view_run.follow_up`,
`oc_view_summary.combine_questions`; `--combiner-model`, default `claude-opus-5-5:xhigh`, measured at 3–10 s on 5–17K
tokens) receives the question and the program's last 10 distinct stored questions (oldest first, each with its newest
whole answer and its time; never the same words), plus Dan's own newest three when agents' questions have
pushed them out of those ten (`THREAD_HUMAN_RESERVE`), and replies `{"base": N | null, "related": [N, …]}`
(contract [ap:NO3P6I] §1.7; `COMBINER_RULES`, round 2's Part C with E3's Fix B, [ap:KLWN5E]). `base` is the one
earlier question the new one repeats or nearly repeats; `related` is every other whose answer looked into what the new
question asks, or part of it. An explicit reference always counts; an answer that looked into something else never
does, even when it mentions a name, record, file, number or fact the new question also names. It selects, never
rewrites: `follow_up` attaches base and related alike, oldest first, under *Earlier questions about this program*,
and keeps the base's key as the decision's `base` (null on the bypass and on a failed call); a base makes the question
a near-repeat, answered as a delta on that answer (*A question asked again*, below), its key still including it. The other candidates reach the gatherer
one line each, with the same test as one choice (`COMBINER_BAR`), and it may add one with an `earlier N` line. Past 80K
tokens across the ten (`THREAD_GUARD_TOKENS`) no call is made: the gatherer gets all ten (an answer over 4,000
characters elided around its file's path) and picks with `earlier N`. The attached keys join the question's key in
order, so the same words in another thread never share an answer; with none attached, the key is a plain question's.
The decision is kept per question's words (`threads.json`, `words|tools`) until another question is answered, so a
re-ask, a poll or `--wait-on` makes no new call (a decision kept before `base` reads as base null); a failed call
answers the question on its own, with a note. The entry
records the attached and dropped questions (`thread`), projected additively as `detail.summary.thread`.
Beyond the ten, up to 40 older questions (`OLDER_QUESTIONS`, from the history below, one per distinct words) reach
the gatherer one line each in the same form, naming their records, under *Older questions about this program*; it
attaches one with `earlier N` too. **`--standalone`** is accepted and ignored, with one line on stderr: every
question joins the program's shared history (a stored `standalone` mark no longer keeps one out; `--wait-on` still
takes a legacy receipt's mark, so its second look keeps its key).

**The history** (contract [ap:NO3P6I] §1). Every answered question is kept for good as a slim record,
`view-summaries/v2/‹program›/questions/‹run id›.json` (`v`, `runId`, `program`, `key`, `question`, `answer`,
`askedAt`, `answeredAt`, `asker`, `nodes`, `size`, `partial`), written at publication beside the entry, one file per
run (a second publication cycle of one run is `‹run›-2`), so a `--refresh` never loses the earlier answer. The sweep
never removes it; the heavy entry beside it (cut, manifest, fingerprints) still ages out. `asker` is `{kind, session,
runtime, program, own}`: `kind` is `oc_managers.caller_identity` on the receipt's caller (`manager`, `fork`,
`conductor`, `worker`, `lead_seat`, `helper`, `inbox`, `session`, `unknown`), `prompt_author` with
`--prompt-author`; `own` when the asker's program is this one. Entries stored before the history are backfilled once,
on a program's first history read and by every sweep before an entry can go (legacy asker: `prompt_author` when
marked, else `manager`). `Cache.questions(since, limit)` reads them, newest first. Looking is free (no build, no model,
no Workflowy write): **`oc.sh view "[ap:PROG]" --asked [--since 7d|ISO] [--limit N | --all] [--json]`** lists them, 10 by
default (`--all` or `--limit 0` for every one; `+N more older · --all` when capped), one row each: `‹run› · ‹YYYY-MM-DD HH:MM›Z · ‹kind›[ own] · "‹question, 100›" · ‹size› ·
‹[ap:node] | no node›` (`--json`: the records without their answers); **`oc.sh view --answer RUN [--json]`** prints one
word for word (a header, `Question:`, `Answer:`; over 400 lines, its head and tail and where the whole text is; an
unknown run: exit 1, one line). **The answer node** `🧾 Answer · ‹run› · ‹the question's first words›` (its note: the
header line, `Question:` and the question, `---`, then the answer byte for byte, verified by an exact read) is written
by the boom under every **`--keep-under S`** (repeatable; also with `--answer RUN`; a joiner's are appended to the
receipt's `keepUnder`): a build's by its owner at publication, a stored answer's by the command at once; with none,
under the run's own `🧰 Boom answer` socket. One node per (parent, run): an existing one is verified, never
duplicated. It prints `🧾 Answer [ap:…] under [ap:S]`, or one `⚠️` line: a failed write never fails the answer. The
packet, its changes and the metadata probe leave `🧾 Answer ·` nodes out (`oc_view_story.without_answers`).
**`--prompt-author`** (a quick program's prompt author asking about its own program) is the opposite: an ordinary
question in the same thread, under the ordinary key, marked `promptAuthor: true` on its receipt and on its entry only
while every ask was the author's (Dan asking the same words, or joining its build, makes it his). **Who asked**
(`oc_view_cache.agent_asker`): a question is Dan's from his Manager, a fork or no session, and when it is legacy and
unmarked; any other `asker.kind` is an agent's, named by its kind and, where its program is known, as this program's own
or from outside (the new question's from the caller's own identity, or `--prompt-author`). Once an agent's question is
a candidate or the new one, the combiner, the gatherer choosing with `earlier N` and the answering agent's thread see
who asked each (`COMBINER_ASKERS`): Dan's bare "following up on that" means his own most recent question it fits, while
a clearly related agent's question stays selectable; a history of Dan's alone is unmarked. An agent's question is
headed as that agent's in the answering material and the gatherer's first message (`question_head`), and both briefs
say who asked it (`waiting_paragraph`); Dan's own prompts are unchanged. The asking session,
read from its own environment (`callerSession`), and any caller that joins the build are named in the gatherer's and
the answering agent's briefs, and in the chained-ask request, as waiting: never asked and never paused. This is
prompt-only: `oc.sh ask` and `steer` do not refuse it. `--wait-on` takes the flag from the receipt. To copy an answer
byte for byte, keep it with `--keep-under`, or take its run id (JSON `detail.summary.update.runId`, or `build.runId`
when `cache.focusMatched`), wait with `oc.sh view --wait-on RUN --no-summary --wait 3000` (a pure wait: 0 ready, 4
failed, 2 still building), then `oc.sh view --answer RUN --json` (its `answer` field), never `summary.text`, which
carries a fallback label or the live messages.

**Immediate display and the common background owner.** Without `--wait`, a verbose request displays its requested account first,
else a labelled fallback: for the standing account, the newest standing account (an earlier boom version's accounts
stay readable) or the newest answer to a question; for a question, an older answer to the same words if one is
still kept, else the newest standing account (`oc_view_cache.newest_standing`), else none, never another
question's answer. Its generation time, writer and coverage remain those of the account actually shown. A cached
standing account says when a freshness check or replacement is pending, or a replacement has failed.
With no account it returns the useful core/card and live messages, `summary.status: skipped` and a pending
descriptor, not a made-up summary or a wait for the model. Recent messages are collected from the native hour
set, including relevant handoff Conductors and a quick job's primary worker, deduplicated and chronological, in
whole rounds: a round the hour touches comes from its opening, even before the hour (at most 400 native rows back
on OpenCode, said when cut), each message marked *written along the way* or *its round's final reply*. The
total display starts at 64 KiB UTF-8 including framing; retain the newest suffix and head/tail excerpts with
explicit omitted counts. It is not an AP-change dump, a model-input cap or a stored model conclusion.

**Budget, ceiling and route (the standing account).** The background owner gathers the deterministic packet (one
cached scry, seconds), composes the direct prompt (the whole packet) and estimates Opus tokens as characters ÷ 2.2
(characters ÷ 4 undercounts about 1.7×). **At or under 300K** the sealed writer reads all of it: the *direct*
route, and every build is a full one. **Over 300K** a gatherer selects the evidence: the *gathered* route.
(A question has tool mode's sizes, below.) **No writer prompt exceeds 700K**: over it, the gatherer gets one "trim to N" turn with its per-item sizes, then selected
evidence is dropped oldest-first (never the maps or SkyView), then the current messages are cropped in the middle;
every omission is recorded in the prompt's coverage section and on the receipt. A frame (the card, SkyView and
current Briefs) over half the ceiling is shaped first, as in tool mode below. Size is never a failure: the
sealed writer's time limit is 180 s up to 200K estimated prompt tokens and grows in proportion above (about 630 s
at 700K).

**Updates and deltas.** Ordinary source changes (reports, continuations, quick legs and any note-bearing program
record) wait inside the key's successful-generation hour. If the check sees candidate changes within that hour,
`--wait` returns the cached account with the next eligible time and up to five newer record handles and titles.
This metadata-only list can include clock-only edits and does not replace reading the records. New or incompatible keys and changed
purpose/SkyView/Brief/assignment are exceptions. New native messages alone, outside AP/file changes and
saved-query changes are **not** generation triggers; age alone spends nothing; unknown freshness is a free
metadata probe behind the displayed account. A question's delta is its own (*A question asked again*, below). The
**standing account's** update, when due: under
the budget it is a full rebuild from the whole packet; over it, a **delta**: its previous account plus what the
gatherer selects from a deterministic **changes file**, every record changed since that account's cut (plans,
scopes, Ledger, ConductorState and the root only when they changed). A change offered to a delta but not selected
stays `pendingChange` and is offered again until an account incorporates it; it never makes an update due by
itself. A **full rebuild** is owed after a missing or incompatible base, three deltas, 24 hours since the last
full build, a purpose/SkyView/Brief or collection-policy change, `--refresh`, or a changes file itself over the
budget. Explicit full work can upgrade unstarted work or remain owed behind a useful running build.

**Failure and affordability.** A failed or quota-refused attempt, including a cold key, preserves the successful
account/cut/time/counters but starts a one-hour automatic retry wait. The terminal error and next eligibility stay
visible; even a changed question's configuration/purpose exception does not bypass its own failed-attempt wait.
Explicit `--refresh` retries immediately. Reading a cached account precedes Max quota admission; unknown quota
retains the existing warning/attempt behavior. A fresh standing account takes one in-memory writer route before the
early Max quota check and optional gatherer. The writer uses that exact account and annual revision, even if the default
or enrollment changes before spawn. Unavailable annual capture can use the verified monthly login for that same
account, with a warning; a rejection never triggers another call. The annual check keeps the existing weekly threshold
on current evidence without a host seat cap. The foreground question combiner takes its own route only when it runs
and does not gain a quota check. Cache hits and retained results take no new credential. One sealed tool-free
`note_writer.write` call produces the standing account. The six writer slots are shared across owners and checkouts;
preparation and gathering never take one. Native gatherer usage and sealed usage are separate.

**Evidence and storage.** `oc_view_story.gather_program` starts with a live-only scry and archive-inclusive omission
metadata, then reads Room program pointers and complete Room-backed tenure history. Registered report pointers,
whole report notes including dated continuations, decisions, plan/scope records, the Ledger and selected explanatory
human/Navigator accounts are distinct from invocation readings. Full-program Room-backed tenures report
`Current Briefs: not known`; neither the authored root registry nor message prose supplies that reading set.
Explicit current or historical Brief items in non-Room fixture inputs remain supported by the pure selector.
**The current overlays are the live ones:** the plan, scope, Ledger and the one live ConductorState. For the active
StageConfiguration, `select_sources` uses `stage_config_handle` when the caller supplies Room `policy_data`,
otherwise the live ConductorState's record; a seed pointer alone is not the active configuration.
These are guaranteed; an earlier-record, archived, outside or completed plan, scope or Ledger is guaranteed history labelled
not current, every other ConductorState copy (verbatim or pruned) soft history, and Dan's Authorization (by its
title) guaranteed history. It preserves completed/child-Dock/archive provenance, directly
follows registry handles absent from live discovery, and uses actual ordered quick Result legs rather than
invented reports/waves. **Every consolidator's FINAL is guaranteed:** each `⚖️ CONSOLIDATION` record (by its title,
else its own gate record's `artifact: Consolidation`) is a whole `consolidation` record in history order beside its
scope's legs and decisions, never dropped by the soft target and counted in the one measured total that routes the
build; so is each open scope's current PREFIX (the newest at a scope with no FINAL; a superseded PREFIX is left out,
with its reason) and a quick program's recorded history summary. An unfilled `⚖️ DISPATCHED · CONSOLIDATION`
socket is only its prompt. **Every leg Result is guaranteed:** on a full program each `prog-result` worker socket's
Result section (from its first `Result`/`PARTIAL` heading) is a whole `leg` record in history order beside its
Conductor's reports, never dropped by the soft target and counted in the one measured total that routes the build;
the prompt above it stays a soft working note. **Current material comes in whole rounds** (`oc_view_reports.rounds`:
a prompt or steer opens a round; a tool result or a background notification arriving mid-round is a step in it):
every assistant text of the current Conductor's or primary worker's newest round with text and of each round with a
text in the hour, uncropped, so an answer written beside a tool call is never lost to a short final reply. Unicode
characters, UTF-8 bytes and estimated tokens are separate measurements.
Selection drops redundant secondary material before the primary chronological spine; cuts and unread sources are
distinct, with no final assembled-prompt head crop or display-flag history cutoff. Observed source versions, not
writer completion time, define the successful cut; changes arriving during work remain new. Archive relocation
of unchanged content is not progress. The background owner and standalone collector reuse the seal path's
fresh-socket stdlib HTTP client for complete large replies, avoiding the SDK clients' SSE event limit and stale
sockets after gatherer/writer waits. References absent from the program inventory use whole shallow cached notes
first, retaining archive provenance and the supported whole-note fallback. **The packet renders the program's own
material only** (Dan, 2026-11-16): reference expansion follows actual Room program pointers and tenure report
pointers, authored job and state-record references, even outside discovery. Non-Room fixture registry Briefs are
supported separately; they do not establish live invocation projection. A link a note merely names is never read.
Both modes request eligible earlier-record Docks from the cut ledger; archive omissions and source gaps stay explicit.
Every block's heading starts with its id, `### B0001 · ‹class› · ‹handle› · ‹title› …` (the changes file's are
`C0001` …).

**Destination 2 Boom authority (`O3`, `scripts/engine/prog/boom.py`, `scripts/oc_boom.py`, `config/boom.json`):**
Boom's managed metadata lives in `engine.sqlite3` (`prog_boom_*` tables, schema `prog.boom` v3): every transition is
one `Store.write("prog")` transaction enforcing single-owner execution under I-9 process witnesses, `(started_at,
run_id)` CAS publication/failure fencing, and a post-COMMIT 0-byte `boom.wake` doorbell on every transition into a
terminal state (`ready`, `failed`, `cancelled`). Heavy content blobs stay on disk under
`~/.local/state/opencode-companion/view-summaries/v2/<program UUID>/` (`gathering.md`, `accounts/`, `questions/`) and
`__repos/oc-scratch/opencode-companion/boom-research/<run id>/`, referenced by path and SHA-256. The system timer
`oc-boom.timer` / `oc-boom.service` (`TimeoutStartSec=21540` and `TimeoutStopSec=21540` per Desk D-782 / Dan
`[ap:ERSQ0A]`) runs **`oc.sh boom step [--config config/boom.json] [--root PATH] [--scratch PATH] [--json]`**, driving
one synchronous pass (`Boom.drive_step`: I-9 dead-owner reconciliation, non-detached awaited `oc.sh view_run --run`
worker children, detail retention configured solely by `config/boom.json`'s `boom_detail_retention_s: 86400` with no
code default, I-9 waiter/blob retention, and inline reclaim); **`oc.sh boom reclaim [--limit 32] [--root PATH]
[--scratch PATH] [--json]`** fsyncs permanent question records first and reclaims confined idle blobs directly.
The cache key serializes `[canonical program UUID, effective question or null]` as compact UTF-8 JSON (a question's key
adds the attached earlier questions' keys in order and `"tools"`). Seven-day idle sweep never deletes permanent question
history (`questions/`), seat sockets, `🧾 Answer` nodes, or native History.

**Every boom seat's lifecycle.** `choose_boom_seat` delegates to the shared `choose_seat` contract:
`Room.allocator_ladders` supplies the declared `boom_gatherers`, `boom_answerers` and finder `helpers` roles,
with program-scoped role mappings before global ones. [ap:UM3CSW] is a one-way display mirror, not a fixed cast.
Named-program starts read `Room.program(P).excluded_families` and `Room.allocator(P).closed_families`;
every stage attempt rereads its exclusions. Selection uses declared models, launch eligibility and prior refusals,
not posture bands or environment overrides. An unreadable Room policy is an error, not a warning-based default.

A requested agent matching a ladder rung evaluates that rung or its pooled group first; another eligible member
of the group can win. Consecutive same-tier DeepSeek candidates with the same declared family, pool model and effort
use uncached provider readings, choosing the largest minimum remaining fraction, with ladder-order ties.
Unknown or ineligible pooled readings are passed over. A disallowed requested agent can be passed over and the
remaining ladder groups tried, with `passed_over` reasons. An explicit model is a separate admission path and is
not swapped. With an unmapped role, an explicit agent is evaluated directly; without one, mapping failure is an
error. Exhausting a mapped ladder raises `ladder_exhausted`. Start-time admission can still fail; a closed native
gate is not a guarantee of another successful start. Tool-mode planning resolves answerer and gatherer choices
before gathering; the stage runner chooses again for the actual attempt.

`run_stage_seat` observes `Room.session` through `Room.open_state_watch`. A recorded `stop_kind` supplies done
or attention; otherwise Claude or Neon process disappearance, or OpenCode `close_requested_at`, supplies gone.
No terminal fact means waiting for a Room state change, with no unknown-state deadline or prose-error classifier.
After an end, the role checks only its recorded attempt-scoped deliverable: a usable manifest render, nonblank
`answer.md`, or parseable finder match/none lines. Usable output is retained with its recorded end category.
There is no same-seat nudge in this runner. An unusable attempt is marked failed before another selection;
Claude and Neon require `process == 'gone'` before retry, while OpenCode requires a recorded `close_requested_at`.
Each role has at most two recorded attempts, each with its own output folder and socket. A recorded attempt with
no session after its launcher exited is marked `launcher_exited_before_writeback`; existing session rows are
observed rather than duplicated. Two unusable attempts raise `stage_exhausted`; an earlier selection or retry
refusal can end the stage sooner. The optional trim path prepares trim instructions, then attempts the currently
unexported `seat.backend_supports_resume` helper before extension-socket creation. Its later `seat.cmd_resume` call starts a generation with NO input:
native resume does not deliver the trim assignment through Mail. Existing ceiling handling records trim failure
and uses deterministic oldest-first drops if the prompt remains oversized; this is not proof of an assigned trim turn.

**The standing account's gatherer** uses that same lifecycle and ladder as a question.
`--research-agent AGENT` requests the actual registered gatherer. Stage selection uses the declared ladder,
current exclusions and recorded eligibility through `choose_boom_seat`; model and level come from the selected
seat facts, not a company-name heuristic or an environment override. Missing policy and refused choices stay
explicit. No fixed provider allow-list or Haiku substitution is implied by this guide. Its socket (`🔬 Boom research · …`) goes under
the caller's Manager Session receipt Dock. It receives the selected frame inline in its first message (the 📇 card
whole, its Result and Owed a dated snapshot, then selected orientation such as the SkyView or quick assignment).
Room-backed invocation Briefs remain not known; explicit fixture Brief items are not a discovered invocation reading set.
Then, for
the gatherer alone, the **references block** (`oc_view_sources.references`: Part A, every Anchor Point, Dock, slice
group, `{"tags", "root"}` parcel and file path the StageConfiguration or a quick `policy:` block names; and the
**curated DECISION list**, each DECISION with only the references it names that the packet neither carries nor
names elsewhere; reference lines only, never the writer's) and the packet's **table of contents** (below), the
deterministic packet file, an identities-only inventory, the current messages, and on a delta the base account and
the changes file, with a **select, never answer** brief and a selection target of about **450K tokens** (`SELECTION_TOKENS`),
less only what the writer's frame (orientation, current messages, a delta's base) leaves under the 700K
ceiling, never below 60K; past that the ceiling guard's trim order above applies. The brief gives Dan's order of
evidence: **the FINALs first**, primary and above the Conductor Reports, selected whole (an open scope's current
PREFIX counts the same); **leg Results secondary**, watched for what only they hold; then Conductor Reports,
decisions and the Ledger. It counts the FINALs and leg Results, which the table of contents lists (a FINAL with its
scope, a leg Result with its leg, unit and note lines; a leg with no Result yet is one count line), and tells it to
read every assistant message of each round it looks at. **The table of contents** (`oc_view_story.packet_toc`, every
gatherer in both modes and both tool jobs) has one line per packet block, `‹id› L‹first›-‹last› ‹size› ‹kind›
‹handle› ‹title›` (size in characters; titles cropped at 128, a DECISION's at 256; `DECISION+` when the curated list
names it; a 📦 for an archived node), under one heading per section and Conductor saying where its blocks came from
(live, an earlier-record Dock with 📦 when archived, or by reference), and one line each for the registry spine, the
current material and the Source qualifications. Inline it walks back to 132,000 characters, one step at a time and
never the orientation or the current overlays (the live plan, scopes, Ledger, ConductorState, StageConfiguration and
program root: those two groups stay whole, past the budget if they alone pass it): soft lines fold into one line under their heading (the group with the most first), then the
largest groups collapse but keep their DECISION and FINAL/PREFIX lines, and those fold last, the oldest first by
creation time (`TOC_LAST`), each group's into one `(folded: 3 DECISION, 1 FINAL, B0412–B0420, created 2026-10-28 –
2026-10-30: …)` line. Every folded or collapsed line is in the whole table, `packet-toc.md` beside
`deterministic-packet.txt`, which the table's head names. Ids are that run's file's block ids, never a manifest locator; lines are 1-based as
`sed -n` and `rg -n` print them; `rg -n '^### B[0-9]{4} · '` lists exactly the blocks. Earlier boom
accounts and answer APs, fork Results and human-readable accounts are commentary: it selects the records they
cite, unless the question is about the account itself; a FINAL is the program's own record.
It may approve a file whole with one manifest `file` line, read deeper (APs anywhere, archives, maps/slices,
code/files, session histories, saved queries) and ask the **current Conductor** through `oc.sh ask` (a question's
agents ask more widely, below), never steers or rulings. Ordered manifests render through `oc_pack` as a library, without a parked seat; per-item gaps do not
weaken seat-base abort-on-error behavior. Read windows/archive labels/query paging and source hashes remain
provenance. A bare `symbol` line is `beacon.snippet`'s guarded call, as in a seat base (header, file line numbers;
past 64 lines a partial item whose elision row names the window that reads the rest); both briefs name its
arguments: `start_line=`/`end_line=`, `limit=`, `max_lines=0`, and `file_path=` for an ambiguous name. A file-write acknowledgement or guard stub is not an evidence body. A stopped gatherer is not ready.
The displayed account names the gatherer's actual model.

**Tool mode: every question, answered by agents that dig** (`oc_view_answer.py`, `oc_view_sources.py`; design:
[ap:GMOCN3]). `oc.sh view "[ap:PROG]" -v --hint-file - --wait 3000 <<'EOF'` … `EOF` answers one question about one
program with agents that use tools, in about 15 minutes on a small program or a large one, so a Manager runs it in
the background; the still-building `--wait-on` line keeps the size and every choice (a proven Manager's pending text notification exits 0; other callers and JSON retain 2). A nonblank question on the verbose path
(`--json -v` included) implies `--tools` at its default size; `--tools [SIZE]` sets the size, implies `-v`, and goes
after the one named program. Each refusal is one line: *a question goes to one program: name it; with no question,
-v shows every program's standing account*; `--tools` with no question, *--tools answers a question: the standing
account needs no tools*; a handle after the flag is an invalid size, never swallowed; `--summary-model` beside a
question, *--summary-model names the standing account's writer, which a question never calls: the combiner has
--combiner-model*; `--answer-agent`, `--helper-agent` or `--combiner-model` with no question,
*… belongs to a question (tool mode)*; `--no-summary` wins. SIZE is `small` 60K, `medium` 150K, `large` 250K (the default) or a token count from
30K to 300K (`180K`, `180000`): the direct budget D, the selection aim 0.8·D, and the ceiling C = 1.5·D on the
answering agent's first message. It is a cost knob, never part of the key: a stored answer is shown whatever size
is asked, and `--refresh --tools 300K` rebuilds it bigger.

The owner reads the packet with the program's earlier-record Docks and builds, from one batched title read, the
**references block** (Part A and the curated DECISION list, as for the standing gatherer above; `references.md`) and
the deterministic **other-sources index** (`other_sources`: Part B, the program's sessions with role, model and
liveness), kept as `other-sources.md`/`.json` in the run's scratch and appended to orientation after the frame, the
block first: the gatherer and the answering agent read both inline, and neither part is ever listed twice. Then **the gatherer always
runs** (`quick-grok47sub-xhigh`): at or under D (job `outside`; the receipt's route `direct` says only that the
packet is not filtered, never that no gatherer ran) the whole packet goes to the
answering agent and the gatherer brings what lies outside it (the references' items, code, session histories, the
program's agents' answers), with a packet of at most 264,000 characters (`INLINE_PACKET_CHARACTERS`) also inline in
its first message under `# The packet`, byte for byte the file; over D (route `gathered`, job `select`) it also selects packet evidence, FINALs first.
It hands over one manifest, its `dossier.md` (its labelled summaries, every Q&A it used verbatim) and boom-local
`earlier N` lines (an earlier question it picks, lifted out before oc_pack parses the rest), and measures the result
before it finishes with `oc.sh view_run --measure RUN` (exit 0 fits, 1 over, 2 the run or manifest missing). An
extraordinarily long frame, over C ÷ 2 before the references block and the index join it, is shaped first ([ap:GMOCN3] §4): every current
Brief but the newest goes by reference, then the newest Brief and the SkyView are cropped head and tail around a line
naming the whole text; the card, the references block and the index are never cropped, and the packet's file keeps every text whole. The
ceiling is the safety net: one trim turn, oldest-first drops of selected packet evidence (gathered) or the packet's
oldest history (direct), never a DECISION, orientation, the index or the outside hand-off, then the middle crop of the current
messages, then the oldest attached earlier answer; still over C, the build fails with a one-line reason. Then one
fresh programless **answering agent** (`quick-opus55-xhigh`; launcher `oc_view.answer`, row `MGR_TOOL.boom`, target
(C + 150K) ÷ its window) starts with its brief (the sealed writer's `SYSTEM` and `FOCUS_SYSTEM` verbatim), three
worker clauses and the material inline: orientation with the index, the packet or selection, the outside hand-off
under `## Gathered for this question`, the newest Conductor messages, the thread and the question. It reads
anything, read-only, and writes only its `answer.md` and optional `unchecked.md`; it never steers, starts helpers or
a summary build. The answer file, not chat, is what Dan receives. The presence of `unchecked.md` marks it partial
and its contents are shown verbatim; chat markers and answer length decide nothing. Both agents are told to ask the program's agents (the Conductor first;
`oc.sh ask … --max 540` — active Unit 4 Chain 1 seam on `oc_ask.py`), a running one through its Conductor (a chained ask), each
answer labelled as that agent's word. Their sockets, `🔬 Boom research · …` and `🧰 Boom answer · …`, go in the
caller's receipt Dock, each with its brief and its asks' 💬 Q&As; inside the program only a chained ask writes, the
Conductor's own 💬 Q&A under the asked worker's socket.

A question's key adds a `"tools"` marker, so an older ordinary answer to the same words is another key; its
follow-ups go through the combiner above.

**A question asked again** (contract [ap:NO3P6I] §1.8; `question_base`, `question_action`, `_delta_generation`). The
caller only asks; the boom decides, and no row needs a flag:
- **The same words within the hour** of the stored answer (or of its last check that found nothing changed): the
  stored answer, no run. "The same words" is the same key, or the newest tool answer to exactly these words whose
  attached earlier answers are all still attached (the selector may since attach a later one); a bare "tell me more
  about that" in another thread is never another thread's answer.
- **Older:** the stored answer is shown at once, labelled, while one update run scries the program and compares every
  record with the answer's cut (the change finder, no model call). **Nothing changed:** the stored answer with
  `Nothing in the program's records has changed since this answer (‹when›).`, the check kept on the entry for its
  hour. **Changed:** a **delta**: one answering seat (`quick-opus55-xhigh`), **no gatherer**, on E2's brief
  ([ap:10RGBW]: *as an update*, merge never append, re-run what a change touches, close with `## What changed since
  the earlier answer`); its material the earlier answer verbatim, the changes' table of contents, the changes inline
  when at most 50K estimated tokens (`DELTA_INLINE_TOKENS`), the other related answers and the question; the changes
  (`changes.md`) and the whole current packet as files in the run's scratch.
- **A near-repeat** (the selector's `base`): a delta on that answer, its answer shown, labelled, meanwhile.
- **A new question:** a full build, the related answers attached. **`--refresh`:** a full build.
- **A full build replaces the delta** on `--refresh`, a partial or failed base, three deltas in a row, a swept cut
  (the heavy entry or its fingerprints aged out), a wider scope (a larger `--tools` size than the base's; for a
  near-repeat, the selector's base already means the same scope) or changes over the size's ceiling C
  (`question_full_reason`); the old answer is then attached as related (from its slim record when its entry is
  gone). Age alone never forces one.
- A delta publishes as its own run (slim record, answer node, `kind: "delta"`); the base's record stays. `--wait`
  waits on the update of a shown answer (`cache.updating`); `--keep-under` on an unchanged check keeps the stored
  answer's node.

While a new answer builds, the stand-in is labelled: a near-repeat's base answer, else an older ordinary answer to the
same words if one is still kept, else the standing account, else none.
A complete answer opens `🧰 Answer · ‹model› (‹agent›) on Max · … · context in use: 155K input tokens (largest single
call; 15.5% of a 1.0M window) · total input: 1.3M tokens summed over all 9 model calls · 17K out`, then the
gatherer's `Investigated by …` line (its job and asks). Both input figures include cache reads and writes. The
window share appears only when known; older answers report that the largest single call was not recorded.
`Partial answer` labels a usable answer with an unchecked file, or one whose typed turn ended in attention or
gone. `No new answer` names an exhausted role without a usable answer file; any previous saved answer stays available.
Explicit stage options are `--answer-agent AGENT`, `--research-agent AGENT`, `--helper-agent AGENT` and
`--combiner-model MODEL[:EFFORT]`. They are actual requests, not environment-variable aliases or a promise
to recover an invalid choice automatically. Current scope, declared ladders, exclusions and the shared
seat-choice owner determine admitted seats. Missing or refused facts remain visible; do not infer a replacement
agent, a fixed provider exception or a company policy from prose. Gatherer lifecycle decisions use the actual
recorded outcome and named ladder, not a refusal word list.
The Max quota is checked before gathering only for a fresh Claude
answering rung; a claimed seat is collected without another admission check. A failed start, including a full
seat cap, follows the same one-fallback table; there is no separate cap retry loop. A boom seat (launcher `oc_view.answer` or
`oc_view.research`) is refused any summary build, because a build from inside one would recurse; it looks at a
program only with `-v --no-summary`.

Publication is local through `engine.sqlite3` (`prog_boom_*`) and `boom.wake`. **Neither JSON nor text creates a
Workflowy marker AP:** callers wait with `oc.sh view --wait-on RUN --wait …` (observing `Room.boom_run` and
`boom.wake`). A caller closing does not cancel work.

`oc.sh view --json` projects that same NOW snapshot as one UTF-8 JSON object on stdout, with no modal,
progress or wake footer; the compact list makes no model call. `oc.sh view --json -v "[ap:PROG]"` returns
structured detail for that program, whatever its age. Several named programs retain input order. `--since`,
`--all`, `-v`, `--no-summary`, `--summary-model`, `--tools` and its overrides, `--research-agent`,
`--programless` and `--exclusions` for explicit programless scope,
`--hint`, `--hint-file`, `--keep-under`, `--wait` and `--wait-on` retain the NOW meanings above (with `--json`, the `--wait-on` line goes to stderr; `--keep-under`'s rows are `detail.summary.kept`). An answer stays
in the existing `detail.summary.text` field; the v1 envelope and nine original summary fields keep their types.
Optional `mode`, `cache`, `coverage`, `live`, common `update`, `notes` and `build` (route, kind, estimates and
actual tokens of the account shown) describe origin, coverage and pending/terminal replacement. A tool answer has
`mode` and `build.request` `tools`, `build.route` `direct` or `gathered` (none on a delta, which runs no gatherer), `build.tools` (`size`, `budget`, `selection`,
`ceiling`, `handoff`, in tokens), the gatherer's `investigator` with `job`, `asks` and `handoffTokens`, an `answerer`
(`agent`, `model`, `effort`, `sessionId`, `socket`, `toolCalls`, `asks`, `messages`, `completionTurn`, `seconds`,
`usage`, `noChinese`) and `thread.offered` / `thread.selectedBy`; `update.state` `gathering` covers the gatherer,
`summarizing` the answering agent. Named JSON requires `-v` (or `--tools`, which implies it); classic/recent
selectors and detail/modal flags are
incompatible and keep argparse's stderr/exit 2 errors (`--running --json` is its own running envelope). Without
`--json`, existing text commands and defaults remain available.

The Boom v1 envelope has `schemaVersion: 1`, `mode` (`list` or explicitly selected `program`), `asOf`, normalized
`since`, `all`, `status`, `sourceStatus`, `notes`, `counts`, `omitted`, `starredBeyond`, `entries` and `error`.
Counts cover the complete selected inventory before the usual display omissions; `--all` removes those
omissions. Entries keep the existing program/job/session classification, grouping reason, card wording/stamps,
lead, observed busy count and relay markers. `detail` is null unless expanded; expanded detail holds the owner's
records-pointer line, current/previous Conductors and cropped messages, latest tool, later-wake count, busy
sessions and omitted count, and summary data. `--records` retains the pointer line in expanded detail, or in
`notes` for a compact entry whose detail stays null. No text block is scraped to produce these fields.

Every wire timestamp is Unix milliseconds, unknown is null. `asOf` dates the core observation, not a cached
summary or a source event. `summary.status` is `ready`, `disabled`, `skipped` or `unavailable`; ready data retains
the original generation `at`, `cached`, actual `model`, `effort`, `seconds` and `usage`. Refreshing/recollecting
known evidence reuses the requested or labelled fallback account rather than forcing a new model call. `summary.at`
belongs to the account shown, not the pending writer; `cache` separates watermark, last-full-account age and
full-gathering age, while `update.nextAutomaticAt` belongs to the requested key's failed-attempt eligibility.
`live` is response-time data; it is included once in ready `summary.text`, or separately on a cold response.
A summary failure remains data and does not discard a usable card/core snapshot.

`sourceStatus` has `opencode`, `claude` and `antigravity` entries from the Room-backed NOW observation,
not a direct native-health probe or separate History coverage field. A core read failure stays visible:
text prints a ValueError with exit 2 or propagates other errors; JSON returns an error envelope,
not a certified empty inventory. `status: ok` exits 0; a usable but incomplete
observation is `partial` and exits 2; an unusable or failed observation is `error`, never a successful empty list.
Warnings stay in `notes`, diagnostics may also use stderr, and unavailable lead status is null. Incomplete
coverage qualifies counts/groups as observed only, never known zero-running, idle, completion or acceptance.

`oc.sh view --running` selects collected Room rows whose exact `shows` is running, prompt open,
waiting (requires action), waiting on a named item, or not known. Text keeps their recorded wording,
omits rows with recorded role manager, and groups by recorded program or standalone session.
Lean rows carry SID, shows, role, model, available label/seat number and socket, without histories or a
modal. Each running row also carries the session's pool
beside its model: `claude:‹login›` and `neon:‹login›` (the public account Room projects for that session), `chatgpt:‹active›`
(a running ChatGPT session follows the active account at its next credential resolution), `kimi:main`,
`zai:main`, `grok:main`, `go`, `openrouter`; an unknown pool shows `pool ?`. It reads no conversation histories
or reports and pushes no modal. Session and explicit parent-ownership reads use Room, not native
inventories or the usage ledger. `--verify-programs` reads paged `Room.programs(running=True)` and up to four
matching `Room.program` rows, with no Workflowy root-note byte/deadline plan. It cannot combine with
`--no-workflowy`. With `--records`, the text path instead reads Room pointer lines and does not enter
verification; Room read errors remain visible rather than promising an unknown-root fallback.
Unverified/unknown ownership stays visible; unavailable live status is an error, never “zero running”.
`oc.sh view --running --json` projects the same observation as one JSON envelope for the seat allocator: every
active session with its `pool` (and `follows_active` on ChatGPT rows), typed `model`/`provider`/`agent`,
`seat_role`, `started_at` (epoch milliseconds) and `recency` (epoch seconds) where Room has them, and a
top-level `accounts` block holding the
sessions in flight by pool and seat role; Manager conversations are included in the JSON (the text view keeps
omitting them with its one count line) and counted in `managers_active`, beside `claude_default_for_new_work`
and `chatgpt_active`. OpenCode `context_tokens` and unavailable call timestamps are omitted, never filled
from a stale usage row. Unknown stays null; `status` is `partial` with named `notes` when a source was
down; an unreadable active list is the
explicit error envelope with exit 2. No model call.
`oc.sh view --recent [N]` (or `--r [N]`, default 15) declares selection by latest recorded activity,
not creation. Sessions with one recorded program group together; programless sessions remain separate entries.
Only standalone entries whose recorded role is Manager are excluded before selecting N; a Manager row inside
a recorded program is not separately filtered. Explicit title/SID selectors are separate
inputs. Grouping uses Room links, not the authored root-note registry, title-derived program ownership or an
automatic small-root Workflowy verification pass. The current named/recent selector has an unresolved source
seam: `run_selected` reads `window.failed`, while the returned `Window` supplies `status_ok` and no `failed`
field. Reaching that access raises AttributeError before session rendering. An earlier named-program modal
request can precede the failure; complete named/recent visualization remains required.

The declared lean projection uses an entry header and one line per selected session. A recent entry passes
every collected member to `render_lean_entry`, not an active-or-two-newest-worker filter.
Its label and seat-number fields are not forwarded by the current session projection, so lean recent rows
show `(unlabelled)` even when their separate session titles are known. Programless entries remain separate,
without helper or same-socket merging; only standalone Manager entries are excluded before the count cap.
There is no parked-base exclusion in this grouping. The complete ownership-aware visualization remains required,
including intended helper/continuation grouping, parked-base treatment and visible active or unresolved work.
Running headers use a recorded program handle, with a name when requested Room verification supplies it,
or a short standalone session ID. Recent headers use their recorded program or session/title grouping;
these renderers do not supply a universal registry/metadata/title-derived evidence suffix.
Complete truthful ownership and conflict presentation remain required.
The lean renderer does not fetch histories; proxy markers are separate observations. The exact proxy inventory is at
`/_proxy/status?session=SID` on the configured proxy. These downstream projection rules are not successful
runtime proof past the selector seam above.

The non-verbose `oc.sh view "[ap:PROG]"` loader reads Room program, kind, seat, report and collected tenure
facts, not authored ConductorState fields. A declared Ledger handle can select a separate Workflowy Ledger
read. Its report renderer declares the latest three collected tenure rows (`--conductors N`), without an
always-shown -001 or ignition. The following describes that projection, not a working invocation past the
current selector mismatch.
An older conductor's final is the last assistant text of the turn spanning successor creation:
the last assistant text before the first later incoming non-assistant message (a return or steer).
If the conductor was already idle when the successor was created, it falls back to the last
pre-creation assistant text; missing evidence says UNKNOWN. Later wake-ups collapse into one line.
Human report accounts retain both ends, cropping the middle.
The current conductor shows ten recent first-line messages (`--lines N`). Workers are program-wide:
five newest finished/idle workers (`--finished K`) plus every live one, with human accounts or last-assistant
fallbacks, dispatch conductor and activity age. Idle is observation, not proof of accepted completion.
The account reader tracks shared budgets of 24 calls and 64 KiB of returned UTF-8 text, with a guarded
note read using max_lines 24. It retains both excerpt ends, but has no 4.5-second deadline or subprocess
timeout; budget, Workflowy and framing errors propagate rather than guaranteeing a fallback or elapsed bound.
Accounts served from export archives remain readable and are labelled `(archived)`; the modal shows the live part only.
`--workers current|all|N` has branch-specific projection rules. The non-verbose named report renderer retains
all rows classified non-idle, then selects at most one newest remaining worker for `current`, every remaining
worker for `all`, or N remaining workers. Its printed LIVE label is not a liveness certificate:
the predicate is status not equal to idle. This compact report renderer reads selected worker histories
for message excerpts, with a socket human account when available.
The detail roster selects one row for `current`, from its narrower live set when present, otherwise the newest worker;
`all` or `--full` selects its whole worker list, and N selects its newest N rows.
Lean recent rows do not consult `--workers`; they pass all collected entry members.
These are downstream source rules, not successful invocation proof past the selector mismatch.
`--detail` restores compact conductor blocks, linked rosters and message summaries for recent/named views.
`--full` requests a `--bytes` tail for each collected entry member not already emitted, without parked-base filtering.
The intended parked-base treatment remains required; this downstream capability does not repair the selector mismatch.
`--sid` accepts an exact ID or a unique recorded prefix: `Room.session` is checked first, then
`Room.session_by_prefix` only after not found. This is recorded identity resolution, not an engine inferred from SID spelling.
`--title` matches collected session titles and uses the same grouping, with explicit Manager rows eligible.
These selectors also share the current mismatch above. No program identities are created by viewing.
Named-program modal and tail flags: `--modal {navigator,human,all,tags}` chooses what the modal renders (`navigator`
default: only the Navigator's human accounts, falling back to every human account with a notice when none exists yet;
`human`: every `🗣️ For the human` node `#prog-human`; `all`: raw GLIMPSE of the program root with Docks descended;
`tags`: the `--tags` family slice, default `prog`, and giving `--tags` implies `--modal tags`; all but `all` are
chronological created-ascending); `--tab` names the target Workflowy tab (default `BOOM`); `--no-modal` skips the modal
push; `--show-tools` includes one-line tool-call markers in session tails.
**All three backends:** Claude Code (`cc-…`), OpenCode (`ses_…`) and Antigravity/Neon (`agy-…`) sessions appear wherever
`oc.sh view` lists sessions. `Room` supplies title and ownership links (program, socket, parent).
Its `shows` is a display projection, not a lifecycle enum: a gone process wins; an observed `running`,
`prompt open` or `waiting (requires action)` turn keeps that wording, followed by `not known`,
then `waiting on WAKE` for a recorded ring. Otherwise a known turn projects `idle`, or `no prompt open`
on Neon; the result is null when no turn or ring supplies a shown state.
`passing_since`, `refused`, `last_stop` and `close_requested` are separate overlays, not aliases for `shows`;
each session's native transcript decoder (`claude_records`, `opencode_records`, `agy_records`) supplies its messages.
`oc.sh peek --sid cc-…` selects a live or historical branch from recorded Room facts;
it does not fall back to History after a live read error. `--original` requests the verified full
original on the historical branch; a missing or unsupported original is an explicit failure,
not a reduced-copy fallback. `--sid` also accepts History's `claude:cc-…` / `opencode:ses_…` keys.
`oc.sh search` selects unclosed Room sessions by default, a paged overlap window with `--since`,
or exact/prefix Room identities with `--sid`, then adds matching labelled History metadata rows not
already selected from Room. Its History time filter uses last activity, not the Room overlap predicate.
The recorded engine and copy branch select the reader; unreadable copies and History errors are named.
`--all` lifts the total hit cap and default per-session cap; an explicit `--per-session N` still applies.
Running mode cannot be combined with these selectors or detail/modal options. Script changes apply immediately,
without a server restart. Canonical usage: Workflowy [ap:8Z49BK].

## One program's For-the-human pages

```bash
bash scripts/oc.sh human "Millions of events: keep"
bash scripts/oc.sh human "pre-seeded" --modal
bash scripts/oc.sh human "[ap:5CKYAT]" --no-view
```

`human` matches a literal, case-insensitive program-name fragment under Manager Sessions, or reads a root by
AP-ID, UUID or its 8-hex handle. Several matches print every candidate's title, handle and Manager Session,
then stop without pushing; use a longer fragment or a handle. Name lookup excludes exported archives.

Stdout is one copy-pasteable formal parcel (a `render_spec` for `glimpse.run`, an estate entry, or View's
**Parcel** box): the same `prog-human` + `fog-dan` slice as **📡 PROGRAMS**, rooted at this program, with full
slice postfix policy and **modified, oldest first** saved in the parcel. Only human-account notes appear;
ancestor headings keep their place in the program. Suppression above the root, or on the root itself,
does not hide those accounts. Nothing creates a named group or changes PROGRAMS.

By default it publishes a named card through the Manager App's existing `POST /api/view/roots` (`visit`).
On either phone or desktop, open **View → 🕘 Recent roots** and choose the program's **🗣️ For the human** card;
the phone opens the bodies too. This shares the root immediately, not an automatic switch of an already-open
document. `--no-view` skips publication. `--modal` additionally uses the boom's existing modal push, with the
same tags and modified order, in the daemon's connected/default Workflowy tab (`--tab ALIAS_OR_ENDPOINT` picks
a particular connected tab). Diagnostics go to
stderr; even if View is unavailable the parcel prints and a requested modal push is still attempted (exit 1
reports a failed destination; exit 2 means no unique program). Script-only activation: no restart.

## HTML reports: `oc.sh html`

```bash
bash scripts/oc.sh html open --about "[ap:X]" --name "‹60 characters at most›"|--name-file F --trigger stop|wave|discretion|request|desk
                             [--brief-file ‹file | -›] [--human "[ap:‹For the human page›]" …] [--also "[ap:‹program›]" …]
                             [--under "[ap:‹page›]"] [--reuse "[ap:‹a report to take up again›]"]
bash scripts/oc.sh html land "[ap:‹ID›]" [--name "…"|--name-file F] [--human "[ap:…]" …] [--also "[ap:…]" …]
```

An HTML report is one Anchor Point with one folder and one address; `oc.sh html` is its one door,
and the truth about it is typed: one `prog_reports` row, its `prog_report_briefs` and its
`prog_report_links`, all in `engine.sqlite3` (`ReportsStore`). The page, the card's Reports lines
and the `For the human` lines are one-way projections of those rows; the page's own note is never
read back as report state. **Identity comes first, meaning second:** `open` validates, then mints
the page's AP-ID, then commits the row; nothing semantic is rendered before the row exists. Before
the cards migration the door refuses with exit **75** (`cards_migration_pending`), before any page,
folder or mirror. `open` finds the
program X sits in (a sealed, archived or missing one needs `--under`), mints the report page (`🖼️ HTML report ·
‹name›`, `#prog-html`; its AP-ID is the identifier) with its head, the brief and the writer's briefing, makes its
folder in nexus-data (`oc.sh export dir "[ap:‹ID›]"` prints it), shows it on the program's card as being written
(`oc.sh card`'s Reports part), and prints the writer's start command and the `land` command. The brief is what only
the taker holds: at a stop or a wave's end it may be left out, and one standing line takes its place; at discretion
and on request or for `desk` it is required. `--reuse` takes a report up again (a dead writer's, or an update): it
reads the committed row, appends a new brief and mints nothing; a page with no committed row is never taken
as authority.
The printed start and structured `report.start` both emit `oc_seat.sh quick --ladder prose_writers --socket "[ap:‹report›]"` (no
hardcoded `--agent`), with `--row RESEARCH.explain`, `--no-wait`, and `--program <P> --no-map` when homed.
Launch resolves writer choice strictly through `oc_seat_posture.choose_seat` over `program:<P>:prose_writers`
or `global:*:prose_writers` (with quick-twin resolution, program exclusions, allocator closures, and
admission-refusal walk); explicit `--model` or `--agent` overrides remain honored on `oc_seat.sh quick`.
The selected Claude login is checked separately from its family: report support uses subscription room, never
paid extra usage reserved for Managers. Updates through `--reuse` follow the same launch path. Nothing running is moved.
Between the head and the brief, `open` (and each `--reuse`, afresh) lists Dan's recorded words: his `↪ Follow-up` and
`Ruling` nodes and the recorded steers labelled `Dan rules:` / `Dan writes:` in the program, since its last report
landed, newest first, dated, with handles, each marked when another report's brief quotes it or it was sent to another
report's writer, and the older ones on one `Earlier` line; the briefing tells the writer to begin there.
For card-linked reports, use `oc.sh desk explain DR-… --write-report` (without the flag it only prints the stored
ruling): [Manager memory](memory.md#grill-me-and-explanation-reports).

On every landing, `land` copies a usable `<section id="lead">` to `lead.json` beside the page
(keys: `schema`, `markdown`, `chars`, `sha256`, `at`). A `desk` page without a usable lead is refused;
other reports without one land with a warning and no lead.

`land` checks `index.html` (there, not empty, nothing over 5 MB, its own `[ap:‹ID›]` and a `<title>`; Mermaid
without `deterministicIds` warns) and publishes nothing when a check fails. Its two outcomes are separate facts.
First the artifact: `lead.json` rides one durable `MemoryWriter` artifact request, committed only under
`writer.lock`; a request still `Queued` after the wait exits **4** with nothing landed in the engine. Then the
metadata: one CAS transaction in `prog_reports` records the artifact path, its SHA-256, the landing provenance,
any new title and every `human_page` / `also_program` link; a conflict or a store error there is a refusal
(exit 1) naming the artifact step that already finished, and running `land` again repairs it without bumping the
artifact or a metadata version that already committed. Only then is the page rendered from the landed row (its head
plus the one-way body, and a one-line Result only when the page carries none), the landed line put first on the card
and above `Full record →` on each `For the human` page that can still be written, and the address checked,
`https://workstation1.tailnet42a.ts.net:8505/r/‹ID›/`, served by `scripts/phone_links_server.py`. A repeated landing
whose committed row already holds exactly this artifact, title, links and writer result writes nothing and repeats
nothing. Exit 0 done (warnings included), 1 refused or a failed check, 2 bad use, 4 artifact queued, 75 pre-migration.

A done stop names its report: `oc.sh card "[ap:ROOT]" --result-file F --report "[ap:‹ID›]"`, or says why there is
none, `--no-report-file W`; while `program_cards.DONE_NEEDS_REPORT` is on, a done Result with neither is refused and
nothing is written ([program cards](program-cards.md)). When a report is started and how its writer works: the
Toolkit's guidance [ap:GHP6FU] §0 and the writer's clause [ap:JMH50D]; the folder and the commit:
[nexus-data](nexus-data.md). Activation: the pane-server restart and the engine's cutover, as the release requires.

## Manager forks

A Manager on **any OpenCode model**, or on Claude Code, forks its own conversation in one call. Dan's words for it,
"engage …", "fork it", "fork boom", the Universal Engage tool and the Universal Program tool, all mean
this call: he never picks a tool.

Native Neon Managers use this same public entry and the existing native fork owner. The Host's PreToolUse
overwrite carries a binding for this invocation into its shell; the bound `fork_call` read verifies generation,
native conversation and active call lifetime. The shared matcher checks the immutable original command's
exact title and kind, never a historical identical hook or the rewritten command. One per-Manager claim
survives a lost reply; the child remains a worker with its own packet, Result and socketless `turn_reply` bell.
Native non-daemon background return does not complete the invocation. Context remains advisory, not Claude's
context refusal. Use native `run_command` with `IsDaemon: false` and a short `WaitMsBeforeAsync` for the bell.

```bash
bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh seat quick --fork-self --row IMPL.repair --title 'fix X'
# A program-launch fork carries --row FORKLIFT.seed_launch:
bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh seat quick --fork-self --row FORKLIFT.seed_launch --title 'build X'
```

The shell examples above are native Claude forms. OpenCode self-forks require the **`oc_self_fork` plugin tool**,
which supplies `--before MESSAGE_ID` from the actual native message boundary. A bare shell self-fork without
that boundary is refused; do not infer or invent it. Claude uses Bash `run_in_background: true`,
`timeout: 3600000`. No socket, job file or copied session id: the fork's job is the conversation up to this call,
including this turn's reading. Claude and Neon resolve the inherited or explicit model/effort through their
native catalog validators; missing or unsupported inherited values have no substitute default.
A Claude Manager's `--model anthropic/M[#V]` and `--variant V` request explicit native choices.
The OpenCode self-fork instead keeps the recorded requested model and effort: its branch does not apply
supplied `--model` or `--variant` overrides. A base-worker fork has a distinct variant-switch path.
Inherited native prompt/history, requested choices and actual cache usage are separate facts.

For Claude fork affinity, `accounts.prepare_claude_preflight` tries the parent's recorded login identity,
directory and scope for a matching confirmed model. It checks actual authentication, bound profile/scope
and quota through `subscription_eligibility`; otherwise it uses the selected new-work login and surfaces
`parent_login_not_kept` with the reason. This entry has no caller login override or fixed meter-age rule.
The shared bound quota reader has its own memo; it is not the old two-hour admission rule or credential
renewal. This is source-backed affinity selection, not a cache-hit guarantee or proof of native activation.
[Full account rule](claude-headless-manager.md#the-managers-quick-workers-and-self-forks).

**What a fork may turn into** (one text for every fork, `oc_seat.manager_fork_prompt`; contract [ap:NO3P6I] §2). It
first checks its own context: too full for the job, it does a narrow version, hands the job to a fresh top-level quick
worker, or, near 70%, gives it back to the Manager. Then it decides as it goes: the job itself; a **fork boom**
(`--title "Boom · ‹what›"`: `oc.sh view … -v --hint-file - --wait 540` in its own foreground, each output appended
byte-exact to its result AP); asking, telling, following up with or resuming programs (one Dan did not name is
*offered* the request and may decline, and the fork keeps it); or zero, one or several quick programs launched on its
own judgment, as the Manager for each (a full program only when Dan's words ask for one; pass `--row FORKLIFT.seed_launch`
for a program-launch fork).

**One look at a program: `oc.sh engage "[ap:A]" ["[ap:B]" …] [--all] [--json]`** (`oc_engage.py`; [ap:NO3P6I] §2.8, the
fork's guide PROGRAM ENGAGEMENT [ap:FWSV8B] §2). Seconds, read by code: no model, no write, nothing sent. Per program:
`[ap:ROOT] · ‹title› · quick|full`, then `state:` (running · waiting on Dan: ‹question› · done · sealed · archived),
`conductor:` (the newest registry row's session · -NNN · mid-turn | background | idle | gone | unknown · compact room `used%/land-by%`),
`workers:` (newest 5 in text, `--all` for every one, `+N more workers · --all` when capped: id · socket · askable|mid-turn|over · room),
`card:` (one-line Purpose, Result, and non-empty Owed), `asked:` (newest 3 `--asked` rows, `+N more asked · --all`),
`company-facing:`, and `You can, now:` with one line naming `oc.sh = …` followed by only the open moves (each once, in
short `oc.sh …` form). A source it cannot read shows `unknown` and why. `--json` keeps the full schema untouched (`handle`,
`uuid`, `title`, `kind`, `root`, `sealed`, `state`, `conductor`, `workers`, `workers_more`, `card`, `asked`,
`company_facing`, `moves`); an unreadable handle prints one line (`resolved: false`, `error`). Exit 0 all printed · 1 a
handle could not be read · 2 bad use.

A fork's `oc.sh ask` of a program, like any asker's from outside the program it asks, records its 💬 Q&A in that
program (the target's socket, else its 📁 Working notes) and appends one line, `💬 Q&A [ap:…] · asked [ap:PROG] · "…"`,
to the asker's own socket or 🍴 Result.

**Its reads** (`oc_fork_packet`). `READS` is a declared library inventory: `always` contains quick-worker rules;
`routing` names PARALLEL PROGRAMS [ap:8TRTVQ], PROGRAM ENGAGEMENT [ap:FWSV8B] and the two program views;
`launch` names posture, health, QUICK PROGRAM's Manager part, Project Maps, shapes, seed advice, ladders and
starter-supplied launch doctrine. The current `_start_self_fork` begins the assigned input with
`Manager self-fork: <title>`, then adds the report-before-stop reminder and covering-stop guidance
without `--close` for the kept-open fork. That guidance is not a report commit or a fresh reading packet:
the start does not gather or attach these groups.
The library's `Packet.save`, when called, writes grouped files and a receipt and prunes the newest 300 receipts
by recorded created_at, not file age. Automatic collection, packet delivery, saving and retention at self-fork
launch remain unresolved requirements. The fork makes the fresh reads its assignment needs; inherited conversation
is not a fresh policy or health observation.

**Its result.** Supply the actual existing receipt Anchor Point in the Manager's session Dock; automatic result-page
creation and binding at self-fork launch remain unresolved. The current command is
`oc.sh seat report --receipt "[ap:R]" --report-json REPORT_JSON --human-file HUMAN_FILE`
(`--no-human` instead of the human file for a boom-only result). The JSON supplies actual `manager_session_num`,
`manager_session_id`, `fork_kind` and `route_kind`, plus structured program rows for every program touched.
The caller's attested identity supplies `fork_session`; `receipt_ap` may instead be supplied in the JSON.
`--report-file` only supplies `route_summary` when absent; it does not parse a prose `Programs:` block.
The renderer accepts an empty array and emits `- none`; complete Programs accounting remains an authored duty.
Worker, Purpose, Records, Owed and the complete narrative are also authored content, not generated by the typed renderer.
The report commit precedes separate Workflowy child and Markdown writes: a mirror failure can leave a committed report.
A human child is created only when requested and no `human_page_ap` was supplied. The command appends the typed summary
to the existing page and prints a confirmation with receipt, child and byte count. Read the committed report through
Room and the actual page separately; a stub or absent page alone proves neither failure nor an absent report.
Automatic result-page creation, full authored-report projection and recovery/interoperability remain unresolved.
**Finding it later.** `oc.sh view --find-file F` indexes every result page, live or archived (title, Manager session,
dates, ROUTE, `Programs:` lines, its human account's first lines) and may answer with one; `oc.sh view "[ap:R]"` shows
the fork's record (its id, human child, programs and last words; a question there points to `oc.sh ask ‹fork id›`);
`oc.sh human "[ap:R]"` prints its human child.
For a recorded relay under PARALLEL PROGRAMS [ap:8TRTVQ], use
`oc.sh peek "[ap:PROG]" --wait-steer "[ap:STEER]"`. It sends nothing and waits through
`Room.open_state_watch`, with no wall-clock deadline, for the recorded answer or a returned outcome.
It reads the actual message and answer relation rather than scraping a native turn.

**Completion of the actual fork input** (`_start_self_fork`, `dispatch_two_tx`, `oc_ring.ring_on`).
The start prints its actual session and first-input M number and registers a `covered:<n>` Mail ring.
Keep that actual first-input identity; no duplicate ring is needed when the start already registered it.
The core wake evaluator follows the current input/carry and recorded coverage, return, close or native process-gone facts.
A wake is not proof of success, a rendered report or whole-program completion. Inspect the actual Room session,
message and committed fork report, then the receipt page; a missing fact stays not known.
The launcher contains no final-message parser that validates the report's presentation. It returns after dispatch
and optional first-input delivery observation; it does not run the old empty-turn continuation or a launch-count/RING-driven
completion switch. Those fork-specific return-processing and whole-program completion integrations remain unresolved
requirements. This is not a judgment on separate native recovery, and is not a reason to infer a report or restart a fork.

A Manager self-fork runs through `oc.sh seat quick --fork-self --title 'Short title' [--override-context]`
(Claude Code and OpenCode, with the OpenCode boundary supplied by the plugin tool as above;
Dan's protections — Claude seat cap 50, D5 quota admission, and Manager fork limit 12 — are read
from `scripts/.oc_config.json` at the start act). Completion wakes travel through Mail rings (`oc.sh ring`) delivered
by the one engine loop rather than caller-held waiting shells. The older `--fork-from ses_… --socket "[ap:JOB]"` route
remains for quick programs and manual boundary forks.

## Rings and native session inspection (`oc.sh ring`, `oc.sh seat info`)

Wakes and timers are Mail rows in `engine.sqlite3` (`scripts/oc_ring.py`, U4-P5 / I-10):

```bash
oc.sh ring --on M-‹n› [--note-file F] [--key K] [--json]
oc.sh ring --at TIME [--note-file F] [--key K] [--json]
oc.sh checkin [--until TIME] [--json]
```

- `ring --on M-‹n›` arms a `kind='ring'` wake (`wake='covered:‹n›'`) addressed to the I-3 caller's held seat (or
  session if unseated); covering M-‹n› via `oc.sh card --‹outcome› --covers M-‹n›` (or closing the target session) fires
  it without holding a waiting shell open.
- `ring --at TIME` arms a timer ring (`wake='at:‹canonical›'`, accepting `+<N><s|m|h|d>`, ISO-8601, or positive epoch
  seconds).
- `checkin [--until TIME]` is the sole explicit `O22` supervision deadline setter and sole `last_checkin_at` writer
  for the attested caller (`card --waiting --until T` sets program `stance_until` only, and `ring --at` timers never
  write deadlines). In `X5`, a stop preserves any live waiting deadline while the session still owes work (and arms
  one from seat-aware `check_in_seconds` if none is live); when no work remains owed, `X5` cancels any waiting
  deadline with `returned_why='covered'` until the next arrival (`X3` re-arms on claim). Worker and helper deadlines
  route through the shared supervisor router (open parent or current program seat, with existing fallback) and re-arm
  still-owed subjects when the supervisor covers the report or closes.
- `oc.sh room` (`Room.open_sessions`, `Room.messages`, `Room.program`) replaces retired background-wait listings and
  separate doorbell commands.

Fresh Neon workers use the same seat commands: `oc.sh seat quick --agent quick-neon-xhigh --socket "[ap:JOB]"
--program "[ap:PROG]" --no-wait`, `seat info agy-UUID`, and `seat socket "[ap:JOB]"`. `seat info agy-UUID` prints
the declared `Room.session` fields by default, including live context and last-turn outcome when recorded.
`--tail N` optionally reads the latest assistant reply from the engine conversation as display-only text; it is
not a committed turn-reply or raw-host diagnostic route and is not native delivery proof. A retained pointer is
not delivery. Its bound `context_status` tool
reports a measured planning reference of 498,303 tokens, advisory preparation at 90% (448,472) and strong landing
concern at 95% (about 473,388), separately from the reported 1,048,576 native window (advice, not refusals). Native
`H4` host carrier details and `M2` Manager-outcome exit conventions reconcile in `10d`
([`docs/claude-headless-host.md`](claude-headless-host.md)).

## Watch coverage and the primary's check-in

> Reconciled against joined `O1` (`scripts/oc_standing.py`, `oc-check-in.{service,timer}`), `O2` (`scripts/oc_managers.py`), and `I-10` (`scripts/oc_ring.py`) at `d2/part2 @ c0d11e6e1` (active Unit 4 Chain 1 seam on `oc_ring.py`).

Destination 2 retires the separate `#mgr-watch` role, background timer shells, coverage notices, and the legacy watch queue. Check-ins and timed wakes run on two first-class mechanisms:

- **Scheduled 50-minute check-ins (`oc-check-in.{service,timer}` / `job:oc-check-in` and `oc-allocator-check-in.{service,timer}` / `job:oc-allocator-check-in`):** run **`oc.sh standing check-in [--role inbox|allocator] [--json]`** (`scripts/oc_standing.py`), sending one keyed scheduled check-in notice directly to `role:inbox` or `role:allocator` via `Mail.send`. No agent arms a background sleep loop or private timer for check-ins.
- **Explicit timed wakes (`oc.sh ring --at`):** when a Manager or other session needs a one-shot reminder at a future time, it records **`oc.sh ring --at TIME [--note-file F] [--key K] [--json]`** (`scripts/oc_ring.py`, `wake='at:‹canonical›'`, default key `timer:‹waiter›:‹canonical›`; `TIME` accepts `+‹N›‹s|m|h|d›`, ISO-8601, or positive epoch seconds) rather than holding a background shell open.
- **Read-only operational overview (`oc.sh managers [--session ‹sid›] [--json]`, `scripts/oc_managers.py`, O2):** projects each standing role (`primary`, `inbox`, `desk`, `allocator`) from `Room.seat`, `Room.session`, `Room.deadline`, `Room.standing_stand_down` (`N-1`), and `Room.seat_latest_number`; `Dan waits on:` from `Room.program_waits` (`N-2`); open sub-sessions (`role="manager_fork"`); `You may steer:` from Unit 4's sole predicate `oc_steer.manager_admission`; open sessions; Workflowy size (`oc_wfsize.status()`); store census (`oc_census.status()`); archive status (`oc_archive_daily`); sign-in (`Room.login_selection()` + `claude_headless.accounts`); and live `systemctl show` / `schtasks.exe` job rows. Unavailable reads display visibly as `not known (‹reason›)`.

## The inbox agent

> Reconciled against joined `4d` (`scripts/oc_inbox_agent.py`), `M1`–`M3` (`scripts/oc_desk.py`, `scripts/oc_room.py`), and `O1` (`scripts/oc_standing.py`) at `d2/part2 @ c0d11e6e1`.

`oc.sh inbox_agent` (`scripts/oc_inbox_agent.py`) is the Destination 2 client for `role:inbox`, built strictly on `engine.sqlite3` via `Room` and F6 `Desk.record_inbox_relay` (zero private `log.jsonl`, zero `state.json`, zero Switchboard watches, zero `B0007.N` prose batch replies, and zero private delivery table). Its Dock is 📥 INBOX under the Manager Sessions root; its job page is [ap:Z08PJ3].

- **Kept verbs (6):**
  - `oc.sh inbox_agent status [--json]`: reads `Room.seat('role:inbox')`, `Room.session(holder)` I-9 process state, and optional display-only `Room.deadline(holder)` (exit `0` alive, `3` not known, `4` gone or `close_requested`, `5` no holder).
  - `oc.sh inbox_agent beat [--json]`: verifies via I-3 (`check_caller` + `holds(..., 'role:inbox')`) that the attested caller holds `role:inbox` (refuses `--session`).
  - `oc.sh inbox_agent show M-‹n› [--json]`: reads one message row via `Room.message(n)`.
  - `oc.sh inbox_agent queue [--json]`: bounded keyset `Room.messages(to='role:inbox', state=..., after_id=..., limit=50)` loop over `('waiting', 'passed', 'not known')` in one read snapshot.
  - `oc.sh inbox_agent log [--since SPEC] [--limit N] [--window T] [--publish --parent "[ap:CORE]"] [-v] [--json]`: newest-first `Room.messages(to='role:inbox', ...)` across all five recorded message states: waiting, passing, passed, not known and returned. `--window T` selects one exact recorded `at:T` wake, accepting epoch seconds or ISO-8601 with an optional `at:` prefix; textually different timestamps are not normalized to one wake. It does not expand a time range or schedule a batch. `--since SPEC` filters `created_at` strictly after its parsed cutoff; `--limit N` returns at most N rows, default 50 and maximum 500. `--publish --parent "[ap:CORE]"` captures the rendered Room answer via `oc_view.WorkflowyHTTP`.
  - `oc.sh inbox_agent relay --to desk|primary --items M-‹a›[,M-‹b›...] [--file PATH] --key KEY [--json]`: transfers passed `role:inbox` items to `role:desk` or `role:primary` through F6 `Desk.record_inbox_relay` in one `("desk", "state")` transaction.
- **Five-minute Desk intake flow:** routine program replies and bare `oc.sh steer --manager` sends arrive at `role:inbox`; explicit `--manager desk` goes to `role:desk`, and `--manager primary` goes straight to `role:primary`. `oc.sh inbox_agent relay` moves selected items into `role:desk` (or `role:primary`) with structured `desk_relays` custody; `role:desk` dispatches fresh `desk-run` sessions via `oc.sh desk run --from-messages M-‹a› …` (`U2-P5` + `X8`), and asks are answered with `oc.sh room answer M-‹n› --file F` (see [memory.md](memory.md)). `oc.sh desk rule` (`Desk.commit_ruling`) refuses `--deliver answer` with `ask_sender_closed` before allocating a ruling when an ask's sender has close requested (surfacing explicit `--deliver to-program | to-manager | recorded` choices), admits `--deliver recorded` without `--answer-found` when no active answer exists and the ask sender is closed (with `NULL` answer/found/ruling IDs and zero manufactured messages, moving `Room.ask_obligation` to `recorded_sender_closed`), and returns read-only `recipient_disposition` (`Room.recipient_disposition(..., live=False, tx=tx)`) on explicit `--deliver to-program`.
- **Lifecycle and completion rings:** standing-seat lifecycle (`holder`, `hand-over`, `recover`, `stop`, `wait-on`, `check-in`) belongs to `oc.sh standing` below. Program completion wakes use `oc.sh ring --on M-‹n›` and `oc.sh card --‹outcome› --covers M-‹n›` rather than Switchboard watches (see [conductor-return-loop.md](conductor-return-loop.md)).

## Standing agent seats and recovery

> Reconciled against joined `O1` (`scripts/oc_standing.py`, `oc-standing-recover.{service,timer}`, `oc-check-in.{service,timer}`), `O2` (`scripts/oc_managers.py`), `O9` (`scripts/oc_tripwire.py`), and Unit 4 (`scripts/oc_engine.py`, `scripts/engine/capture.py`) at `d2/part2 @ c0d11e6e1` (active Unit 4 Chain 1 seam on `oc_engine.py` and `windows_duties.py`).

The primary, inbox, desk and allocator are the four standing roles declared in `config/standing_roles.toml` (`scripts/oc_standing.py`, Unit 8 `O1`). All live standing state lives in `engine.sqlite3` via `Room`, core `sessions`/`messages` writers, `operations` stand-down (`N-1`) and program-wait (`N-2`) tables, F5 deadlines, Unit 6 `choose_seat` / `background_seat_policy` (Neon is forbidden for declared background work in `config/allocator-providers.json` `background_work`, including direct `--agent` and `--to agy-…` overrides; the human primary Manager is adopted, not started as a background role), and U2-P5 start/close helpers.

- **Kept `oc.sh standing` verbs (6):**
  - `oc.sh standing holder [ROLE] [--json]`: shows current holder(s) for `primary`, `inbox`, `desk`, `allocator` with seat number, session, deadline, and stand-down facts.
  - `oc.sh standing hand-over ROLE [--to SESSION] [--number N] [--carry FILE|-] [--agent AGENT] [--dry-run] [--json]`: seats an existing (`--to`) or freshly started session into `ROLE` (using Unit 6's `choose_seat` and `config/standing_roles.toml`, refusing Neon for declared background work), closes the outgoing holder atomically (`handoff_close_outgoing=True`) and stops its engine via I-8.
  - `oc.sh standing recover [--role ROLE] [--dry-run] [--json]`: evaluates and recovers eligible dead/unseated recoverable roles (`inbox`, `desk`, `allocator`); sole scheduled owner is `job:oc-standing-recover` (`oc-standing-recover.{service,timer}`). Stopped roles carrying a matching seat-number stand-down are left alone.
  - `oc.sh standing stop ROLE [--json]`: closes the current holder of a recoverable role (`inbox`, `desk`, `allocator`) and records a seat-number-scoped stand-down (`N-1`).
  - `oc.sh standing wait-on ["[ap:PROG]" [--clear]] [--json]`: sets, clears (`--clear`), or lists Dan-waits-on marks (`N-2`, `operations.program_waits`, `role:primary` writes; displayed on `oc.sh managers`'s `Dan waits on:` line; preserved across lead `--done` `F8 X5` and non-primary auto/lead seals so `role:inbox` sees it at the 5-minute `X14` boundary, and cleared only by `role:primary` `--clear` or `role:primary`/`app:*` `F8 X7` seal).
  - `oc.sh standing check-in [--role inbox|allocator] [--json]`: sends one scheduled check-in notice to `role:inbox` (`job:oc-check-in`, `oc-check-in.{service,timer}`) or `role:allocator` (`job:oc-allocator-check-in`, `oc-allocator-check-in.{service,timer}`).
- `oc.sh seat cancel ses_… --note TEXT`: OpenCode's own abort of the session's turn (the owner card's OpenCode terminal act); it never closes or deletes the session.

**The engine loop and infrastructure jobs (`scripts/oc_engine.py`, Unit 4):**

- **`oc.sh engine run [--passes N]` (`oc-engine.service`):** arms capture, runs one finite F5 startup adoption of quiet handled current deadline report sets before `READY=1`, then runs the single-job Mail delivery loop (`Mail.step`), settling dead claims, returning superseded/session-closed waiting rows (via `resolve_sender_notice_target`), emitting snapshot-prechecked and transactionally revalidated `program-blocked:` notices on open `holder_closed`/`no_holder` programs for qualifying non-F5 mail and owner-verified due current F5 reports (leaving original program mail waiting and excluding standing seats and ordinary rings), and spawning one per-claim pass process (`oc.sh engine pass-one M-‹n› [--halt-incident ID]`, `settle-one M-‹n›`, `stop-pass M-‹n›`, `stopped` for `ExecStopPost=`). `oc.sh engine pass` runs one `Mail.step` pass by hand without `sd_notify`.
- **`oc.sh engine alert` (`OnFailure=oc-engine-alert.service`, `job:oc-engine-alert`):** reads `MONITOR_*` environment variables only (zero `systemctl show`), sends one keyed Mail notice to `role:primary`, and launches that notice's pass unit explicitly.
- **Declared infrastructure timers (verified against `config/field_ownership.toml` `[[units]]`):**
  - `oc.sh engine infra-watch [--json]` (`oc-infra-watch.{service,timer}`, `halt_class = "run"`): declared-unit watch over owner managers.
  - `oc.sh engine seat-cutoff [--json]` (`oc-seat-cutoff.{service,timer}`, `halt_class = "pause"`): candidate-only SW-1 one-hour seat cutoff client for bounded standing/worker seats.
  - `oc.sh engine access-heal [--json]` (`oc-access-heal.{service,timer}`, `halt_class = "run"`): D4-9 Windows Tailscale service and Serve self-heal; alarms go locally to `role:primary` (readable over the Cloudflare backup door `https://mgr.example-app.test/m` when Tailscale is down).
  - `oc.sh engine workflowy-tab [--json]` (`oc-workflowy-tab.{service,timer}`, `halt_class = "run"`): D4-9 NEXUS Workflowy tab watch and single-attempt replacement in the unique personal NEXUS Chrome profile (never during a tripwire halt).
  - `oc.sh engine windows-watch [--json]` (`oc-windows-watch.{service,timer}`, `halt_class = "run"`): D4-9 Windows-side native infrastructure watch (`oc-tripwire-e` and `wsl-backup-watchdog` task health).
  - *(Unit 4 Chain 1 remains active on `oc_engine.py` and `windows_duties.py`; recheck any changed edge in the final changed-dependency check.)*
- **`oc.sh engine status [--json]`:** display-only live systemd status and loopback probes.
- **Capture before a restart (`oc.sh engine capture [--json]`, `oc.sh engine restart [--json]`, `scripts/engine/capture.py`):** signals an armed keeper via verified kernel `pidfd` `SIGUSR2` to capture `faulthandler` and Python/asyncio stacks under `captures/‹UTC stamp›-pid‹pid›/`; `engine restart` captures first, then runs `systemctl restart --no-block oc-engine` (a failed capture is reported and does not block restart).
- **The daily pass (`oc.sh engine daily [--dry-run] [--direct] [--json]`, `oc-engine-daily.{service,timer}`):** act-5 daily inspection seat (`agents/memory/engine-daily.md`) checking system health, documentation drift, landed-vs-live activation drift, Git, archives and sizes; starts nothing while a previous pass runs or a tripwire halt stands.
- **Unit installation (`oc.sh engine install [--print]`):** installs all 14 declared Unit 4 system units (`oc-engine.service`, `oc-engine-alert.service`, and the 6 timer pairs `oc-infra-watch`, `oc-engine-daily`, `oc-seat-cutoff`, `oc-access-heal`, `oc-workflowy-tab`, `oc-windows-watch`), verifying every timer against `config/field_ownership.toml` `[[units]]` (system manager) with zero sudoers preflight.

The legacy delivery-table file, Switchboard watches/housekeeping, per-runtime mail worker services, and minute keeper-check / desk-sweep timers are removed under Destination 2; `oc.sh room` reads all managed engine state directly from `engine.sqlite3` (below).

## The one engine store and Room: `oc.sh room`

Under Destination 2 (Database Design [ap:CQBBJZ]), all managed state lives in one SQLite store
(`~/.local/state/opencode-companion/engine/engine.sqlite3`: core tables `programs`, `sessions`, `messages`, one-row
`cutover`, plus module tables `prog_*`, `desk_*`, `alloc_*`, `proxy_exchanges`, `refusals_events`, `operations`,
`session_supervision`, etc., each owned by its declared module in `config/field_ownership.toml`).

- **One read path (`Room` / `I-4`):** `oc.sh room` is the sole managed-state reader across programs, sessions,
  messages, rings, cards, reports, marks, Desk rulings, allocator policy/ladders, proxy exchanges and refusals.
  `oc.sh room mail obligation M-‹n›` reads `Room.ask_obligation` (explicit Priority 1–7 precedence separating `mail_state`,
  `covered`, `custodian`, `sender_disposition`, answer-chain evidence, and qualifying closed-sender recorded Desk rulings;
  `messages.replied_at` is Neon prompt-RPC bookkeeping and never answeredness). `oc.sh room mail asks --unanswered [--to T | --from S]`
  lists bounded indexed asks filtered strictly to `unanswered` and `answer_returned`. Text-mode mail rows (`oc.sh room mail`)
  display `· reply_to M-‹id›` whenever stored `messages.reply_to` is present, and delivered `kind='answer'` (and carried answer)
  messages append `Answer to ask M-‹id› (kind=answer · reply_to=M-‹id›)` strictly from stored `reply_to`.
- **One write discipline (`I-3`):** every managed write attests caller identity inside its transaction; `oc.sh room
  answer M-‹n› --file F` writes the answer to an ask; `oc.sh room session-meta set ‹S› --socket [ap:X]` declares a
  session's Workflowy socket once (`WHERE socket IS NULL`, by self or `role:primary`, delegated to
  `engine.state.sessions.declare_socket`); `oc.sh seat close ‹S›` and `oc.sh room close ‹S›` close sessions.
- **Retired:** the old Program Core overlay (`engine/meta`), the Switchboard (`engine/switchboard`), automatic
  PAGE/COMMITMENT return execution (`[ap:U2PV19]`), and every records table or NEXUS write-log reader (Dan
  `[ap:ERM79I]`: zero records table, zero birth-kind metadata, zero `activity-YYYY-MM.jsonl` reader). See
  [conductor-return-loop.md](conductor-return-loop.md) and [memory.md](memory.md). Remaining operational client
  surfaces (`O1`–`O12`, `M2`–`M3`, `C0`–`C2`) reconcile in `10d`.

## Paused programs: `oc.sh pause`

Dan's ⏸ (`oc.sh pause`, [program-cards.md](program-cards.md)): a program set aside on purpose, resumable and not over.
`oc.sh pause "[ap:P]" --until T` or `--forever` records `pause_why` and `pause_ref` on the program's row in
`engine.sqlite3` (`--clear` removes it); `Room.program` is the sole reader, and the program's card renders the pause
status (never written into the program root note; legacy root pause blocks are left unread in place). While paused, a
quick program is not auto-sealed by age or `--done`. Dan's own Seal is admitted and ends the pause. Not the
allocator's throttle line.

## The frozen state: freeze, unfreeze, frozen, pin, unpin, release

MasterSpec [ap:NMAS6N] §4–§5, §7.1, §8. A page marked `#frozen` (its whole subtree) is finished: the Workflowy daemon refuses every write to it (`frozen_target`, nothing written) while it stays in place, readable, with its handle. A pinned page (`#pinned`) will still be written and cannot be frozen. The daemon keeps a register of freezes and a journal of writes under the archive folder's `state\`; the companion cut validates frozen pages but does not compute the work-day window. A page with neither mark is live: writable, and never moved by the cut. On a frozen page the daemon still allows other trailing tags, completing and uncompleting, and a move of the frozen root as a whole; `#frozen` and `#pinned` themselves change only through the freeze and pin verbs, never through a tag verb or a rename. A `#frozen` typed or deleted by hand is adopted at the daemon's next cache refresh. A refused write, or a change made outside the daemon, makes the root **contested**: the cut never moves it until it is unfrozen or reaffirmed (`node.freeze.reaffirm`, which has no companion command). These commands share `scripts/oc_freeze.py`; each prints what the daemon answered. A daemon without these verbs makes each command say so and change nothing. The daemon's own verbs are `node.freeze`, `unfreeze`, `pin`, `unpin`, `freeze.status`, `freeze.verify`, `freeze.reaffirm`, `freeze.release`, `freeze.release_revoked` and `activity`: `freeze.status` and `activity` only read, and `freeze.verify` records a root it finds changed as contested.

- `oc.sh freeze "[ap:X]" … --basis CODE [--basis-ref "[ap:R]"]` freezes explicitly named pages. The CLI attests the caller and forwards the basis and optional reference to NEXUS; it has no placement-based precheck. NEXUS owns the freeze admission and answers any refusal.
- `oc.sh unfreeze "[ap:X]" … --reason-file F` reopens pages whose work continues (only pages you own and still work). A node that is only inside a frozen page is refused, naming the root to unfreeze.
- `oc.sh pin | unpin "[ap:X]" … --reason-file F` marks or clears pages that live long.
- `oc.sh frozen "[ap:PROG]" [--all] [--json]` reads `Room.program` and NEXUS `node.freeze.status`: frozen roots, anomalies, pins, release and read problems. It lists anomalies before the capped normal roots; `--all` removes that cap. It reads no write journal and supplies no computed ripeness or work-day count.
- `oc.sh release "[ap:PROG]" --reason-file F [--revoke] [--json]` records or revokes a release through NEXUS with the actual attested caller as actor. Use it only on Dan's word or the Manager's standing authority. It moves nothing. JSON uses the seal reply envelope, with transcript output on stderr. Release UI placement, retained Undo receipts, work-based cancellation and grace enforcement are not proved by recording a release.
- `oc.sh card "[ap:PROG]" --result-file F --halted --pin "[ap:HALT]" --pin "[ap:…]"` is the one act at a halt (§8.2): it pins the halt record, its page for the human and every page the program writes when it resumes.
- Completed pages are frozen explicitly at the act by their writer (`oc.sh freeze`, basis `write_once` or acceptance basis; `oc.sh steer --record` and completed 💬 Q&As freeze once written). Automated heuristic freeze sweeping is retired under Destination 2 (`O19` loud writer-at-the-act freezing).

**Work days and release policy.** The work-day window, release grace and cancellation on renewed work
remain requirements of the archive policy, not current selector output. The current explicit cut
checks the caller's named frozen pages; the daily selector checks freeze facts, pins and open-session
socket overlap. It does not enforce the work-day window or release grace. `frozen` does not bridge
that gap. Do not infer eligibility from a release timestamp, a report title or a page's age.
Automated heuristic freeze sweeping is not a current implementation of these requirements.
The policy's idle-release qualification [ap:08D1A2] is not an automatic age-based release owner.

## Archive cut at a wave boundary

The cut is an explicit caller-named operation, not an automatic planner. The caller must hold
the program seat or `role:primary`. Supply the program, one or more non-overlapping pages and
exactly one destination form. These are separate preview examples; add `--apply` only to the
chosen, reviewed call:

```sh
bash scripts/oc.sh archive_cut "[ap:PROG]" --pages "[ap:PAGE]" --target "[ap:DOCK]"
bash scripts/oc.sh archive_cut "[ap:PROG]" --pages "[ap:PAGE]" --create-target --parent "[ap:PARENT]"
```

`--handles` aliases `--pages`. `--create-target` needs a real parent; optional `--name` names the
new Dock. `apply_cut` does not select pages automatically, compute work days, read release grace,
or inspect session sockets. Those are not guarantees supplied by a successful explicit cut.
Its preview refreshes the cache and verifies freeze facts, so it is not a write-free observation:
NEXUS can record a changed frozen page as contested.

Before any Dock creation or move, the cut resolves all supplied handles, rejects duplicates or
ancestor/descendant overlap, checks ancestry and destination topology, and requires registered
frozen roots, no enclosing frozen root, no pins or register mismatch, and successful freeze
verification. A page already directly under the supplied target is a retry skip. The program
root itself is not a cut page. After validation, moves are sequential and confirmed. A lost
Dock-create reply is uncertain, not permission to create another Dock: inspect the named parent,
then use the actual target if creation succeeded.

The default receipt ledger is `~/.local/state/opencode-companion/archive/cuts.jsonl`; `--ledger`
selects an explicit file. Malformed lines and a torn tail are reported before apply effects.
Confirmed moved roots and their original parents are recorded, including a stopped partial cut.
Current placement `after` and `before` are null; the receipt does not prove original sibling
positions. `--move-root-to HANDLE` is a separate root move, or follows an explicit page cut; a
root-only move does not require pages.

The primary Manager can explicitly record the earlier-record target and export a cut Dock:

```sh
bash scripts/oc.sh archive_cut target "[ap:PROG]" "[ap:DOCK]"
bash scripts/oc.sh archive_cut export "[ap:DOCK]"
```

The target act verifies the live Dock outside the program and writes `operations.archive_targets`.
The export call previews by default; `--apply` exports and deletes through the protected archive
path. It checks every direct child is a registered frozen root, verifies the export's identity,
byte count and node count, refreshes the cache, then calls `oc_freeze.archive_delete` with that
verified file. That helper owns the nexus-data checkpoint and NEXUS verified-export deletion
contract. Kept files are not overwritten: retries use `-retry-N`. A refused or uncertain delete
keeps the verified export. A positively archived Dock needs a matching delete receipt to return
`already_archived`; a missing or failed source read is not proof of archival.

Offline placement attestation uses retained evidence rather than a new cut plan:

```sh
bash scripts/oc.sh archive_cut "[ap:PROG]" --attest-dock "[ap:DOCK]" --attest-snapshot /absolute/pre-cut.json
```

This prints a placement event; `--attest-apply` appends it. The ledger must name the Dock and
program, and the retained snapshot must support the placement. This is not a current snapshot
capture command or a runtime page-selection mechanism. Source: `oc_archive_cut.apply_cut`,
`set_cut_target`, `export_cut_dock` and `run_attestation`; policy and the fuller procedure:
Workflowy [ap:8Z49BK].

## Archive daily

`bash scripts/oc.sh archive_daily` runs a preview, not a per-program preview. It writes a local
daily report and may call freeze verification, which can mark a changed root contested. It does
not move pages or send the scheduled receipt without apply. `--apply` belongs exclusively to the
attested `job:oc-archive-daily`; it is not a hand-run substitute. The combined
`oc.sh history install-capture` installer owns its timer installation. Read actual timer state
with `oc.sh archive_daily --status`; a guide's commissioning record is not proof it is enabled now.

The current `run_daily` order is:

1. Read all programs and active program Keep marks through Room. For each open program,
   `_plan_and_cut_open_program` reads NEXUS freeze facts and every unclosed Room session, including
   an OpenCode session whose process is not known. A missing or unresolved socket holds the
   candidates; a resolved socket holds a frozen root when it overlaps in either ancestry direction.
   Pins, contested freezes, register problems, failed verification and damaged cut-ledger facts
   are reported as holds. Selection is not restricted to full programs and has no size threshold.
2. Use `Room.archive_target` for the earlier-record Dock. A verified live target is reused; an
   absent or positively archived target permits creating and recording the next acknowledged
   Dock. An unreadable or transient target is a hold, not inferred absence. Apply cuts selected
   roots, then exports and deletes the acknowledged cut Dock through `export_cut_dock`.
3. Consider programs already sealed in Room, not Keep-marked, and past `sealed_at` plus
   `archive_sealed_after_days[kind]` from `config/archive.toml`. Missing or malformed kind/retention
   is explicit. `export_sealed_root` owns the open-session and verified-export checks and publishes
   the archive fact only after confirmed deletion. The daily does not seal open quick programs.
4. For sealed-export outcomes `archived` and `would_archive`, call governed development-root
   cleanup with the same apply mode. `already_archived` does not enter this cleanup branch.
   Inspect the nested `removed` and `held` root results: `cleaned` and `would_clean` are wrapper
   labels, not proof that every root was removed. Preserve held roots and their actual release
   conditions; complete cleanup accounting remains required. On apply, send
   one Mail notice to `role:inbox` containing the actual cut, sealed-archive and cleanup facts. Write the daily report
   and enforce filename-order count retention. The default report folder is
   `~/.local/state/opencode-companion/archive/daily/`.

Current selection does not establish work-day and release-grace eligibility, work-based release
cancellation, automatic quick sealing, automatic pending-piece recovery, or an all-program
size/owner/held-since diagnosis. These remain unresolved features, not consequences of the
current preview or the existence of a release record. Explicit cut/export doors are separate
from this scheduled owner; there is no private lock or side queue to use as a replacement.

**Surfacing comes first** (Dan's ruling [ap:32YZXP]). The current notice reports facts, not a repair
classification: program outcomes, root counts and named holds, sealed-archive results and cleanup
status. The intended complete still-large/size/owner diagnosis, missed-slot account and
**Needs a fix**, **Held on purpose**, **Waiting on Dan's word** presentation are not proved by
that notice. Dan's standing repair ruling [ap:G5MLJR] remains; neither a hold nor an unknown fact
authorizes a release or seal. The original hint qualification, *"This is a hint. It
might not be correct."*, is not a claim that the current daily produces hints.

**Do a program's records parse?** `oc.sh records_check "[ap:PROG]"` (read-only; `--note HANDLE` adds a note,
`--json`) checks YAML syntax on caller-named pages and root `program_interface` blocks (never judging or repairing
managed state), and prints every error with its note line, its cause and the exact repair as unique old → new
text for one targeted `node.edit`. A parser stops at its first error, so the check applies each known repair in
memory (an invalid `\` escape in double quotes, an apostrophe in single quotes) and parses again, listing every
line the same round must fix. A missing `program_interface` says **missing**, not "Records parse".
Exit 0 parses with an identity block, 1 missing or invalid records, 2 unreadable. This is an
authored-record check, not the daily selector's managed lifecycle authority.

The source sends kind `notice` directly through `engine.sqlite3` `Mail.send` as the attested
`job:oc-archive-daily`, using key `archive-daily:<started ISO>:<body SHA-256>`. `reply_to` is not
supplied: this factual receipt is not an answer to an ask. The report records the stored message
id, key and creation result; Room supplies delivery state, and passing is not handling or a
complete diagnosis. There is no `daily/schedule/notices/` side queue or `--ack` command.
Do not reintroduce a check-in run.

**Workflowy text size.** Dedicated system timer `oc-wfsize.timer` (`19:15 UTC`, `oc-wfsize.service`, `pause`-class, literal `TimeoutStartSec=3600` / `TimeoutStopSec=3600`, `ExecStopPost= oc.sh engine stopped`, attested actor `job:oc-wfsize`) runs `oc.sh wfsize --scheduled` independently of `oc-archive-daily`. It imports `oc_archive.measure_cache`, resolves the daemon runtime via `nexus_adapter.runtime_path()` (`config/workflowy_pointers.toml` `[nexus] state_dir`), follows the coherence manifest's named base snapshot and records its timestamp and epoch; this text measurement never calls the daemon, refreshes the cache or replays the journal. Size is UTF-8 name plus note bytes, completed nodes included, not JSON record bytes. Each node belongs to its nearest program root strictly from `Room.programs(include_sealed=True, live=False)` matched by `anchor_ids.leading_ap` (zero `#prog-root` scraping), so nested programs are not counted twice. The first successful scheduled measurement establishes a baseline without existing-size alerts; independent retained-root findings or read failures can still send a notice.
`oc.sh wfsize [--all] [--json] [--output PATH] [--runtime PATH]` is a dry measurement printing a concise text summary (budget line, node counts, top 15 programs, top 10 nodes, top 5 Manager Session blocks). `--all` changes only text lists: all programs and Manager Session blocks, plus nodes at least 100 KiB or the top 10 if none meet that threshold; existing title clipping remains. `--json` prints the JSON summary, with top 10 nodes and programs, all measured Manager Session blocks and no full node map. `--output PATH` writes that same summary; `--all` does not expand either JSON form. The dry path never changes the live baseline, queries `dev_roots`, or sends a notice.

The sentinel reports positive additions beside net change, so a large cut cannot cancel a new dump. Additions
over 2 MB for the document or 1 MB for a program trigger a notice; MB means 1,000,000 bytes. New nodes and first
crossings at 100 KiB (102,400 bytes) trigger once; existing large nodes need another accumulated 100 KiB since their baseline or
last alert, so a steady page or a slowly growing ledger stays quiet between real growth steps. KiB means 1,024
bytes. After the first new daily `📜 Inbox log · DATE` page is named, the same parent's later logs appear as a
summary, not fresh node alerts, unless one is another 100 KiB larger. They still count in document and program
additions. An unchanged snapshot says **no new snapshot since TIME**, never zero growth. A gap compares the
whole interval with the one-day thresholds, without averaging away a dump, and says that its peak day is unknown.

Local state is outside the repositories and daemon folder, under
`~/.local/state/opencode-companion/workflowy-size/`: `state.json.gz` is replaced with the latest id-to-size map and
noise anchors; `nights/` and `reports/` keep 30 calendar nights (`KEEP_NIGHTS = 30`) strictly by `YYYY-MM-DD` filename prefix and the step removes older ones.
`status.json` is the small stored result behind the standing **Workflowy:** line in `oc.sh managers` (`oc_managers.read_workflowy_status` -> `oc_wfsize.status()`, and `workflowy_size` in its JSON; also consumed by `oc_census.py`), showing text MB against Dan's 50 MB budget, the multiple and excess, changes and
snapshot time; the listing never opens the large cache. A failed or overdue (> 36 h) check is named beside its last reading, and an unreadable or malformed `status.json` raises visibly.

Notices deliver directly through `engine.sqlite3` `Mail.send` (`sender: job:oc-wfsize`, act-2 `notice`, `to: role:inbox`, key `wfsize:<kind>:<day>`, zero `daily/schedule/notices/` sidecar files or `--ack` command). While `reports/YYYY-MM-DD.json` keeps the complete unclipped report on disk, `report_text()` bounds each Mail notice structurally per section (≤20 alerts per kind, ≤15 growing programs, ≤15 top growth sources, ≤25 retained dev roots with `"Retained dev-roots report failed:"` lines always verbatim first, and a 120-byte single-line UTF-8 title cap) with explicit omitted counts and always ends with `Full local report: <path>` and the no-acknowledgement footer. It is a size report, not a halt or a repair order. On measurement failure it records the error in `status.json`, notifies `role:inbox` (bounding >25 retained dev roots with `oc.sh dev_artifacts list --state active`), and exits non-zero so `ExecStopPost= oc.sh engine stopped` reports it.

Sharing the same read-only `Room` reader (`Store.reader()`), `run_nightly` also calls `retained_dev_root_lines` directly over keyset-paginated `Room.programs(lifecycle="sealed", include_sealed=True, live=False)`, `Room.marks(kind="keep", subject_prefix="program:")`, and indexed `Room.dev_roots(program=P, state="active")` (zero `oc_relay` subprocesses and zero recursive filesystem scans). Active development roots (`worktree`, `scratch`, `clone`) on sealed, unkept programs are recorded deterministically under `"retained_dev_roots"` and join the same `role:inbox` Mail notice with their path, program, kind, and creation time when present; open programs, `keep`-marked programs, and `state='removed'` roots stay quiet. A refused, malformed, or incomplete `Room` read adds an explicit `"Retained dev-roots report failed: ..."` line (never silently returning empty) and notifies while preserving a valid `status.json` reading; when measurement fails while `Room` remains readable, retained-root lines still attach to the failure notice. Neither check deletes a root or changes its lifetime, and `oc.sh relay artifacts` remains preserved independently for direct operator inspection. The silent baseline still suppresses existing node-size alerts while independent retained dev-root findings can report that night.

**Is archiving working?** `oc.sh archive_daily --status` prints systemd facts only for
`oc-archive-daily.{timer,service}`, not the newest report or a computed archive-health verdict.
Its status branch returns 0 after printing; it supplies no healthy-versus-failed exit verdict.
Read the run's actual report and Room Mail receipt for program outcomes. A disabled timer is a
fact to reconcile, never permission to enable it. Safe Workflowy archiving [ap:EYKTCP] is the
commissioning record, not a current runtime-status certificate.

## Carry forward: archive old Manager Sessions

The attested primary Manager supplies one actual source subtree and exactly one destination.
Preview first; append `--apply` to the reviewed call to move and archive:

```sh
bash scripts/oc.sh carry_forward --from "[ap:OLD]" --to "[ap:CURRENT]"
```

`carry` reads `Room.programs` and active `Room.marks` program Keep marks. Within the source it
automatically carries a program whose lifecycle is `open`, or one carrying a Keep mark. Extra
pages require actual `--handles H...`. Automatic and explicit selections collapse to maximal
roots; duplicate or overlapping explicit handles are refused. The inventory and printed plan
name lifecycle, Keep facts, carried/subsumed handles and retry identity, not inferred completion.
It does not read Residue or Board, authored keep lists, Owed, pause blocks, curated checkpoints,
session quiescence or the daily's still-large diagnosis to select pages. Automatic protection
and diagnosis from those sources remain unresolved features, not promises of this command.
Dan's red-flag requirement (Manager-Session-325) remains; the current inventory is not proof of
that size-based diagnosis or automatic protection for external write targets.

Both preview and apply refresh the cache and validate actual ancestry, destination topology and
NEXUS freeze locks before any creation or move. Preview writes a count-retained local receipt
under `~/.local/state/opencode-companion/archive/carry/`. Apply creates one acknowledged local
container under `--to` when there is something to carry and moves sequentially. A lost create or
move reply stops without deletion; reconcile the actual container and confirmed moves.

Retry an existing container with its real identity and explicit carried handles, or the explicit
empty set. These are alternatives, not two commands to run in sequence:

```sh
bash scripts/oc.sh carry_forward --from "[ap:OLD]" --container "[ap:BOX]" --handles "[ap:CARRIED]"
bash scripts/oc.sh carry_forward --from "[ap:OLD]" --container "[ap:BOX]" --handles-none
```

Append `--apply` only after review. A positively archived source returns `already_archived` only
on a verified container retry; each named handle must be directly under that container. A
not-found or transient source is not archival evidence.

Before archiving the remainder, every remaining Room program must be sealed and unkept. The
export is verified and rescanned, then compared with a refreshed witness. Deletion goes through
`oc_freeze.archive_delete` with the verified file; refusal or a lost delete reply keeps the
verified file. Retry files use `-retry-N` and do not overwrite earlier retained exports.
There is no prior-preview age gate, daily-slot exclusion or private apply lock in this path.
Source: `oc_carry_forward.carry` and `archive_block`.

## Archive measure

`bash scripts/oc.sh archive measure` prints one 📏 line: cache/kinds, 24-hour refresh cycles, archives, disk watch and problems, then the result path.
Results: `measure_dir` (default `~/.local/state/opencode-companion/archive/measure`), `measure-YYYYMMDDTHHMMSS.ffffffZ.json`; if an absolute path would overflow the 600-byte line, its printed name is relative to `measure_dir`.
Count-only cleanup attempts to keep the newest `max(1, measure_keep)` results (default 30), always this run; removal errors are reported without changing a successful publication's exit code. Current-run temporary cleanup is separate. Removal of matching owned temporaries older than one hour remains required, but is not the current cleanup_results operation.
Sources are read-only: no refresh, host/network call, trim, checkpoint or VACUUM; SQLite may create its own `-shm` read index and empty `-wal` (never removed here).
Missing or corrupt sources remain explicit statuses/nulls; exit 0 means JSON published and read back, not every source measured. No target verdict is printed.
Schema `oc-archive-measure` v1; methods `cache.v1`, `downloads.v1`, `archive.v1`, `watch.v2`, `trimming.v1`: contract [ap:MZD2GT] rev 4 §6.1.
Downloads time whole coordinator refresh cycles (including joins/waits/publication), not standalone HTTP downloads; log times use the process local zone recorded in JSON.
The watch reports 23 locations/subsets, including archive_daily, archive_carry, archive_cuts_ledger and measure_results, without cleaning any; tool-results is already included in Claude projects and is not added twice.
Baseline budget: at most 60 seconds wall / 4 GiB peak RSS on real sources. The later daily report reuses this API and result, not a second measurement owner.

## Usage database: every model response by program and seat

`bash scripts/oc.sh usage_db build --since 48h` incrementally loads OpenCode,
native Claude and Neon responses into `~/.local/state/opencode-companion/usage.sqlite`
and records the subscription meters. Normal success is quiet; `--json` prints
the build receipt. Neon uses provider `antigravity`; every build backfills its
recoverable completed planner calls from host-recorded transcript references,
with native conversation / step deduplication and partial-source diagnostics.
`usage_db report --provider antigravity` and the ordinary Tokens pane read those
rows; no transcript content, message history or memory source is imported.
`usage_db report` gives program × seat type × model × thinking
level statistics, a by-phase cut, the refusal events by pool, kind and hour, cache-read
distributions, drain per seat hour and conditional
GLM Flash seat budgets. Each build also stamps `phase` and `activity`. `usage_db phases` restamps every loaded call. `--program`, `--role`, `--model`, `--level`, `--provider`
and `--account` select the report; `--hours-per-week` selects the workload target,
`--weekly-glm-credits` the GLM week the Flash budgets use (default 140,000),
`--summary` drops the full matrix from Markdown and `--output PATH` writes to a file.
`usage_db rates [--since 14d]` gives agent × seat × context-band session cost
quartiles per seat-hour and busy hour in each pool's own unit, with token/call
rates, relative speed and a separate post-2026-11-10 Conductor cut. `--json` is
the pool-unit `rates` list (`--json --detail`: the whole report with seat hours); rows without a meter fit remain
API-dollar-only in Markdown rather than mixing units.
`usage_db sample` reads `oc.sh subscriptions snapshot` and persists its normalized account/window
observations, preserving their source clocks and statuses. `--import-file PATH` instead persists a supplied
normalized receipt; it does not read providers.
`oc.sh posture` displays direct provider meter readings, selected Claude/ChatGPT logins, Room program and
allocator records, and recorded six-hour spend by family and Room session role. It does not compute family bands,
pace ratios, login proposals or hold releases. Its display is not a seat-selection cache or a freshness-based
ranking rule. At a start, `choose_seat` separately evaluates declared ladder candidates and reads live meters
for eligible pooled DeepSeek groups; failed or partial pool readings remain `not known`.
`posture --at TIME` bounds recorded spend before a past moment and omits live meter/selected-login
reads; its program, queue and role facts still come from current Room, not a historical Room snapshot.
`usage_db query --file PATH` runs
SQL against the independent ledger. It makes no model calls or runtime changes.
`usage_db speed` reports effective tokens a second (output plus reasoning over
stream time after first output) by provider, model, thinking level and context
band, with waits to first output, `--by-hour` Eastern-time blocks and `--running`
last-hour seats flagged against their model's own window median.
`usage_db pace [--aim PERCENT]` reads the latest stored reading per provider/account/window.
Its display-only line uses that reading's `used_percent` and `resets_at`; the optional target is in
(0, 100], with arithmetic targeting 100 percent when omitted. A missing percentage or reset makes pace
`not known`. Balances and available peak-clock metadata are displayed separately. This is not reset-segmented
burn, a stale-meter estimate, a posture band or quota-admission policy.
`usage_db timers --install` (once per machine) keeps it filled and backed up: a
meter reading every 5 minutes, a call load every 15, and `usage_db backup` daily
into the Manager Library's `usage-db/` folder (14 days plus one per month).
See [the usage database method and examples](usage-db.md) for source coverage,
fork exclusion, unknown account provenance and the limits of quota fitting.

## Telemetry: context and wall clock per phase

> Reconciled against joined `oc_telemetry.py` (`Room` + `claude_records` + `agy_records` + `opencode_records`), `allocator_telemetry.py` (A2), `oc_usage_db.py` (O4 N-5 `meter_builds`), and `oc_optimizer.py` (Unit 9) at `d2/part2 @ c0d11e6e1`.

`oc.sh telemetry "[ap:PROG]"` prints one line per implementer job segment; `--sid SID` does one session
(`ses_…` prefix, or `cc-` or `agy-` + ≥8 hex, or unique Room prefix). All three backends (OpenCode, Claude, and Neon on
Antigravity) are read live strictly through `Room` and the three engine decoders (`claude_records`, `agy_records`,
`opencode_records`) with zero local caches, zero legacy DBs, zero folder scans, and **no Workflowy calls**; missing
facts read honestly as `not recorded` / `copy unavailable` or fail loudly by name.

    N07 · ses_eac38000a · Sol Fast · Leg 6 · start-up 50.3 KT · edit@57.2 KT · report@427 KT · end 481 KT · 0/0/96/14 min · ⚑2

Context is occupancy in **KT** (input + cache read + cache write of the response issuing the boundary call):
start-up = at the first source read, edit@ = the first real edit, report@ = the first write to the worker's own
socket subtree after its last file edit. Minutes are loading / source recon / implementation / finalization.
Source means contents, not glob/ls/find filenames, directory listings or empty/failed searches. Printed Python
`-c`/heredoc file windows (including guarded output), `git show REV:path` and observed `git grep` code hits
(timeout/env wrappers included) count at the issuing call. Shell-derived boundaries remain ⚑; unresolved content
searches, dynamic Python paths/conditions or unsupported output transforms get `b1_uncertain` without guessing B1.
A follow-up job in the same session shows `carried` context, never start-up. ⚑ counts review flags (a boundary
resting on shell parsing, or report writes before the last edit); `--full` shows each boundary's message index
(`oc.sh peek --sid … --at N` checks it), the phase table, growth by activity, top 5 largest items (KB), helpers and every
flag (bounded to the newest 10 job segments by default; `--all` uncaps). `--json` is the same data, one record per segment plus a roll-up (schema `oc-telemetry/1`, for the pane).
Only implementers' job-context phases are classified in this default view. **The pane** shows it on every
program-tree row (desktop sidebar and phone Programs) through `pane_program` / `pane_session`, the library entry it
calls in-process: these same fields for implementer jobs, and for every other role only its context at each job
segment's first and last response and its wall clock (transcription-pane README, History page). Roles come from the session title,
the socket's title or its `session_role:` line. A quick worker's role is the role word there; one with no role word
stays unclassified, and the pane shows its context and wall clock only, not an implementer phase split. Each flat RESULT leg is a job socket; leg/unit labels come from its
title, and same-session follow-ups remain separate jobs.
`oc.sh telemetry` is always live and uncached (no local cache directory and no sweep verb; `--no-cache` is accepted as a
compatibility no-op). `--pane-batch` serves the Manager App's batch child (JSON requests on stdin, JSON lines on
stdout). Rules and evidence: the feasibility study [ap:9J9VCU]; doctrine [ap:06CBK0]. Tests:
`bash scripts/run_tests.sh scripts/test_oc_telemetry.py` (frozen golden sessions under `scripts/fixtures/telemetry/`).

**Stream/tool timing, for any role on supported backends:** `oc.sh telemetry --sid SID --phases` reports wall-clock minutes and
shares for **wait for first output / thinking / writing tool calls / own tool execution / helper waits / idle gaps / other**. A program handle
instead of `--sid` includes every labelled program session and its descendants on either backend, with per-session and
by-role totals; `--role "PROMPT AUTHOR"` (or any recorded role) filters without asserting a different role.
Claude sessions report `phases unavailable` in this view and optimizer digests; the
separate Claude JSONL `usage_db_phases` reader is unchanged.
This is a separate view, not the four job-context phases above. **The pane** shows available timing, one
line per run under that run's own line, including OpenCode helpers on any model (`oc_telemetry.pane_stream_phases`): each run's window runs from its
follow-up message to the next one's, through the same selection (`phase_window`), so the pane's numbers equal
`--phases --since … --until …` over that window (the exact command is in the row's hover/tap view).

```bash
bash scripts/oc.sh telemetry --sid ses_e9fc0d8a1ffecW6yOdcvyh2Po9 --phases \
  --since '2026-10-21T18:01:25-04:00' --until '2026-10-21T20:29:05-04:00'
```

`--since`/`--until` are ISO timestamps (explicit offset recommended; otherwise local time). They select **whole
steps by request start**, inclusive/exclusive, not clipped intervals. `--full` adds step pins with their stable
`peek --index` message pin (bounded to the newest 25 steps on one session, or newest 10 steps across the newest 10
sessions on a program; `--all` uncaps); `--json` includes full step details, counts and fractional wall/active shares (`oc-telemetry-phases/2`).
`peek --index` also shows stored created→completed duration in seconds, or a dash when unavailable/live.

Timing uses OpenCode's stored event clocks, not token-rate estimates: wait = step created→first item created;
thinking = union of reasoning created→completed; writing = last reasoning end (else first tool created)→last tool
ran (arguments complete); own execution = union of non-wait tool ran→completed. **Tools split into blocking tests, map refreshes and other
tools** in CLI/JSON and pane lines/hover: pure executed `run_tests.py`, pytest, `node --test`, `npm test` and the
job classifier's other test-runner forms count as tests; quoted mentions do not. Directory/env setup and output/exit
plumbing remain with the runner, including reading its own redirected log. A shell mixing tests with other work
stays wholly in other tools with `mixed_test_work`, not a guessed allocation. Tests take concurrent test/other tool
wall time; `tool_execution.overlap_ms` discloses that overlap. Executed `oc_map_refresh.sh`/`.py`, direct
`beacon.map.refresh` and that job's `system.job.status` calls count in `tool_execution.refresh`; mixtures stay
other with `mixed_refresh_work`. Tests + refresh + other equals the tool interval union.
**Background tests and refreshes** show `tests in background …m concurrent` / `refreshes in background …m concurrent`
in CLI/pane and `background_tests` / `background_refreshes` in JSON.
Pure test launches paired to their terminal OpenCode shellID or Claude generation/task/run receipt count from
dispatch to completion notification, including red exits. This is observed elapsed time, not process CPU time;
notification delivery can lag process exit. A later explicit `TaskOutput` wait or pure shell poll of the exact
task/shell output identity counts as blocking tests/refresh; just its overlap with the job lifetime is removed from
the concurrent clock. Mixed polling shells remain other and flagged, not guessed apart. The separate interval
unions disclose overlap with steps/tools and per-run witnesses, without changing execution totals, helpers, idle,
wall or active. `blocking_ms` is the within-lifetime waited portion; blocking tool calls also retain delivery tails.
Parallel background runs are unioned within a session; program totals sum session time.
Both launch and completion must be inside the selected window. Unfinished/unmatched/mixed launches stay flagged,
never extrapolated. Raw shell `&`/`nohup … &` launches without runner completion evidence remain unmatched: an
enclosing shell's exit, a PID, a later log read or a poll is not the runner's finish timestamp. `nohup` without `&`
does not itself background a process. A helper's suite counts in the helper's own tests, not again on its parent;
program phase reports include helpers through recorded parent links on either backend. Daemon refreshes use
`created_at`→terminal `updated_at` (UTC), not the later poll's arrival. A refresh wrapper's task output can supply
the exact daemon job identity; its own timeout does not finish the refresh. Missing terminal evidence stays flagged.
**Helper waits (historical transcript spans):** when analyzing older pre-cutover transcripts, pure legacy wait-shell
invocations move out of tools into `helpers` (Destination 2 sessions use `oc.sh ring` instead of wait shells);
overlapping own work takes priority, so parallel spans do not multiply time or erase real work. A shell mixing wait
plumbing with tests or other work cannot be split from one clock: it stays in tools with `mixed_helper_wait`, not a
guessed allocation. Launch/setup remains tools. For async shell completions in older transcripts, a successful synthetic
completion (`shellID`, exit 0) must match a pure wait launch in the selected window; only no-step gaps from registration
to that notification become helpers. No matching receipt, a timeout or an unrelated background test leaves gaps **idle**.
A matched notification can extend the observed wall beyond the last completed step; unfinished spans are never
extrapolated. Windows/forks never pull in a launch from before their boundary. The clocks measure observed elapsed
waiting through notification, not exact helper CPU time. **Other** is remaining inside-step text, tails and unknown
spans. **Active** = wall minus helper waits and idle gaps (including inside-step other); CLI shows both wall and active
shares, pane rows label wall shares and hover/tap adds active shares and the blocking/background split. A text item
often has no start clock: **streamed is not its first byte**, so that wait stays unknown. Missing clocks and incomplete
steps are counted, never extrapolated. Multiple calls with no reasoning are counted as **unseparable**: their observed
wait can hide server-buffered writing, and writing is unknown, not guessed. Tools can run while later calls stream:
overlap is disclosed and shares are non-exclusive. Program/role totals are **summed session time**, with elapsed
duration shown separately; parallel sessions are not mistaken for serial elapsed time.

**Claude** reports exactly `phases unavailable` for phase telemetry, pane run segments
and optimizer digests. Its former host-event and raw-stdout phase decoder is removed;
no native starts or zero-duration measurements are invented. Claude JSONL usage phases
remain available through the independent `usage_db_phases` reader.
Method for OpenCode timing: [ap:H8JUSO] §2.

**Neon (Antigravity)** sessions come from `Room` like the other two backends (`Room.open_sessions`, `Room.session`),
with their transcripts decoded read-only through `agy_records` at the recorded transcript path. Antigravity transcript
rows carry creation timestamps without split wait/thinking/writing clocks, so model time stays in **other**
(`agy_model_unsplit`); a session with no hook/transcript records reports unavailable, and an unfinished tool call stays
`missing_tool_time`.

**Allocator telemetry, usage ledger, and wall-clock optimizer (joined `A2` / `O4` / Unit 9):**
- `scripts/allocator_telemetry.py` reads declared v7 `usage.sqlite` facts read-only over an explicit UTC window (zero
  migrations, private tables, ambient caches, or guessed rates; absent fields report `not recorded` / `not known`).
- `scripts/oc_usage_db.py` (`build`, `report`, `speed`, `rates`, `sample`, `query`, `timers`, `backup`) writes the N-5
  `meter_builds` row atomically on each v7 build commit (retention configured by `config/usage.json`
  `meter_build_retention_days: 30`; see [usage-db.md](usage-db.md)).
- `scripts/oc_optimizer.py` (`start`, `resume`, `done`, `skip`, `release`, `status`, `once-over`, `digest`, `install`)
  reads solely through `Room` and records pass declarations through `engine.optimizer.store.record_pass_event`
  (`sessions.row == "ANALYST.wallclock"` for clock passes; declarations are display-only and arm no doorbell).

Tests: `bash scripts/run_tests.sh scripts/test_oc_telemetry_phases.py scripts/test_oc_telemetry_claude_phases.py scripts/test_oc_telemetry_agy.py scripts/test_oc_telemetry.py scripts/test_oc_cli.py`.

## Stall telemetry

Tools for watching the OpenCode response-completion stall beside the proxy's built-in stall detector
(*Response observation*, above), all read-only except the watchdog, in `scripts/stallwatch/` (each header is its
usage; outputs in `~/stallwatch/`, override with `STALLWATCH_DIR`). The full guide, including the overnight
stall-watch routine, is [ap:BQ5UWS] in Workflowy.

- `load_recorder.sh`: OpenCode's main-thread CPU (from `/proc`, never its API), RSS, `/global/health` latency and
  loaded-location count (`GET /api/debug/location`), every 60 s for 48 h by default; `--once` for one sample.
  100% main thread means OpenCode is saturated. Stop: `kill "$(cat ~/stallwatch/load_minute.pid)"`.
- `wake.sh`: the 15-minute stall-watch check (step-open markers, observer state, latest load line, and each running
  OpenCode GPT session flagged `<<< STALL SIGNATURE` when its last step's tools are complete and 10+ minutes passed).
- `observer_check.py`: the detector's newest record per session from `/_proxy/status`, flagging
  `<<< RELAY ENDED, STEP OPEN`.
- `proxy_watchdog.sh`: every 10 minutes, restarts the proxy only if its stall observer has failed or it passes 3 GB;
  `--check` reports without restarting. Probably unnecessary once the stall program's Unit 2 (an observer that
  survives proxy restarts) is installed.

## The wall-clock optimizer: `oc.sh optimizer`

> Remaining `oc_optimizer.py` operational client edges (`O27`/`A7`) reconcile in `10d`.

A frontier seat chosen through `Room.allocator_ladders` ([ap:UM3CSW] mirror; global ladders owned solely by `role:primary`) —
`wallclock_optimizers` (Sol 6.1 or Opus 5.5 at xhigh/max, then Neon xhigh behind the H2 start gate) for **clock mode**
(default), **Tower mode** (`--mode tower`), and scheduled `once-over`, or `side_channel_veto` (`global:*:side_channel_veto`:
Neon xhigh preferred, Opus 5.5 xhigh acceptable, zero last-resort rung) for **side-channel veto mode** (`--mode veto --note-file F`).
For the veto, Tower, right-of-refusal and remediation doctrine, read its
live owners rather than restating them here: veto seat [ap:QBVKQP], Tower [ap:3OYGGK], right of refusal [ap:6EKDRI] §4.0,
and optimizer/remediation manual [ap:3XGMY1] §6. Code: `scripts/oc_optimizer.py`.

`oc.sh optimizer resume "[ap:ROOT]" --session ID --mode tower|veto [--socket "[ap:PARENT]"] [--note-file F]`
continues an open Tower or veto session in that program with its expected row. It writes the new socket with the
same `compose_prompt` a start uses, so the architecture paragraph and `SkyView:` line come from code, then sends
the socket through Core Mail with steering delivery. A close-requested session refuses; start a fresh seat.
For both start and resume, `--socket "[ap:PARENT]"` is required when Room.program has no recorded `notes_ap`;
otherwise that recorded pointer supplies the parent. Supply an actual permitted parent, never an inferred one.

`background_seat_policy` enforces Dan's Neon background exclusion independently of posture and editable or
cached ladders for the inbox, allocator, watch, non-Desk memory seats, engine daily pass,
boom finder, sealed writers and background/tool-mode helpers of those excluded roles, with every classification declared in
`config/allocator-providers.json` `background_work`; other model families remain subject only to their existing rules.
Boom gatherers and boom answerers (`MGR_TOOL.boom`, `oc_view.research`, `oc_view.answer`) and wall-clock optimizers,
Towers, vetoes, and the scheduled once-over (`ANALYST.wallclock`, `ANALYST.tower`, `ANALYST.veto`) are allowed on Neon again (Dan, 2026-12-11;
both sides of the Tower may run on Neon), counted as host `job` sessions by `oc.sh neon_switch quiet`/`drain` and
skipped to the next open rung whenever the H2 start gate is closed.
Retained background Neon executions cannot create a new resume/load generation. Ordinary program workers,
Conductors and Dan's own Manager conversation are not banned.

For a Neon account switch, `oc.sh neon_switch quiet [--json]` is the machine's quiet reading (`census.agy_processes`,
via host `health(neon_quiet=true)` with a 10 s local `/proc` fallback when the host does not answer): it checks every
exact `comm == "agy"` process across all users, every host-user descriptor on the shared Neon login file (naming the
ruled host-user `systemd --user` / `(sd-pam)` exemptions), and whether the login file changed during the scan — never
stored host records. It closes, resumes and signals nothing, exiting `0` only on `verdict: "yes"` (`quiet: true`), `1`
on `"no"` (`quiet: false`), and `2` on `"unknown"`. The Manager App's `GET /api/neon/sessions` login counter reads this
same quiet output (enriched with host session names without letting host records decide the count). Full switch control
(`drain`, `gate status|close|open`, `check`): `docs/claude-headless-host.md` and [ap:DSXMTG] §4.8.2.

- `start "[ap:ROOT]" [--mode clock|tower|veto] [--socket "[ap:PARENT]"] [--hot-list "[ap:H]"] [--note-file F] [--agent A] [--dry-run]`:
  enforces core program-authority preflight (`program:[ap:P]`, `role:primary`, or attested open non-legacy `desk-run`;
  standing `role:desk` excluded), reads Neon background admission solely through
  `background_seat_policy.neon_allowed`, checks `engine.neon_gate.require_open` before socket capture when Neon is
  allowed, and selects a seat through `oc_seat_posture.choose_seat(..., prefer_quick=True)` over `wallclock_optimizers`
  (`clock`/`tower`) or `side_channel_veto` (`veto`); refuses exit 3 with zero socket written when the ladder is absent
  (`unmapped_role`) or exhausted (`ladder_exhausted`). In `clock` mode (default), refuses while an unreleased
  `ANALYST.wallclock` pass runs (exit 2), clears an active skip (`skip_clear`), builds the digest, writes
  `⚡ QUICK · WALL-CLOCK OPTIMIZER · since HH:MM UTC · ‹agent›` (#prog-recon, beneath `--socket` or `Room.program.notes_ap`),
  and launches `oc_seat.sh quick --ladder ‹resolved SeatChoice.ladder› --socket "[ap:PASS]" --program "[ap:ROOT]" --row ANALYST.wallclock --no-wait --json` (omitting `--agent`
  on default ladder starts so `oc_seat.cmd_quick` preserves program-scoped role bindings, records `requested_ladder`/`requested_rung`, and walks admission refusals,
  while preserving explicit `--agent` overrides). With `--mode tower` or `--mode veto`, starts without blocking on a running
  clock pass, builds no telemetry digest, leaves `optimizer_passes` untouched, writes
  `⚡ QUICK · THE TOWER · WALL-CLOCK OPTIMIZER · HH:MM UTC · ‹agent›` or
  `⚡ QUICK · SIDE-CHANNEL VETO · HH:MM UTC · ‹agent›` (#prog-recon), and launches `oc_seat.sh quick --ladder ‹resolved SeatChoice.ladder› --socket "[ap:PASS]" --program "[ap:ROOT]" --row ANALYST.{tower|veto} --no-wait --json --keep-open`.
  Here PASS is the newly captured pass socket; ROOT is its program. This launch socket is not the
  parent operand supplied to `optimizer start --socket "[ap:PARENT]"`.
- `done "[ap:ROOT]" --hot-list "[ap:H]" --next 1h–12h|none [--why-file F]`, `skip "[ap:ROOT]" --until UTC|duration|done --why-file F`
  (`--clear`), `release "[ap:ROOT]" --session ID --why-file F`, `status ["[ap:ROOT]"] [--all] [--json]`:
  appends declarations (`done`, `skip`, `skip_clear`, `release`) to `optimizer_passes` in `engine.sqlite3` via
  `engine.optimizer.store.record_pass_event` and reads declarations plus open `ANALYST.{wallclock,tower,veto}` sessions
  strictly through `Room` (`optimizer_passes`, `optimizer_program_summary`, `open_sessions`). Per-program clock passes
  (`ANALYST.wallclock`) call `done` then `oc.sh card --done --covers M-‹n› --close`; Towers, vetoes, and programless
  once-overs never call `done` (refused `no_authority`). Declarations (`next_at`, `skip`) are display-only and drive no
  doorbell or schedule; `release` frees the per-program clock-pass slot without cancelling the session.
- `digest "[ap:ROOT]" [--since/--until ISO]`: builds the digest a pass reads first, writing `digest.md` and `digest.json` in
  `…/optimizer/‹program›/‹stamp›/`, or the supplied `--out DIR`. It selects Room program members
  and transitive recorded children, then summarizes the available engine-decoder observations.
  Claude phases are unavailable; inspect the reported problems and unsupported sessions rather
  than treating an omitted session as idle. The current classifier checks a recorded parent
  before assignment_purpose, row and role: any parent means support, even for an `IMPL.` row.
  Without a parent, a supplied typed purpose takes precedence over row, then role; unrecognized
  or absent classification facts remain not known. There is no socket-title or Workflowy-cache classification.
  The reported primary busy span is a union of classified primary step intervals; gaps of at
  least ten minutes and transitions use that classification. Per-session active and test-side
  totals can overlap: this is not a productive-time or utilization certificate. Reconcile the
  underlying records when the labels misdescribe actual workers. Complete question-wait and
  audit-gating measurements remain required; this digest supplies no dedicated fields for them.
- `once-over [--dry-run]`: the scheduled cross-program once-over tick (`ExecStart` of `oc-optimizer.service`, attested
  `job:oc-optimizer`): checks `Room.open_sessions()` for `started_by_job == 'job:oc-optimizer'` — exits 0 if open `< 1h`,
  or if `>= 1h` closes the session via listed-job `sessions.request_close` + engine stop with exact recorded generation and
  sends one act-2 `optimizer-timed-out:<sid>` notice to `role:primary`. Otherwise requires `>= 2` open `Room.programs()`,
  resolves `role:primary`'s recorded `socket`, reads Neon background admission solely through
  `background_seat_policy.neon_allowed` (`ANALYST.wallclock`, `oc_optimizer.fleet`) + conditional pre-capture
  `engine.neon_gate.require_open`, chooses via `oc_seat_posture.choose_seat(..., prefer_quick=True)` on
  `wallclock_optimizers` (exiting 0 waiting with zero socket when exhausted), captures its socket beneath `role:primary`'s
  socket, and launches in-process via attested `oc_seat.cmd_quick` with `agent=None, socket=socket_ap, program=None, ladder=‹resolved SeatChoice.ladder›, row="ANALYST.wallclock"`
  (`socket_ap` is the captured pass socket; the call stamps `requested_ladder`/`requested_rung` and walks admission refusals). The once-over concludes with
  `oc.sh card --done --covers M-‹n› --close` (never `oc.sh optimizer done`).
- `install [--dry-run]`: validates `oc-optimizer.{service,timer}` through the X-12 `oc_tripwire.check_timer_registry_for_enable`
  gate, writes `scripts/systemd/oc-optimizer.{service,timer}`, and enables the timer, as `oc.sh engine install` does. A new
  standing job: only on the Manager's or the Desk's word. The engine's minute check watches it (`oc_engine.JOBS`) and raises
  `UNINSTALLED` after five minutes if its unit is absent.

## The allocator overlay

`oc.sh allocator_queue` writes typed allocator rows in `engine.sqlite3`; [ap:153CP4] is a one-way display mirror.
Read through Room or `show [PROGRAM] [--json] [-v]`. Each mutation uses the attested allocator writer
and one atomic transaction, with explicit expected versions rather than note-text search and retry.

```text
oc.sh allocator_queue add "[ap:P]" --class CLASS --care-file C --words-file W
oc.sh allocator_queue set "[ap:P]" --note-file N
oc.sh allocator_queue hold "[ap:P]" --why-file W --release RELEASE
oc.sh allocator_queue lift "[ap:P]" [--why-file W]
oc.sh allocator_queue remove "[ap:P]"
oc.sh allocator_queue move "[ap:P]" --before "[ap:OTHER]"
```

Choose CLASS from critical, important or background, and care from strict, careful, flexible or open.
Creating an entry requires both; missing values stay not recorded, not a default policy.
Filenames above are real input files. An existing-entry `set` changes only the supplied fields.
`add` and `set` also accept words, note, release and unlined, plus explicit lines-fixed, demand-lines
and share declarations and their corresponding clear flags. None is inferred from session counts.
`move` takes exactly one of `--before` and `--after`.

Choose RELEASE explicitly: `manual` (also spelled `dan`), `resume`, `sealed [ap:BLOCKER]`
(one or more actual blocker programs), or `at TIME`. The hold reason and release are required.
`spike add` requires `--for PROGRAM…`, `--from TIME`, `--pace PACE`, `--release-by TIME`
and `--why-file W`, with optional `--on`; `spike remove N` uses the one-based number from show.
`--page HANDLE`, before the verb, changes the display destination only; it does not create isolated allocator state.

Queue declaration, launch admission, pause and lifecycle cleanup are distinct owner acts. A stored
resume-release hold has no verified launch or steer caller for automatic release; a successful resume
or a follow-up line is not evidence that it was lifted. Inspect the actual hold and use the explicit
lift act when authorized. Do not infer missing policy, class, care, model or allowance from this page.

## Quick-run model selection

For a full program, use `oc.sh quick --full --parent "[ap:SESS]" --title-file T --job FILE --row CODE
--exclusions EXCLUSIONS --authority-file A [--brief-file B]`. Choose EXCLUSIONS from the actual launch policy.
Write Purpose afterward with `oc.sh card "[ap:ROOT]" --purpose-file P`, using the returned root.
The launch creates the root, job and optional shape Brief,
acknowledges the canonical root note, then writes the card and places it first among the children before starting
only the Conductor, through INIT; the Conductor writes the StageConfiguration from the job.
The Brief holds Dan's shape words for the Conductor alone. Full launches take the same Conductor and map
flags, but no `--route`, fork or worker flags; `--brief-file` is full-only. `--dry-run` shows the records and
ignition without writes. `launch --seeded` only finishes a root `quick` created (`seed.kind: quick | job`);
it no longer creates a full program or takes `--purpose` / `--owed`. Procedure: [ap:XUWU84].

The launch modes require an explicit model and thinking level:

```text
oc.sh launch "[ap:P]" --birth --quick|--full --exclusions EXCLUSIONS --model MODEL --variant LEVEL
oc.sh launch "[ap:P]" --seeded --quick|--full --model MODEL --variant LEVEL
oc.sh launch "[ap:P]" --resume --model MODEL --variant LEVEL
```

Choose exactly one kind flag for birth or seeded launch. MODEL is the actual provider/model;
LEVEL is low, medium, high, xhigh or max. Birth records the caller's chosen EXCLUSIONS;
seeded launch requires the kind already recorded by the birth act. Resume uses the existing program.

**Quick launch checks, creation order and flags (`oc.sh quick`):** everything is checked before the first write —
The optional `--row` codebook code (`config/allocator-providers.json` `background_work.rows`),
required `--exclusions` and `--authority` or `--authority-file`, non-empty `--job` file (becomes the verbatim job note),
`--route {fork,fresh,scouted}` (on `fork`, `--fork-from` names the Manager's own session id and
`--before` defaults to the first message after its latest user message so the fork holds Dan's request and none of the
turn in progress), `--parent` and every `--map` handle (repeatable, multiple values or comma lists, deduplicated;
omitted maps infer from repositories named in the job via `project_maps_location`, `--no-map` skips inference;
`policy.maps` stores all and `policy.map` keeps the first or null), optional `SkyView:` line in the job file (under
`## Purpose` or above the first heading; resolves to `seed.skyview`, placeholder/none records none, unknown or two
different handles refuse), Purpose/Owed card limits, and Claude host / quota / seat-cap checks for Claude workers
(`quick-opus55-*`, `quick-fable51-*`, `quick-fable52-*`) or Claude Conductors (`--model anthropic/claude-…`). Writes
then run in order: (1) local Anchor Dock root `⚡ QUICK PROGRAM · ‹title›` under `--parent` with the five program-root
tags (`prog-root`, `sift-programs--expand`, `sift-sessions--suppress`, `curated--suppress`, `meta-meta--suppress`),
unstarred; (2) job `⚡ QUICK · ‹title›` (`prog-result`, verbatim job file);
(3) on `fork`/`fresh`, the worker starts immediately before the Conductor (`scouted` starts no worker here); (4) root
note and Purpose card through `ProgramCards` / `engine.sqlite3`; (5) `oc_launch.py --seeded` binds the Conductor
(if ignition is not confirmed, re-running the same launch binds or starts once and never creates a second Conductor).
A failed card write leaves the root and job intact, prints its ordinary `oc.sh card` repair command (or asks for
read-back when the write outcome is unknown), and does not block the Conductor launch.
`--json` emits one compact Contract C JSON receipt as the last line of stdout.
Quick programs have no worker-start cap and no Board rows.

During the December 16 Claude freeze, `oc.sh quick` launches a **GPT-6.1 Sol worker** and an
**ordinary GPT-6.1 Sol/xhigh Conductor**, reserving Claude for Managers and their own forks. **GPT speed has no
default:** at each launch and steer, choose Fast (the priority tier — about 2.5 times ordinary Sol's subscription usage for the
same work) or ordinary non-Fast Sol at the same thinking level, by how the current week is going — program load
and the risk of running out of allotment before the next reset. State it explicitly:
`--worker-speed fast|standard`, `--worker-thinking low|medium|high|xhigh|max`,
`--conductor-speed fast|standard` (default thinking xhigh), and
`--conductor-thinking low|medium|high|xhigh|max` (`--variant` still works). If neither `--worker` nor
`--worker-speed` is given, the launcher falls back mechanically to Fast/xhigh; that fallback is not the policy default.
Existing selectors remain; do not combine `--worker` with worker dimension flags, or `--model` with `--conductor-speed`.
Worker choices persist for scouted starts and fresh continuations; forks still inherit the Manager's model/level.
Change a running program's speed by steer; its Conductor changes its own speed at its next hand-over.
*(Dan's ruling `[ap:U2PV19]` retired the Manager's native subagent route; Manager self-forks via
`oc.sh seat quick --fork-self` and top-level quick seats via `oc.sh seat quick --agent …` stay.)*
The fallback is `quick-sol61-fast-xhigh`; `quick-astra-LEVEL` offers GPT-6 Astra. The GPT-6.2 agents (`sol62*`,
`astra62*`, `quick-sol62*`, `quick-astra62*`) stay installed for explicit replays and experiments only: Dan ruled
GPT-6.2 out for every role, and each of their descriptions says so. The retained 872K harness operating cap is not an upstream
ceiling proof. Install agents/config through `restart_oc_server.sh --activate`; a warm restart
replaces the OpenCode process. Its wrapper's PID and job-list readbacks are not proof of native-turn or background-work continuity.
The shared GPT-6.2 launch guard names Dan's ruling and the exact older model/agent twin on `seat create|fork|quick|dispatch`,
Manager self-forks, `quick` and `launch`, after resolving the actual model. Explicit experiment replays may pass
`--allow-gpt62` to those launch commands or set `OC_ALLOW_GPT62=1`.
Running sessions and ordinary `seat resume` are never changed by this launch-only guard.
Real quick launches refuse missing agents or unsupported live models/levels before writes; dry-run reports pending agent activation.

**Seat choice and posture display (`scripts/oc_seat_posture.py`):** `oc.sh posture` is a read-only display of live
provider meter readings (not a seat-selection cache or derived-band authority). At start, `choose_seat` (Unit 6 `b1`)
selects among candidate DeepSeek subscription pools **by room left** directly from each candidate pool's live provider
usage answer (failed or partial reads are `not known`, never free capacity), honoring `Room.allocator(program)`
`closed_families`, `programs.excluded_families`, and the declared ladders (`alloc_ladders` / `alloc_ladder_rungs`).
Background admission uses `background_seat_policy` (`neon_allowed` / `check_launch` over
`config/allocator-providers.json`'s `background_work` table plus one-hop parent/fork-source `seat` and `row`, zero
dedicated DB table). Kimi's R17 gate counts unclosed rows for its pool inside the start transaction against the
declared concurrency limit. Dan's three protections (Claude cap 50, D5 quota admission, Manager fork limit 12) are read
from `scripts/.oc_config.json` at the start act. OpenRouter cash is closed at C7 under Dan `[ap:IS1M0D]`. See
[subscription-providers.md](subscription-providers.md).
Canonical procedure and examples: Workflowy [ap:XUWU84] and [ap:XLJKT1].

## The series relay

`oc.sh relay` runs opt-in implementation series: cheap legs, mechanical landing
checks, stronger-seat hand-ups, a pre-screen and a split audit. It is not the
proxy's relay marker. Commands, flags, exits, state and evidence forms:
[`docs/relay.md`](relay.md).

## The WSL backup and the safety net

`oc.sh backup` copies the WSL home every 15 minutes (the usage and Claude host databases every 6 hours, the
Workflowy nodes cache hourly, the Windows-side items daily) into `E:\WSL-Backup\`, and a daily credential-free set
into the Manager Library: `status`, `verify`, `restore` (a side folder, or `--in-place` for the databases), the
alarms and the install are in [`docs/backup.md`](backup.md); History's own 15-minute capture is in
[`docs/session-history.md`](session-history.md). The sentinel tripwire (`oc.sh tripwire`, live in `halt` on WSL and
E:), every check it runs and what to do after a trip: [`docs/tripwire.md`](tripwire.md). How the backups, the delete
guard and the tripwire fit together, and what to do after a loss: Workflowy [ap:SDSOWU].

## Dead connections: `oc.sh net_sysctl`

`oc.sh net_sysctl --install` (as the user; it calls `sudo -n` itself; safe to rerun) writes
`/etc/sysctl.d/90-opencode-companion-net.conf` with `net.ipv4.tcp_retries2 = 8` and applies it live; `--status`
checks it (exit 1 when missing), `--uninstall` restores the kernel default 15. Data the far end never acknowledges
then fails its connection in about two minutes instead of 15–17, and its owner retries on a fresh connection (Claude
Code at once, the payload proxy before any byte is relayed). With nothing in flight, keepalive probes find a dead far
end: Claude Code's runtime arms them on every API socket (60 s idle, 10 probes 1 s apart), the payload proxy on every
upstream socket (`UPSTREAM_KEEPALIVE`: 60 s idle, 6 probes 10 s apart). A live far end acknowledges data and probes
whatever its model is doing, so silent models and long streams are never cut; the one-hour application timeouts stay.
A dead request socket in `ss -tnpoi`: ESTAB, a non-zero Send-Q, `timer:(on,…)`, `backoff` climbing, `lastrcv`
growing. Why, and the proof: Workflowy [ap:OKUCEJ].

## System vitals: `oc.sh vitals`

`oc-vitals.timer` (system, :30 past every minute; `oc.sh vitals --install | --status | --uninstall`) appends one JSON
record a minute to `~/.local/state/opencode-companion/vitals/YYYY-MM-DD.jsonl`: machine CPU (all cores and the
busiest), load, pressure, memory, disk, process counts, RSS and CPU by kind, the Claude host's answer time, loop lag
and busy share over the minute, OpenCode's answer time, the Workflowy daemon's control and read times and its Windows
CPU and memory, and session counts. It never lists sessions through the host, and it raises no alarm. Read it with
`oc.sh vitals [--since 6h] [--all] [--slow] [--hourly] [--json]`. Every field, its unit and source, and the cost:
[System vitals](vitals.md).

## What does NOT live here

- **Workflowy MCP tooling**: `workflowy-nexus-mcp-tools` (separate, open-source).
- **LLM Relay** (transport-only dedup proxy): **standalone repo** at
  `E:\__daniel347x\__Dan_Root\__repos\llm-relay`. Spec: `[ap:LGDT9Y]` · dock: 🔀 LLM Relay.
