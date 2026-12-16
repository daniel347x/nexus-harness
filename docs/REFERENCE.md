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
| `scripts/` | The **Manager CLI** (`oc_*.py`, all on `oc_client.py`, the one client of the OpenCode server API): the boom `oc_view`, `oc_steer` (a program's Conductor or worker; `--manager NNN[-x]` another Manager session, under the steering rules; bare `--manager` the Manager on duty: the inbox agent while it covers (`oc_inbox_agent`, below), else the current primary directly; `--manager inbox` the inbox agent itself; `--manager primary` the current primary itself, never the inbox agent (how the watch and the inbox agent's batches reach it; the allocator's notices go to the inbox agent while it covers); every message labelled with its true sender, and `rules` only for a ruling: `Dan rules:` relays Dan's ruling, `Manager-Session-NNN writes:` / `rules, under [ap:X]:` is the Manager's own, `Conductor -NNN of [ap:P] writes:` / `rules:`, `worker on [ap:S] writes:`, a session whose own record cannot be read `session ‹id› writes:`; `writes` (`--asks`, alias `--writes`) assumes nothing about the message, and every parse also reads the older `asks`; any non-Manager may message a Manager, never with `--rules`, at most 1,500 characters, always recorded (a worker, lead seat or helper under its own socket, a Conductor in its program's 📁 Working notes); Dan's own words (`Dan rules:` / `Dan writes:`) and Manager steers into a program's Conductor or worker are recorded with or without `--record`: a primary or sub-session Manager's own words, delegated rulings and adds below Dan's words, and its fork/forklift relays; the report door's list still includes only Dan's words), `oc_managers` (`oc.sh managers`: the current Manager, the open and closed sub-sessions and their conversations, whom programs ask (`Programs ask:`), which sub-session runs the watch (`Watch:`; several: the most recent, the others told to stand down), whom the caller may steer), `oc_ask` (`oc.sh ask ‹id | socket | program›`: one question to any agent, never into a turn in progress: a target mid-turn is refused before anything is sent (exit 4, with the same command plus `--when-idle 300` ready to run, its Conductor's relay and its history), `--when-idle SECONDS` waits for its turn to close, and one only waiting on background tasks is askable (OpenCode takes it queued, `delivery: "queue"`, under its own `msg_` id; Claude through the host's only-if-idle Send, `priority: "later"`, where its health has `send_only_if_idle`, else the same check client-side); at the target's handoff context line one ⚠️ line, past its land-by line a refusal unless `--force-context`; the answer printed whole: every assistant message of the turn the question opened (a tool result or notification inside it is a step, not its end), labelled `*assistant message 0*` … `*assistant message final*`, naming the copy it read; `--check-answer` lets a small sealed model (`--check-model`, default `claude-haiku-5-5:xhigh`) take a finished answer from a turn still open, looking every five minutes; one `📨 sent` line the moment it is sent, with the target, state and receipt id; the 💬 Q&A written at send, marked as waiting, and filled in by whoever collects the answer: an asker from outside the program it asks files it in that program (the target's socket, else its Working notes) with one pointer line in its own socket or result (*Manager forks and forklifts*); otherwise under the asker's socket, a fork's own Result (when its launch made one), the target's socket or the program's Working notes, else the asking Manager's own `Manager-Session-NNN` Dock (never the Manager Sessions root; nothing if that Dock is uncertain), with a one-line `💬 Q&A pointer` there when a Manager's Q&A lands inside a program; a conversation whose live copy is gone is refused before sending, and `--wait-on` re-reads from History by the native question id; from a worker: its own Conductor (`oc.sh ask "[ap:P]" --max 540 --when-idle 300`), labelled `Question from worker on [ap:S] (not Dan)`, the 💬 Q&A under the asker's socket), `oc_launch`, `oc_preflight`, `oc_peek` (a conversation's messages: live first, then History's reduced copy, `--original` for the verified full original), `oc_seal`, `oc_pause` (`oc.sh pause`: Dan's ⏸ Pause and ▶ Unpause; *Paused programs*, below), `oc_session` (sub-sessions; `sub --watch` starts the watch, the hourly liveness and quota loop, its page tagged `#mgr-watch`; `close` drops the tags), `oc_sessions`, `oc_shelves`, `oc_card` (the one Purpose/Result/Owed door), `oc_html` (`oc.sh html open | land`, an HTML report's one door; *HTML reports*, below), `oc_starred` (the favorite-card groups and Keep/Clear), `relay` (the opt-in series relay; [commands and forms](relay.md)), and `oc_quick` (a QUICK PROGRAM in one command: root, card, job, worker and Conductor; no Board row). The **seat machinery** (`oc_seat` on `oc_pack`, `oc_measure`) and the conductor's WSL wrappers (`oc_seat.sh`, `oc_self_resume.sh`, `oc_map_refresh.sh`). The **restart and upgrade scripts** (`restart_oc_server.sh` → `opencode_server.py`, `oc_upgrade.sh`). Live checks: `oc_cache_check.py` (the ChatGPT plan's prompt cache hits through OpenCode, in a session and on a fork's first turn) and `oc_mcp_silence_test.py` (a long, silent MCP call survives). The tests (`test_*.py`). |
| `proxy/` | The **payload proxy** in front of API-key providers (Anthropic, OpenRouter, Moonshot; xAI goes direct, on Dan's Grok subscription OAuth) and the ChatGPT plan's installed OpenAI route: unchanged cache/effort handling, pre-byte 429/5xx backoff and request log. Its sole response relay publishes exact ending facts immediately; `stream_observation.py` parses already-forwarded bytes and writes Responses usage off-path. |
| `plugins/` | **OpenCode plugins:** the tool-output guard (`tool-output-stub.ts`: guards foreground tool results via `execute.after` and oversized background shell completions via `session.context`/`compaction`/`generate` at 51,200 bytes, saving full bytes under `tool-output` and replacing them with a stub carrying path, SHA-256, final state, exit status, command and a tail/head sample while failing open), `context_status` (`context-status.ts`: measured occupancy, advisory targets and the current UTC/New York clock), the MCP fetch timeout and [Workflowy invocation identity](workflowy-invocation.md) (`mcp-fetch-timeout.ts`: per-call keys and the not-sent retry; retained-receipt recovery only before OpenCode 2.2), the metadata-only OpenAI observer (`openai-usage-tap.ts`: request stamps and scoped public-native scalar events, no HTTP-body hook), the billing-identity recorder (`billing-identity.ts`: the credential ID active for each `openai`/`xai`/`opencode-go`/`openrouter` request, for the [usage database](usage-db.md)'s accounts), the Anthropic proxy role header (`anthropic-cache-role.ts`: stamps `x-oc-agent` on local-proxy Anthropic requests so `oc_payload_proxy` selects Manager/Conductor cache TTL from typed agent identity instead of prompt text), and the optional [Workflowy run-on safeguard](runon-safeguard.md) (`runon-safeguard.ts`: Manager alerts and live-qualified sparse DeepSeek cleanup on; repairs commit to the existing invocation payload, spaces only and fail open). |
| `agents/` | **The cast** (`agents/agent/*.md`, each with `model: provider/model#variant`; the workers are `mode: subagent` and deny only native dispatch, code mode, questions and skills), **the Manager** (`agents/agent/manager.md`, `mode: primary`: its body is the whole Manager system prompt, the default agent in the `manager-sessions` project), and `AGENTS.md`, the worker instructions, installed to `~/AGENTS.md` so it reaches every session in the home folder and never the Manager. File editing and web search/fetch are allowed for every role. |
| `config/` | `opencode.json`, the master config. |
| `packages/` | `seatbases.json` (seat-base handle → parked session id) and manifests. |
| `chrome-extension/` | Home for the Chrome extension for the OpenCode web view (README only so far). |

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
- **Strands:** a config reload or an OpenCode restart ends background shells (a Conductor's `oc_seat wait`, a test
  run) without waking their idle owners. `bash scripts/oc.sh strands` lists them (read-only); `--wake` notifies each
  owner once; `restart_oc_server.sh` sweeps after every reload and restart, and `--install` adds the every-2-minute
  timer (`--status`). Why and how: `docs/server-lifecycle.md` § Background shells across reloads and restarts.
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
  Existing file-only inputs keep their names (`oc.sh ask --file`, `oc.sh steer --file`, `oc.sh inbox_agent reply|rule --file`,
  `oc.sh seal --account`, `oc.sh html --brief-file`, `oc.sh claude --prompt-file`, `oc.sh view --hint-file`).
  Exactly two named exceptions stay inline: the Manager self-fork's `seat quick --fork-self --title` and the
  Conductor's `seat fork --self --note`. Keep them short and one line, in single quotes; write an apostrophe as
  `'\''`, for example `--title 'Dan'\''s $58'`. They have no file or heredoc form: the unchanged caller proofs
  compare the literal shell words with received argv and refuse if Bash expanded them. This is Desk-031's
  decision under [ap:9CZAZP], ruling [ap:X0ML97], not Dan's direct ruling.

  ```bash
  # A holds Dan's words, written first; the Purpose comes on stdin, so it is the one stdin source
  oc.sh quick --parent "[ap:SESS]" --title "Seat cost check" --job job.md --route scouted --row CODE --authority-file A --purpose-file - <<'EOF'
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
  calls keep legacy raw keys). `bash scripts/oc.sh subscriptions snapshot [--provider P] [--refresh-only] [--all]`
  prints a concise, actionable JSON view of enabled accounts (`--all` includes disabled accounts). A focused read uses
  `--account P:LABEL`, or `--provider P --account LABEL`, and adds `subscription`; a bare `--account LABEL` still
  means Claude. The private `~/.config/opencode-companion/subscriptions.json` holds labels, order, settings and
  credential references only; `oc.sh subscriptions list` and `check` inspect it without reading quota.
- **Seat allocation fit:** `bash scripts/oc.sh allocator solve --file problem.json [--scenarios 3] [--node-limit N] [--time-limit 20] [--out FILE]` fits one `seat-allocation-problem/1` file deterministically and answers `solved` (balanced, fastest, thrifty), `no_solution` (what is short, the relaxations that close it) or `too_complex` (the best fit so far, what to fix); exit 0 / 3 / 4, 2 for a malformed file. Format and algorithm: design page 2 [ap:F2VZM6].
- **Seat allocation pools:** `bash scripts/oc.sh allocator pools [--horizon 24] [--merge STANDING.json] [--out FILE]` writes the pools-and-rates half of a problem from `oc.sh usage --json`, `usage_db rates --json --detail` (bands blended by seat hours, Conductors since the preload rewrite) and `view --running --json` (each pool's `tail_per_hour`); `--merge` keeps the agent's programs, couplings, weights, `current`, pool policy (`budget`, `max_seats`, `monthly_price`) and hand rates where nothing was measured. It sends and switches nothing; exit 0, or 2 when the meters or rates are unreadable.
- **Seat allocation check:** `bash scripts/oc.sh allocator check --allocation FILE [--json] [--window 1]` re-projects the allocation in force (FILE's `current`, applying from `current.applies_from`) against fresh meters, rates and running sessions with no model call: one line per pool (cold, on line, hot, dry), per program (as allocated, or the off-allocation session) and per clock event in the next hour (peak, reset, banked reset expiring); exit 0 nothing to do, 10 look (the reasons on stdout), 2 inputs unreadable.
- **Kimi Code and z.ai:** the plain output includes Kimi's five-hour/monthly windows and z.ai's five-hour/weekly
  credit windows, read with the account's saved OpenCode credential in memory. Focus one with `--provider kimi`
  or `--provider zai`; the raw `kimi` and `zai` JSON keys remain beside the normalized snapshot.
- **Grok subscription quota:** the plain output shows the account-wide weekly pool, or focus it with `--provider grok`.
  The meter uses whole points, rounded up, and resets at the billing period end; above 100% it reads 100 used / 0 left
  with an exhaustion note. At 100% Grok refuses (overage off); no overage balance is shown. The reader uses the saved
  xAI subscription OAuth, not the metered API key. When that key is active, the sole subscription is still readable and
  marked inactive. Expired or rejected tokens show an auth-needed or stale reading while the meter wake makes one tiny
  Grok call through OpenCode, which renews its own OAuth (`oc.sh usage --wake grok` by hand); the reader itself never
  refreshes, rotates or activates a credential. This replaces the scratch
  `grok-sub/grok_check.py billing` reader.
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

Every start stamps the codebook row the session fills. The codes are `scripts/oc_stamp.py` `ROWS`, the one list
(`oc.sh stamp --rows` prints it, by family; contract [ap:CLOD2S] §1b). The row is the launcher's default (a pre-pass
`PREPASS.base`, a helper `HELPER.<its parent's row>`, a fork with the `--forklift` hint `FORKLIFT.seed_launch`, a Conductor `CONDUCTOR`),
else the socket's declared role (implementer → `IMPL.primary` …), else none. `--row CODE` on `oc_seat quick |
dispatch | fork`, `quick --fork-self` and `oc_quick` overrides it (e.g. `--row RESEARCH.measure`); on `oc_seat
resume` it stamps the follow-up's own row. An unknown or reader-only code is refused before anything starts, with
every option. The Manager's launch forms require it: `oc_quick` (recorded as `policy.row`, which the Conductor passes
to the workers it starts), `quick --fork-self` with or without `--forklift`, and a quick seat with no `--program`,
`--parent-seat` or `--helper`; elsewhere a missing row keeps its default. Program Core reads a session's `role` from
its flat launch-stamp `row` first, else typed `seat_role`, across OpenCode, Claude and Antigravity (`oc.sh meta session
‹id›`).

## The line a seat serves (`--line`)

Every start with a socket stamps the line its work is on (the legs of one piece of work, in sequence): `--line-file F`
(or `--line` for a short line) on `oc_seat quick | dispatch | fork --base` and `resume`, else the line its socket's title
names at that moment (the words before `· Leg N`), else none. It is written with the session's other relationships through one vocabulary,
`scripts/engine/meta/vocab.py` (OpenCode metadata and Claude labels alike), and on the first message's send stamp; a
follow-up's send stamp names its own socket's line. Meta answers a session's line from the stamp first, then its socket's
title (`oc.sh meta session ‹id›`). A Manager's fork, a Conductor and its forks have no socket and stamp no line.

## Read once, independent seat jobs

Use a real tool-reading pre-pass on the model that will do the jobs (OpenCode `ses_…` or native Claude `cc-…`):

```bash
bash scripts/oc_seat.sh dispatch --agent sol61-xhigh --lead --pre-pass \
  --model openai/gpt-6.1-sol-fast#xhigh --socket '[ap:READING]' --program '[ap:PROG]' --no-wait
bash scripts/oc_seat.sh wait RETURNED_BASE_ID --max 540
bash scripts/oc_seat.sh fork --base RETURNED_BASE_ID --socket '[ap:JOB1]' --no-wait
bash scripts/oc_seat.sh fork --base RETURNED_BASE_ID --socket '[ap:JOB2]' --variant high --no-wait
bash scripts/oc_seat.sh resume RETURNED_BASE_ID --extend --socket '[ap:MORE_READING]' --no-wait
```

Copy every returned id. The reading socket assigns background reading and a stop, not author work. Fork the
**completed base directly for each independent job**, never the previous author. Each job has its own authoritative
socket; the inherited conversation, including settled tool results, is already-read background, not permission to
continue the base's task or write its socket. A job's socket may still require current/additional reads.
`--extend` deliberately adds reading to the **same base**, preserving its original socket. Wait for that extension
before another fork: later forks inherit it; earlier jobs do not change. Manifest-built `sb-…` snapshots/helpers
remain a separate path. One pre-pass serves one model; a fork may change thinking level before its first prompt.

Native Claude forks keep their base's login and monthly/annual credential route through the existing
parent-affinity rule, not the allocator's new-work default. Fresh work keeps that default. After a warm host
restart for health `seat_fork_login`, commission `oc.sh base_warm install` once: future native pre-passes and
sources actually forked by seats/Conductors get a fixed tiny idle-only call after 50 quiet minutes, until owner
release, program done/halted/sealed, or eight hours since real fork use. `base_warm release cc-UUID` stays off
until explicit `arm`; `status`, `arm --max-age SECONDS` and `off` provide the controls. Installation enrolls no old
sessions. OpenCode warming stays off. Full operation: `claude-headless-host.md`, *Owned fork-base warmth*.

`wait` and `info` show the same first **NEW model call** account (tools allowed), against the last completed call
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

- **OpenCode seat bases (`create`, `fork --base sb-…`, `list`):** `oc.sh seat create` renders the one fenced block
  under `## Manifest` on the conductor's seat-base node (`oc_pack.parse_manifest`: `map [ap:…]` required, optional
  `skyview [ap:…]`, then `note | ap | file | dock | estate | symbol | render | text` in reading order; never a worker
  clause), sends it as the only message to a parked top-level OpenCode session (`kind=warm`; the model answers `ACK`)
  and maps its handle `sb-…` (a hash of the exact snapshot bytes plus `agent|model|variant`) in
  `packages/seatbases.json` (metadata: `role`, `agent`, `model`, `variant`, `program`, `maps`, `skyview`, `seat_base`,
  `conductor_sid/_n`; [ap:MCC7MG], [ap:QBMHEQ]). A byte-identical `create` reuses a live parked session; an unknown or
  gone handle stops loudly (`create` again). Nothing is kept warm and provider retention is not promised; a MISS never
  blocks a job or removes inherited reading. `fork --base sb-… --socket "[ap:S]"` forks the parked top-level session
  (keeping the prompt-cache key shared with its source; metadata `kind=seat|helper`, `warm_sid`, `socket`,
  `parent_seat`) and sends the one worker line (read the Primary Worker Clause, then your socket). A base parked on an
  earlier day misses on its first fork (OpenCode's system prompt carries the date): `fork` warns and `list` marks it
  stale.
- **Thinking level (`--variant`):** part of a session's model (`{providerID, id, variant}`). `create` stamps
  `--variant` (else the agent file's `#variant`) on the base; every fork copies it and `resume` keeps it
  (`fork --variant` / `resume --variant` switch it on that one session, which may miss the cache). Dispatched workers
  run at their agent file's level unless `dispatch --variant`.
- **Follow-ups (`resume`):** `resume SID --socket "[ap:S]"` sends a follow-up to an idle seat in the same session,
  naming `[ap:BQP053]` and the socket, and prints only the follow-up's turns. Context is checked first
  (`--check-only` exits `0` ok · `3` at/past `--land-by`: fork a fresh seat instead; `--force` overrides;
  `--window`/`--land-by` override on OpenCode and refuse on Claude, where the host owns the target).
  `resume cc-… --model anthropic/M [--variant V]` switches the same Claude conversation (history kept) before sending:
  it checks host `seat_settings_switch` support and context fit against the new model's measured window, applies
  `set_model`/`apply_effort` and verifies native readback (else nothing is sent; expect one prompt-cache miss on the
  first call after a model switch; OpenCode `--model` is not implemented).
- **First-input idempotency & live model preflight (OpenCode):** `quick` picks and records a session's id and first
  message id before creating anything (`record_first_input`), so an interrupted start finishes the same session and
  first message via `finish_first_input` instead of repeating. On OpenCode, `/api/model` can return HTTP 200 with an
  empty or partly populated catalog while a cold location's plugins activate: `oc_seat` retries inconclusive reads and
  model-policy mismatches with backoff, warns with the reason if still inconclusive (never "not enabled") while keeping
  the requested model and thinking pinned without falling back to a default model, and still refuses explicit
  disabled/unsupported/non-priority responses after rechecking.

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

## Conductor bookkeeping: `step` and `handoff`

- `oc.sh step PAGE [--max SECONDS] [--dry-run] [--json]` carries the Conductor's
  one authored return page through checked socket/state/account/card projections,
  the supplied start and its existing wait. Run it in a background shell with a
  covering timeout: seat `--max 3000` / 3600000 ms, relay `--max 6900` / 7200000 ms.
  A program that has adopted the return loop (its own `return_loop: adopted` and
  Switchboard stage 2) runs it in the foreground instead: it returns once the
  Switchboard holds every wait (`Wait owner: Switchboard`), and keeps the
  caller-owned wait above when that custody is not acknowledged
  ([conductor-return-loop.md](conductor-return-loop.md)).
- `oc.sh handoff PROGRAM --file ABSOLUTE_PATH [--dry-run] [--json]` carries the
  small session-facts file through log/tidy, Report/registry, HTML-link-before-freeze,
  existing self-resume (hand-over only) and card. Execution is the default;
  dry run has no domain effects. A nonzero self-resume is not proof of no successor.

Forms, HOME, explicit per-job carry, receipts/recovery, observation output and
measuring-only sizes: [conductor-bookkeeping.md](conductor-bookkeeping.md).
Completed passes freeze only their final receipt when its block equals `journal.summary()`; stale receipts are logged and left writable, finished repeats replay the stored final journal receipt without loading input or writing to Workflowy, and return pages and their human children stay writable.
The commands carry decisions, never make them; no running program adopts them
merely because the scripts or Toolkit wording changed.

## Conductor session registry

A program root's `program_interface.sessions` holds only live rows and launch reservations.
Closed rows stay whole in an untagged child fixture written in parts (MasterSpec §9.1):
`sessions_archive` names the open part, and each later part names every earlier one.
A part that a write would take past 64 KiB (`PART_BYTES`) is closed: frozen, never written
again, and free to leave Workflowy with a cut, after which it is still read by its handle.
The open part is never frozen, so no cut moves it. `sessions_archive_version` invalidates
readers' process-local history cache. The shared `oc_registry` reader joins the root and every
part in numeric order for numbering, liveness checks, sealing and every historical boom view;
a part it cannot read is an error, never a shorter registry. Live note text is never expanded
by a parser or written back with historical rows.
The companion's shared `node.read` splitter removes recognized leading archive and elision
banners before separating name and note; raw replies retain the daemon's disclosures.
Archive status remains explicit in seal and account/story projections.

`oc.sh launch` compacts old closed rows before ignition; `--self-resume` closes and moves the
predecessor after binding its successor. `oc.sh seal` closes every remaining row after the
seal lands. Other Conductor stops use `oc.sh registry close "[ap:ROOT]" --number N`
(`--report "[ap:REPORT]"` also links the report). A same-session reattach uses
`registry activate "[ap:ROOT]" --number N`; it allocates no new number.
Manual startup uses `registry register "[ap:ROOT]" --authority-file A [--session-id SID]`
with known `--model` and `--variant`; an unknown identity stays unknown, not a reservation.
`registry read "[ap:ROOT]"` prints metadata and one copy of live plus newest 5 closed rows (`--all` includes every closed row; `--number N` returns one session; `--live` reads only root rows).
`registry compact "[ap:ROOT]"` migrates already-closed rows; run it only when its Conductor
is quiet and no registry write is in progress. Copy/readback precedes root removal, so an
interrupted move is completed by repeating that registry operation, never by launching again.

## Steering: `oc.sh steer`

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
  words under `Manager-Session-‹yours› adds (its reading, not Dan's):`. `--asks` (alias `--writes`) sends a non-ruling
  message labelled as the sender's (`Manager-Session-‹yours› writes:`, `Conductor -NNN of [ap:P] writes:`,
  `worker on [ap:S] writes:`). `--note` with `--note-id ID` records a quiet note in `📁 Working notes` and queues it
  for the Conductor's next real wake without sending now (a retry with the same `--note-id` reuses the record and line;
  Dan's words, rulings, and relayed questions still go at once). Fixed script identities: `--allocator` (`Seat allocator`,
  never `--rules`), `--tripwire` (`Sentinel tripwire`, `--manager --asks` to the current primary only, up to 8,000
  chars), and `--desk NNN` (`Desk-NNN`, `--rules` only with `--under DESK_PERMISSION` to a program, `--asks` to a
  program or `--manager primary` up to 64,000 chars for whole stamped rulings; never Dan's). `--session NNN[-x]` sets a
  Manager's stamp (else `scripts/.oc_config.json → manager_session`, else prompt; `--remember` writes it to
  `scripts/.oc_config.json`; a session known not to be a Manager is labelled as itself and its `--session` is ignored
  for a program or refused for a Manager).
- **Recording & worker steers:** `--record` captures the steer as `📨 Steer · …` (`#prog-steer--expand`) in the
  program's `📁 Working notes` else root (worker steer: under `--socket`, else ConductorState `in_flight`, else root;
  Manager steer: in the target session's Dock; non-Manager to Manager: always recorded — worker, lead seat or helper
  under its own socket, Conductor in Working notes else root). Dan's own words (`Dan rules:` / `Dan writes:`) and
  Manager steers into a program (primary, sub-session, fork/forklift; own words, delegated rulings and adds below Dan's
  words) are recorded with or without `--record`; the report door still gathers only Dan's words. For worker steers,
  `--force` sends even if the worker is idle (normally refused because nobody awaits an idle worker), and
  `--no-reminder` omits the one-line `steers_received` reminder appended to the message.
- **Delivery, queueing, switches & dry run:** default steers at the next step boundary; `--queue` delivers only after
  the current turn ends (on a mid-turn Claude target, watches locally up to `--max` seconds, default 3000: exit 2 still
  mid-turn nothing sent, exit 5 host unavailable at deadline nothing sent; a worker also needs `--force`).
  `--deliver-wait` sets the Claude delivery/acknowledgement observation window (default 120 s; still queued or
  unacknowledged exits 0 with the receipt id, never resent) or OpenCode's observation window (default 4 s check within
  a 60 s wall-clock cap). On Claude targets, `--model anthropic/M[#level]` and `--variant {low,medium,high,xhigh,max}`
  switch the same conversation's model/thinking first, verified by readback (needs its turn closed, else `--queue`;
  not implemented for OpenCode). `--dry-run` prints resolved session, status, and exact message without sending.
  Optional allocator overlay flags (`--queue-class`, `--queue-care[-file]`, `--queue-note[-file]`,
  `--queue-hold[-file]`, `--keep-hold`): see *The allocator overlay* below.

## The boom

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
An idle OpenCode session with its own running shell is `bg-wait`, like Claude background waits: it counts as
live in NOW, `--running` and their JSON/detail views, not as idle or stuck after the ten-minute quiet grace.
One bounded shell-registry read covers only loaded directories, never booting evicted folders; unreadable
coverage is a note and UNKNOWN, not evidence of idle or live. Card verdicts and the quiet-grace rule are unchanged. `--records`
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
writer (default `claude-opus-5-5:high`, an unsuffixed model retains medium; refused beside a question).
During a Claude crunch, `sealed_models` in `config/claude-crunch.json` can choose
other writers: the first crunch chose ordinary `openai/gpt-6.1-sol` for the standing writer and selector at xhigh and
the ask checker at high. That crunch ended and its file was retired on 2026-12-13 (`8cd82b088`), so the Claude
choices and print route apply. Explicit flags and their environment overrides still
win. `sealed_opencode: true` enables only OpenCode's public
`experimental.generate.text` stopgap: one stateless combined prompt, explicit
model and effort, no tools, MCP or session history. Its reply has no usage,
resolved-model echo or native receipt id; records identify the requested route,
not a captured account. A client timeout or closed page does not prove server
cancellation. No automatic retry or Claude fallback is added by the harness.
Setting `sealed_opencode` to `false`, or removing those settings, restores the
existing Claude choices and print route.

`--research-agent AGENT` or `OC_VIEW_RESEARCH_AGENT` selects the gatherer for standing-account builds over the
budget and for every question (the `boom_gatherers` ladder, initially Grok 4.7 xhigh, then GLM 5.4 max;
while `engine.sqlite3` holds an enabled `crunch_overlay:boom` ladder, its rungs replace the page's for the boom: Dan's
Claude-less days, set or removed with `oc.sh room allocator ladders --scope crunch_overlay:boom`, `scripts/claude_crunch.py`;
the crunch file's old `seat_ladders` key is retired and ignored);
an unknown name warns and uses
the next default, and never refuses. **`--no-chinese`** (or
`OC_VIEW_NO_CHINESE=1`) runs no Chinese-provider model anywhere in the build (the gatherer below); it is automatic
for company-facing programs (`NO_CHINESE_PROGRAMS` in `oc_view_research.py`, e.g. `rule:no_chinese`),
whoever starts the boom. The writer and the question selector are Claude-only either way (the sealed writer
accepts only `claude-…` ids). A running or expanded program's Conductors are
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

**Finding a program: `oc.sh view --find "QUESTION"`** (`scripts/oc_view_find.py`; `--find-file F` reads the question
from a file, and `--find-file -` or `--find -` from stdin) returns zero, one or a few programs, full or quick, each a NOW-like row with why it matches and the
commands to look closer (`view -v`, `card --show`, and `ask` while its conversations are live), or a fork's result
page (*Manager forks and forklifts*, *Finding it later*). Quick seats and helpers outside a program never appear. A
deterministic index, one line per program, newest first, is
built in seconds from History's program units (so programs whose live sessions were trimmed are there), the 📇
cards, the last week's live sessions and Workflowy's live and archived `#prog-root` titles (one
`include_archives` render, kept six hours). One programless finder seat (`--find-agent AGENT`, else
`OC_VIEW_FIND_AGENT`, else the `helpers` ladder: DeepSeek subscription pools by room, its company-facing order
under `--no-chinese`) reads the last week's lines, searches the rest,
digs (sift, cards, archives) only when the index cannot decide, and writes `match [ap:CORE] · why` lines. Its
socket, `🔎 Boom find · …`, goes untagged into the caller's Manager-Session Dock. The call waits `--wait`
seconds (default 540; still searching prints one `--wait-on find-…` line, exit 0 for a proven Manager and 2 for other callers); a search usually takes one to two minutes (one took 11), so a Manager
runs it in the background like a verbose boom (below). The same
question within the hour shows the stored answer (`--refresh` searches again); `--since 30d` narrows the index.
Finished receipts (`~/.local/state/opencode-companion/view-find/`) and run files (`oc-scratch/…/boom-find/`) are swept
after seven days. A running or unknown claim remains joinable and is not expired by age.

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
with its reason) and a quick program's `quick_state.history_summary`. An unfilled `⚖️ DISPATCHED · CONSOLIDATION`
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
registry's Briefs and reports, the quick job, the `quick_state`/`conductor_state` pointers of its own notes), even
outside discovery; a link a note merely names is never read. Both modes read the program's earlier-record Docks.
Every block's heading starts with its id, `### B0001 · ‹class› · ‹handle› · ‹title› …` (the changes file's are
`C0001` …).

Scripts own shared `~/.local/state/opencode-companion/view-summaries/v2/<program UUID>/`: one self-contained
`gathering.md`/`gathering.json`, `program.json`, `threads.json` (follow-up decisions), small
`accounts/<full SHA-256 key>/entry.json` and `runs/<run id>/run.json` receipts. The key serializes
`[canonical program UUID, effective question or null]` as fixed compact UTF-8 JSON; a question's key adds, in
order, the attached earlier questions' keys (a follow-up; `{"all": …}` when the gatherer picks) and the `"tools"`
marker. The gathering is always the latest
**deterministic packet**, whichever route wrote the account; a gatherer's selection belongs to its account entry
(`manifest`, `build`). Each entry's `build`
records the route, kind (full or delta), the request (`summary` or `tools`), the direct estimate, the changes
estimate, the final prompt estimate, the writer's actual input tokens, the base (a question's full build that replaced
its delta names the old answer it attached, `"attached": "related"`; a question's delta adds `delta`: its changes and
files) and any ceiling trimming; `deltaCount` and `lastFullAt` sit beside it. Atomic
local publication/flock claims coalesce work; owner loss resumes the same run and reconciles known effects. Large
run files live under `__repos/oc-scratch/opencode-companion/boom-research/<run id>/`, not per account.
Successful publication removes transient scratch. One six-hour-throttled global sweep covers **all** owned
program caches and run scratch after seven idle days, including abandoned programs: the packet, `threads.json`
and finished runs by the program's last use, each account by its own (a question's entry unused for a week is gone,
so the selector sees only that week's questions; the older ones reach the gatherer from the history). It never
removes the history (`questions/`): it first writes the record of every stored question lacking one, and keeps an
entry whose record could not be written. It protects the standing fallback (or newest usable other if none),
active owners and waits. The boom's seat sockets (the gatherer's and the answering agent's, with their 💬 Q&As),
`🧾 Answer` nodes, older answer APs, marker APs and native History are not cache garbage.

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
`--research-agent` or `OC_VIEW_RESEARCH_AGENT` names a registered quick agent; model and level come from its file.
**Under the no-Chinese rule** (read again by the owner, so an old receipt cannot drop it) only allow-listed
providers start (`anthropic`, `openai`, `xai`, `antigravity`); a disallowed explicit agent does not start. The company-facing
gatherer ladder uses Haiku instead of GLM. The brief allows helpers only on `quick-haiku55-high`, and a helper
seen on another provider is named on the account's
investigator line; a request under the rule never joins a build started without it. Its socket (`🔬 Boom research · …`) goes under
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
--combiner-model*; `--answer-agent`, `--helper-agent`, `--combiner-model` or `--check-model` with no question,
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
`oc.sh ask … --max 540 --when-idle 300 --check-answer`), a running one through its Conductor (a chained ask), each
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
Overrides, each flag beating its environment
twin (an unknown agent warns and uses the default; a model that is not a Claude id refuses, and an unsuffixed Claude
model takes `xhigh`; under both, an enabled `crunch_overlay:boom` ladder in `engine.sqlite3` replaces the page's for
the boom):
`--answer-agent` ·
`OC_VIEW_ANSWER_AGENT`, `--research-agent` · `OC_VIEW_RESEARCH_AGENT`, `--helper-agent` · `OC_VIEW_HELPER_AGENT`
(the gatherer's helpers, `quick-ds41go-flash`; `quick-haiku55-high` under the no-Chinese rule), `--combiner-model` ·
`OC_VIEW_COMBINER_MODEL`, `--check-model` · `OC_VIEW_CHECK_MODEL` (the answer checker the agents' ask lines name,
`claude-haiku-5-5:xhigh`). Gatherer fallbacks use the shared lifecycle and named ladder, not a refusal word list.
The Max quota is checked before gathering only for a fresh Claude
answering rung; a claimed seat is collected without another admission check. A failed start, including a full
seat cap, follows the same one-fallback table; there is no separate cap retry loop. A boom seat (launcher `oc_view.answer` or
`oc_view.research`) is refused any summary build, because a build from inside one would recurse; it looks at a
program only with `-v --no-summary`.

Publication is local. **JSON creates no Workflowy AP** and exposes null `update.result`/`update.doorbell`; poll
the same view. Text callers without `--wait` may get a marker-only AP and the existing `seat wait --socket`
descriptor; the owner completes the marker at either terminal outcome, and marker failure is only a warning. A
caller closing does not cancel work.

`oc.sh view --json` projects that same NOW snapshot as one UTF-8 JSON object on stdout, with no modal,
progress or wake footer; the compact list makes no model call. `oc.sh view --json -v "[ap:PROG]"` returns
structured detail for that program, whatever its age. Several named programs retain input order. `--since`,
`--all`, `-v`, `--no-summary`, `--summary-model`, `--tools` and its overrides, `--research-agent`, `--no-chinese`,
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
**Both backends:** Claude Code sessions (`cc-…`, on the headless host) appear wherever OpenCode sessions do. The host's
records supply title, ownership links (program, socket, dispatching conductor) and live status (`busy`, `bg-wait` =
only background tasks, `starting`, `recovering`, `unknown`, with the host's reasons); each session's native Claude Code
transcript supplies its messages (`scripts/oc_claude_view.py`), now including words delivered mid-turn.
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
The printed start and structured `report.start` both go through `seat quick` with row `RESEARCH.explain`.
Opus xhigh remains the default. At launch, the program's allocator `prose worker` seat can replace that built-in
choice; a different explicit `--agent` takes precedence over the overlay. Closed or walled families still step down
on the existing `prose_writers` ladder, with company-facing exclusions.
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

## Manager forks and forklifts

A Manager on **any OpenCode model**, or on Claude Code, forks its own conversation in one call. Dan's words for it,
"engage …", "fork it", "forklift …", "fork boom", the Universal Engage tool and the Universal Program tool, all mean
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
# A sub-session's stamp goes before quick; --forklift is a hint that Dan asked for a program:
bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh seat --session 227-a quick --fork-self --forklift --title 'build X'
```

Run it with the OpenCode **`shell` tool's `background: true`** (Claude: Bash `run_in_background: true`,
`timeout: 3600000`). No socket, job file or copied session id: the fork's job is the conversation up to this call,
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
own judgment, as the Manager for each (a full program only when Dan's words ask for one). `--forklift` only says Dan
asked for a program: the fork reads its launch group in its first batch, its row defaults to `FORKLIFT.seed_launch`,
and it keeps the forklift's title and labels.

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
300 forks kept). Inside the fork, `oc.sh seat fork-reads [--group routing|launch|all] [--max 120]` waits for the save
and prints `‹group› · ‹path› · ‹bytes› · ‹items›` per file; exit 2 names what was not saved and where to read it.

**Its result.** Before the first message the call makes the fork's result AP in the session Dock (`🍴 Result · ‹title›`,
with the hint `🚜 Forklift · ‹title›`), tagged `sift-programs--expand` so the programs lens sees it, and prints its
AP-ID at the end of its `🍴 QUICK FORK WORKER` / `🚜 FORKLIFT` line. A `⚠️ … not pre-created` line instead (no certain
session Dock, a Workflowy error, or no reply within 20 s) means the fork creates its own. The fork finishes with
`oc.sh seat report --receipt "[ap:R]" --title "‹fork title›" --human-file human.md --report-file report.md`
(`--no-human` instead of the human file for a boom-only result). The report starts with `ROUTE:`, then
`Worker: ‹id› · fork of …` (the id the Manager asks it again by), a Purpose per program launched, its `Programs:`
block (`- engaged|resumed|created|declined [ap:ROOT] · ‹phrase› · …`, or `- none · ‹why›`; refused without it), a
standalone `For the human →` placeholder, the rest, and last a `RING:` line when the launch doctrine asks for one. The
command writes the human child, appends the linked report below the stub, renames a `🍴 Result` page `🚜 Forklift`
once the fork launched, and prints a two-line receipt naming the receipt and human child AP-IDs (not the report body);
the fork ends with `[ap:R]` on line 1 followed by its `report.md` with `For the human → [ap:H]` filled in.
**Finding it later.** `oc.sh view --find-file F` indexes every result page, live or archived (title, Manager session,
dates, ROUTE, `Programs:` lines, its human account's first lines) and may answer with one; `oc.sh view "[ap:R]"` shows
the fork's record (its id, human child, programs and last words; a question there points to `oc.sh ask ‹fork id›`);
`oc.sh human "[ap:R]"` prints its human child.
For a recorded relay under PARALLEL PROGRAMS [ap:8TRTVQ], use
`oc.sh peek "[ap:PROG]" --wait-steer "[ap:STEER]" --deadline 2026-11-22T12:50:00Z` in the foreground. It never sends;
it returns the linked native reply and live disposition or, at cutoff, the evidence it observed.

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

AT END waits, within what is left of `--max`, through the engine's watch on the program while its keeper runs: the
call claims the stop (`oc_inbox_agent.claim`; never batched), and it settles only on a Manager-side receipt, the stop's
own text in the Manager's conversation (`oc_call_receipt`). On Claude, prompt-bearing attachments count only if the
shared transcript reader recognizes them as delivered queued commands. A call that ends first leaves the stop to the
batch. AT END rings now when the engine does not watch the program (its keeper silent), a claim cannot be made, or any
piece of that receipt does not answer (`oc_seat.claim_identity`).
`--doorbell launch` never waits for a stop; `--doorbell program` waits for one quick program's stop (with no inbox, on
its Conductor's first stop); `--doorbell none` rings nothing. A STEERED pending route files one inbox item.
Re-arm with `oc.sh seat wait --fork ses_… --max 3000` (`cc-…` on Claude; `--forklift` is the older spelling).
Manager doorbells exit 0 when still running or handed over: read the first outcome line, re-arm only still running,
and stop on handover. Internal waits and non-Manager callers retain 2 and 9, so worker wait loops are unchanged.
Report the outcome to Dan in one plain line, never a normal call's exit code or a “failed” notice.

OpenCode already sets `OPENCODE_SESSION_ID` on its shell tool. The script joins its native shell's kernel pid
to this process tree and its `shellID` to the exact history tool call (title and `--forklift` hint included).
It waits for that background call's assistant step to settle, then uses OpenCode's own exclusive `before`
boundary at the next message: no lost current-turn reads, no copied later Manager step, no source-history edits.
An accidental foreground call copies the completed current-turn history before its still-running step and returns
the wake line with the manual re-arm (*The wake line*, below); use background for the through-call snapshot and
automatic bell.
The Manager-only test, 65% context limit (`--allow-high-context` forks past it in an emergency, with one line naming
the context) and 12-live-fork cap apply; a per-call receipt under
`~/.local/state/opencode-companion/manager-forks/` prevents replay even if the native fork reply is lost.
Claude's Max quota/seat guard stays on Claude launches; an OpenCode fork never requires a working Claude host.
The older `--fork-from ses_… --socket "[ap:JOB]"` route remains for quick programs and manual boundary forks.
Scripts and Workflowy instructions apply immediately; edited agent prompts activate at the next idle OpenCode restart.

## The wake line: nothing wakes whoever started a session but its own wait

Fresh Neon workers use the same commands: `oc.sh seat quick --agent quick-neon-xhigh --socket "[ap:JOB]"
--program "[ap:PROG]" --no-wait`, then `seat wait agy-UUID`, `seat info agy-UUID`, `seat socket "[ap:JOB]"`
or `seat wait --socket "[ap:JOB]"`. CAST lists the host-only alias, whose machine registry is
`config/native-quick-workers.json`, not an installed OpenCode agent/provider. An explicit `agy-` host id or unique prefix stays on Antigravity; its native
conversation id is separate. Native setup, durable first-input admission and native consumption are separate facts.
Wait uses the host's phase and requires a landed socket Result plus no required incomplete delivery before success.
A checkpoint after proved tool-result consumption changes residency to summary only, not delivery to incomplete;
a checkpoint before consumption remains unresolved.
Ordinary wait prints the concise outcome line and `--tail` Result excerpt; on attention or failure it prints
deduplicated reasons once and points to `seat info agy-UUID --diagnostics`. `seat info agy-UUID` prints concise status
by default (`--tail N` reads the committed `turn_reply`); `seat info agy-UUID --diagnostics` is the detailed
inspection route (raw host, delivery and context records; can be large — redirect to a file when inspecting a long
history). Delivery proof/residency qualifications remain visible; a pointer is not delivery.
Viewer timeout never stops work. Public native resume/load/fork are deferred in this fresh-worker release;
they retain the old id, Result and evidence, with no replacement, replay or fallback. Host activation and production
qualification remain the integration owner's, not a side effect of a seat command.
After `health.antigravity_feed: 1`, host consumers can read stored native `changes`, `select` and `inputs`
through the same `antigravity` method, including while stopping. Cards expose their native version and
stored last-write time; feed reads never observe transcripts or compute context. Gone owners report
settled done or unsettled attention, never historical running; socket release still requires stored
positive process absence and an unheld owner lock. Wire shapes and freshness semantics:
`docs/claude-headless-host.md`, *Seats through the oc_* scripts*.
Use a fresh socket each time and keep one large Workflowy read pending at a time. Its private bound context tool
reports a measured planning reference of 498,303 tokens, advisory preparation at 90% (448,472) and strong landing
concern at 95% (about 473,388), separately from the reported 1,048,576 native window. These are advice, not refusals.
The native runtime can compact to a summary; the 100% compaction override has no verified effective readback.
`oc.sh quick --route fresh --worker quick-neon-xhigh` also admits the alias; its Conductor still uses an existing
Claude or OpenCode route. Native callers retain their own worker/helper identity in outgoing asks and steers,
including when their host record is unreadable; they never become Dan's terminal or a Manager.

A top-level session (every seat, quick worker, helper, fork and Conductor) never notifies whoever started it; only
a background wait the caller started itself wakes it. So every script that leaves a session running prints one line
(`oc_doorbell.wake_line`): a start with `--no-wait` (`seat dispatch|quick|fork|resume`, `oc.sh claude start|follow-up`),
`oc.sh quick` and `oc.sh launch` (on the Conductor), a wait that returns at 2 or 5 (`seat wait`, a start's own wait,
`oc.sh claude wait`, `ask`; a Manager's normal wait notification exits 0), a delivered `steer`, and a look at a live session (`seat info`, `seat socket`,
`claude info|socket`, `doorbells` with an unwatched start; pure reads `oc.sh view` and `view --running` omit it):

The example below is the worker/internal numeric form; a Manager notification replaces that legend with the plain
outcome instructions above.

```
🛎️ No doorbell (no auto-notice): `bash …/oc_seat.sh wait ses_… --max 3000` in bg (Bash run_in_background: true, timeout: 3600000) · exit 0 done · 2 running: re-arm · 4 attn · 5 UNKNOWN · 9 handed over
```

The bracket says why nothing will wake the caller; the command is exact (the id, socket or `--fork` form, with the
caller's `--tail`, `--keep-others` and `--force`); the background form is the caller's own runtime's, told by its
nearest process ancestor (OpenCode: the shell tool's `background: true`, which has no timeout), and both forms when
neither (a terminal). A self-resume prints the handoff form instead: no doorbell on the successor. A done prints none.
While the engine's keeper runs, `oc.sh launch` and `oc.sh quick` print the engine's watch line instead (`📥 The engine
watches [ap:PROG] …`): a change of that program's state reaches the Manager on duty, and the caller arms no doorbell of
its own (*The inbox agent*, Watches).

The same `seat wait --socket` surface recognizes a typed `boom_view_run` before native session allocation.
Ordinary exit 0 means local account publication, or a completed metadata check that reused the known account;
research exit 0 means an acknowledged answer publication, with its durable terminal AP as fallback. Marker
completion alone, an idle gatherer and a model return are not success. Pending/re-arm is exit 0 for a Manager and 2 for other callers; 4 is terminal failure,
or a pending receipt whose owner process is gone (look again without `--refresh` to resume it), 5 unknown, and
ordinary socket/SID handover and not-found semantics remain. After ready, rerun view without
`--refresh`; an ordinary marker contains no account. JSON callers poll, and `--wait` callers wait on the local
receipt, rather than create a wait AP.

An idle OpenCode session that still owns a running background shell (its end resumes the session) is still running
for `seat wait` and `seat info`, as a Claude session's `bg-wait` is: the wait names the shell once and takes one settle
lap after it ends, to catch the resumed turn. Shells are read only in a folder OpenCode has loaded
(`/api/debug/location` never boots an evicted one); an unreadable list leaves the idle marker to decide, with a note.

## Manager doorbells

Normal notifications lead with the outcome. A fork did the job or steered the request; a job is still running and its printed
command re-arms the doorbell; or another Manager owns the bell now. All end cleanly. Exit 0 alone is not completion
proof. Only real errors, missing Results, genuine needs attention and UNKNOWN need an error report.
The same caller distinction applies to `ask`: a sent question not answered yet, or a typed mid-turn deferral with
nothing sent, exits 0 for a proven Manager. Other callers retain 2 not yet and 4 busy; context/target refusals,
ended-without-answer and UNKNOWN remain non-zero. Claude `steer --queue` at its known-busy deadline likewise exits
0 for a Manager and 2 for other callers; a host gap remains 5. JSON and the Manager App's machine readers are unchanged.

`oc.sh doorbells` lists the calling Manager's live background tasks and the forks
and top-level quick seats it started that are still running, plus programs its
forks launched (both backends); a fork shows as a forklift when a Conductor's `launched_by` names it, never by its
title or hint. Each start is **watched** or **unwatched**, with an exact
re-arm command for the latter (`oc.sh seat wait --fork ‹id›` for every fork). Nothing is registered, stopped, sent or re-armed by listing.
`--manager ses_…`, `--manager cc-…` or `--manager agy-…` selects another conversation, `--session NNN` (or `NNN-x`) a Manager-Session label,
and `--all` every Manager. Fresh seats carry only that numeric provenance stamp, not an
exact creating-conversation id; the output says so. Unknown task targets/liveness, queued
inbox work and unavailable backend reads are explicit. A fork bell that rang at a launch does not watch its running program,
and a program bell does not follow a successor Conductor. Native Managers use the same waiter registry and typed
Manager role. Their task inventory reports the native owner's actual coverage; a task whose command is not exposed
does not invent a target or prove a matching wait. No restart required.
The engine's watches appear under their own heading: its keeper (live or down) and active open watches, while
already-rang/idle watches collapse to one count line pointing to `oc.sh inbox_agent watches` (`--session` and
`--manager` collapse all engine watches to that count line, and `--all` collapses Managers with no live doorbells). A
start the engine watches still counts as watched (`engine/watch`). They are read from the engine's store, never
registered as a Manager's waiters. While the keeper runs, the Manager arms no doorbell of its own on a program it
launches: the launch registered it with the engine.

## Watch coverage and the primary's check-in

`oc.sh managers` keeps **page election** separate from **coverage**. The newest open `#mgr-watch` page is
selected; with none open, the inbox's holder is the watch (`Watch: the inbox agent Inbox-NNN, as no sub-session carries
#mgr-watch`). The watch is a **role** of the standing seats (`config/standing_roles.toml`, spec [ap:D0GOY0] §11.3,
§13, §16): its `check-in` is a duty the engine's keeper wakes on whoever holds the role when it is due, and **no one
arms a watch timer**. Its `Watch:` / JSON `watch` projection is Seats' one reading of that role: `covering`,
`overdue`, `stopped` or `unknown`, plus `covering`, `owner`, `revision`, `acknowledged_by`, `last_check_at`,
`next_wake_at`. Only **covering** transfers the primary's recurring check-in and self-started quota loop: the watch
covers while its check-in is not late (done within 10 minutes of being due) and the keeper runs.

- `oc.sh session sub --watch`, run by the sub-session's own conversation, opens the watch's tenure on it
  (`Manager-Session-NNN-x`, its page); `session close NNN-x` ends it, and the inbox holds the watch again. `oc.sh
  managers` reconciles the same election from its reading (a page tagged by hand), as it adopts the primary.
- **The check-in:** the keeper delivers `Check-in due: run the check, then oc.sh standing done watch check-in, then dispose the watch queue: oc.sh standing items watch.` to the
  watch's holder at the due time; the holder runs its sweep and ends it with **`oc.sh standing done watch check-in`**
  (`--next 10m` for an earlier one; at most 2 h), which sets the next due time. A holder that has not reported is
  reminded once 10 minutes after its wake, then once a period. If the role changes hands between the wake and `done`,
  the new holder is woken; the retired one's `done` is refused (`You are retired: …`, exit 6).
- A primary keeps its own check-in only while programs need it and **no watch covers**:
  `oc.sh timer 45m --check-in --label "program check-in"` in its own background shell prints the current coverage
  instruction when it rings. Plain `oc.sh timer 45m --label "…"` keeps its one-shot sleep/print behavior exactly. The
  old watch, inbox, progress, stand-down and coverage-ack timer modes are gone.
- **Coverage notices:** when the watch's coverage changes (covering ↔ not), the keeper sends the **current primary**,
  never the inbox, one `WATCH COVERAGE NOTICE` at once under a new revision; a handover that keeps it covering sends
  nothing, and an unacknowledged notice also reaches a new primary. On a notice, re-read `oc.sh managers --json`.
  While covering, stop **only your own** check-in and self-started quota tasks (Claude Code: `TaskStop` on your own
  task; OpenCode: your own background shell); let an active sweep finish. On fallback, check programs and every
  subscription's quota (`oc.sh usage`) **at once**, then restore your own cadence under [ap:XLM018]. Never revive
  `quota50.py`. Keep Dan's separately requested reminders and any deliberately requested faster stall loop.
- After acting, the current primary runs **`oc.sh standing ack REV`** with the revision the notice names; a stale
  revision does nothing and says to re-read.

## The inbox agent

`oc.sh inbox_agent` (`scripts/oc_inbox_agent.py`) runs Dan's inbox agent, Inbox-001, -002, …: one cheap standing
session that takes the programs' messages to the Manager.
Its Dock is 📥 INBOX under the Manager Sessions root; its job page is [ap:Z08PJ3].

- **Lifecycle**, as the allocator agent's: `start --page "[ap:P]" [--agent … | --model grok|kimi|gpt] [--successor-of ID]`,
  `status [--json]` (covering · starting · overdue · stopped, exit 0 · 3 · 4 · 5; `oc.sh managers` prints it as
  `Inbox:`), `beat`, `stop --session ID`. Its queue and the watches live in the engine's store; its history in
  `~/.local/state/opencode-companion/inbox-agent/log.jsonl` and the store's journal (`oc.sh standing migrate --apply`
  carried the old `state.json` in and renamed it `state.json.migrated`).
- **Routing:** while it covers or is starting, a non-Manager's bare `oc.sh steer --manager` or `--manager NNN` naming
  the current primary reaches it, tagged `📥N`, as do the Seat allocator's usual notices. A script's notice (its
  sender's fixed label, the allocator's headline kind) or a message opening `MESSAGE FOR DAN`, `For Dan` or `RTM
  question · halt` takes its class from the delivery table first (*Standing agent seats*, below): what the table sends
  at once (the tripwire, the allocator's `money` and `runaway` notices, those openings) goes straight to the primary
  whoever is on duty, what it logs only is journalled and never sent, and the rest reach the Manager on duty as before
  (an inbox item records its class). Explicit conversation IDs,
  Manager-to-Manager steers and the inbox and allocator's own routes are unchanged. `oc.sh managers` names it on
  `Programs ask:`. It reads overdue when an item waits 20
  minutes for its disposition, when a due batch is not out 10 minutes after its time, or when its session is gone;
  then every message goes straight to the current primary. While it covers, a primary's own messages
  to programs say `reply with oc.sh steer --manager`, so replies are batched too.
- **Dispositions** (the inbox's own verbs): `done N --note-file F` settles bookkeeping, `reply N --file F` answers it on the sender's own
  route as `Inbox-NNN writes:`, `hold N --text-file F [--recommends-file R] [--urgent]` puts it in the next batch or sends it at
  once, as the delivery table says, and `rule N --file F` is its own ruling on a halt the halt bar clearly answers,
  `Inbox-NNN rules, under [ap:9YT8P2]:` (Dan's standing permission; logged `ruled`). Any other `--rules` from it is
  refused. **`hold`'s class:** a class recorded where the item entered (a ring, a notice) decides, whatever `--urgent`
  says; otherwise a held message of a program Dan waits on or a critical one goes at once, to the Desk first (its
  question, or a HALT stated only in its words: *The batch*, below), and `--urgent` (free text whose own words are an
  at-once row) goes at once with the primary's copy first; the rest wait for the batch. `hold` records the kind that
  decided (`delivery_kind`), and says when the table's class is not what `--urgent` asked and when an at-once item goes
  to the Desk first. It takes no cadence (no `--every`): the window is the table's.
- **The batch:** the role's batch duty (`engine.seats.batch.advance`, one step per pass of the engine's keeper; `tick
  --now` runs it by hand; no background process) sends one `📦 Batch B0007` to the primary's holder once its turn is
  closed, at the window's stored due time: the delivery table's window after the window opened (15 minutes, always;
  nothing reads the posture). One batch is out at a time, except that an urgent item (one the table sends at once)
  goes now, with whatever else waits, as `⚡ Urgent B0008`: it waits neither for the primary's turn to close nor for
  an earlier batch's reply. Before the primary sees a composed batch, it is offered once to the Desk (`oc.sh desk run`,
  spec [ap:UPUFQU] §8.10, P3 [ap:Y1I5DT] §E3.1) in a detached transient user unit (`oc-desk-offer-<token>`,
  `engine/seats/offer_wrapper.py`) so the keeper pass never waits on a Desk start; `batch.reconcile_offers` settles
  outcomes on a later pass, using monotonic CAS ownership on `seats_batches` (`offering → claimed → accepted |
  released | withdrawn`) and `batch.confirm_offer` (enforced by `desk rule` and `desk finish`, and by P4 S10
  `gitwriter.drain` before commit) so no withdrawn Desk run can rule or finish while the primary also holds the
  batch: the Desk keeps the items it accepts, and the primary gets the rest under their own positions
  (`B0141.2`), the head saying how many went to the Desk. An urgent batch goes to the primary at once first, then its items are offered;
  the Desk answers what it takes. A program's question goes the other way (Dan, [ap:C7XHYT]): a message the inbox held
  by the table's `hold` row (a program's question, or a HALT stated only in its words; a recorded HALT rings as itself)
  and a watch's `question` ring are left out of that copy and offered to the Desk first, as the allocator's own notices
  are (below); what the Desk does not take, whatever the reason, reaches the primary at once, and a batch whose only
  urgent items are these has no copy (`engine.seats.batch._desk_first`). Each offered item carries `primary_copy`,
  whether the primary was sent it at once: a delivery fact, never a sign that Dan read it. An item held before these
  kinds were recorded keeps its copy. An item a standing role answers is never
  offered, except the allocator's own notices ([ap:F8AWGW]): while someone holds the allocator, each is offered
  under its current holder's page and left out of an urgent batch's at-once copy (with no urgent item that keeps the
  copy, the batch is offered first). Only the offer is readdressed: the stored item, and what the primary gets when the Desk
  does not take it, keep `role:allocator`.
  A Desk that cannot start, fails, never answers within 120 s (with host-receipt confirmation before withdrawing a
  claimed launch), or leaves an unstarted offer past 180 s leaves the whole batch to the primary:
  nothing is dropped and no offer is retried. Each line shows where its answer goes, a program's root or a standing role by name
  (`→ allocator`). The primary answers in its own chat, one line per item: `B0007.N → TARGET: …`, with
  `(rules, under [ap:X])` or `(Dan rules)` after the target for a ruling, `B0007.N (noted)`, or `B0007 (hold)`. The
  finish notice points to `(noted)` to settle it without waking the Conductor. The duty reads the reply from the
  primary's conversation and sends each reply line verbatim, once, under the primary's own label, naming the inbox in
  the tail: `(from Manager-Session-NNN via Inbox-NNN, not Dan; …)`: a role's to its holder now (an old page of it
  redirects), a program's through `oc_steer`. Only those lines are sent; a reply without one is asked about once,
  never guessed; unanswered items ride the next batch, and an item the inbox never disposed of rides it after 40
  minutes, marked `not seen by the inbox`. The primary answers an allocator notice to the allocator role, never a page.
- **Watches** (the engine's, `engine.switchboard.watches`, spec [ap:D0GOY0] §15; the inbox arms nothing): every
  Conductor start (`oc.sh launch`, `oc.sh quick`, a forklift's, a self-resume) registers its program, owned by the
  Manager on duty and resolved when it rings, whether or not the inbox covers; by hand, `watch (SESSION | "[ap:PROG]")
  [--program "[ap:P]"] [--by WHO]` (SESSION `cc-…`, `ses_…` or an exact `agy-‹uuid›`), `unwatch`, `watches [--json]`
  (the keeper, and each live watch). An `agy-` seat rings `finished` only on a done turn whose required delivery is
  complete and whose socket's newest Result or PARTIAL carries its own attribution line (`oc_agy.collection`'s rule);
  anything else is attention, and attention while its native writer may still run says so: never start a replacement.
  Its last words are that Result, or the host's reasons; never a `seat wait` on it. The keeper looks
  at each watched Conductor or seat every pass, follows a handover to the program's newest Conductor, and journals each
  new input with its **cause**, read from its send stamp: the inbox's relay, a question (`oc.sh ask`), Dan's ruling, a
  Manager's steer, a launch or resume, a notice, a message from inside the program, or unknown. A turn end **rings only
  when the program's facts changed**: a finish the watch has not said (a new Result, a rewritten card Result, a second
  landing on its socket; the same finish read again, however its socket reads, rings once only) or a new Owed entry
  (`[ap:X] finished, Result ready: [ap:R]`), a HALT or a question (`[ap:X] halted: ‹question›`), a PARTIAL, or a death
  (gone). After
  Dan's or a Manager's word with nothing changed and no background wait it rings once (`stopped without a next step
  after ‹cause›`), unless the program's facts already hold its finish: then its Conductor only rested after answering
  (logged), or it stopped again on the same open waits (without a typed identity, the same open question) that already
  rang: then it only rested (logged). In doubt
  (an unknown cause, unreadable facts) or when the session needs attention it rings, whatever the
  cause; a turn that ended on an error its backend recorded (a provider's refusal, a context overflow; a deliberate
  interrupt is only attention) is an error stop, its error named. A relay, an `oc.sh ask`, a resume or a notice that
  changed nothing is logged, never rung; a repeat never rings. **A halt is told once per typed open wait** (U04, spec
  [ap:06TT8A] §6.7). What a program waits on is Program Core's reading (`rules.open_waits`), never its `status`, which
  keeps its word: open work still reads `running`, and `running` never means nothing is waited on. Where every open
  wait has a typed identity (a quick program's halt question, or a decision the Docket wrote), a halt rings only when a
  new open wait joins (a removal or a reorder never does): a changed question rings, and on the same open waits a
  net-new Owed row still rings while an Owed only reworded or shrunk does not. Each new wait rings once, its once key
  `told:‹id›:halt:‹program›` recorded right after the ring; one the record already told (the card record's open stop
  episode, its once key, or the decision that converted it) rests (`its open wait(s) were already told`), so a
  Conductor handover or a keeper restart tells nothing again, and a wait that carries a Docket decision is never the
  watch's to tell. A question rewritten only in its spacing is the same wait; the same question asked after its episode
  ended is a new one ([program cards](program-cards.md)). A
  full program halted on its card and a quick halt naming no question have no typed identity, and a program whose
  waits do not read `ok` cannot show one: their stops are classified exactly as before (a full program's re-stop after
  Dan's or a Manager's word still rings `stalled`; a new matter on its card is never silenced). Then every readable
  Conductor stop on open waits that read `ok` (no death, error stop, attention or background wait; a card wait counts;
  the program neither finished nor sealed) is recorded through `ProgramCards.stop`, the card record's one writer, as
  the halt's episode in its local `stop` (when the halt began, else unknown; how many stops; the last; its open
  waits: [program cards](program-cards.md)). Restores: losing the engine store alone re-tells nothing; losing the card
  record alone re-tells nothing while the watch still holds the halt; after a restore of the card record to before the
  halt's first stop plus a stretch back at work, that one halt can be told once more, and a program with no card record
  has the same limitation (accepted risk, [ap:JCAAXD]). Any re-telling with no card restore (a handover, a keeper
  restart, a store-only restore), or any halt left untold, is outside that risk and must be reported. It is an open
  seam for the Docket, the later owner of typed telling ([ap:5LF7GV]): a told identity that survives a card restore
  belongs with its typed records. Each turn end is one journal event (`socket.landed`,
  `seat.halted` for a HALT, PARTIAL or question, `seat.gone`, `seat.failed` for an error stop, `seat.stalled`,
  `seat.rested`, `seat.waiting`), classed by the delivery table with its program's class: a finish, HALT, question,
  death or error stop of a program Dan waits on (`oc.sh standing wait-on`) or a critical one goes to the primary at
  once (an urgent item the keeper sends on its next pass, whoever is on duty; its item records the ring's own kind,
  `ring_kind`, and a question goes to the Desk first: *The batch*), and a finish sent at once ends Dan's
  wait on it; any other ring is held for the batch, whoever is on duty (a HALT held while the inbox covers also tells
  the inbox to apply its halt bar: `rule N` when it clearly answers, else it rides the batch); a rest or a wait is
  logged only (one
  the table sends anyway, as a table that does not load does, reads as resting or waiting, never as a stop, and
  supersedes nothing). A stop the check-in already holds is one item, and a newer ring supersedes the watch's earlier
  stop still only held. A
  watched seat's
  notice names its session ID and known socket, and carries an explicit `For the human → [ap:H]` from the Result
  when present; a last-words teaser fits whole sentences in at most 160 characters. `status` counts the watched
  programs (`watching`).
- **History:** `log [--since 6h] [--limit 50 | --all] [-v] [--json]` reads `log.jsonl` (every item, hold, desk offer,
  batch and relay, each message the delivery table logs only, each waited-on mark set, cleared or ended, kept for good)
  and the engine's watch outcomes together (each ring with its class, `seat.rested`, `conductor.gone`), capped to the
  newest 50 events by default with `+N more events · --all` (`--since 0 --all` for everything; `-v`/`--verbose` adds
  low-level engine journal traces such as `steer.arrived`, `seat.started`, `seat.ended`, `seat.waiting`, `leg.changed`,
  `action.done` and `context_watchdog` for watch debugging; `RECORD_ONLY` rows and `return_clock` heartbeats are never
  shown); `log --batch B0141` prints one batch whole: its items and text, when it was composed, sent (to whom) and
  answered, the primary's reply and every relay. After each batch the day's history goes to `📜 Inbox log ·
  YYYY-MM-DD` under the inbox's session page (readable in the Manager App's 📄 View). Failed relays show why.
  `queue` lists the open items.
- **The hourly check-in:** while no `#mgr-watch` page is open the inbox is the watch (*Watch coverage*, above): the
  bare `oc.sh view`, `-v --since 1h --no-summary` only for a candidate, quota (`oc.sh usage`) unless the allocator
  covers, and each finding into the batch with `finding KEY --text-file F [--program "[ap:P]"] [--urgent] [--again |
  --known]`: a new item (sender `Inbox-NNN check-in`) held once per KEY, its successor included. A quiet check sends
  nothing. Its job: [ap:Z08PJ3] *The hourly check-in*.

## Standing agent seats and recovery

The inbox, the allocator, the primary and the watch are **roles** of the standing seats core (`scripts/engine/seats`,
spec [ap:D0GOY0]; declared in `config/standing_roles.toml`): each is held by one session at a time, its tenures
numbered by the role alone (Inbox-040, Allocator-060), and only a handover changes the holder. The role's queue (the
inbox's items, batches, 📥N and B-number counters, batch window) is the role's, in the engine's store. **What reaches
Dan, and when,** is one table beside it, `config/delivery.toml` (spec §17, Dan's ruling [ap:5SZ1TM]), read only by
`engine.seats.policy`: every message to the Manager on duty, from where it is already structured (a watch's event, a
notice sender's label or the allocator's headline kind, a message opening for Dan or an RTM halt, the inbox's
disposition) and with its program's class (waited on, critical), goes **at once** (straight to the primary), in the
**batch** (within the table's window, 15 minutes, always) or to the **log only** (journalled, never sent). A message no
row names goes in the batch; a table that does not load sends everything in the batch, its window 15 minutes. Each
process reads the table once, at its start: a changed table takes effect at the keeper's restart (a command reads it
at once), and a table the keeper cannot read is its heartbeat's error, shown by `oc.sh engine status` and told by the
engine check.

- `oc.sh standing holder ROLE [--json]`: who holds the role now (number, session, page, since).
- `oc.sh standing hand-over ROLE [--carry FILE] [--agent quick-…] [--page P] [--to SESSION]`: ends the tenure and
  opens the next: the first rung on the role's ladder [ap:UM3CSW] outside `hot` and `wall` (else the first `hot`;
  all at `wall`: said, and the first taken; unreadable: the declared fallback, Grok 4.7 high for the inbox, Opus 5.5
  max for the allocator), a page in the role's Dock from its launch template with the next number filled in,
  the start (`oc.sh seat quick --standing-role ROLE`), then one stand-down line to the predecessor.
  Neon is forbidden for every standing or background role, including direct `--agent` and `--to agy-…` overrides;
  the choice skips Neon even in old cached ladders. `--to` otherwise adopts an existing session.
  The human primary Manager is adopted, not started as a background role, and is unchanged by this policy.
- `oc.sh standing stop ROLE`: stands the role down (no successor; programs' messages reach the primary).
- `oc.sh standing health [ROLE] [--json]`: one reading per role (covering · starting · overdue · stopped · unknown):
  the same reading `oc.sh managers` and the App's Standing agents list show. Every role reads `unknown` while the
  engine's keeper has not run for five minutes (`oc.sh managers` says so first).
- `oc.sh standing done ROLE DUTY [--next 15m]`: from the holder's own session, its report that a duty's work is
  complete (`done watch check-in`, `done allocator wake`); the next due is the duty's period from now, or `--next`
  (at most 2 h). Duties are the role's: the keeper wakes whoever holds the role when one is due, so a handover
  strands nothing, and no agent arms a timer for a role duty.
- `oc.sh standing ack REV`: the primary acknowledges the watch's coverage notice of revision REV (above).
- `oc.sh standing items watch [--json]`: open session and census items, each with its
  default disposition. The same watch holder gets an `items` nudge every 30 minutes
  while work remains undisposed; a key is raised once until its cause ends.
- `oc.sh standing item watch N --as close|stay|dan|owner|release|steer|todo|default
  [--until ISO] [--force] [--why REF]`: only the watch holder disposes. `stay` needs
  an expiry; `steer` and `todo` record an act the holder already performed and need
  its handle in `--why`. `owner` sends a card naming the terminal act and the
  final-close deadline to the session's nearest live owner: a job's live Conductor
  (as `Standing seats writes:`), else the Manager on duty; a Manager's goes to the
  Desk, else Dan. A departure from the default, and explicit `--force`, needs
  `--why`. An owner refusal records nothing. A stay whose hold ends, or a `dan`,
  `owner`, `steer` or `todo` seven days old, reopens if its cause remains, except
  `close_stuck`, `release_stuck`, `class_unknown`, `work_cut_by_close` and
  `envelope_unreviewed`, which have no term. A default is judged again when its
  program's state changes, so a job's item becomes `close` once its program is done.
  Stale, pending or absent card evidence ends neither a cause nor a stay: only a
  current card can prove removal or early hold release. Explicit `--until` expiry
  still reopens a stay without a current card.
- `oc.sh standing item raise|clear --json FILE|-`: the census's one JSON array of
  items or keys, with an opaque scalar generation. An unopenable store exits
  non-zero and writes nothing. Census reasons do not use the session catalogue.
  The census producer sets `detail.after_arrival: true` once the destination
  declares arrival: `dan` then replaces the default steer to `detail.owner`;
  Workflowy lines always default to `dan`. No arrival registry is added.
- After 24 hours the keeper hands a still-new watch item on by its default: `close`
  or `owner` to the session's owner, as `owner` does, else to Dan when no owner can
  be named; `dan` (such as `close_stuck` and `release_stuck`) to Dan. It disposes it
  as `keeper`, reference `undisposed:24h`, unattested, with the path taken. It
  releases an orphaned hold itself (`keeper`, `orphaned:24h`). An item with no
  default ends by the host's rule. An OpenCode item still standing at its deadline
  (48 hours with no boundary) gets OpenCode's own abort from the keeper, never on a
  Manager, a held session or one active within 48 hours. Cards to the Manager, the
  Desk and Dan enter the inbox's existing batch under the delivery-table kind
  `watch-item`; they do not wake the inbox model.
- `oc.sh seat cancel ses_… --note TEXT`: OpenCode's own abort of the session's turn
  (the owner card's OpenCode terminal act); it never closes or deletes the session.
- `oc.sh managers` prints `Reaping:`: the host's `health.lifecycle` resident and
  past-grace counts beside Meta's watch queue count and oldest current item age.
  Missing readings show `unknown`, never zero. Neon's stall and context watchdog
  read Meta's stored card boundary and context, with no host call of their own.
- `oc.sh standing delivery [--json]`: the delivery table in words, class by class, as the inbox's job page carries it;
  a table that does not load says why.
- `oc.sh standing wait-on ["[ap:PROG]" [--clear]] [--json]`: the Manager's mark that Dan is waiting on a program
  (`seats_waits`): while it stands, the program's finish, HALT, death or error stop reaches the primary at once, and
  its question (a `question` ring, or a message the inbox holds) goes at once to the Desk first, reaching the primary
  at once if the Desk does not take it. The delivery of its finish at once clears it by itself (`inbox_agent log`: `⏳ … Dan's wait on it ends`); a
  HALT or an error stop leaves it standing; `--clear` clears it now. With no program it lists the marks in one line, as `oc.sh managers` shows them
  (`Dan waits on:`, only while one stands). A program whose status-page entry [ap:153CP4] says `class: critical` is
  sent at once the same way, unmarked.
- `oc.sh standing migrate [--apply]`: the release's one-time move of the two registries into the store, numbered as
  their pages are titled, with the inbox's queue (an open window cut to the delivery table's) and its watches (open
  ones stay open; ones that rang rest with the kind they rang, so the same state never rings again); `--apply` writes
  once (a second run changes nothing) and renames both state files `state.json.migrated`.
- A role's page or session of any tenure is a record that redirects: `oc.sh steer "[ap:‹an old allocator page›]"`
  reaches the allocator's holder now, with one line saying so; `oc.sh steer --manager allocator` reaches it too. A
  retired holder's verbs print `You are retired: Inbox-040 holds the inbox; end your turn.` and change nothing.
- `oc.sh inbox_agent start|stop|beat` and `oc.sh allocator_agent start|stop|beat` are one release's shims onto these.

**The engine's keeper** (`oc.sh engine`, `scripts/engine/keeper.py`, the system unit `oc-engine.service`) runs one
pass every five seconds: it settles a send whose outcome a crash left unknown, looks at every watched program (the
Switchboard's step, *The inbox agent*, Watches), wakes each due duty on the role's holder now, sends and collects the
inbox's batch (retrying busy standing-role relays and busy inbox arrivals every 30 s rather than failing or dropping
them; busy is the Door receipt's typed `send_busy` code, never its words), re-nudges an item left undisposed, tells the primary when the watch's
coverage changes, and **recovers** a standing seat proved dead: a holder its backend calls gone (OpenCode 404, the host's
gone or archived with nothing to resume; Antigravity standing holders follow Claude's same-execution resume rule when
proved gone on an active tenure, stay owned across warm restarts, and hand over cleanly after explicit `stop` + bounded
`close` + `hand-over`) or whose family is at its wall is handed over (ending `recovered`), at most
once per role per 30 minutes, and the primary hears of it in the next batch; a second failure inside the 30 minutes, or
a successor's start that fails, goes to the primary at once. Quietness is never proof, and an unreadable backend
decides nothing. The look runs outside the pass ([ap:RKOXZ0]): one detached `oc.sh standing ensure` child on the
keeper's store (the same records, compare-and-swap and window, under the keeper's own deadline, so a recovery that
cannot reach Workflowy before writing still waits), never a second while it lives (its witness, `recovery-look.json`
beside the store, outlives a keeper restart); the pass names its pid, then its exit and lines (`recovery` step). While
it runs, every duty resolves the old holder until the child's commit, as on the passes before the look. Each call a
pass makes into the Workflowy daemon gets at most 25 s (`WORKFLOWY_DEADLINE`, its retries
included), and the pass gets 60 s of total Workflowy waiting (`WORKFLOWY_TOTAL`), inside the same `PassDeadline`
([ap:XIMNDR]). The first call with no answer, or the spent total, makes the rest of that pass go on without Workflowy
and names the cause on the same `workflowy` line. The duties that need no Workflowy answer still run in it (a wake,
a nudge, the batch to the last adopted primary, the coverage notice); what needs one waits for the next pass, never
decided from the missing answer, and the pass's errors say `workflowy: unreachable`, on its end beat and on the first
beat of every pass after it until one ends without a miss (so the heartbeat says it all through an outage, though each
such pass begins as soon as the last ends). Every Claude host call a pass makes (the Door's sends and receipts, the
inbox batch's relay and reply read, Meta's Catalog, a check, a ring) gets 10 s (`CLAUDE_HOST_CALL`: the host is
local, so no answer by then is a stalled host) and the same 60 s total on that `PassDeadline`'s own Claude host leg
(Desk-316): a host call with no answer, or the spent total, refuses the rest of that pass's host calls (never its
Workflowy calls), and the errors say `claude host: unreachable` the same way. A send that must first resume an ended
Claude session watches its readiness for the Door's 5 s at most (never more than the leg has left), not an hour;
still not ready, nothing is sent (the Door refuses it; a relay says NOT SENT), and the pass says so as a `claude host`
step, not an error. A relay whose target is still starting on a later pass is held as a busy holder's is, tried again
after 30 s; a held line never holds back the inbox's other batches (urgent ones go at once), and past its delivery
window (15 min from the reply it relays) it fails and its item rides the next batch. A relay not sent then (a steer or Send the host never got
included) waits whole for the next pass, one handed over keeps its receipt id, and nothing is resent; the batch's relay watches a Claude target's delivery 5 s (the Door's), not `oc.sh steer`'s 120. A stood-down
role is left alone. `oc.sh engine status` shows its last pass, steps and errors,
the engine check's last look, alarm and recovery, and the daily pass's newest run; `oc.sh engine pass` runs one pass by
hand; `oc.sh engine install` writes the system units (sudo -n: the keeper's, the engine check's service and timer,
the daily pass's and the Desk sweep's), reloads systemd, enables the keeper at boot without starting it and starts the
three timers (`--print`
shows the units and the commands); `sudo systemctl start oc-engine` starts the keeper. At boot its first recovery waits until OpenCode, the Claude host and a Workflowy tab
answer. The sentinel tripwire's halt freezes it. `oc.sh standing ensure [--dry-run]` is one recovery pass, the keeper's own look and by hand;
`scripts/start_after_reboot.sh` still runs it after waiting briefly for those three, harmlessly beside the keeper.
The unit's `ProtectSystem=full` gives the keeper its own copy of the mounts, taken when it starts. Its Workflowy
client reads the daemon's `broker_token` under `/mnt/c` (`oc_view._token_candidates`). So when `/mnt/c` drops with
`Input/output error` and is remounted by hand, the remount does not reach a running keeper: its meta and mirror steps
keep raising `no Workflowy MCP bearer token found` until `oc.sh engine restart` (2026-12-15). A unit run by a timer
gets a fresh copy of the mounts each time it starts.

**The engine check** (`oc.sh engine check`, `scripts/oc_engine.py`; the system timer `oc-engine-check.timer`, every
minute) watches the keeper from outside it. When the keeper has not been seen passing for five minutes (the heartbeat's
own rule), counted from its newest pass or a deliberate start of its unit, the check tells the primary Manager at once,
once per outage: what is wrong and since when (hung, stopped, restarting over and over, frozen with no tripwire halt
standing, or its store unopenable within 5 s), what that means, and the commands to look and to restart (a hung keeper
or a held store: `oc.sh engine restart`, which captures it first, below). It tells once more when passes resume. A keeper that passes but whose heartbeat says it cannot read its delivery table is an outage
of its own (`table`), told once, and once more when a restart reads a table again. So is a keeper whose heartbeat has
said at every look for fifteen minutes that its passes cannot reach Workflowy (`workflowy`, counted from the first look
that saw it; a shorter gap is quiet, and a silent keeper is still told at five minutes), told once, and once more when a
pass reaches Workflowy again. So is a step of its passes that raised at one look and still raises at the next (`step`:
a keeper step that raises is not a passing heartbeat; its other steps still run), told once with the step's error, and
once more when that step passes again. It commits a keyed system notice directly through `Mail.send` to
`role:primary`, never the covering inbox, and immediately kicks that holder's system `oc-mail-<runtime>.service`
through `Mail.launch_worker`, even with the keeper stopped. Read-only receipt polling lasts at most ten seconds;
pending is not delivery. Both alarm and recovery attempts are reconciled before either judge, with sixty-second
re-kicks of the same row and fresh sequence keys for escalations or returned retries. Each job sends independently.
An unreadable store or non-live Mail authority refuses the send without a native fallback; the incident stays owed.
It stays quiet while the tripwire's halt holds the keeper frozen. Its memory is `engine-check.json` beside the store,
never in it. It never restarts, stops or thaws the keeper; its only store mutation is Mail admission.
`--dry-run` looks and prints what it would send, changing nothing; `--drill hung|stopped|restarting|frozen|unreadable|
table|workflowy|step|recovered` composes that message as of now and routes it the same way as a dry run. The same look
then watches the background jobs (`JOBS` in `scripts/oc_engine.py`: the systemd rows of ✅ A HEALTHY SYSTEM [ap:813C0E],
`wsl-backup-library.service` included: its own `wsl-backup-library.timer` at 05:35 is its switch, never the daily backup
unit's success) from systemd's own record, and tells the primary once when a job's runs keep failing, a run hangs, none has ended well
for its period and an hour more, a systemd unit in `JOBS` is not installed (`LoadState=not-found`, lasting five minutes),
a service stays down, or the exporter's bookmark stands still while the journal grows,
and once more when it runs well again; an installed unit switched off in place is quiet (deleting a listed unit file via
`--uninstall` raises `UNINSTALLED` until reinstalled or removed from `JOBS`). `JOBS` also holds the seven parts with no
systemd unit described here, the four Tailscale rows (below), `native-surface` (`docs/native-surface.md`) and, since the
Desk cutover of 2026-12-10 (`47d6b4e0`), the Desk's two rows: `oc-desk-sweep` (a system timer running `oc.sh desk sweep`
every minute) and `desk-health` (`desk_health_reading`, a read-only look at the Desk's tables in `engine.sqlite3`;
`docs/architecture/opc-engine-check.md` §3), plus `mail-health`: 43 rows in all. `mail-health` reads
`Room.mail_health()` and the three mail units' failed states: overdue pending messages with a live holder, stuck
sending attempts and overdue scheduled uncertainty probes are faults; parked uncertainty (`next_look_at IS NULL`)
and future probes are informational only. An unreadable Room is `unknown`, never green.
`desk-health` is quiet (`off`) until the Desk's protocol
reads live; after that it reports a problem when the sweep has stamped no heartbeat (or its heartbeat is five minutes
old while Desk messages are active), when a non-legacy Desk ruling or notice has been pending or delivering in Mail
(`msg_messages`, which owns every Desk delivery since W2-C) for ten minutes, when one is uncertain or returned (before
the mailbox table exists it reads `desk_rulings.delivery_state` instead), when any run is `abandoned` (runs carry no
legacy filter), or when `memory/rulings` or `memory/desk-modes.yaml` is still in nexus-data's `HEAD`. A problem lasting five minutes
(`STALE_AFTER`) makes the row down. Four must give a real answer, its whole body read within 5 s (`REAL_ANSWER_WAIT`; `WATCHDOG_ANSWERS`):
OpenCode's `/api/info` with its PID (its CPU between two looks, read from `/proc`, is shown and never alarms); the NEXUS
daemon's read-only control snapshot (a GET of `/_nexus/drain` with the existing bearer, never a drain); the Claude
host's health with its session counts, set against the native `claude` processes counted in `/proc` and judged as two
rows (`claude-host-health`: answered in time; `claude-host`: 20 or more processes above the host's busy/active sessions,
`CLAUDE_PROCESS_EXCESS`, is trouble, a count rising across three consecutive looks above that line is named, and while
its alarm stands it tells again each time the count reaches 20 above the count it last told); the host-live count and
both gaps are shown beside it ([ap:O1GL9M]); and Dan's Workflowy workspace tab (`workflowy-tab`, [ap:CJAZVV]): the
NEXUS broker's registered pages (`system.broker.status`, read through `scripts/oc_workflowy_tab.py`), of which only
`oc_workflowy_tab.workspace_endpoints` says which is the workspace tab. Every registered page counts for now, so a
stray Workflowy page hides a missing workspace tab (Dan's accepted limitation, [ap:BQXKNA]). With none registered, the
check opens one replacement tab (`replace_workspace_tab`: read the broker again so a returning tab wins, resolve the
one enabled personal NEXUS Chrome profile, then one `open_tab`), once per episode until the row is ok again; a failure
before the launch is said and tried at the next look, a failed launch is said and never repeated, and a dry run or a
tripwire halt opens nothing. It never closes or changes a tab. One of these four that stays bad for fifteen minutes
(`FAILING_AFTER`) is down, told once; once good again it reads `watching` until fifteen quiet minutes have passed
(`CALM_AFTER`). The other three are watched only by whether each answers, within
3 s: the payload proxy (4097) and the Manager App (9911) take a connection, and the two Windows tasks' files are fresh
(`oc-tripwire-e`'s `C:\ProgramData\oc-tripwire\state.json`, its heartbeat every 5 minutes; `wsl-backup-watchdog`'s
`E:\WSL-Backup\receipts\watchdog-last.json`, hourly: each within two of its periods and a minute); one that has not
answered for five minutes is down, told once. Answering is not health: their own status commands are the daily pass's to
read. `oc.sh engine status` lists every job not ok.

The same minute check reads **Windows Tailscale and the actual Serve pages**: the Windows service, `BackendState`,
health warnings, desktop online state, the three expected Serve mappings, and complete HTTPS GETs of the Manager
App's `/m` and ports 8501 and 8505. Windows curl verifies TLS and finishes each body within five seconds.
One shared parallel reading supplies four independent rows (`tailscale`, `tailscale-443`, `tailscale-8501`,
`tailscale-8505`), so a broken dashboard never hides a later App outage. The 443 row also reports
a Windows loopback `/m` GET, to distinguish an App failure from the Serve path. These rows reuse the existing
five-minute sustained-outage rule and one recovery, not the other real-answer watchdogs' fifteen-minute window.
A failure is retried after three seconds; a still-non-running Windows service gets `Restart-Service Tailscale`, and a
missing Serve entry gets `tailscale serve --bg --yes --https=PORT http://127.0.0.1:TARGET`. Every attempt and outcome
is logged to `journalctl -u oc-engine-check`; after repairs it pauses three seconds and verifies again. A health
warning, non-Running backend state or failing App/A100 backend is reported, not treated as permission to restart
that app or a running Windows Tailscale service. An existing different Serve target is reported, not overwritten. A failed Windows permission
check remains unhealthy; service-control rights must be supplied on Windows if needed. Dry runs and tripwire halts
perform no repairs.

Tailscale alarms use the existing at-once primary-Manager notice, whose local delivery does not use the tailnet.
Dan can read it at **https://mgr.example-app.test/m**, the existing Cloudflare backup door, without Tailscale.
This is not an iPhone push notification, and if the App itself is down the backup door cannot show its conversation
either. No email or phone-push transport is configured here. The check is a fresh process each minute from published
`origin/main`: pushing the change activates it on the next timer look; no keeper or App restart is required.

**Capture before a restart** (`oc.sh engine capture`, `oc.sh engine restart`, `scripts/engine/capture.py`; Dan's
authorization [ap:16HJLP], after a restart lost what a hung keeper was stuck on, [ap:NQ8WW9]). `oc.sh engine run` arms
the keeper before its first pass (its first journal line says so, or why not): on SIGUSR2, `faulthandler` writes every
thread's stack from C into its spool, `captures/keeper-‹pid›.spool` beside the store, then a Python handler appends, once
the main thread runs Python, every thread by name, every loop's pending asyncio tasks with their await chains, and the
keeper's pass, step and that pass's Workflowy deadline. `oc.sh engine capture` takes one: the heartbeat's pid and
systemd's MainPID, each verified from `/proc` (alive, running `oc_engine.py run`), signalled through a pidfd and only
when armed (a keeper started before the capture landed is never signalled: SIGUSR2 would end it). What the signal added
within 10 s goes to `captures/‹UTC stamp›-pid‹pid›/` (`faulthandler.txt`, `python.txt` and `capture.json`, the record);
the command prints that folder or precisely why it failed, never a stack (exit 0 captured or partial, 1 failed).
`oc.sh engine restart` is the remedy the `hung` and `unreadable` alarms name: the capture first, then `sudo -n systemctl
restart oc-engine`, its outcome added to the capture's record. A failed capture is said first and never holds the
restart (exit 0 captured and restarted, 3 restarted with the capture failed, 2 not restarted). Nothing prunes the
captures but the empty spools of keepers gone.

**The daily pass** (`oc.sh engine daily`; the system timer `oc-engine-daily.timer`, once a day at 11:30 UTC, not
persistent) is the model's look on top of the minute check, for what a script gets wrong (Dan, [ap:ZHTJD0]). It starts
one fresh Claude seat (Opus 5.5 xhigh) through the Desk's launcher, `memory.seats.start_seat`, with the doctrine
`agents/memory/engine-daily.md` as its system prompt, and a first message saying where to look and what to check: the
system up and documented, the documentation against the scripts, the scripts against their files on disk, the files
against the databases, every listed sentinel present, the health of the six with no systemd unit through their own status
commands, landed-vs-live activation drift (installed unit templates, root-installed pinned copies `oc-tripwire` and
`oc-memory-cap`, resident daemon commit lag verified by component path diff against `origin/main`, and expired dated
policy exceptions), the runs, Git, the archives and the sizes, with the minute
check's word at its last look (never told again). The seat may fix documentation (Workflowy pages in place, `docs/*.md`
committed and pushed), never a script, a unit, a config file or a database; when something is really wrong it tells
the inbox once (`oc.sh steer --manager --asks --file ‹file›`, refused over 1,500 characters, so the evidence stays in
its report), else nobody; it writes `report.md` in its run folder,
`engine/daily/DP-‹UTC stamp›/` beside the store (with `run.json` and `brief.md`, what it was told). It starts nothing
while the previous pass's seat still works or the tripwire's halt stands; a seat that cannot start fails the unit (exit
3), and the minute check, which watches `oc-engine-daily` among its jobs, tells the primary. `--dry-run` prints what it
would look at, starting and writing nothing.

**The journal** (`engine_events` in the engine's store, spec §21) is the engine's one record of what it saw and did: a
closed list of kinds (`store.EVENT_KINDS`, unit 2's spec [ap:VXED27] §7), each with one writer and one meaning.
Program Core's observations: `seat.started`, `seat.ended` (phase done · attention · failed · waiting · gone, told
from the session's `card/1`), `steer.arrived`
(with its cause), `leg.changed` (a landed leg's with the `episode` its landing is attributed to), `conductor.seated`,
`conductor.gone`, and the coarse lifecycle facts the state machine reads, never rung and never in the inbox's log
(`oc_inbox_agent.RECORD_ONLY`, beside `pause.changed`): `session.closed` (its `proof` and typed `decider`),
`session.captured`, `session.forgotten` (its `decider`), and the hold step's `hold.admitted`, `hold.released`,
`hold.refused`, `hold.orphaned`. The Switchboard's verdicts and decisions:
`socket.landed`, `seat.halted`, `seat.gone`, `seat.failed`, `seat.rested`, `seat.stalled`, `seat.waiting` (the
watches' turn-end verdicts, classed by the delivery table), `timer.fired`, `commitment.changed`, `action.done`. Each row
is written by the store for the module that records it, inside that module's own transaction; an unknown kind, or a
kind recorded by a module that is not its writer, is refused. Stepped retention (P3 E3.2) prunes rows older than 30 days
in bounded 500-of-2,000 indexed `(age, rowid)` steps (at most one step or hourly piece per keeper pass), and
`Switchboard.housekeeping` closes watches quiet for 7 days in a pass of its own. `oc.sh inbox_agent log` reads it beside `log.jsonl`; `oc.sh meta changes` and
`oc.sh switchboard status` read it too.

## Program Core and the Switchboard: `oc.sh meta` and `oc.sh switchboard`

Unit 2 of the engine (spec [ap:VXED27]; what it is, in short: ⚙️ [ap:UTKAIP]), two steps of the keeper's pass on the
same store. **Program Core** (Dan's name; `Meta` in the code and the spec, `scripts/engine/meta/`) is the session and
program record: one read-only answer to five questions (a session, a socket, a program, the overview, the changes since
a cursor), from four feeds it reads once a pass (the Claude host's catalog, OpenCode's session list, the host's stored
Antigravity cards, the NEXUS write journal) into an index in the store that `oc.sh meta rebuild` can drop. Every
session's state is its `card/1` (P3 E2.1): `phase(card)` through one table (busy · waiting · idle · ended · attention ·
`UNKNOWN`; a done session that owns open Switchboard watches reads waiting). Claude's and Neon's cards ride on their feeds'
rows through part 2's adapters (a pending, behind or missing card reads `UNKNOWN`); OpenCode's is written by Program
Core's card writer and kept as the row's `facts.card1`. An `agy-` session (a native Neon seat) is a first-class session,
read through `changes`, `select` and `inputs` only, never the host's `state`. A host that does not advertise
`antigravity_feed` leaves the feed `not offered` (its cursor row: `silent: host predates antigravity_feed`), which
changes nothing for Claude, OpenCode or Workflowy. Durable record kinds live separately in
`engine.meta.records` (`meta.records`, independent of the index); rebuilding the index never drops kinds or retype
history. A source it cannot read is `UNKNOWN` in the
answer's coverage, never idle or gone. **The Switchboard** (`scripts/engine/switchboard/`) acts on what Program Core
records: watches, commitments, the death and hang signals, and the rules in `config/switchboard_rules.toml`.

- `oc.sh meta` (`scripts/oc_meta.py`): the overview; `me`; `session ‹id›`; `socket "[ap:S]"`; `program "[ap:P]"
  [--now] [--shape [--svg | --mermaid]] [--fresh]` (`--now`: each running line · leg · socket · worker · since;
  `--fresh` reads that program from its sources instead of the index); `changes [--since N]`; `rebuild [--dry-run]`;
  `backfill [--dry-run]`; `export "[ap:P]"` (rewrites that program's diary and shape); `compare ‹reader› ‹handle›`.
  Every verb takes `--json`. Exit 0 known · 3 a source silent · 4 not found. A count it can read only in part says
  `at least N, unread: ‹backends›`, never 0.
- **Record kinds** (typed-state contract [ap:K8CN9Y]): `kind "[ap:X]"` reads one stored row; `kinds ["[ap:P]"]
  [--unknown]` lists stored rows by AP. These are artifact kinds, not the program's `quick|full` mode or its current
  state. The list is `config/record_kinds.toml`: nineteen program kinds in seven families, `page` and `unknown`, with
  the Docket's disjoint entry vocabulary alongside. `retype "[ap:X]" KIND --by WHO --why-file F` intentionally changes
  a kind and appends its actor, old kind, new kind and reason in one transaction; `--by-file` and `--why` are twins,
  and `-` reads stdin. `backfill-kinds [--snapshot PATH] [--archives DIR] [--dry-run]` judges absent APs once from the
  daemon's nodes snapshot and the export archives, using tag, exact title, typed note facts, then position; it never
  re-judges stored rows, including `unknown`. Dry runs open the engine store read-only and create no tables. The
  Python API is `engine.meta.records.record(store, ap)`, `records(store, program=None, kind=None)`,
  `unknown(store, program=None)`, `retype(store, ap, kind, by, why)` and
  `backfill_kinds(store, *, snapshot=None, archives=True, source="backfill", dry_run=False)`. The hourly caller uses
  `read_snapshot(snapshot=None) -> (path, nodes)` once, then passes that same nodes list as `snapshot` with
  `archives=False, source="inferred"` over the same live corpus, pages outside programs included. A snapshot path
  still works, and the default still reads the daemon's manifest. The keeper also infers new AP-bearing direct
  children in its existing tracked-root child read, within a pass or two; nested records and outside pages wait at
  most about an hour plus snapshot lag. The same hourly snapshot reconciles every stored AP's `carriers`, `node`
  (only one live carrier) and `seen_at`, never its kind, in stepped 500-row `ap`-ordered transactions over one compact
  in-memory carrier map dropped when the cycle finishes (inferred kinds past 500 rows step the same way). The step also reads NEXUS journal `births`: a
  historical line whose explicit `record_kind` is readable becomes a `source: birth` row, replacing `inferred` or
  `backfill`, never `retype` or another birth. An unlisted word is stored as `unknown` with the word retained in
  `rule`; an explicit historical birth row keeps its received provenance, and a historical derivative copies its
  source's stored kind. NEXUS accepts neither `record_kind` nor birth `refs` — a stale argument is refused as removed /
  omitted — and its internal kind-inheritance forwarding is gone too; a new birth carries node and AP identity only,
  so its authoritative received kind is not known, nothing is stored for it, and inference supplies a typed
  judgment. `kindless [--since TIME]
  [--json]` lists those kindless program births from the journal, grouped by creator; TIME is epoch seconds or ISO
  time. It is a historical and creator-side diagnostic, not a lever on NEXUS policy. Typing failures are reported
  without stopping the pass.
  Reads return no
  stored answer when the Overlay is missing or unreadable, so a caller retains its own Workflowy reading. Nothing
  writes kinds into Workflowy. `anchor_ids` supplies the shared leading-only, case-insensitive AP reader and its
  0/1/N carrier lookup; copied names never select an arbitrary UUID.
- **Waits, milestones and stop** (U04, spec [ap:06TT8A]): beside its unchanged `status`, a program's `records` carry
  `waits` and `milestones` (each `{items, coverage, revision, read_at}`, coverage `ok`, `stale`, `unknown` or
  `conflict`) and `stop`, its halt episode from the card record ([program cards](program-cards.md)). `program` prints
  them under its status line: `Stop: since ‹time or unknown› · N stop(s) · last ‹time› · waiting on N open wait(s)`
  (`Stop: none recorded` when the card record holds none), `Waits: N open · coverage ‹state›[: ‹why›]` and
  `Milestones: N · coverage ‹state›`; what Program Core cannot read prints `unknown`, never 0, and `--json` carries
  all three in `records`. A wait ends only on a positive record (applied, withdrawn, resumed, superseded, finished);
  old records are read, never rewritten, and what they cannot say reads `unknown`. The shape (`--shape`,
  `shape.json`) takes each leg's status from the same leg rows as the program view, the journal giving only its times;
  a leg known only from the rows is listed in `unplaced`, never drawn, and `shape.journal` and the `coverage` sentence
  name where the program's journal begins (the store keeps 30 days) instead of claiming its first day.
- **Session lifecycle** (U05, design [ap:E7O4O0] §2.5–3.3): a leg is a direct child whose stored record kind is
  `socket` (no name tag decides; a leg row a stored kind contradicts leaves the views). A leg row records its landing's
  episode (`execution_id`, `message_uuid`; `attributed` `named` by the Result's own header lines right after its
  heading, else `observed`) and the note's `note_revision`; an earlier episode's Result does not land the socket, so a
  follow-up (a send stamp `launch` or `follow-up`, the session's `assignment`) reopens it as `running` until its own
  Result; a question does not. OpenCode's phase is one decision, `engine.meta.opencode.observe` (through
  `oc_seat.wait_phase`): a pending inbox reads `waiting`, an unreadable work read `unknown`, archive is a fact and
  only a 404 is `gone`; the step commits OpenCode's sessions, events and cursor in their own `meta` transaction
  before the Claude host is first asked (P3 E1.2: a host that never answers delays no OpenCode card; the rest of
  the pass is planned with them in memory) and reads an idle session's inbox when it is updated (CF-06). Session rows take a store-wide `version` under an index identity (`index.session_changes`). Each start
  stamps `lifetime_class` (`vocab`, a Manager's launch labels `manager`; SessionView reads it, `unknown` unstamped);
  `Meta.claims(ids)` reads standing, base and watch claims (a base claim only while the session is a value in the
  seat-base map `packages/seatbases.json`, P3 [ap:Y1I5DT] E1.4); `engine.meta.holds.decider(kind, ref, attested)` is
  the typed decider (`attested` true only where the host proved the caller; `keeper` is the engine's own rule). The
  step records `session.closed` when a Claude card's owner turns `gone` or a Neon card's absence is proved (decider:
  the card's typed `decider`, carried unchanged, else `collector` for `close_reason: collected`, else `unknown`) and
  `session.forgotten` (decider `unknown`) for a session gone with no History prune; the hourly housekeeping records
  History's captures and prunes past its `history.facts` cursor (decider `history`).
- **Holds** (P3 E1.5, E1.6): after each step the keeper's `Meta.admit_holds` admits tenure, then base claims of
  Claude and Neon sessions as holds on their cards (`seat_turn.hold`; a watch claim never), releases a hold whose claim
  ended with a record (a handover or stand-down; leaving the seat-base map) with decider `keeper`, and records a hold
  whose claim is gone with no record on two passes as `hold.orphaned`. It does nothing until the host lists `hold`
  (`health.implemented`, `antigravity_operations`, read once a minute while neither lists it, then once a pass);
  `seat_turn.hold`, `release` and `close` answer `not_advertised`
  until then, with no fallback, and refuse OpenCode (`no_holds`, `no_process`). `oc.sh seat close ID [--force]
  [--why REF] [--decider dan|manager]` is the by-hand close: the calling session's decider, its private binding passed
  for the host to prove; with no calling session `--decider` is required. Every start that names a socket stamps
  `oc_landing.result_boundary` on the input it sends, its id chosen before the send (P3 E1.3): fresh starts,
  dispatches and forks keep it with their first-input record, and a follow-up (`resume`) stamps its own input.
- **The files:** each program's diary (`events.jsonl`, its journal events, appended) and shape (`shape.json`) under
  `‹library_dir›/engine/programs/‹program›/`, written by the keeper's Program Core step. They are exports, rebuildable,
  never read to decide anything; backed up as group L ([backup](backup.md)).
- `oc.sh switchboard` (`scripts/oc_switchboard.py`): `watch --session S [--program P] [--owner ADDR] [--with S2 …
  --all]` (wake the owner when the session ends; a row that outlives its waiter) · `commit --program P --after S
  --start "[ap:SOCKET]" --agent A [--command quick|dispatch]` · `confirm N` · `cancel N --why-file W` · `resume N
  --ruling "[ap:DECISION]"` · `status [--program P] [--since 2h] [--mirror] [--json]` · `off --why-file W [--program P]` ·
  `on --why-file W [--program P]`. Exit 0 done · 1 refused (nothing changed). The return loop's verbs:
  `return-status [--program P] [--json]` (read only; its `switch` field shows stage 1 or 2) · `return-arm --file F
  [--json]` (called by `oc.sh step` for an adopted program) · `note --program P --id ID --file F [--json]` ·
  `return-message --file F` · `return-message-receipt --file F` (exit 0 acknowledged · 2 malformed · 3 incomplete,
  the same request reconciles · 4 refused). Internal: `return-action --id ID` (the detached action child) ·
  `return-fork-proof --id A --attempt N --candidate K [--json]` (the fork lane's return proof: 0 bound or adopted ·
  2 malformed · 4 refused). Forms, the `then` grammar, failures and recovery:
  [conductor-return-loop.md](conductor-return-loop.md); the fork lane: [conductor-forks.md](conductor-forks.md).
- **The return loop, adopted per program** (its own `return_loop: adopted` plus stage 2; installing it adopts no
  program): the Switchboard holds every wait `oc.sh step` starts, a rule the Conductor wrote handles a plain
  outcome, and anything else reaches the current Conductor with the queued lines. **A quiet note** works for every
  program: `oc.sh steer "[ap:PROG]" --note --note-id ID --file F` records the note in the program's 📁 Working notes
  and queues one line through `oc.sh switchboard note`, sending nothing; a ruling, Dan's words or a relayed question
  still goes at once. `--queue` is different: a real steer that waits out an open turn and is then sent. A question
  (`oc.sh ask`) to a program's current Conductor carries the queued lines inside the same input.
- **Stage 1, every program:** a background wait (`oc_seat.sh wait`) is mirrored as a watch row, and the Switchboard
  records what it would have done, starting and waking nothing (`status --mirror`). Every Conductor start's watch for
  the Manager on duty, and the alert when a program's Conductor is gone, run in every stage.
- **Stage 2, opt-in per program:** `on --program "[ap:P]"`. Its watches are delivered (the owner is woken when the
  session ends, a successor Conductor in its place), and its commitments fire. `--then-start` on `oc_seat.sh quick`,
  `dispatch` and `fork` (or `commit` by hand) arms one commitment per entry of the author socket's `prompt_for` as the
  author starts, after a check that refuses with nothing started. When the author lands clear (`launch: clear`) and every check passes, the Switchboard starts
  the worker and watches it for the Conductor, without waking it. The start never holds the keeper's pass: it runs
  detached (capped at 600 s, its output and exit status under `seat-starts/` beside the store), and the first pass
  after it ends settles it once from its exit (killed at its cap, or dead with no status, by its socket's sessions);
  it is never made twice. A failed check (a `launch: hold` among them) wakes
  the Conductor, naming the check; so does the worker's own landing. What it did meanwhile rides the next message
  that reaches the Conductor, under `From the Switchboard, not Dan`. While a commitment is armed on a socket, every
  other start on that socket is refused, `--force` included (`oc.sh switchboard cancel N` first). `off` stops every start and Conductor wake at once; looking and recording go on,
  and so do the Manager on duty's rings and the alert when a Conductor is gone.

## Paused programs: `oc.sh pause`

Dan's ⏸: a program set aside on purpose, resumable and not over (spec [ap:2UPBBM]). Its record is one `program_pause`
block in the root note holding only Dan's acts (when, by whom, through which door, why; when he unpaused it);
`scripts/oc_pause.py` is its only writer, and Program Core alone decides from it whether a pause is in force
(`engine.meta.rules.pause_now`; `oc.sh meta program "[ap:P]"` prints `⏸ paused since … by … · underlying …`). Every
view asks that answer: the 📇 cards' Paused group, the Programs rows and their ⋯, NOW, find and the boom (⏸; *Needs
you* is ✋), the status scan's word *Paused*, the archive.

- `oc.sh pause "[ap:ROOT]" --by Dan [--why-file F] [--ref "[ap:…]"] [--via app:desktop|app:phone|cli] [--json]
  [--dry-run]` pauses; `--undo --by Dan [--ref "[ap:…]"]` unpauses; `--status [--json]` prints Program Core's answer,
  read fresh, and writes nothing. Dan's word only: any `--by` but `Dan` is a usage refusal, and a Manager acting on his
  recorded word cites it with `--ref`. The App's ⋯ **⏸ Pause** and **▶ Unpause** (Programs and the Running strip,
  desktop and phone; one press, no confirmation) run it through the seal queue.
- It takes the seal's per-program lock and writes nothing when it refuses: exit 3 for a sealed program (*Unseal it
  first*), a record that has left Workflowy, an unreadable root or one that is not a program, and, for a pause, a
  member working now; exit 4 when it cannot tell whether the program is sealed or working, Workflowy did not answer or
  refused the account, or another press held the lock. An act already so is a no-op (exit 0, saying which); a write
  its read-back did not confirm is exit 5, never re-sent.
- While a pause is in force the program is never sealed by age (*Archive daily*), never offered for seal (not
  *Finished* in the scan, never *Finished and forgettable*, never *✓ Seal and accept*) and never archived with an old
  Manager Session (*Carry forward*). Release stays offered for a full program and a paused quick program offers none;
  Dan's own Seal is admitted and ends the pause. It also ends when the program is picked back up: a resume (`oc.sh
  launch --resume`, or the explicit follow-up line steered to its Conductor: `oc.sh steer --rules` with text opening
  `follow-up [ap:X]:`) or its work (a socket created or a program session started). A plain ruling, a question
  (`--asks`), an allocator line, the host restarting an ended Conductor process, or silence never ends it, nor lifts
  its allocator `release: resume` hold, and no age does (the steer says so on one line). A halted program's question
  waits on its card and is back in *Needs you* at the unpause.
- Not the allocator's `pause` line (`allocator.state: paused`, a throttle) and not the seal queue's *⏸ Seals are
  paused* bar. `oc.sh records_check` validates the block.

## The frozen state: freeze, unfreeze, frozen, pin, unpin, release

MasterSpec [ap:NMAS6N] §4–§5, §7.1, §8. A page marked `#frozen` (its whole subtree) is finished: the Workflowy daemon refuses every write to it (`frozen_target`, nothing written) while it stays in place, readable, with its handle. A pinned page (`#pinned`) will still be written and cannot be frozen. The daemon keeps a register of freezes and a journal of writes under the archive folder's `state\`; the archive cut moves only frozen pages that waited out the window. A page with neither mark is live: writable, and never moved by the cut. On a frozen page the daemon still allows other trailing tags, completing and uncompleting, and a move of the frozen root as a whole; `#frozen` and `#pinned` themselves change only through the freeze and pin verbs, never through a tag verb or a rename. A `#frozen` typed or deleted by hand is adopted at the daemon's next cache refresh. A refused write, or a change made outside the daemon, makes the root **contested**: the cut never moves it until it is unfrozen or reaffirmed (`node.freeze.reaffirm`, which has no companion command). These commands share `scripts/oc_freeze.py`; each prints what the daemon answered. A daemon without these verbs makes each command say so and change nothing. The daemon's own verbs are `node.freeze`, `unfreeze`, `pin`, `unpin`, `freeze.status`, `freeze.verify`, `freeze.reaffirm`, `freeze.release`, `freeze.release_revoked` and `activity`: `freeze.status` and `activity` only read, and `freeze.verify` records a root it finds changed as contested.

- `oc.sh freeze "[ap:X]" … --basis CODE [--basis-ref "[ap:R]"] [--by WHO]` freezes pages. Basis codes: `accepted_final`, `behind_prefix`, `accepted`, `locked_lineage`, `write_once`, `backfill`. It refuses, before calling the daemon, a program's `📁 Working notes` or `📚 Doctrine pointers` container (a direct child of the root): freeze the finished pages inside it. The daemon refuses a `#prog-root` node, a Cartographer-mapped node and a subtree holding a pinned page.
- `oc.sh unfreeze "[ap:X]" … --reason-file F` reopens pages whose work continues (only pages you own and still work). A node that is only inside a frozen page is refused, naming the root to unfreeze.
- `oc.sh pin | unpin "[ap:X]" … --reason-file F` marks or clears pages that live long.
- `oc.sh frozen "[ap:PROG]" [--all] [--json]` summarizes the program's frozen roots (ripe vs waiting counts), shows any contested/unmarked/unregistered root, and lists the top 20 ripe roots (`+N more ripe roots · --all`), plus pins, release, and work-day evidence (`--all` lists every frozen root; `--json` emits the full payload).
- `oc.sh release "[ap:PROG]" --by Dan --reason-file F [--revoke] [--via app:desktop|app:phone] [--json]`: Dan's word only (or the Manager's on his standing word), never a sweep, timer or Conductor. It records the word and moves nothing: while the release stands (no work write after it and the journal after it read whole), the freeze sweep treats it as satisfying the work-day wait for finished matches written at or before the release, and frozen roots ripen once the grace has passed since the later of the release and their freeze — each only if still frozen, uncontested, verified equal, unpinned and clear of every live or unclear session's socket (none at, inside or above it), and only when a cut runs. A work write in the program ends it. A seal is a different act: it archives the whole program at the next archive run, and discharges nothing its card still owes. The App offers Release beside Seal in Programs and Running ⋯ menus and selection Actions; it uses the same seal queue, records `Dan via app:desktop|app:phone` with reason `pressed Release in the Manager App`, and uses its retained successful queue receipt for Revoke release (Undo, not a fresh release-status check). `--json` uses the seal script's final `{ok, message, refusal:{class}}` contract, including a refusal when the daemon lacks the verbs; the transcript goes to stderr. Releases made elsewhere, or whose queue receipts have aged out, can still be revoked through the CLI.
- `oc.sh card "[ap:PROG]" --result-file F --halted --pin "[ap:HALT]" --pin "[ap:…]"` is the one act at a halt (§8.2): it pins the halt record, its page for the human and every page the program writes when it resumes.
- `oc.sh registry state "[ap:PROG]" [--target "[ap:S]"] [--apply]` writes the root's `program_interface.state` pointer to its one ConductorState (§9.2; dry run by default). It refuses unless the target is the direct root child titled `⚙️ ConductorState ·`, and when two children carry that title; it changes nothing else in the root note. `oc.sh launch` writes it too. Every ConductorState reader takes the pointer, else the one root child titled `⚙️ ConductorState ·`; a pointer that does not resolve, two titled children or a state that does not parse is an error, never a read of another page. `oc.sh records_check` prints the pointer and whether it resolves.
  The pointer-writing command uses the shared headings-only direct-child view
  for Dock and plain roots, without fetching child notes. Completed and globally
  suppressed children are excluded from that view; an already bound pointer
  still undergoes title and explicit-target validation. Canonical state readers
  and their pointer-first resolution are unchanged.
- `oc.sh freeze_sweep "[ap:PROG]" [--all] [--apply] [--json]` (§7.3) freezes what the program's own records already show as finished, by five rules: S1 an accepted FINAL's scope; S2 `prog-steer`/`prog-closed` records, finished Navigator accounts and Conductor Reports, one work day old; S3 a page whose newest real marker heading is a Result, whatever its title, and S4 a completed decision, settled verdict or handoff anywhere beneath the root, each untouched for W work days; S5 any other page directly inside a Working-notes placement, untouched for five complete work days. *What the sweep reads*, below, has each rule's shapes and limits. Dry run by default: summary counts by rule and hold reason, the top 25 actionable candidates (`+N more candidates · --all`), every blocking hold (`pin`, `live socket`, `facts unreadable`), a cap line for routine holds (`already frozen`, `window`, `no work day`, `control record`), and live sessions (ended sessions counted only). `--all` lists every matched page; `--apply` freezes only ungated matches, the outermost one where matches nest, basis `sweep_S1` … `sweep_S5`.
- Records the scripts write are frozen once complete (basis `write_once`): a steer `oc.sh steer --record` writes, and a 💬 Q&A once its answer is in (never while it waits).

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

`bash scripts/oc.sh archive_cut "[ap:PROG]" [--list]` previews a cut; `--apply` moves what ripened. The preview moves nothing and writes no page, but it is not write-free: planning calls `freeze.verify` on every candidate (`read_facts`), and a root found changed is recorded as contested. `oc.sh frozen`, `oc.sh freeze_sweep` without `--apply` and the offline `--snapshot` plan write nothing. A **candidate** is a frozen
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
number and to find the program's sessions. The freeze sweep (`oc.sh freeze_sweep`) is what freezes finished pages from the
program's records; the cut never decides that a page is finished. A program is **held**, and nothing moves, only when a fact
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

`bash scripts/oc.sh archive_daily` previews cuts, quick seals and sealed program archives without writing a page. It is not write-free: like the cut's preview it calls `freeze.verify` on every candidate, so a changed root is contested, and it writes its own `daily-‹UTC›Z.json` report, which `--status` then reads as the newest whole run. Bare `oc.sh archive_schedule` runs this same preview.
The batch shares the seal command's stdlib HTTP client. Seal child notes use the existing out-of-band scry reader
and its owned-file cleanup, so a large live program does not send its subtree as one MCP response. The daemon
forbids file output from archives, which retain the existing in-band read through the stdlib client; quiescence
checks and archive eligibility stay unchanged.
Its timer is on: enabled by Dan's go in safe Workflowy archiving [ap:EYKTCP] (the commissioning checks: MasterSpec [ap:NMAS6N] §11, in the schedule paragraph below), it runs daily at 19:00 UTC; `oc.sh archive_schedule --status` shows the live state. With `--apply`, it seals done quick programs after two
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

For each full program it plans and cuts first, then runs the freeze sweep (§7.3; `oc.sh freeze_sweep`), even after a held
or failed plan. Nothing frozen today can ripen today. The sweep is a dry run unless `--sweep-apply` —
`--apply` alone never applies it, and the scheduled run passes both — whose per-program summary says what it froze or would
freeze, by rule, and what its gates held. Each
line names what moved or would move, the frozen roots still waiting and why, and the sweep's summary. A plan with nothing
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
once a day with no catch-up runs, its service runs `oc.sh archive_schedule --apply`, which claims the day's slot and runs
`oc.sh archive_daily --apply --sweep-apply`: the scheduled run applies each program's freeze sweep as well as the cut and
the archive step. Bare `oc.sh archive_schedule` stays a preview, and `oc.sh archive_daily --apply` typed by hand still
never applies the sweep. It is a **system** unit in
`/etc/systemd/system` running as the installing user (User, Group, HOME), like the backup and History-capture
timers, so a lost home cannot take it. `--install` is the switch: it installs or refreshes the units and then runs `systemctl enable --now`, so no form of it only installs. It is run only on Dan's word (MasterSpec [ap:NMAS6N] §11), from the primary checkout
with `bash scripts/oc.sh archive_schedule --install` (as the user, not root: it calls `sudo -n` itself; rewrites a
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
fixes under Dan's standing ruling [ap:G5MLJR] (any record, live or dead Conductor, or a forklifted Opus 5.5
program; halt only when a fix is dangerous or ambiguous), for Needs a fix only. `daily/schedule/holds.json`
keeps exactly the programs held now, with the day each was first held (a large one held a day or more gets a
"held since" line). `oc.sh archive_schedule --repair "[ap:X]"` prints one program's reasons and hints. The next
daily run reads the same facts again.

**Do a program's records parse?** `oc.sh records_check "[ap:PROG]"` (read-only; `--note HANDLE` adds a note,
`--json`) checks the required root identity and every YAML block of the root note (program_interface, policy/quick_state) and of its live
ConductorState, and prints every error with its note line, its cause and the exact repair as unique old → new
text for one targeted `node.edit`. A parser stops at its first error, so the check applies each known repair in
memory (an invalid `\` escape in double quotes, an apostrophe in single quotes) and parses again, listing every
line the same round must fix. A missing `program_interface` says **missing**, not "Records parse".
Exit 0 parses with an identity block, 1 missing or invalid records, 2 unreadable. The daily's parse holds use it.

If delivery cannot be confirmed, the notice waits in `daily/schedule/notices/`: the next Manager runs
`oc.sh archive_schedule --pending` at startup and uses `--ack YYYY-MM-DD` after reading it. Do not reintroduce a
check-in run.

**Workflowy text size.** The same 19:00 UTC slot starts `oc.sh wfsize --scheduled` as an independent child
before starting the archive command, without waiting for its cache parse or delivery. No new unit or installation
is needed. It imports the archive measurement reader, follows the coherence manifest's named base snapshot and
records its timestamp and epoch; this text measurement never calls the daemon, refreshes the cache or replays the journal. Size is
UTF-8 name plus note bytes, completed nodes included, not JSON record bytes. Each node belongs to its nearest
`#prog-root`, so nested programs are not counted twice. The first scheduled run silently establishes a baseline.
`oc.sh wfsize [--all] [--json] [--output PATH]` is a read-only dry measurement printing a concise text summary (budget line, node counts, top 15 programs, top 10 nodes, top 5 Manager Session blocks; `--all` expands, `--json` emits the full JSON schema, `--output PATH` writes that JSON file); it never changes the live baseline or sends a notice.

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
noise anchors; `nights/` and `reports/` keep 14 calendar nights and the step removes older ones. A report and its
measurement wait longer only while its notice is undelivered; the next run can remove them after delivery.
`status.json` is the small stored result behind the standing **Workflowy:** line in `oc.sh managers` (and
`workflowy_size` in its JSON), showing text MB against Dan's 50 MB budget, the multiple and excess, changes and
snapshot time; the listing never opens the large cache. A failed or overdue check is named beside its last reading.

Size notices are stored separately as `daily/schedule/notices/YYYY-MM-DD-wfsize.json`, then use the existing
Manager-on-duty route and archive message allowance (200,000 characters), with an explicit local report pointer
if all rows cannot be inlined. This variant uses the already adopted primary tenure and current runtime/inbox
directory, not Workflowy, and captures no steer in Workflowy. A confirmed native receipt clears it; an uncertain
dispatch is not blindly resent. If no Manager received it, the existing `archive_schedule --pending` displays it
once and marks it read automatically: **no acknowledgement is required**. It is a size report, not a halt or a
repair order. Its errors are logged and retained without changing the archive command or its exit result.

After taking the text measurement, the scheduled child also calls `oc.sh relay artifacts --json` once per night.
That existing read-only report reads
program metadata through the relay's own client; roots with a reported problem join the same Workflowy size notice
with their path, program, reason and available byte size. Healthy listed roots stay quiet, regardless of size.
Exit 1 with findings is normal; an unavailable or malformed report adds one failure line and the size pass continues.
Neither check deletes a relay root, arms a series or changes its lifetime, and no relay-file threshold is applied.
The silent baseline still suppresses existing node-size alerts; independent relay findings can be reported that night.

**Is archiving working?** `oc.sh archive_schedule --status` (read-only; exit 1 on a problem) says whether the
system timer is installed and enabled, its next run, the last run's result, whether the newest due 19:00 UTC slot
ran (3 hours' grace), any notice that never reached a Manager, and what is held in the newest whole run (apply or dry run), with real sizes or, when that receipt carries none, "size not recorded" (never 0.0 MiB); every program that needs a fix is named beneath it with its size and cause class. A dry run's would-cut is judged by what it would move. `oc.sh managers` prints the same
verdict as its `Archive:` line, so a dead or failed timer shows wherever a Manager looks. While it is switched off on purpose, a disabled timer is the expected reading: the line `⚠️ the archive timer is disabled: oc.sh archive_schedule --install` and the missed-slot line are not faults, and the hint is not permission to install. The `held since` lines come from `daily/schedule/holds.json`, written by the last scheduled run: lines that speak of a keep list or a state that does not parse date from the cut before the frozen state, which the current cut never reads, and are not to be repaired.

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
exactly the solver's pool-unit `rates` list (`--json --detail`: the whole report with seat hours, which
`allocator pools` reads); rows without a meter fit remain
API-dollar-only in Markdown rather than mixing units in the solver input.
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

`oc.sh telemetry "[ap:PROG]"` prints one line per implementer job segment; `--sid SID` does one session
(`ses_…` prefix, or `cc-` or `agy-` + ≥8 hex). All three backends (OpenCode, Claude, and Neon on Antigravity in the
same host); read-only (OpenCode's database and the host's database with `mode=ro`, native Claude transcripts);
**no Workflowy calls**.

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
Parsed sessions are cached in `~/.local/state/opencode-companion/telemetry/` (`OC_TELEMETRY_DIR`), so a repeat
reads only new messages: a whole program takes ~1 s uncached, around 0.5 s cached. CLI startup and the pane's
idle telemetry worker silently collect old extractor versions, archived/removed sources and parses unused
for seven days, on one shared six-hour throttle; recent and in-flight entries stay. Cache misses recompute
from authoritative records. `oc.sh telemetry --sweep-cache` runs that collection alone, silently;
`--no-cache` still leaves the cache untouched. Rules and evidence: the
feasibility study [ap:9J9VCU]; doctrine [ap:06CBK0]. Tests: `python3 -m pytest scripts/test_oc_telemetry.py -q`
(frozen golden sessions under `scripts/fixtures/telemetry/`; refreeze with `--freeze [SID ...]`, see the test's docstring).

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
**Helper waits** separate pure
`oc_seat.sh wait`, `oc.sh seat wait`, `oc_seat wait` and Python/Claude-seat equivalents (including simple shell
wrappers and tail/tee pipelines). Foreground waits move out of tools; overlapping own work takes priority, so
parallel waits do not multiply time or erase real work. A shell mixing waits with tests/other work cannot be split
from one clock: it stays in tools with `mixed_helper_wait`, not a guessed allocation. Launch/setup remains tools.
For background waits, a successful synthetic shell completion (`shellID`, exit 0) must match a pure wait launch
in the selected window; only no-step gaps from registration to that notification become helpers. No matching
receipt, a timeout or an unrelated background test leaves gaps **idle**. A matched notification can extend the
observed wall beyond the last completed step; unfinished waits are never extrapolated. Windows/forks never pull
in a launch from before their boundary. The clocks measure observed waiting through notification, not exact helper
CPU time. **Other** is remaining inside-step text, tails and unknown spans. **Active** = wall minus helper waits
and idle gaps (including inside-step other); CLI shows both wall and active shares, pane rows label wall shares
and hover/tap adds active shares and the blocking/background split. A text item often has no start clock: **streamed is not its first
byte**, so that wait stays unknown. Missing clocks and incomplete steps are counted, never extrapolated.
Multiple calls with no reasoning are counted as **unseparable**: their observed wait can hide server-buffered
writing, and writing is unknown, not guessed. Tools can run while later calls stream: overlap is disclosed and
shares are non-exclusive. Program/role totals are **summed session time**, with elapsed duration shown separately;
parallel sessions are not mistaken for serial elapsed time.

**Claude** reports exactly `phases unavailable` for phase telemetry, pane run segments
and optimizer digests. Its former host-event and raw-stdout phase decoder is removed;
no native starts or zero-duration measurements are invented. Claude JSONL usage phases
remain available through the independent `usage_db_phases` reader.
Method for OpenCode timing: [ap:H8JUSO] §2.

**Neon (Antigravity)** sessions are listed by Program Core like the other two backends (`oc_meta.members`,
`on_sockets`), and each one's launch facts (program, socket, parent, launch labels with title and stamp row) are its
stored card through Program Core's own Antigravity reader (`Inventory._agy_card`); a card that cannot be read leaves
the session out and marks its program or socket unread. Only the step timeline comes from the host database, read-only
(`oc_telemetry.agy_steps`): every native hook, timed by its `native hook` event. One PreInvocation→PostInvocation model
invocation is one step; tools run PreToolUse→PostToolUse with their paths, commands and Workflowy handles; the model's
own time inside an invocation (wait, thinking, writing) has no separate clock and stays **other** (`agy_model_unsplit`).
A Neon session with no hook records reports unavailable; a tool call whose PostToolUse never came stays
`missing_tool_time`.
Tests: `python3 -m pytest scripts/test_oc_telemetry_phases.py scripts/test_oc_telemetry_claude_phases.py scripts/test_oc_telemetry_agy.py scripts/test_oc_telemetry.py scripts/test_oc_cli.py -q`.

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

A frontier seat (the `wallclock_optimizers` ladder [ap:UM3CSW]: Sol 6.1 or Opus 5.5 at xhigh/max, then Neon xhigh behind
the H2 start gate, by room) that a program's Conductor starts in two modes: **clock mode** (default, every two to six hours
to find any way the program could finish sooner; rewrites `🏎️ Wall-clock hot list`) and **Tower mode** (`--mode tower`,
clearing non-trivial specifications on mapped source in one combined flight by default, or optional takeoff and landing;
reports in its socket without touching the hot list or clock cadence). Design [ap:G6ZET3], [ap:MYMMK5]; manual
[ap:3XGMY1]; the Conductor's rule ⚖️ Authority [ap:P7G3HA] §🏎️. Code: `scripts/oc_optimizer.py`.

The same `start` command also starts the **side-channel veto seat** (`--mode veto --note-file F`, F naming one
specification draft or remediation revision; refused without it): a frontier seat that rules only `pass` or `fail` on
side channels, inferred or guessed state, brittle made-up algorithms and a feature cut instead of supported on
first-class facts; each `fail` names the feature it touches and the route that keeps it, or `no clean fit`, and the
remediation revision keeps the feature (its page [ap:QBVKQP]; when a program uses it: Universal Brief Template
[ap:CDRDBM] §7). Its seat is the `side_channel_veto` ladder (built in: Neon xhigh behind the H2
start gate, then Opus 5.5 xhigh, never cheaper; exit 3 when neither is open), its birth row `ANALYST.veto`, and it writes
no optimizer state.

`oc.sh optimizer resume "[ap:ROOT]" --session ID --mode tower|veto [--note-file F]` continues a Tower flight or a veto
seat warm (renewed clearance of a revised draft): it writes the new socket with the same `compose_prompt` a start uses, so
the architecture paragraph and the `SkyView:` line come from code, then runs `oc_seat.sh resume --no-wait` with the mode's
send-stamp row; exit 3 when the seat's context is full (start a fresh one).

`background_seat_policy` enforces Dan's standing/background Neon exclusion independently of posture and editable or
cached ladders for the inbox, allocator, watch, memory seats other than the Desk, automatic Desk report writers, engine daily pass,
boom finder, sealed writers and background/tool-mode helpers; other model families remain subject only to their existing rules.
The exact `memory.desk` launcher is exempt under Dan's December 16 instruction;
its native Neon seat uses the existing host start gate, quiet check and drain.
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

- `start "[ap:ROOT]" [--mode clock|tower] [--note-file F] [--agent A] [--dry-run]`: in `clock` mode (default), refuses
  while a clock pass runs (exit 2); builds the digest; picks the first open rung (not closed by the program's allocator
  line, not at its wall; exit 3 when none); writes the socket `⚡ QUICK · WALL-CLOCK OPTIMIZER · since HH:MM UTC · ‹agent›`
  (#prog-recon, beneath `📁 Working notes` or the root) with its prompt; starts
  `oc_seat.sh quick … --row ANALYST.wallclock --no-wait` and prints the background wait. With `--mode tower`, picks from
  the same frontier ladder (exit 3 when no rung is open) without blocking on a running clock pass, builds no telemetry
  digest, writes `⚡ QUICK · THE TOWER · WALL-CLOCK OPTIMIZER · HH:MM UTC · ‹agent›` (#prog-recon) with a Tower
  clearance prompt (one combined flight by default, or optional takeoff/landing), records only `tower_history` in the program state file (leaving clock-mode `last_start`,
  `last_done`, `skip`, `reminders`, hot list and `done` untouched), and prints the background wait.
- `done "[ap:ROOT]" --hot-list "[ap:H]" --next 1h–12h|none`, `skip "[ap:ROOT]" --until UTC|duration|done --why-file F`
  (`--clear`), `release "[ap:ROOT]" --session ID --why-file F`, `status ["[ap:ROOT]"] [--json]`: the pass state, one
  JSON per program in `~/.local/state/opencode-companion/optimizer/programs/`; with no `done` on record, `status` reads
  the program's newest session stamped `ANALYST.wallclock`. A pass is running while its session, stamped or recorded by
  `start` in that file, reads busy or waiting now (a native pass: while its host socket is unreleased), unless it is
  released: a native pass whose host knows its owner gone and which never reached SessionStart, or one named by
  `release`, the operator's word (recorded even when the host reads it owned, and said so; `status` names it with its
  time and reason). A program done, halted or sealed by its own record (the seal, its 📇 card's current Result,
  or `quick_state`) reads `finished`, never due, even while leftover sessions make Program Core read it running.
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

`oc.sh allocator_queue` is the one writer of Dan's YAML status page [ap:153CP4]:
`show [PROGRAM] [--json]`, `add PROGRAM`, `set PROGRAM`, `hold PROGRAM --why-file W [--release "…"]`,
`lift PROGRAM [--why-file W]`, `remove PROGRAM`, `move PROGRAM --before PROGRAM2` (or `--after`),
`spike add --for PROGRAM… --from "UTC time" --pace 0.3 --release-by "UTC time" --why-file W`,
`spike remove N` (the one-based number from `show`), and read-only `check`.
`add` and `set` accept `--words`/`--words-file`, `--class`, `--care`/`--care-file`, `--note`/`--note-file`,
`--release` and `--unlined true|false`.
Use `--page HANDLE` before the verb to work on a scratch copy; `normalize` converts old boolean hold comments once.
The writer preserves other entries and unknown fields, prints before and after, and retries a changed entry once.

Full launches ensure an entry. Quick launches write one only with an optional `--queue-class`, `--queue-care-file`,
`--queue-note-file` or `--queue-hold-file` (`--queue-care`, `--queue-note` and `--queue-hold` remain for short words);
these same flags on `launch` and `steer` carry later words.
A quick card's transition to done queues removal without delaying the card; a full done entry is dormant until seal.
Every seal route removes its entry, including the App and daily quick seal. A seal never changes the archive timer's enabled state.
Resumes lift `release: resume` unless `--keep-hold` is passed to `launch`, `steer` or `seal --reopen`.
A Conductor's `--self-resume` handoff neither lifts a hold nor advances the card's `resumed_at`, so it cannot
satisfy posture's resume-release backstop. A quick Unseal, confirmed halted-card resume, actual Claude process
resume and the formal `follow-up [ap:F]: …` line do release a resume hold; a word in prose does not. While Dan's
pause is in force (*Paused programs*), a steer releases it only with that follow-up line.
New holds default to `resume` and carry factual `held_at`; the other releases are `dan`, `sealed [ap:X]` and `at TIME`.
Posture reports released holds for the allocator to `lift`, and measured one-hour runaways with their program contributors.
Every running, non-held program is governed unless `unlined: true`; unlisted programs use `important, flexible`
below Dan's listed order. Running needs an attributed call in the last 15 minutes or a live session observed busy;
registry rows, boom groups and aggregate in-flight counts alone are not running evidence.
An exited Claude process is not live, even when an unfinished input receipt still gives it a running phase.
`check` prompts when a note's cited Manager Session lags a recorded `Dan rules:` steer; it edits nothing.

## Quick-run model selection

For a full program, use `oc.sh quick --full --parent "[ap:SESS]" --title-file T --job FILE --row CODE
--authority-file A --purpose-file P [--brief-file B]`. It creates the root, job and optional shape Brief,
acknowledges the canonical root note, then writes the card and places it first among the children before starting
only the Conductor, through INIT; the Conductor writes the StageConfiguration from the job.
The Brief holds Dan's shape words for the Conductor alone. Full launches take the same Conductor, map and queue
flags, but no `--route`, fork or worker flags; `--brief-file` is full-only. `--dry-run` shows the records and
ignition without writes. `launch --seeded` only finishes a root `quick` created (`seed.kind: quick | job`);
it no longer creates a full program or takes `--purpose` / `--owed`. Procedure: [ap:XUWU84].

**Quick launch checks, creation order and flags (`oc.sh quick`):** everything is checked before the first write —
`--row` codebook code (required; `oc.sh stamp --rows`), non-empty `--job` file (becomes the verbatim job note),
`--route {fork,fresh,scouted}` (on `fork`, `--fork-from` names the Manager's own session id from `context_status` and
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
note (`program_interface`, `policy`, `quick_state`), then its Purpose card after the root write is acknowledged
(the ordinary card writer keeps its identity validator and places the card first among the children);
(5) `oc_launch.py --seeded` adopts row 001 and binds the Conductor
(if ignition is not confirmed, re-running the same launch binds or starts once and never creates a second Conductor).
A failed card write leaves the root and job intact, prints its ordinary `oc.sh card` repair command (or asks for
read-back when the write outcome is unknown), and does not block the Conductor launch.
`--session` sets the Manager session stamp for workers' labels (default `scripts/.oc_config.json`), `--json` emits one
compact Contract C JSON receipt as the last line of stdout, and `--continuations` / `--board` are accepted for older
callers and ignored (quick programs have no worker-start cap and no Board rows).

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
Change a running program's speed by steer; its Conductor changes its own speed at its next self-resume.
Manager-direct `subagent` uses `agent: manager-quick` and its native `model` override, e.g.
`openai/gpt-6.1-sol#medium` or `openai/gpt-6.1-sol-fast#xhigh`; choose and pass speed and level explicitly on each
fresh call. Omitted `model` uses the generated Fast/xhigh wrapper fallback, not a speed policy.
The fallback is `quick-sol61-fast-xhigh`; `quick-astra-LEVEL` offers GPT-6 Astra. The GPT-6.2 agents (`sol62*`,
`astra62*`, `quick-sol62*`, `quick-astra62*`) stay installed for explicit replays and experiments only: Dan ruled
GPT-6.2 out for every role, and each of their descriptions says so. The retained 872K harness operating cap is not an upstream
ceiling proof. Install agents/config through `restart_oc_server.sh --activate`; a warm restart keeps workers running.
The shared GPT-6.2 launch guard names Dan's ruling and the exact older model/agent twin on `seat create|fork|quick|dispatch`,
Manager self-forks, `quick` and `launch`, after resolving the actual model. It currently **warns, rather than refuses**,
because the running model A/B program [ap:58NKE4] still names 6.2 workers in its cast; Conversation view has moved to 6.1.
Explicit experiment replays may pass `--allow-gpt62` to those launch commands or set `OC_ALLOW_GPT62=1`.
Running sessions and ordinary `seat resume` are never changed by this launch-only guard.
Real quick launches refuse
missing agents or unsupported live models/levels before writes; dry-run reports pending agent activation.
Before it starts anything, `oc.sh quick` (its Conductor and, without `--full`, a fresh or scouted worker) and `oc.sh seat quick` (a fresh
worker that is not a helper) print one `🎛️ posture` line: each seat's subscription family and its band from
`oc.sh posture` (`scripts/oc_seat_posture.py`, about two seconds). A family reading hot or wall adds one `⚠️🎛️` line
naming the next seat on that role's seat ladder ([ap:UM3CSW], read live; else the allocator's cached copy) whose
family is open, with the flag that asks for it (OpenRouter cash has no band and is not open unless the allocator's
`rules.cash_routes` names it with standing cash open, or the program's line in force names that seat; an explicit
OpenRouter start still runs as asked). It warns and never refuses; an unreadable posture is one line, and
`OC_SEAT_POSTURE=off` (the test suite's setting) skips it. Quick Conductors keep Opus first; posture never suggests
Kimi, but an explicit Kimi choice is allowed. A helper (`--helper` or `--parent-seat`) instead chooses among the four
DeepSeek subscription pools by room left at start, even without a program: coldest posture band first, with ladder
order breaking ties. Wall pools and the program's `closed:` families are skipped (and helpers of a background parent or background helper stamp also skip Neon through `background_seat_policy`, while ordinary helpers keep Neon); its closed set is the allocator's
look unioned with the line its Conductor records in ConductorState `allocator:` or `quick_state.allocator`.
An agent name alone does not pin a pool: fixed-pool starts, including live proofs and tests, pass `--model`, or the
program closes the other DeepSeek families. A known closure still binds that model. New helper bases choose at
creation and keep their model for forks. Non-DeepSeek requests and company-facing choices stay unchanged unless
closed. One `🎛️` line names the choice and why; unreadable posture starts as asked with one warning while known
closures still bind. A line or ladders page that cannot be read in time (10 s and 8 s) binds as last read live on this
machine (every live read is kept in `last-read/` beside the allocator's state), named with its time, and the by-room
choice still runs; with no earlier reading the line closes nothing, named. Only a ladder with no open rung stops it. An `oc.sh seat quick` worker reads the same closed
set once: its posture lines name a closed family and where it was read, and never suggest a closed family, unnamed
OpenRouter cash, or Neon on a standing/background ladder (even from a cached ladder); a DeepSeek pool its program closes moves by room as above, only to another open DeepSeek pool (none
open: nothing starts; relay step-down implementers reuse `worker_seat` and the same closure read). An explicit
non-DeepSeek worker on a family its program closes steps down its role's ladder (socket `role:` / `session_role:`, else
`--row`, through the allocator's `roles:` map, enforcing `RULES['no_chinese']` for company-facing programs, skipping
unnamed OpenRouter cash, and skipping Neon on standing/background ladders even from a cached ladder); unmapped roles warn and start as asked, hot bands only warn, unreadable closures warn and
start as asked, and only a ladder with no open rung stops with nothing started.
The ladder entry `neon-xhigh` resolves only to the registered native alias `quick-neon-xhigh`.
`config/native-quick-workers.json` declares each native entry's eligible `launch` modes (`["quick", "conductor"]` for `quick-neon-xhigh`); `SeatCatalog` compiles Conductor selections to `launch: conductor` and non-Conductor quick selections to `launch: quick`, while dispatch and manifest bases remain unsupported.
Posture reads its `neon` family from a labelled local estimate of completed native planner calls, with provisional
Ultra $200 allowances and assumed first-use resets, never a measured Google quota. Unknown or failed reads give
no room or band. `oc.sh usage_neon [--json]` reads the same meter; `docs/usage-db.md` explains its coverage and
calibration ([ap:NVRZK6]). Account identity is unknown, and Dan switches native
accounts by hand. It remains selectable when the measured Claude and GPT families are short, subject to the
ladder's tier and program closures. No Manager or Conductor seat is enabled by this quick alias. Explicit
`--model antigravity/gemini-4-neon --variant xhigh` Conductor routing, admission, `systemPrompt.append`
Conductor prompt composition (`seat_prompt.compose_agy_conductor_prompt`), `oc.sh launch` / `oc.sh quick`
launch, ignition, adoption, fresh-successor self-resume and handover bookkeeping (`conductor_bookkeeping`),
`oc_freeze.live_sessions` liveness, and `execution: {backend: antigravity, id: "agy-…"}` registry binding
(`role: worker`, labels `standing_role: conductor` + `result_required: "false"`, never reusing `kind`) are
wired (Pieces A–B); Meta/watch (Piece D), incoming steer/ask (Piece E), native fork/resume (Piece F) and the
live proof (Piece G) follow.
Separately, Kimi Code launches and idle-seat resumes refuse at four
open seats (exit 10, no override), naming each counted program, role and session plus the same-level Sol fallback.
Open means active, retrying, pending input or waiting on an own background shell, or an idle Conductor on a
non-stopped live registry row of an unsealed program that is not done or halted; idle workers/helpers/bases and
archived Conductor rows do not count. A same-program Conductor handoff excludes its predecessor. An unreadable
count warns and admits; `oc.sh kimi_seats` prints the read-only count and its evidence, with no model call.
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
