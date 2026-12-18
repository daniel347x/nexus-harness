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
| `agents/` | **The cast** (`agents/agent/*.md`, each with `model: provider/model#variant`), composed prompt sources (`agents/prompts/**`), and standing-role doctrine (`agents/memory/*.md`). File editing and web search/fetch are allowed for every role. (The Manager's native subagent route is retired per Dan `[ap:U2PV19]`; `oc.sh seat quick --fork-self` and `oc.sh seat quick --agent …` stay.) |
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
  `~/.config/opencode-companion/chatgpt-accounts.json`, waits for observed running/default/probe Location catalogs
  and requires one exact Sol Fast `OK`. Failure restores and verifies the previous login, exiting nonzero.
  `--timeout 30` bounds each catalog pass, `--probe-timeout 180` each probe; rollback has its own budgets.
  `status --json` is catalog-only and read-only; `list --json` shows the public logins and mapping. No restart or
  fleet halt, and no atomic guarantee for prepared requests or idle/new Locations. Details: [account switching](claude-headless-manager.md#one-weekly-watch-every-subscription).
- **Every subscription in one call:** `bash scripts/oc.sh usage` prints every enabled account in adapter order:
  Claude Max, ChatGPT, Kimi Code, z.ai, Grok and OpenRouter (nine accounts on Dan's machine), then any ledger
  estimates. `--json` prints `subscriptions`, the full normalized
  snapshot with registry metadata, per-provider active ids and one reading per account (focused `--provider`/`--account`
  calls keep legacy raw keys). `bash scripts/oc.sh subscriptions snapshot [--provider P] [--all]`
  prints a concise, actionable JSON view of enabled accounts (`--all` includes disabled accounts). A focused read uses
  `--account P:LABEL`, or `--provider P --account LABEL`, and adds `subscription`; a bare `--account LABEL` still
  means Claude. The private `~/.config/opencode-companion/subscriptions.json` holds labels, order, settings and
  credential references only; `oc.sh subscriptions list` and `check` inspect it without reading quota.
- **Kimi Code and z.ai:** the plain output includes Kimi's five-hour/monthly windows and z.ai's five-hour/weekly
  credit windows, read with the account's saved OpenCode credential in memory. Focus one with `--provider kimi`
  or `--provider zai`; the raw `kimi` and `zai` JSON keys remain beside the normalized snapshot.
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
  `seat wait` still distinguishes UNKNOWN from done and prints its existing re-arm instruction.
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
  facts (`scripts/oc_relay_marker.py`): the boom's
  running/recent rows, every `seat wait` return but done, and `seat info` by default show at most one marker per
  session, `⚠ final reply reached proxy 3m ago, turn still open`, only when the newest reply reached the proxy,
  nothing streams since and the turn stayed open past its kind's threshold (final text 2 min, unparsed 5 min,
  tool call 15 min, a bad relay end 1 min). A completed reply with an exactly bound open step and settled tools
  uses 2 min from the later of reply completion, native provider return and tool settlement, including a
  tool-call reply; ordinary turns closing within seconds show nothing new.
  `seat info SID --relay` prints the exact unresolved-authority list (every unresolved
  ending and coverage line) before slow native/history reads. Exit codes and
  polling remain unchanged: 0 needs native run-ended proof, 2 still running at `--max`, 5 UNKNOWN, 1 gone,
  9 superseded (and existing Manager-fork outcomes). Relay/provider/tool/step phases are independent facts,
  never a hang verdict or an early wake. Missing shared provider IDs say `native step binding unavailable`;
  unavailable proxy/native evidence is explicit, never an empty/healthy inventory. Nothing acts on these facts.
  `OC_PROXY_URL` also redirects these readers to an isolated proxy.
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
`config/allocator-providers.json` `background_work.rows`. Optional `--row CODE` on `oc_seat quick | dispatch | fork`,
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
Manifest-built `sb-…` snapshots/helpers remain a separate path. A fork may change thinking level before its first prompt.

Native Claude forks keep their base's login and monthly/annual credential route through the existing
parent-affinity rule, not the allocator's new-work default. Fresh work keeps that default. After a warm host
restart for health `seat_fork_login`, commission `oc.sh base_warm install` once: future native pre-passes and
sources actually forked by seats/Conductors get a fixed tiny idle-only call after 50 quiet minutes, until owner
release, program done/halted/sealed, or eight hours since real fork use. `base_warm release cc-UUID` stays off
until explicit `arm`; `status`, `arm --max-age SECONDS` and timer `disable` provide the controls. Installation enrolls no old
sessions. OpenCode warming stays off. Full operation: `claude-headless-host.md`, *Owned fork-base warmth*.

`oc.sh seat info` shows the first **NEW model call** account (tools allowed), against the last completed call
in that fork's copied history: raw input/read/write/full-input, **new-input cached %** and **base-input coverage %**.
Coverage is approximate and can exceed 100%. OpenCode labels ≥90% coverage HIT, <10% MISS, otherwise PARTIAL;
Claude retains its separate 95% convention. Missing evidence says PENDING/UNAVAILABLE with a reason. A MISS changes
cost, never permission or inherited reading; recall alone is not a HIT, and a HIT does not prove socket obedience.
Level/date/runtime/provider retention can make a fork cold; no TTL or universal warmth is promised. Follow-up spend
and text remain follow-up-only; any displayed fork account is labelled original, not follow-up warmth.

`oc.sh cache_check` keeps its simple-turn diagnostic; its opt-in feature smoke is for explicitly owned scratch
inputs and real post-merge proof, not something ordinary dispatch/wait runs automatically. Upgrade `--check`
reports schema/SOURCE compatibility, not provider-cache retention or candidate-binary execution. Script-only seat
changes need no service restart; installed plugin/config changes still use the existing activation procedure.

## Seat bases, follow-ups and live model preflight

- **OpenCode seat bases (`create`, `fork --base`, `list`):** `oc.sh seat create` renders the one fenced block
  under `## Manifest` on the conductor's seat-base node (`oc_pack.parse_manifest`: `map [ap:…]` required, optional
  `skyview [ap:…]`, then `note | ap | file | dock | estate | symbol | render | text` in reading order; never a worker
  clause), sends it to a parked top-level OpenCode session (`kind=warm`; the model answers `ACK`) and records the base
  in `engine.sqlite3` (read via `Room`; the old standalone seat-base JSON map is retired; [ap:MCC7MG], [ap:QBMHEQ]).
  A byte-identical `create` reuses a live parked session; an unknown or gone handle stops loudly (`create` again).
  Nothing is kept warm and provider retention is not promised; a MISS never blocks a job or removes inherited reading.
  `fork --base ‹id› --socket "[ap:S]"` forks the parked top-level session (keeping the prompt-cache key shared with its
  source) and sends the one worker line (read the Primary Worker Clause, then your socket).
- **Thinking level (`--variant`):** part of a session's model (`{providerID, id, variant}`). `create` stamps
  `--variant` (else the agent file's `#variant`) on the base; every fork copies it and `resume` keeps it
  (`fork --variant` / `resume --variant` switch it on that one session, which may miss the cache). Dispatched workers
  run at their agent file's level unless `dispatch --variant`.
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
- **First-input idempotency & live model preflight (OpenCode):** `quick` commits session identity and M1 atomically
  through `oc_seat.dispatch_two_tx` (`record_first_input` semantics via keyed M1 in `engine.sqlite3`), so an interrupted
  start deduplicates on its key instead of repeating. On OpenCode, `/api/model` catalog reads remain fail-closed without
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

`oc.sh steer` sends a message to a program's live Conductor or worker, a standing agent page, or a Manager
conversation (`--manager`), labelled with its true sender.

- **Targets:** give a positional program root or standing agent page (e.g. `[ap:Y3DWY2]`, omitted with `--manager`),
  or `--manager [NNN|NNN-x|ID|current|inbox|primary]`. Bare `--manager` (or `current`) reaches the Manager on duty:
  the inbox agent while it covers, else the current primary (a non-Manager naming the current primary by number also
  reaches the inbox while it covers). `inbox` names the inbox agent itself; `primary` names the current primary itself,
  never the inbox (used by watch and inbox batches; Seat allocator notices still route to the inbox while it covers).
  Dan's steering rules decide (`oc.sh managers --help`). `--sid SID` overrides the registry lookup with an explicit
  OpenCode `ses_…` (or unique prefix), Claude `cc-…` (exact or `cc-` + 8+ hex), or Antigravity `agy-…` (exact or
  `agy-` + 8+ hex) session id.
- **Message kinds & sender labels:** `--file FILE` reads UTF-8 text (`-` = stdin). `--rules` sends a ruling
  (authority): from a Manager or its fork, relays Dan's ruling as `Dan rules:` (or with `--under [ap:X]`, the Manager's
  own `Manager-Session-‹yours› rules, under [ap:X]:`, never Dan's; from the inbox agent only `[ap:9YT8P2]`, Dan's
  standing permission); from a Conductor, its own ruling to its program's sessions only. With `--rules` alone (Dan's
  ruling relayed), `--adds-file F` (`-` = stdin when `--file` is a file) appends the Manager's own reading below his
  words under `Manager-Session-‹yours› adds (its reading, not Dan's):`. `--asks` sends a correlated question;
  `--writes` sends a non-ruling steer. Both use the same delivery default and are
  labelled as the sender's (`Manager-Session-‹yours› writes:`, `Conductor -NNN of [ap:P] writes:`,
  `worker on [ap:S] writes:`). Questions and steers reach a busy agent at its next supported native pause.
  Explicit `--queue` requests delivery after the current turn ends. Fixed
  script identities: `--allocator` (`Seat allocator`, never `--rules`), `--tripwire` (`Sentinel tripwire`,
  `--manager --asks` to the current primary only, up to 8,000 chars), and `--desk NNN` (`Desk-NNN`, `--rules` only with
  `--under DESK_PERMISSION` to a program, `--asks` to a program or `--manager primary` up to 64,000 chars for whole
  stamped rulings; never Dan's). Caller identity and Manager stamps come solely from I-3 session attestation and Room
  (retired at C7: `--session`/`--remember` stamp persistence in `scripts/.oc_config.json`; remaining Unit 4 Chain 1
  cleanup on `oc_steer.py` pending-flag stubs waits for the final changed-dependency check).
- **Recording & worker steers:** `--record` captures the steer as `📨 Steer · …` (`#prog-steer--expand`) in the
  program's `📁 Working notes` else root (worker steer: under `--socket`, else ConductorState `in_flight`, else root;
  Manager steer: in the target session's Dock; non-Manager to Manager: always recorded — worker, lead seat or helper
  under its own socket, Conductor in Working notes else root). Dan's own words (`Dan rules:` / `Dan writes:`) and
  Manager steers into a program (primary, sub-session, fork; own words, delegated rulings and adds below Dan's
  words) are recorded with or without `--record`; the report door still gathers only Dan's words. For worker steers,
  `--force` sends even if the worker is idle (normally refused because nobody awaits an idle worker), and
  `--no-reminder` omits the one-line `steers_received` reminder appended to the message.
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

`oc.sh view` alone is the NOW view (`scripts/oc_view_now.py`): every program and Manager job with activity in
the last 48 hours (`--since 6h`, `2d`, `90m`), one line each. Running programs come first, then the programs
that need Dan (their 📇 card says halted, stuck or kept), then those Dan has paused (⏸, *paused since …*), then the ten newest finished, each with its card's
first Owed item; idle Manager jobs collapse into one count line (`--all` lists everything), and starred programs
halted beyond the window get one line. Sessions and messages come from OpenCode's own database read-only (the
API when it cannot be read); cards, seals and stars from their local stores; History's program units, through
`--find`'s index, keep a program whose conversations were all trimmed in the list under its real name, marked
`📦 trimmed (in History)` (in `--json`, one of its `markers`); no Workflowy call. The compact and `-v` lines show
each program's kind, first and last activity in Eastern time, and total agents across both backends (excluding
parked seat bases, using History's count when larger, and marked `≥` when a source was unreadable).
Manager jobs show their kind and observed activity range too; JSON keeps `agentCount`, `updatedAt` and `firstAt`,
and adds `programKind`, `lastAt` (milliseconds), `firstAtEt` and `lastAtEt` (Eastern time strings).
Live session states come strictly from `Room`'s recorded `shows` field (`starting`, `busy`, `recovering`, `waiting`,
`idle`, `attention`, `gone`, `unknown`), never from a shell-registry scan or a ten-minute quiet-grace timer; an
unreadable source is reported as `unknown` with a note, never as idle or live. `--records`
adds each listed program's cache-only records line. `-v` expands every running or needs-you program (or each
`oc.sh view "[ap:PROG]" -v`, whatever its age) into the card's Purpose | Progress | Result | Owed, the records pointers,
the current Conductor's newest five assistant messages (and every one of its newest round) and latest tool call,
the previous Conductor's whole closing turn (at least its last three messages) ending with its handoff-turn final,
the busy sessions, and its **standing account** (`scripts/oc_view_summary.py`), written by the sealed writer from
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
recurring check-in that needs what moved runs `oc.sh view -v --since 1h --no-summary`: every program active in
the last hour with its Conductors' newest words, deterministic and back in seconds (measured 8–10 s, the local
reads; no quota): the sessions' own histories and states, the local card, seal and star stores, History's program
list and one cache-only read of each shown root note; no model call, no agent, nothing written or cached (`--json`
gives the same detail with `summary.status: disabled`); one named program works the same way. **What carries it is
the 📇 card, printed whole and short by design:** four fields kept with `oc.sh card` (Purpose and Result a
paragraph each, Progress one line, Owed a few one-line items; each part warns past 700 characters and is refused past 1,400,
`program_cards.WARN_CHARS`/`MAX_CHARS`), not the program's root note, which can run to hundreds of KB (Signal
Swarm's about 197 KB); each paragraph prints as one line, up to about 1,000 characters. Each message is cut to its
first and last 350 characters around `… [middle cropped] …` (`TEXT_CROP`; a short one prints whole), the previous
Conductor's handoff final to 700 + 900 (`FINAL_CROP`), and up to eight busy sessions show their newest line
(`WORKER_LINES`): about 1,500–2,500 tokens a program (5–8 KB measured), whatever the program's size.
`--no-summary` needs `-v`: the compact list never calls a model, so there it changes nothing. One program can be
boomed three ways: `-v` adds the standing account (written by a model, cached), a question goes to tool mode, and
`-v --no-summary` is neither, the raw recent record, free and instant.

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

**Evidence and storage.** `oc_view_story` walks the complete numeric registry, whole report notes including dated
continuations, historical/current Briefs, recursive decisions, actual plan/scope names, the whole Ledger and
selected explanatory human/Navigator accounts. **The current overlays are the live ones:** the plan, scope, Ledger,
the one live ConductorState (the root's direct child carrying that record) and the seed's StageConfiguration, all
guaranteed; an earlier-record, archived, outside or completed plan, scope or Ledger is guaranteed history labelled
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
material only** (Dan, 2026-11-16): reference expansion follows explicit ownership alone (the seed's records, the
registry's Briefs and reports, the quick job, and the program's own state/record pointers), even
outside discovery; a link a note merely names is never read. Both modes read the program's earlier-record Docks.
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

**Every boom seat's lifecycle.** Seats come from Dan's editable seat ladders page [ap:UM3CSW]:
`boom_gatherers` (`grok47sub-xhigh`, then `glm54sub-max`, the DeepSeek pools, and `neon-xhigh` as last resort;
company-facing: Grok, then `haiku55-xhigh`, `neon-xhigh`, and `sol61-xhigh`),
`boom_answerers` (`opus55-xhigh`, then `neon-xhigh`, then `sol61-xhigh`), and `helpers` for the finder.
One posture reading skips walled families before any seat spends, and a closed H2 Neon start gate skips Neon boom
rungs to the next open rung (never waiting or failing the boom). An explicit agent or its environment twin is rung 0,
even at a wall, with a warning (an explicit Neon override still skips to the next open rung while the H2 gate is closed). Unreadable
readings warn and use available ladder order or one built-in default. No open rung starts nothing.
The answering rung is resolved before the gatherer and keeps its existing Max quota precheck.

Every role waits for typed done, attention or gone, then checks its actual deliverable: at least one usable item
in the owner's manifest render, a nonblank `answer.md`, or parseable finder match/none lines.
Usable output is used; attention or gone labels it incomplete with the typed category. A clean end without usable
output gets one nudge on the same seat; otherwise the next open rung is tried once. Running observations re-arm,
never fail or start another seat. Unknown observations re-arm too, but not forever: a turn end that reads unknown
without a break for 3 hours (`UNKNOWN_BOUND_SECONDS`; a live reading breaks the stretch, which survives an owner
restart) ends as attention, category `turn end unknown`, and the rules above decide (a usable file is used labelled
partial; otherwise the ladder, then the one-hour retry). Error words are diagnosis only. Claimed rows in
`seats.gatherer`, `seats.answerer` and `seats.finder` are adopted after an owner restart; each role has at most two
seats, and a second seat has its own child socket and output path. A trim is a further turn of the same gatherer;
its typed end and size check return directly to oldest-first drops, spending no nudge or fallback.

**The standing account's gatherer** uses that same lifecycle and ladder as a question.
`--research-agent AGENT` requests the actual registered gatherer. Stage selection uses the declared ladder,
current exclusions and recorded eligibility through `choose_boom_seat`; model and level come from the selected
seat facts, not a company-name heuristic or an environment override. Missing policy and refused choices stay
explicit. No fixed provider allow-list or Haiku substitution is implied by this guide. Its socket (`🔬 Boom research · …`) goes under
the caller's Manager Session receipt Dock. It receives the frame inline in its first message (the 📇 card whole,
its Result and Owed a dated snapshot, then the SkyView and the current Briefs, as the writer gets them), then, for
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

`sourceStatus` names actual OpenCode and Claude availability. `status: ok` exits 0; a usable but incomplete
observation is `partial` and may exit 2; no usable observation is `error`, never a successful empty list.
Warnings stay in `notes`, diagnostics may also use stderr, and unavailable lead status is null. Incomplete
coverage qualifies counts/groups as observed only, never known zero-running, idle, completion or acceptance.

`oc.sh view --running` lists server-wide active jobs/sessions once, omitting only
positively identified Manager conversations, grouped by
program/Manager ownership with task, agent and model/thinking (deduplicating redundant `conductor/conductor`,
parent program/job title, duplicate socket and routine busy phase prose, with no `Peek a session:` or pure-read
doorbell footer). Each running row carries the session's pool
beside its model: `claude:‹login›` and `neon:‹login›` (the public account Room projects for that session), `chatgpt:‹active›`
(a running ChatGPT session follows the active account at its next credential resolution), `kimi:main`,
`zai:main`, `grok:main`, `go`, `openrouter`; an unknown pool shows `pool ?`. It reads no conversation histories
or reports and pushes no modal. Every session read uses fully paged Room questions, never native inventories or the
usage ledger. By default it makes no Workflowy calls; `--verify-programs` opts into bounded
Room program-name verification (not with `--no-workflowy`; with `--records`, `--verify-programs` is not entered
because the cache-only records read replaces its live enrichment, printing `records: unknown` for an unreadable root).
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
`oc.sh view --recent [N]` (or `--r [N]`, default 15, ending with `+M more older entries · --recent N` when more exist)
selects **N logical entries by latest observed update/activity,
not creation**: all observed conductors and owned workers/helpers of one program count once; each
independent Manager-direct job counts separately, with its lead worker's messages and its own helpers.
Manager conversations are excluded **before selecting N**, so they consume no recent slots; Manager labels
remain job provenance, not conversation summaries. Explicit `--title` / `--sid` still select Managers,
including alongside `--recent N` without consuming its slots. Grouping/deduplication happens
before limiting, across the complete session inventory. Title-only identity says **Group (unverified)**;
registry/explicit metadata establishes program ownership. Unclassified/conflicting ownership remains visible.
Recent makes only bounded small-root identity/registry checks (up to four roots); `--no-workflowy` skips
even those. It does not load reports, program state or push a modal unless program roots are explicitly named.

Running and recent share a lean entry header and one line per selected session: SID, live status,
role/agent, model/thinking and title. Recent shows active sessions, or the newest conductor/lead and
up to two newest workers when none are active. It fetches no histories. Program headers use the
same ownership/verification grammar in every mode; unavailable evidence stays unverified. Both lean views add
at most one relay marker per busy session from one proxy status batch (a footer line explains it), without
acquiring history reads; `seat info SID --relay` has the exact relay list.
`oc.sh view "[ap:PROG]"` retains program state, registry, Ledger count and the modal, and shows
the last three registry conductors (`--conductors N`), without an always-shown -001 or ignition.
An older conductor's final is the last assistant text of the turn spanning successor creation:
the last assistant text before the first later incoming non-assistant message (a return or steer).
If the conductor was already idle when the successor was created, it falls back to the last
pre-creation assistant text; missing evidence says UNKNOWN. Later wake-ups collapse into one line.
Human report accounts retain both ends, cropping the middle.
The current conductor shows ten recent first-line messages (`--lines N`). Workers are program-wide:
five newest finished/idle workers (`--finished K`) plus every live one, with human accounts or last-assistant
fallbacks, dispatch conductor and activity age. Idle is observation, not proof of accepted completion.
Report/account reads are guarded and count/byte/deadline bounded; unavailable reads use visible fallbacks.
Accounts served from export archives remain readable and are labelled `(archived)`; the modal shows the live part only.
`--workers current|all|N` changes the recent worker selection (live workers remain included).
`--detail` restores compact conductor blocks, linked rosters and message summaries for recent/named views.
`--full` requests `--bytes` tails for every owned session, excluding parked bases.
`--sid` still selects exactly the requested session, children included;
`--title` uses the same grouping, including Manager-direct native jobs. No program identities are created by viewing.
Named-program modal and tail flags: `--modal {navigator,human,all,tags}` chooses what the modal renders (`navigator`
default: only the Navigator's human accounts, falling back to every human account with a notice when none exists yet;
`human`: every `🗣️ For the human` node `#prog-human`; `all`: raw GLIMPSE of the program root with Docks descended;
`tags`: the `--tags` family slice, default `prog`, and giving `--tags` implies `--modal tags`; all but `all` are
chronological created-ascending); `--tab` names the target Workflowy tab (default `BOOM`); `--no-modal` skips the modal
push; `--show-tools` includes one-line tool-call markers in session tails.
**All three backends:** Claude Code (`cc-…`), OpenCode (`ses_…`) and Antigravity/Neon (`agy-…`) sessions appear wherever
`oc.sh view` lists sessions. `Room` supplies title, ownership links (program, socket, parent) and recorded `shows`
status (`busy`, `waiting`, `starting`, `recovering`, `idle`, `attention`, `gone`, `unknown`, with host/engine reasons);
each session's native transcript decoder (`claude_records`, `opencode_records`, `agy_records`) supplies its messages.
`oc.sh peek --sid cc-…` and `oc.sh search` read the same copies in the same order: live first, then History's
reduced copy, with `--original` preferring the verified full original over History; every block and summary names
the copy read, and `--sid` also takes History's `claude:cc-…` / `opencode:ses_…` keys. An unreachable host is said
in the header, never read as "no Claude sessions".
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
including this turn's reading. It retains the native agent, model, supported thinking level and cache affinity;
`--variant V` changes only the fork's level. An unsupported inherited native level resolves to the registered
model default with one explanation line; an unsupported explicit level still refuses.
A Claude Manager's fork also takes `--model anthropic/M[#V]` (another
Claude model, e.g. Fable 5.2: a cold cache, its first call writes the conversation again); an OpenCode Manager's
refuses it. A Claude self-fork also takes `--login parent|default|LABEL`: parent (default) keeps the
Manager's recorded login (matched by identity) and its credential route, monthly sign-in or annual token (the
two render different request bytes, so the other route starts cold), for the same model with a recorded weekly
meter below 90% and at most 2 hours
old; otherwise it takes the new-work default, printing one reason line. default or an enrolled,
logged-in label overrides this fork only. Ended Manager forks keep their own login under the same room
rule; fresh seats, helpers, Conductors, non-fork resumes and programs a fork launches still use the
default. OpenCode refuses `--login`. [Full account rule](claude-headless-manager.md#the-managers-quick-workers-and-self-forks).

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

**Its reads** (`oc_fork_packet`). The first message goes out at once: the text, the quick worker's rules (the `always`
group) and a menu of two held-back groups the call gathers beside the start and saves when they land: `routing`
(PARALLEL PROGRAMS [ap:8TRTVQ], PROGRAM ENGAGEMENT [ap:FWSV8B] and the two program views) and `launch` (posture,
health, codebook, QUICK PROGRAM's Manager part, the Project Maps index, shape library, seed rules, seat ladders, and the
**Launch doctrine**: seed step,
records, launch lines, a full program's Board row and status entry, the RING line). They are saved as
`~/.local/state/opencode-companion/fork-packets/‹fork id›.‹group›.md` with the receipt `‹fork id›.json` (the newest
300 forks kept). The fork reads its saved group files; the packet receipt records the gathered items and paths.

**Its result.** Before the first message the call makes the fork's result AP in the session Dock (`🍴 Result · ‹title›`),
tagged `sift-programs--expand` so the programs lens sees it, and prints its AP-ID. A `⚠️ … not pre-created` line instead (no certain
session Dock, a Workflowy error, or no reply within 20 s) means the fork creates its own. The fork finishes with
`oc.sh seat report --receipt "[ap:R]" --title "‹fork title›" --human-file human.md --report-file report.md`
(`--no-human` instead of the human file for a boom-only result). The report starts with `ROUTE:`, then
`Worker: ‹id› · fork of …` (the id the Manager asks it again by), a Purpose per program launched, its `Programs:`
block (`- engaged|resumed|created|declined [ap:ROOT] · ‹phrase› · …`, or `- none · ‹why›`; refused without it), a
standalone `For the human →` placeholder, the rest, and last a `RING:` line when the launch doctrine asks for one. The
command writes the human child, appends the linked report below the stub, and prints a two-line receipt naming the receipt and human child AP-IDs (not the report body);
the fork ends with `[ap:R]` on line 1 followed by its `report.md` with `For the human → [ap:H]` filled in.
**Finding it later.** `oc.sh view --find-file F` indexes every result page, live or archived (title, Manager session,
dates, ROUTE, `Programs:` lines, its human account's first lines) and may answer with one; `oc.sh view "[ap:R]"` shows
the fork's record (its id, human child, programs and last words; a question there points to `oc.sh ask ‹fork id›`);
`oc.sh human "[ap:R]"` prints its human child.
For a recorded relay under PARALLEL PROGRAMS [ap:8TRTVQ], use
`oc.sh peek "[ap:PROG]" --wait-steer "[ap:STEER]"`. It sends nothing and waits through
`Room.open_state_watch`, with no wall-clock deadline, for the recorded answer or a returned outcome.
It reads the actual message and answer relation rather than scraping a native turn.

**The call is its doorbell** (`oc_seat.fork_wait`). Success requires the receipt AP-ID as the first nonblank line
and a populated `Programs:` block later in the final message. Narrative and blank lines may intervene;
`ROUTE:` and `Worker:` remain requested report metadata, not mandatory presentation evidence. An arbitrary reply
or reading plan is not a report. A native Manager fork that ends with no tool calls and no report receives one
continuation through the existing idle-only Send and a stable input receipt; re-arming waits on that same input
without sending another. It then decides
by the Conductors whose `launched_by` is the fork (`launched_conductors`), and prints the final message:

| The fork ended … | It rings | Exit |
|---|---|---|
| with its final Result, launching nothing (any ROUTE) | now | 0 |
| having launched one full program | at the launch | 0 |
| having launched one quick program | by its `RING:` line: NOW now, AT END when the program stops; none readable: now | 0 |
| having launched two or more programs | once, now, with every launch line | 0 |
| without its final Result, on an error its backend recorded (`seat_turn.turn_end`), or a wait failed | needs attention | 4 |
| still running at `--max` | the re-arm line | 2 |
| handed over to a newer claim | — | 9 |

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
- `checkin [--until TIME]` renews only the attested caller's own live `O22` supervision deadline.
- `oc.sh room` (`Room.open_sessions`, `Room.messages`, `Room.program`) replaces retired background-wait listings and
  separate doorbell commands.

Fresh Neon workers use the same seat commands: `oc.sh seat quick --agent quick-neon-xhigh --socket "[ap:JOB]"
--program "[ap:PROG]" --no-wait`, `seat info agy-UUID`, and `seat socket "[ap:JOB]"`. `seat info agy-UUID` prints
concise status by default (`--tail N` reads the committed `turn_reply`); `seat info agy-UUID --diagnostics` is the
detailed inspection route (raw host, delivery and context records; redirect to a file on long histories). Delivery
proof and residency qualifications remain visible; a retained pointer is not delivery. Its bound `context_status` tool
reports a measured planning reference of 498,303 tokens, advisory preparation at 90% (448,472) and strong landing
concern at 95% (about 473,388), separately from the reported 1,048,576 native window (advice, not refusals). Native
`H4` host carrier details and `M2` Manager-outcome exit conventions reconcile in `10d`
([`docs/claude-headless-host.md`](claude-headless-host.md)).

## Watch coverage and the primary's check-in

> Reconciled against joined `O1` (`scripts/oc_standing.py`, `oc-check-in.{service,timer}`), `O2` (`scripts/oc_managers.py`), and `I-10` (`scripts/oc_ring.py`) at `d2/part2 @ c0d11e6e1` (active Unit 4 Chain 1 seam on `oc_ring.py`).

Destination 2 retires the separate `#mgr-watch` role, background timer shells, coverage notices, and the legacy watch queue. Check-ins and timed wakes run on two first-class mechanisms:

- **Scheduled hourly check-in (`oc-check-in.timer` / `oc-check-in.service`, `job:oc-check-in`):** runs **`oc.sh standing check-in [--json]`** (`scripts/oc_standing.py`), sending one keyed scheduled check-in notice directly to `role:inbox` via `Mail.send`. No agent arms a background sleep loop for check-ins.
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
  - `oc.sh inbox_agent log [--since SPEC] [--limit N] [--window T] [--publish --parent "[ap:CORE]"] [-v] [--json]`: newest-first `Room.messages(to='role:inbox', ...)` across all five closed states (or indexed by `--window T`); `--publish --parent "[ap:CORE]"` captures the rendered Room answer via `oc_view.WorkflowyHTTP`.
  - `oc.sh inbox_agent relay --to desk|primary --items M-‹a›[,M-‹b›...] [--file PATH] --key KEY [--json]`: transfers passed `role:inbox` items to `role:desk` or `role:primary` through F6 `Desk.record_inbox_relay` in one `("desk", "state")` transaction.
- **Five-minute Desk intake flow:** routine program replies and bare `oc.sh steer --manager` sends arrive at `role:inbox`; explicit `--manager desk` goes to `role:desk`, and `--manager primary` goes straight to `role:primary`. `oc.sh inbox_agent relay` moves selected items into `role:desk` (or `role:primary`) with structured `desk_relays` custody; `role:desk` dispatches fresh `desk-run` sessions via `oc.sh desk run --from-messages M-‹a› …` (`U2-P5` + `X8`), and asks are answered with `oc.sh room answer M-‹n› --file F` (see [memory.md](memory.md)).
- **Lifecycle and completion rings:** standing-seat lifecycle (`holder`, `hand-over`, `recover`, `stop`, `wait-on`, `check-in`) belongs to `oc.sh standing` below. Program completion wakes use `oc.sh ring --on M-‹n›` and `oc.sh card --‹outcome› --covers M-‹n›` rather than Switchboard watches (see [conductor-return-loop.md](conductor-return-loop.md)).

## Standing agent seats and recovery

> Reconciled against joined `O1` (`scripts/oc_standing.py`, `oc-standing-recover.{service,timer}`, `oc-check-in.{service,timer}`), `O2` (`scripts/oc_managers.py`), `O9` (`scripts/oc_tripwire.py`), and Unit 4 (`scripts/oc_engine.py`, `scripts/engine/capture.py`) at `d2/part2 @ c0d11e6e1` (active Unit 4 Chain 1 seam on `oc_engine.py` and `windows_duties.py`).

The primary, inbox, desk and allocator are the four standing roles declared in `config/standing_roles.toml` (`scripts/oc_standing.py`, Unit 8 `O1`). All live standing state lives in `engine.sqlite3` via `Room`, core `sessions`/`messages` writers, `operations` stand-down (`N-1`) and program-wait (`N-2`) tables, F5 deadlines, Unit 6 `choose_seat` / `background_seat_policy` (Neon is forbidden for standing and background roles, including direct `--agent` and `--to agy-…` overrides; the human primary Manager is adopted, not started as a background role), and U2-P5 start/close helpers.

- **Kept `oc.sh standing` verbs (6):**
  - `oc.sh standing holder [ROLE] [--json]`: shows current holder(s) for `primary`, `inbox`, `desk`, `allocator` with seat number, session, deadline, and stand-down facts.
  - `oc.sh standing hand-over ROLE [--to SESSION] [--number N] [--carry FILE|-] [--agent AGENT] [--dry-run] [--json]`: seats an existing (`--to`) or freshly started session into `ROLE` (using Unit 6's `choose_seat` and `config/standing_roles.toml`, refusing Neon for background/standing roles).
  - `oc.sh standing recover [--role ROLE] [--dry-run] [--json]`: evaluates and recovers eligible dead/unseated recoverable roles (`inbox`, `desk`, `allocator`); sole scheduled owner is `job:oc-standing-recover` (`oc-standing-recover.{service,timer}`). Stopped roles carrying a matching seat-number stand-down are left alone.
  - `oc.sh standing stop ROLE [--json]`: closes the current holder of a recoverable role (`inbox`, `desk`, `allocator`) and records a seat-number-scoped stand-down (`N-1`).
  - `oc.sh standing wait-on ["[ap:PROG]" [--clear]] [--json]`: sets, clears (`--clear`), or lists Dan-waits-on marks (`N-2`, `operations.program_waits`, `role:primary` writes; displayed on `oc.sh managers`'s `Dan waits on:` line and cleared by seal/lead done-stop hooks).
  - `oc.sh standing check-in [--json]`: sends one scheduled check-in notice to `role:inbox` (sole owner: `job:oc-check-in`, `oc-check-in.{service,timer}`).
- `oc.sh seat cancel ses_… --note TEXT`: OpenCode's own abort of the session's turn (the owner card's OpenCode terminal act); it never closes or deletes the session.

**The engine loop and infrastructure jobs (`scripts/oc_engine.py`, Unit 4):**

- **`oc.sh engine run [--passes N]` (`oc-engine.service`):** single-job Mail delivery loop (`Mail.step`), spawning one per-claim pass process (`oc.sh engine pass-one M-‹n› [--halt-incident ID]`, `settle-one M-‹n›`, `stop-pass M-‹n›`, `stopped` for `ExecStopPost=`). `oc.sh engine pass` runs one `Mail.step` pass by hand without `sd_notify`.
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

MasterSpec [ap:NMAS6N] §4–§5, §7.1, §8. A page marked `#frozen` (its whole subtree) is finished: the Workflowy daemon refuses every write to it (`frozen_target`, nothing written) while it stays in place, readable, with its handle. A pinned page (`#pinned`) will still be written and cannot be frozen. The daemon keeps a register of freezes and a journal of writes under the archive folder's `state\`; the archive cut moves only frozen pages that waited out the window. A page with neither mark is live: writable, and never moved by the cut. On a frozen page the daemon still allows other trailing tags, completing and uncompleting, and a move of the frozen root as a whole; `#frozen` and `#pinned` themselves change only through the freeze and pin verbs, never through a tag verb or a rename. A `#frozen` typed or deleted by hand is adopted at the daemon's next cache refresh. A refused write, or a change made outside the daemon, makes the root **contested**: the cut never moves it until it is unfrozen or reaffirmed (`node.freeze.reaffirm`, which has no companion command). These commands share `scripts/oc_freeze.py`; each prints what the daemon answered. A daemon without these verbs makes each command say so and change nothing. The daemon's own verbs are `node.freeze`, `unfreeze`, `pin`, `unpin`, `freeze.status`, `freeze.verify`, `freeze.reaffirm`, `freeze.release`, `freeze.release_revoked` and `activity`: `freeze.status` and `activity` only read, and `freeze.verify` records a root it finds changed as contested.

- `oc.sh freeze "[ap:X]" … --basis CODE [--basis-ref "[ap:R]"]` freezes pages. Basis codes: `accepted_final`, `behind_prefix`, `accepted`, `locked_lineage`, `write_once`, `backfill`. It refuses, before calling the daemon, a program's `📁 Working notes` or `📚 Doctrine pointers` container (a direct child of the root): freeze the finished pages inside it. The daemon refuses a `#prog-root` node, a Cartographer-mapped node and a subtree holding a pinned page.
- `oc.sh unfreeze "[ap:X]" … --reason-file F` reopens pages whose work continues (only pages you own and still work). A node that is only inside a frozen page is refused, naming the root to unfreeze.
- `oc.sh pin | unpin "[ap:X]" … --reason-file F` marks or clears pages that live long.
- `oc.sh frozen "[ap:PROG]" [--all] [--json]` summarizes the program's frozen roots (ripe vs waiting counts), shows any contested/unmarked/unregistered root, and lists the top 20 ripe roots (`+N more ripe roots · --all`), plus pins, release, and work-day evidence (`--all` lists every frozen root; `--json` emits the full payload).
- `oc.sh release "[ap:PROG]" --by Dan --reason-file F [--revoke] [--via app:desktop|app:phone] [--json]`: Dan's word only (or the Manager's on his standing word), never a sweep, timer or Conductor. It records the word and moves nothing: while the release stands (no work write after it and the journal after it read whole), the freeze sweep treats it as satisfying the work-day wait for finished matches written at or before the release, and frozen roots ripen once the grace has passed since the later of the release and their freeze — each only if still frozen, uncontested, verified equal, unpinned and clear of every live or unclear session's socket (none at, inside or above it), and only when a cut runs. A work write in the program ends it. A seal is a different act: it archives the whole program at the next archive run, and discharges nothing its card still owes. The App offers Release beside Seal in Programs and Running ⋯ menus and selection Actions; it uses the same seal queue, records `Dan via app:desktop|app:phone` with reason `pressed Release in the Manager App`, and uses its retained successful queue receipt for Revoke release (Undo, not a fresh release-status check). `--json` uses the seal script's final `{ok, message, refusal:{class}}` contract, including a refusal when the daemon lacks the verbs; the transcript goes to stderr. Releases made elsewhere, or whose queue receipts have aged out, can still be revoked through the CLI.
- `oc.sh card "[ap:PROG]" --result-file F --halted --pin "[ap:HALT]" --pin "[ap:…]"` is the one act at a halt (§8.2): it pins the halt record, its page for the human and every page the program writes when it resumes.
- Completed pages are frozen explicitly at the act by their writer (`oc.sh freeze`, basis `write_once` or acceptance basis; `oc.sh steer --record` and completed 💬 Q&As freeze once written). Automated heuristic freeze sweeping is retired under Destination 2 (`O19` loud writer-at-the-act freezing).

**Work days and the window.** A work day is a calendar day (`day_zone`, default America/New_York) with at least one accepted work write in the program's tree. Writes at or beneath its control records (ConductorState and history, Ledger, card, sessions registry, StageConfiguration, Development artifacts, SkyView, standing Briefs, Conductor Reports), `prog-steer` records (Q&As, steers), the program root node itself, freeze-family calls, allowed writes to frozen pages and the archive machinery's own moves and deletes never count, so a Conductor keeping only its own records, or an agent woken only to answer, adds none. A frozen root has waited out the window after W complete work days after its freeze day (`window_work_days`, default 2); today never counts. The settings live in `config/session-history.json`: `window_work_days`, `day_zone`, `release_grace_days` (2), `idle_release_after_days` (0, off).

**What the sweep reads.** The sweep is the one place that reads headings and gate records, and it can only freeze. Its matching is best effort and errs toward not freezing: a page it misses simply stays in Workflowy.
Read a record's own typed block or facts first, a title only when it has none; that legacy fallback never grows.

- **S1** · an accepted FINAL freezes the scope it covers, one work day after that scope's last write. The FINAL is read from the node's own `gate_record` (artifact Consolidation, kind FINAL), from a `consolidation:` record, or from the bare fields of a YAML fence (kind FINAL with its `covers`). A record whose status is not `accepted` (an older DRAFT payload under an accepted title) counts only with its explicit acceptance: its `accepted.decision` links a typed Decision whose own record is not unfinished, whose `decision` opens with ACCEPT and which names this FINAL and the payload's own revision as `rev N`. A title, a dispatch's `consolidation_assignment`, a quoted or labelled record, an older revision or a REVISE is no acceptance.
- **S2** · records in the `prog-steer` and `prog-closed` families, finished Navigator accounts and Conductor Reports, one work day old.
- **S3** · a page whose newest real marker heading (`## Result`, `## PARTIAL` or `## Continuation`) is a Result, untouched for W work days. Headings are read outside fenced examples. A fence opens at a line start (any indentation) with three or more backticks or tildes, and closes only at a line holding a run of the same character, at least as long, and nothing else; an unclosed fence runs to the end of the note; CRLF reads as LF. Backticks or tildes inside a sentence, and a code span, open nothing. One legacy shape is kept for compatibility: prose, then a run with a language word right after it and nothing else on the line (``inline ```markdown``) opens an example, which closes at a line ending in its closing run. A heading in a blockquote or a code span is not a heading. The title is never read for state.
- **S4** · a completed decision, a settled verdict or a completed handoff anywhere beneath the root, untouched for W work days: a `gate_record` typed Decision, Verdict or Handoff; a bare `verdict:` in a YAML fence that is GO, AMEND, NO-GO, REVISE or UPHOLD; a `decision:` block; or a `⚖️ DECISION · …` title over prose. Never S4: a typed Result or Consolidation (S3 and S1 decide those, at the root and below it); a page whose newest real marker heading is a PARTIAL or Continuation; a record whose own `status:` says DRAFT or PARTIAL; a typed Verdict whose own `verdict:` is present and not settled; a quoted, Markdown-fenced or labelled template. A record that omits `status:` and `verdict:` reads as a completed legacy record; no other status word and no other field is interpreted.
- **S5** · any other page directly inside a Working-notes placement (a root child titled `📁 Working notes`, or that plus ` · ‹scope›`), whatever its title, once five complete work days of its program lie after the newest write anywhere in its subtree. The five is a constant of the rule, not a setting. It never takes the placement itself, a deeper page, or a page another rule already takes.

What a listing leaves out, as built. A record inside an accepted FINAL's scope, or inside a closed audit Dock directly beneath the root, is not listed on its own: it freezes with that scope or Dock, and waits with it when a gate holds it. A Dock directly beneath the root closes whole (as S4) when exactly one page directly inside it records a settled verdict; with none or two it stays open, and a verdict directly inside such a Dock is decided by that rule alone. Deeper down, each settled verdict is S4 on its own and an audit Dock never closes whole. An acceptance worded without ACCEPT and `rev N` is missed.

Every match passes the same gates, and the first that holds is printed: already frozen (itself, or inside a frozen page); a control record; a pinned page inside it (a pin holds what contains it, never what lies beneath the pinned page); a live or unclear session's socket at or inside it (`live socket`) or above it (`live socket (above it: …)`), so a socket protects its whole subtree and everything that encloses it, while an unrelated sibling is not held; sessions that cannot be read, or a socket that resolves to no node or to several (`live socket (unclear: …)`, holding every match); freeze facts that cannot be read; no work day of the program since the match's last write, and the rule's own wait (`window k/n work days`) — both satisfied when a confirmed release stands for the program and the match's last write is at or before it.

## Archive cut at a wave boundary

`bash scripts/oc.sh archive_cut "[ap:PROG]" [--list]` previews a cut; `--apply` moves what ripened. The preview moves nothing and writes no page, but it is not write-free: planning calls `freeze.verify` on every candidate (`read_facts`), and a root found changed is recorded as contested. `oc.sh frozen` and the offline `--snapshot` plan write nothing. A **candidate** is a frozen
root — a page carrying `#frozen`, or one the daemon's freeze register holds frozen — with no frozen ancestor beneath the
program root; a program root that is itself frozen, or lies inside a frozen page, has none, and its pages leave with that
page. A candidate is **ripe** when (1) the register holds it frozen and uncontested and its mark is on the page; (2) W
complete work days of its program (`window_work_days`, default 2, zone `day_zone`, today never counted) lie after its
freeze day, or the program has a recorded release (`oc.sh release`, Dan's word) with no work write since and whose grace (`release_grace_days`, default
2) has passed since the later of the release and the root's freeze; (3) `freeze.verify` answers equal; (4) its subtree holds no pinned page, and it does not
overlap a live or unclear session's recorded socket in either direction: the socket is neither the candidate nor inside it,
and the candidate is not beneath the socket (an unrelated sibling of a socket is not held). Everything else stays, listed
with its reason.

The cut reads only the mark, the register, the journal's work days, pins, releases, live sessions and the inventory's own
facts (ids, parents, bytes): never a ConductorState, keep list, scope list, in-flight row, close evidence, title or gate
record. A title only names the Dock and its archive file. The registry is read only for the earlier-record Dock's Conductor
number and to find the program's sessions. Writers freeze finished pages explicitly at the act; the cut never decides that a page is finished. A program is **held**, and nothing moves, only when a fact
cannot be read: a daemon without the freeze verbs, an
unreadable or partly malformed register, an unreadable journal, live sessions or a live socket that cannot be read, a failed
`freeze.verify`, a parent cycle.
`--finished`, `--narrow-keep`, `--empty-keep` and every keep-list hold, warning and override are removed. With
`idle_release_after_days` set (default off) the cut prints that this build applies only a recorded release, so nothing
ripens by it ([ap:08D1A2]).

Each ripe root moves whole, one `node.move` at a time, into the earlier-record Dock beside the program's root
(`‹program› · earlier record, cut at -NNN`), or, for a root inside `📁 Working notes`, into that Dock's
`📁 Working notes · earlier` lane. Before each move the cut asks again for the facts above (still beneath the program root
under the same parent, still frozen and uncontested, verify equal, no pin, no live or unclear socket at, inside or above
it, its ancestors asked of the daemon afresh) and re-runs no rule; a root that fails stays. Nothing moves means no cut receipt and no export to perform. `--move-root-to HANDLE` moves the root itself
afterwards — after the cut, or with nothing cut — e.g. under the current Manager Session Dock so that Dock can be exported
whole. `--list` prints every Working-notes title to move. An interrupted cut resumes into the same named sibling Dock; a
repeat cut at the same `-NNN` whose archive file already exists gets the UTC date (then time) in its Dock name and file name.
The receipt each cut appends also carries `placements` — one entry per moved frozen root with its original parent and the
siblings that stood immediately before and after it in document order — which the bookkeeping reader consumes to read moved
rows at their own scope. An older cut, made before that field existed, can be attested from a retained pre-cut
`--inventory-out` snapshot: `bash scripts/oc.sh archive_cut "[ap:PROG]" --attest-dock <dock> --attest-snapshot <file>`
builds and prints the append-only `placement` event offline (a dry run; `--attest-apply` appends it), refusing a snapshot not
taken strictly before the cut, a snapshot of another program, or a Dock no receipt names. The attested placement is as of the
snapshot; the window from the snapshot up to the cut is unobserved.

The live reader needs no Workflowy tab: it uses `node.scry` and markers-off ancestry, never recursive peeks or
extension-config discovery. File transport is the default; `--read-route inband` is the explicit uncapped
in-memory alternative. By default, each run uses a Windows-accessible temporary directory under `/mnt/c/tmp/oc-archive-cut-*`.
`--scry-dir` (or `OC_ARCHIVE_CUT_SCRY_DIR`) chooses its temporary root, not retention. Raw terrain/Markdown/original
files are removed after use, on success and failure. For keystones, the exact returned `nexus_backups` path wins. If
absent, only the unique new filename (not present just before this read) whose size and streamed SHA-256 match this read's
terrain JSON is removed. The backup directory follows NEXUS's Windows runtime precedence; `OC_ARCHIVE_CUT_KEYSTONE_DIR`
explicitly overrides that directory (Windows or WSL path). Zero/several matches or an unavailable directory warn and delete
no keystone; older names and different bytes stay. `--keep-scry` keeps raw files and the identified copy for inspection.
Cleanup failures warn without failing the cut; removed bytes are printed. Explicit `--inventory-out` / `--plan-out` outputs
remain, as does the zero-byte apply lock (removing a flock inode would let waiters overlap). Dock-placement peeks during
apply still require a connected Workflowy tab; dry runs and rechecks do not. Supplied Dock bases are `wfy-ns` and
`mealplan-docks`, with local/favorite identity and no deprecated-only identity. Missing notes, truncation stamps, duplicate
IDs or count mismatches report `inventory_incomplete` and produce no plan.

For an offline copy: `bash scripts/oc.sh archive_cut "[ap:PROG]" --snapshot /absolute/snapshot.json` (no daemon connection
or writes); a snapshot holds no register, journal or live sessions, so nothing ripens offline. `--dock-tags '#custom'`
overrides the offline Dock base vocabulary; live reads use the explicit installation vocabulary. `--inventory-out FILE
--plan-out FILE` freezes the exact live input and a compact JSON plan without duplicating note bodies; first-read/full-plan
timings are printed separately.

The script never edits the program root/state, exports or deletes Workflowy records. `--apply` appends the cut to the cut
ledger (`~/.local/state/opencode-companion/archive/cuts.jsonl`, `OC_ARCHIVE_LEDGER`) as pending export, each receipt naming
the frozen roots it moved. Then either `oc.sh archive_daily --export-only --apply` archives every pending cut in one batch,
or the Manager adds the root's earlier-record link and follows the printed calls: a cache refresh (the moves keep their
former sibling positions in the daemon's cache until one, and the delete compares child order), export, one cache
refresh, `freeze.verify` of every frozen root, the printed `oc.sh export now` line (the nexus-data checkpoint, `docs/nexus-data.md`:
exit 1 stops there with nothing deleted; exit 2, not set up, go on), then `node.delete` naming the verified export, and
`system.archives.list`. Only a
`verified: true` export permits the printed delete step. Full procedure: Workflowy [ap:8Z49BK], *Archiving a live program:
every day, at a wave boundary, and when it is finished*.

## Archive daily

`bash scripts/oc.sh archive_daily` previews cuts, quick seals and sealed program archives without writing a page. It is not write-free: like the cut's preview it calls `freeze.verify` on every candidate, so a changed root is contested, and it writes its own `daily-‹UTC›Z.json` report, which `--status` then reads as the newest whole run (`oc.sh archive_daily` is the sole archiving CLI).
The batch shares the seal command's stdlib HTTP client. Seal child notes use the existing out-of-band scry reader
and its owned-file cleanup, so a large live program does not send its subtree as one MCP response. The daemon
forbids file output from archives, which retain the existing in-band read through the stdlib client; quiescence
checks and archive eligibility stay unchanged.
Its timer is on: enabled by Dan's go in safe Workflowy archiving [ap:EYKTCP] (the commissioning checks: MasterSpec [ap:NMAS6N] §11, in the schedule paragraph below), it runs daily at 19:00 UTC; `oc.sh archive_daily --status` shows the live state (sealed-program age horizons live in `config/archive.toml` `[archive_sealed_after_days]`, Desk D-922 `full = 1`, `quick = 2`, with no code default). With `--apply`, it seals done quick programs after two
quiet days with no pending follow-up or active seat, and cuts each unsealed full program whose plan is not held and at
least `--min-mib` (default 1) has ripened. A `carry_forward` move is not activity: Workflowy stamps the moved root's
clock, so the root keeps the clock its carry receipt recorded before the move. An explicit Keep mark skips automatic
seal; the daily never clears a ★. Unsealed full programs still need Dan's seal. A program Dan has paused (*Paused
programs*) is never sealed by age: a root holding a `program_pause` block asks Program Core fresh, and one it cannot
answer for counts as paused. Its line reads *paused since …: not sealed by age*, a quiet hold like the age hold
(`hold_kind: paused`; the summary counts *N paused by Dan, not sealed by age*), and the seal re-checks under its lock,
so a pause that lands meanwhile wins. A paused full program's line adds *⏸ paused since … (Dan's: no seal is
offered)*; its cut follows its own rules.
Selection, live admission and the daily seal use `oc_seal_status.parse_root`'s one done-quick verdict: a usable
`program_interface` plus the quick policy and done state, excluding promotion. A broken candidate is named with
its specific missing or malformed block before any seal is attempted. A later seal refusal retains its class and
exact message in the batch receipt, rather than an empty `seal_reply.message`.

For each full program it plans and cuts ripe frozen roots (writers freeze finished pages explicitly at the act; `G1` archival fact publication commits directly via `operations.program_archives`). Nothing frozen today can ripen today. Each
line names what moved or would move and the frozen roots still waiting and why. A plan with nothing
ripe leaves no cut or pending export.

The batch exports in one order. The pending Docks whose cut receipts name frozen roots are exported first, after a
refresh of their own (verified, with the node count the ledger expects): a cut's moves keep each moved root's former
sibling position in the daemon's cache until a full refresh, and the delete's fingerprint compares child order, so an
export taken before it can never match the live Dock (the refusal of 2026-11-30); a refresh that joined an earlier
download holds them. A piece whose earlier verified export was kept (its delete refused or its checkpoint failed) is
exported again as `‹file›-retry-N.json`, and its delete names that file; the kept file is never overwritten or removed.
The sealed program roots are staged before the one
`system.cache.refresh`. After
it, each sealed root's refreshed subtree is compared with its file and then deleted — a head holding a frozen root only
after `freeze.verify` answers equal, naming its verified export. A pending Dock whose receipts name frozen roots is
verified the same way before its delete. A Dock the old planner cut (no frozen root) keeps the old order: export after the
refresh, plain delete. A changed or unknown answer, or a daemon that does not know the verbs, deletes nothing. Every
delete of archived material begins with the nexus-data checkpoint (`oc_freeze.archive_delete`; `docs/nexus-data.md`):
where that export is set up, what is leaving is first committed to its local Git repository, and a checkpoint that fails
deletes nothing and keeps the verified file; where it is not set up, the delete proceeds as before. The
program's lock excludes Seal and Unseal from its export through deletion. GUI edits after the shared refresh are not
covered. Changed or short exports leave the program in Workflowy for the next run. One `system.archives.list` reports the
files' states; a file is `dormant` until the cache sees the root gone, then `active`. Archived program handles still read,
but a seal archived with its program cannot be undone.

`oc-archive-daily.timer` is the only scheduled owner. At **19:00 UTC** (2 PM Eastern standard time, 3 PM daylight time),
once a day with no catch-up runs, its service (`job:oc-archive-daily`, `Type=exec`, `RuntimeMaxSec=72000`) runs
`oc.sh archive_daily --apply`, executing cuts, quick seals, sealed-program archives, and dev-root cleanup (writers freeze finished pages at the act; `oc.sh archive_daily` without `--apply` stays a preview). It is a **system** unit in
`/etc/systemd/system` running as the installing user (User, Group, HOME), like the backup and History-capture
timers, so a lost home cannot take it. Its unit files are installed through `oc.sh history install-capture` and enabled
only on Dan's word (MasterSpec [ap:NMAS6N] §11), from the primary checkout (rewrites a
unit only when its text changed; keeps the slot clock; disables, never deletes, an old user-unit copy). Stop
future runs with `sudo systemctl disable --now oc-archive-daily.timer`. Before it is installed §11 must hold, each point checked at that time: the daemon's freeze verbs and journal live, and the refusal doctrine installed; the nexus-data checkpoint on `main` as the first step of the archive's delete, and the export's settings on the machine inspected (`docs/nexus-data.md`: a local repository with no remote, so never an off-machine backup; a failed checkpoint deletes nothing; its own timer is separate and is not switched here); `window_work_days` 2, `release_grace_days` 2 and `idle_release_after_days` 0 in effect; and one attended run: the sweep applied, the cut's plan read, then the cut and the archive step applied, with what ran and what stayed held recorded. The historic backfill, its certification and its pinned scope are not prerequisites: unclear historic material stays live, an unanswered release is no release, and no seal is inferred. The earlier question of pages beneath a live or unclear session's socket is settled in the code: such a socket holds its whole subtree, in the sweep and in the cut. The service needs the Windows Workflowy
daemon and may need a connected tab; a run longer than 20 hours is stopped. It writes the usual
`~/.local/state/opencode-companion/archive/daily/daily-‹UTC›Z.json` receipt and logs to
`journalctl -u oc-archive-daily.service`.

Every run prints and records each held or failed program with its Workflowy size (`tree_bytes`, the `tree:`
metric), its exact reason (a quick program whose root records do not parse names the node, the note line and every
further line the same repair must fix; otherwise it is the freeze fact that could not be read — the register, the
journal, `freeze.verify`, or who is live — or a parent cycle) and its owner (the newest registry row and whether a
steer reaches it now). A healthy quick program given with `--program` reads as quick, never planned as a full one.

**Surfacing comes first** (Dan's ruling [ap:32YZXP]). One notice per scheduled run goes to the Manager on duty
or the inbox (`oc.sh steer --manager --asks`, never cropped below about 200,000 characters, `oc_steer.ARCHIVE_CAP`)
and names **every held, failed or still-large program**, each with its archived and remaining size and its cause,
or "cause unknown": a hold of any size, an exception, a cut that moved little (under a tenth, or under 1 MiB) while
4 MiB or more remains, or nothing to cut while large. It also carries missed slots, archive and seal failures and
seal warnings; only the ordinary quick-program age hold and a paused quick program's hold are silent. The notice has three sections:
**Needs a fix**, **Held on purpose** (including Keep, a full program Dan has paused, named *paused by Dan since …* with
Release his choice and no Seal offered, keeps or partial cuts caused only by an unreachable session host — which read
*retries at the next run*, while a large hold standing past a day still alerts — runs whose sweep just froze pages, and
ordinary window, pin or live-socket waits), and
**Waiting on Dan's word** (a full program whose plan reports no work days, no work in flight and no release).
The last two are not faults or repair orders. Unknown facts and mixed faulty evidence remain in Needs a fix;
the labels change no eligibility and authorize no release or seal. Fixes are hints, labelled *"This is a hint. It
might not be correct."* unless certain (a parse repair from `records_check` is re-parsed, so certain). The Manager
fixes under Dan's standing ruling [ap:G5MLJR] (any record, live or dead Conductor, or a fork-launched Opus 5.5
program; halt only when a fix is dangerous or ambiguous), for Needs a fix only. `daily/schedule/holds.json`
keeps exactly the programs held now, with the day each was first held (a large one held a day or more gets a
"held since" line). `oc.sh archive_daily --program "[ap:X]"` previews one program's reasons and holds. The next
daily run reads the same facts again.

**Do a program's records parse?** `oc.sh records_check "[ap:PROG]"` (read-only; `--note HANDLE` adds a note,
`--json`) checks YAML syntax on caller-named pages and root `program_interface` blocks (never judging or repairing
managed state), and prints every error with its note line, its cause and the exact repair as unique old → new
text for one targeted `node.edit`. A parser stops at its first error, so the check applies each known repair in
memory (an invalid `\` escape in double quotes, an apostrophe in single quotes) and parses again, listing every
line the same round must fix. A missing `program_interface` says **missing**, not "Records parse".
Exit 0 parses with an identity block, 1 missing or invalid records, 2 unreadable. The daily's parse holds use it.

Notices route directly through `engine.sqlite3` `Mail.send` (`job:oc-archive-daily`), so Room holds delivery truth with no `daily/schedule/notices/` side queue or `--ack` command. Do not reintroduce a check-in run.

**Workflowy text size.** Dedicated system timer `oc-wfsize.timer` (`19:15 UTC`, `oc-wfsize.service`, `pause`-class, literal `TimeoutStartSec=3600` / `TimeoutStopSec=3600`, `ExecStopPost= oc.sh engine stopped`, attested actor `job:oc-wfsize`) runs `oc.sh wfsize --scheduled` independently of `oc-archive-daily`. It imports `oc_archive.measure_cache`, resolves the daemon runtime via `nexus_adapter.runtime_path()` (`config/workflowy_pointers.toml` `[nexus] state_dir`), follows the coherence manifest's named base snapshot and records its timestamp and epoch; this text measurement never calls the daemon, refreshes the cache or replays the journal. Size is UTF-8 name plus note bytes, completed nodes included, not JSON record bytes. Each node belongs to its nearest program root strictly from `Room.programs(include_sealed=True, live=False)` matched by `anchor_ids.leading_ap` (zero `#prog-root` scraping), so nested programs are not counted twice. The first scheduled run silently establishes a baseline.
`oc.sh wfsize [--all] [--json] [--output PATH] [--runtime PATH]` is a read-only dry measurement printing a concise text summary (budget line, node counts, top 15 programs, top 10 nodes, top 5 Manager Session blocks; `--all` expands, `--json` emits the full JSON schema, `--output PATH` writes that JSON file); it never changes the live baseline, queries `dev_roots`, or sends a notice.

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

Notices deliver directly through `engine.sqlite3` `Mail.send` (`sender: job:oc-wfsize`, act-2 `notice`, `to: role:inbox`, key `wfsize:<kind>:<day>`, 190,000-character inline budget with an explicit local report pointer if rows overflow; zero `daily/schedule/notices/` sidecar files or `--ack` command). It is a size report, not a halt or a repair order. On measurement failure it records the error in `status.json`, notifies `role:inbox`, and exits non-zero so `ExecStopPost= oc.sh engine stopped` reports it.

Sharing the same read-only `Room` reader (`Store.reader()`), `run_nightly` also calls `retained_dev_root_lines` directly over keyset-paginated `Room.programs(lifecycle="sealed", include_sealed=True, live=False)`, `Room.marks(kind="keep", subject_prefix="program:")`, and indexed `Room.dev_roots(program=P, state="active")` (zero `oc_relay` subprocesses and zero recursive filesystem scans). Active development roots (`worktree`, `scratch`, `clone`) on sealed, unkept programs are recorded deterministically under `"retained_dev_roots"` and join the same `role:inbox` Mail notice with their path, program, kind, and creation time when present; open programs, `keep`-marked programs, and `state='removed'` roots stay quiet. A refused, malformed, or incomplete `Room` read adds an explicit `"Retained dev-roots report failed: ..."` line (never silently returning empty) and notifies while preserving a valid `status.json` reading; when measurement fails while `Room` remains readable, retained-root lines still attach to the failure notice. Neither check deletes a root or changes its lifetime, and `oc.sh relay artifacts` remains preserved independently for direct operator inspection. The silent baseline still suppresses existing node-size alerts while independent retained dev-root findings can report that night.

**Is archiving working?** `oc.sh archive_daily --status` (read-only; exit 1 on a problem) reports native systemd state for `oc-archive-daily.{timer,service}`, its next run, the last run's result, and what is held in the newest whole run (`daily-‹UTC›Z.json`), with real sizes or, when that receipt carries none, "size not recorded" (never 0.0 MiB); every program that needs a fix is named beneath it with its size and cause class. A dry run's would-cut is judged by what it would move. `oc.sh managers` prints the same
verdict as its `Archive:` line, so a dead or failed timer shows wherever a Manager looks. While it is switched off on purpose, a disabled timer is the expected reading and never permission to enable it. Pre-C7 config checks: `config/archive.toml` `[archive_sealed_after_days]` (`full = 1`, `quick = 2`, Desk D-922), `config/seat_roles.toml` `[check_in_s]."oc_usage_grok.refresh"` (`300`, Desk D-922), and `config/memory.json` (`claims_run_retention_days`, `note_record_retention_days` — null until Dan or the Manager sets chosen days). The `held since` lines come from `daily/schedule/holds.json`, written by the last scheduled run: lines that speak of a keep list or a state that does not parse date from the cut before the frozen state, which the current cut never reads, and are not to be repaired.

Hand runs still work. `--apply` takes the same cut lock; a competing apply exits 2 without changing anything.
`--export-only` processes pending cuts only. `--sealed-only` skips cuts and pending pieces; repeat `--program "[ap:X]"`
to select roots, or pass `--limit N` to bound seals and head exports. It was built and enabled by Dan's go in safe Workflowy archiving [ap:EYKTCP].

## Carry forward: archive old Manager Sessions

`bash scripts/oc.sh carry_forward --from ‹one old session Dock, or a container holding only old session Docks›
--to ‹the current primary's Dock›` prints one plan and writes nothing in Workflowy (one receipt,
`~/.local/state/opencode-companion/archive/carry/carry-‹UTC›Z-dry.json`). Every program root under `--from` goes on
one of two lists, with its session, its size and the reason:

- **moves forward** (into one container `📦 Carried forward from … (‹from uuid8›)` created inside `--to`; handles
  unchanged): a root that is not Finished, that owes Dan or the Manager anything but its seal, has a Keep mark or an
  owed quick follow-up, that Dan has paused (reason *paused since …*; a pause block Program Core cannot answer for
  counts as paused), whose sessions may be live (the seal's own quiescence check; "can't tell" counts as live),
  that a Residue line outside its 🧵 session-record lines points at or into, or that cannot be judged; plus every
  page such a Residue line points at, a tether the Board names, the external keep-list targets of the programs
  moving forward, and the newest `🔖 curated` checkpoint if it is in the block. `--forward "[ap:X]"` adds one.
- **archived with the block:** everything else, finished programs (done, only awaiting a seal) included, Board or
  not (marked `⚠️ ON THE BOARD`): they can be sealed from the Manager App afterwards, never resumed.

The plan opens with the **🚩 red flags** (Dan, Manager-Session-325): every program root of 4 MiB or more (the peek's
`tree:` size) that moves forward while the newest whole daily run held it, failed on it or cut little from it (the
daily's own still-large rule), or never planned it (a quick program is never cut), each with the daily's line and its
labelled hint. Each is a failure to archive the Manager looks into; the daily's notice names a full program again
every run while it stays large. The plan ends with the Residue and Board lines that will point at a moved or an
archived node, for the Manager. Each move row in the apply receipt keeps the root's clock from before the move.
The dry run exports the block once to a private folder it removes, calls no `freeze.verify` and contests nothing. Its plan is deterministic (no model: the same records give the same plan), but it rests on records, not on the frozen state: cards and status words, seals, Residue and the Board, Keep marks, the seal's quiescence check and, for the external write targets, each forward program's ConductorState `keep_writable.nodes` (`keep_targets`). A stale list moves the wrong pages or leaves a written one behind, and a page in the block that a program outside the block still writes is not seen unless Residue cites it or `--forward` names it. There is no range form: the command plans, exports and deletes exactly one subtree, and `--apply` honours only a dry run of that same `--from`, so one session Dock at a time or one container holding only session Docks is the check.
`--apply` needs a dry run of the same `--from` in the last 24 hours and stops if anything that dry run moved forward
would now be archived, or a root it never showed would be. It refuses within an hour before the daily's 19:00 UTC
slot and while it runs, while a Seal all is queued or running, and while the daily's cut lock
(`/tmp/oc_archive_cut.lock`) is held. With the timer disabled the slot never advances, so the slot refusal covers 18:00 UTC to midnight UTC every day. Then: the moves (each read live first; gone or already moved is normal), and,
under the block's programs' seal locks, one verified export installed as `ManagerLibrary\workflowy\manager-sessions-
NNN-MMM.json` (never replacing a file), the export checked again, one `system.cache.refresh`, a second export
compared with the first (an edit between export and delete stops the run and removes its file), then `node.delete`: a
block holding a frozen root only after `freeze.verify` answers equal, through `node.delete` with `verified_export`; with
no frozen root it deletes as before. A daemon that refuses `verified_export` deletes nothing, keeps the verified file and
stops with that reason (it is never retried without it). Then `system.archives.list` (the new file reads `dormant` until
the daemon's next refresh). A re-run after any stop finishes the job. Exit 0 planned or done, 1 stopped (said plainly;
nothing deleted unless it says so), 2 not now.

## Archive measure

`bash scripts/oc.sh archive measure` prints one 📏 line: cache/kinds, 24-hour refresh cycles, archives, disk watch and problems, then the result path.
Results: `measure_dir` (default `~/.local/state/opencode-companion/archive/measure`), `measure-YYYYMMDDTHHMMSS.ffffffZ.json`; if an absolute path would overflow the 600-byte line, its printed name is relative to `measure_dir`.
Only these results are retained: newest `max(1, measure_keep)` (default 30), always this run; matching owned temporaries older than one hour are removed after publication.
Sources are read-only: no refresh, host/network call, trim, checkpoint or VACUUM; SQLite may create its own `-shm` read index and empty `-wal` (never removed here).
Missing or corrupt sources remain explicit statuses/nulls; exit 0 means JSON published and read back, not every source measured. No target verdict is printed.
Schema `oc-archive-measure` v1; methods `cache.v1`, `downloads.v1`, `archive.v1`, `watch.v2`, `trimming.v1`: contract [ap:MZD2GT] rev 4 §6.1.
Downloads time whole coordinator refresh cycles (including joins/waits/publication), not standalone HTTP downloads; log times use the process local zone recorded in JSON.
The watch reports 21 locations/subsets without cleaning any; tool-results is already included in Claude projects and is not added twice.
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
`usage_db sample` records one snapshot, including explicitly estimated ledger windows for
any pool still on a ledger account (Open Design's month today; Go and Command Code read real meters). `oc.sh posture` bands those separate pools by the same
worst-window rule as provider meters; their source data age and estimate labels stay visible.
Posture treats a meter older than 15 minutes, or one reporting a failed or stale status, as unknown:
it contributes no usage, room or burn. A family's bands use only its fresh logins, and read unknown when
none is fresh. Stale login rows remain visible with their age; helper starts rank unknown after measured room,
not as an invented cold pool. Annual Claude observations retain their shorter freshness limit.
`usage_db query --file PATH` runs
SQL against the independent ledger. It makes no model calls or runtime changes.
`usage_db speed` reports effective tokens a second (output plus reasoning over
stream time after first output) by provider, model, thinking level and context
band, with waits to first output, `--by-hour` Eastern-time blocks and `--running`
last-hour seats flagged against their model's own window median.
`usage_db pace [--aim 85]` prints each window's line, burn (1/6/24 h, reset-aware),
projection at the reset, state (cold/on_line/hot/dry) and peak clock — the same
pace every window of `oc.sh usage` carries, with an own-calls estimate for a
stale meter and OpenRouter's dollars a day.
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

A frontier seat (`wallclock_optimizers` ladder [ap:UM3CSW]: Sol 6.1 or Opus 5.5 at xhigh/max, then Neon xhigh behind
the H2 start gate, by room) started in **clock mode** (default), **Tower mode** (`--mode tower`), or **side-channel
veto mode** (`--mode veto --note-file F`). For the veto, Tower, right-of-refusal and remediation doctrine, read its
live owners rather than restating them here: veto seat [ap:QBVKQP], Tower [ap:3OYGGK], right of refusal [ap:6EKDRI] §4.0,
and optimizer/remediation manual [ap:3XGMY1] §6. Code: `scripts/oc_optimizer.py`.

`oc.sh optimizer resume "[ap:ROOT]" --session ID --mode tower|veto [--socket "[ap:PARENT]"] [--note-file F]`
continues an open Tower or veto session in that program with its expected row. It writes the new socket with the
same `compose_prompt` a start uses, so the architecture paragraph and `SkyView:` line come from code, then sends
the socket through Core Mail with steering delivery. A close-requested session refuses; start a fresh seat.
For both start and resume, `--socket "[ap:PARENT]"` is required when Room.program has no recorded `notes_ap`;
otherwise that recorded pointer supplies the parent. Supply an actual permitted parent, never an inferred one.

`background_seat_policy` enforces Dan's standing/background Neon exclusion independently of posture and editable or
cached ladders for the inbox, allocator, watch, memory seats other than the Desk (declaratively admitted via
`config/allocator-providers.json` `background_work`), automatic Desk report writers, engine daily pass,
boom finder, sealed writers and background/tool-mode helpers; other model families remain subject only to their existing rules.
Boom gatherers and boom answerers (`MGR_TOOL.boom`, `oc_view.research`, `oc_view.answer`) and wall-clock optimizers,
Towers and the scheduled once-over (`ANALYST.wallclock`, `ANALYST.tower`) are allowed on Neon again (Dan, 2026-12-11;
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

- `start "[ap:ROOT]" [--mode clock|tower|veto] [--socket "[ap:PARENT]"] [--note-file F] [--agent A] [--dry-run]`: in `clock` mode (default), refuses
  while a clock pass runs (exit 2); builds the digest; picks the first open rung (not closed by the program's allocator
  line, not at its wall; exit 3 when none); writes the socket `⚡ QUICK · WALL-CLOCK OPTIMIZER · since HH:MM UTC · ‹agent›`
  (#prog-recon, beneath `📁 Working notes` or the root) with its prompt; starts
  `oc_seat.sh quick … --row ANALYST.wallclock --no-wait` (wakes travel through Mail/Room). With `--mode tower`, picks from
  the same frontier ladder (exit 3 when no rung is open) without blocking on a running clock pass, builds no telemetry
  digest, writes `⚡ QUICK · THE TOWER · WALL-CLOCK OPTIMIZER · HH:MM UTC · ‹agent›` (#prog-recon) with a Tower
  clearance prompt (one combined flight by default, or optional takeoff/landing), records only `tower_history` in the program state file (leaving clock-mode `last_start`,
  `last_done`, `skip`, `reminders`, hot list and `done` untouched), and returns the started session and ring id.
- `done "[ap:ROOT]" --hot-list "[ap:H]" --next 1h–12h|none`, `skip "[ap:ROOT]" --until UTC|duration|done --why-file F`
  (`--clear`), `release "[ap:ROOT]" --session ID --why-file F`, `status ["[ap:ROOT]"] [--json]`: the pass state, one
  JSON per program in `~/.local/state/opencode-companion/optimizer/programs/`; with no `done` on record, `status` reads
  the program's newest session stamped `ANALYST.wallclock`. A pass is running while its session, stamped or recorded by
  `start` in that file, reads busy or waiting now (a native pass: while its host socket is unreleased), unless it is
  released: a native pass whose host knows its owner gone and which never reached SessionStart, or one named by
  `release`, the operator's word (recorded even when the host reads it owned, and said so; `status` names it with its
  time and reason). A program done, halted or sealed in `Room.program` / its 📇 card reads `finished`, never due.
  A program Program Core reads `paused` is never reported due or reminded: its stored schedule, skip and reminder
  records stay untouched, and the same schedule is used again when Core reads it unpaused.
- `digest "[ap:ROOT]" [--since/--until ISO]`: the one file a pass reads first (the critical path, test-side model time,
  test runs, transitions, what several sessions read or ran again), in `…/optimizer/‹program›/‹stamp›/`, over every
  session of the program (Program Core's members, with their helpers) on OpenCode, Claude and Neon (Antigravity: timed
  from the host's own hook records). A primary
  worker has no parent seat, is not on a SUPPORT socket, and has an IMPL row, or a RESEARCH, PROSE or unknown row on a
  leg or unit RESULT socket (classified from the current Workflowy cache title and tags when resolved, falling back to
  telemetry's socket title); each session row says why.
- `sweep [--dry-run] [--no-fleet]`: the doorbell, `oc-optimizer.timer` every 30 minutes (`--no-fleet` switches the once-over off; the installed unit runs it). A running program (never one finished by its own record) with a live Conductor,
  work in the last 30 minutes, no pass running, no skip and no allocator pause gets one steer labelled `Wall-clock
  doorbell writes:` once its pass is 30 minutes overdue, one per two-hour period; after two unanswered reminders, one
  notice to the inbox, then silence until a pass, a skip or a new due. It starts nothing inside a program and does
  nothing while the tripwire's halt stands.
- `fleet [--dry-run]`: the once-over across programs, started by the sweep every six hours while two or more programs are
  active: one fresh frontier seat chosen by room on the `wallclock_optimizers` ladder (as a program's pass is; it
  waits when no rung is open), started through `oc_seat.sh quick --row ANALYST.wallclock` with no program. Its socket
  (its doctrine `agents/memory/fleet-optimizer.md`, then its brief) goes in the current primary Manager Session Dock;
  its run folder is `…/optimizer/fleet/FO-‹stamp›/` (`run.json`, `brief.md`, its `report.md`). It tells the inbox only
  when something is worth acting on.
- `install [--dry-run]`: writes `scripts/systemd/oc-optimizer.{service,timer}` into `/etc/systemd/system` (sudo -n) and
  enables the timer, as `oc.sh engine install` does. A new standing job: only on the Manager's or the Desk's word. The
  engine's minute check watches it (`oc_engine.JOBS`) and raises `UNINSTALLED` after five minutes if its unit is absent.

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
ceiling proof. Install agents/config through `restart_oc_server.sh --activate`; a warm restart keeps workers running.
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
