# Headless native Manager — launch, pane Send and operation

This is the pane-independent Manager seat's operator surface: a deterministic **body-only Manager
prompt** for the persistent Claude host, and a **thin launcher** that asks an already-running host to
launch or resume one native Manager session. It composes text and submits one exact host request; it
runs no inference, starts no process of its own, sends no message and installs nothing global. The
pane now provides live viewing and registered Manager Send/controls. The host provides correlated `interrupt`, `set_model`,
`apply_flag_settings`/`apply_effort` and `get_settings` with native applied readback; see
[host contracts](claude-headless-host.md). Launch alone never starts a model turn.

## Restart the host, not the conversation

`bash scripts/oc.sh claude_restart --warm` replaces host
code while a Manager on channels and its tools, subagents and doorbells keep running. It queues the
operation and returns its ID; there is no Manager end-turn or fleet-quiet requirement. Adoption
runs at every host start, including after a crash: FIFO input and append-file output belong to
the operating system, so the replacement resumes reading the same process at committed offsets.
The Manager keeps its UUID, generation, account, actual credential and context bindings, and
current turn. It receives **no automatic
continue, resume or notice turn** because the host changed.

Required launch/Send/steer calls wait through a host connection gap. Pane polls and an old
context child can briefly report unavailable/UNKNOWN; a lost Send reply is reconciled from its
original receipt, never sent again. The [host-gap contract](#host-gaps-commands-wait-observers-stay-bounded)
describes the separate observation budgets.

Pipe generations are **pipe, interrupted**, never adopted. Host exit closes their pipes: an idle
CLI ends, while a busy one can finish its current tool before a later tool meets the transport's
false refusal and stops. Eligible non-Manager work recovers only after proved exit; a Manager waits
for Dan's deliberate Send. A long background doorbell can keep its old pipe CLI alive, so a fallback
Conductor may not return immediately: recovery waits for that CLI's end or proved exit.

Which operation each change needs (host code, the Claude Code binary, a launch snapshot, another
login): [host doc § Choose the operation](claude-headless-host.md#choose-the-operation); every
component's restart starts at 🔁 RESTART [ap:0FKM2G] in Workflowy.

A failed binary probe changes future launches only: an already-running channel generation keeps
its lane and remains adoptable. Detected disk-full channel failures release automatically when
space returns, including a batch that encountered the full disk before the tick; freeing space is
the human step, not a restart. A fill-and-free between ticks or wholly in a host gap leaves no mark;
so does a flip the full disk cannot record followed by host death and space freed in the gap.
A missing reply may then need a readback or steer; native transcripts and tools' files are not removed.

A readable live record that cannot be adopted stays ownership unknown, with one escalation naming
the reason and PID. An **undecodable** row (invalid UTF-8/JSON, or JSON that is not an object) instead
stays byte-untouched and is left out of the host's in-memory list. The host starts and names its UUID
once in an escalation and `health.warm.uncertain`; an exact lookup still raises, so launch refuses
rather than overwrites. A live FIFO child waits for a good host to adopt it once the row is repaired,
or can be ended with `kill <exact pid>`. An undecodable row remains omitted after exit until repaired;
a readable record takes the orphan recheck's ended path. No failed adoption retires a session
automatically.

OpenCode is separate: [`restart_oc_server.sh --activate`, OpenCode `--warm`, the default guarded
restart and proxy-only restart](server-lifecycle.md) do not replace this host. Its binary,
service environment and process-wide MCP fetch wrapper still need a real OpenCode restart.

## The composed prompt

Source: `agents/agent/manager.md` — the body below its YAML frontmatter is the whole Manager system
prompt. `scripts/claude_headless/manager.py::compose_manager_prompt` produces the native version:

* **Body only.** The frontmatter (`description`, `mode`, `model`, `permissions`) is removed, so no
  OpenCode agent metadata reaches a native prompt.
* **Native mechanics.** Five exact doctrine passages that described OpenCode-only mechanics are
  replaced (each anchor must match exactly once; a drifted one is skipped with a loud warning, as
  below, never refusing the launch): the native Workflowy tool
  names and native connection reporting; `context_status` bound explicitly to native
  `mcp__context__context_status` with no arguments; OpenCode's oversized-output stub and `read` limits
  (Claude Code's own Read limit and saved-result handling instead); and OpenCode's `grep`/`glob`
  tool descriptions (Claude Code's own Grep and Glob).
* **Native runtime section.** An adapted closing section derived from the generic WSL manager
  guidance, with its terminal-only directions removed: no `/context`, no Remote Control, no pane
  history page. It keeps the OpenCode `oc.sh` dispatch bridge (conductor/worker dispatch — the
   `fresh` / `scouted` routes from this Manager; OpenCode `fork` still needs an OpenCode source) and states explicitly that a native Claude
  session UUID (`cc-…`) or native transcript id never goes through OpenCode's fuzzy `ses_`
  resolvers, and that OpenCode never drives, resumes or forks the native conversation. The one
  exception takes no id: the Manager's own `oc.sh seat quick --fork-self` (below) finds this
  conversation from its own environment; `--fork-from` stays OpenCode-only.
* **Context overlay.** `claude_headless.context.RUNTIME` follows the runtime section, preserving
  the no-argument role-tool duty with the explicit native name, native provenance and unknown/stale rule.
  Every report also carries a separate current `clock` in UTC and America/New_York (EST or EDT),
  including when occupancy is unknown. Usage `as_of` remains the older completed-call timestamp.
* **Everything else is the source doctrine, unchanged** — the Manager role, the Workflowy doctrine,
  the Toolkit and initiative, the guardrails — verified by tests that recompose the source body with
  only the declared overrides and by a doctrine-line survival check.

The composer returns the text plus its evidence: `source_path`, `source_sha256` (the doctrine file's
bytes), `prompt_sha256` (the composed text's bytes), `bytes`, and the applied override names.
Composition is deterministic. Doctrine drift (an override anchor missing or repeated) never refuses a
launch: that one override is skipped, the passage keeps its OpenCode wording, and a loud `DOCTRINE DRIFT`
warning goes to stderr and the launch record (`drifted`, `drift`; the `prompt_drift` label);
`scripts/test_claude_doctrine_drift.py` fails on it, so whoever edits the doctrine sees it at edit time.
Missing frontmatter still refuses (there is nothing to compose), as does any warning under `--strict`.

### Native Neon Manager composition

`claude_headless.manager.compose_agy_manager_prompt()` composes the same body-only
`agents/agent/manager.md` doctrine for Antigravity's `systemPrompt.append` interface. Its
opening explicitly overrides the native coding persona; it does not claim replace-mode
support. The shared exact-anchor machinery adapts Workflowy discovery, context, large-result
delivery and file-search mechanics. The closing native runtime uses `mcp_workflowy_*`,
`mcp_context_context_status`, `run_command` and `manage_task`, absolute project paths from the
isolated launch workspace, script-started workers and the existing Manager self-fork entry.
It does not install a second persona file or use Claude's Agent definitions.

The result includes the source and prompt hashes, byte count, applied overrides, drift
warnings and `doctrine_source` for the existing native launch. Drift warns by default;
`strict=True` is the explicit composition check. The native host stores `role: "Manager"`
and the typed Manager-Session label, while a Manager fork remains a worker with inherited
relay lineage. Host execution `agy-UUID` and native conversation identity stay separate.
The ordinary `oc.sh seat quick --fork-self` entry uses that native fork with the existing
inherited-read packet, Result and bell. Its call-specific shell binding comes from the
Host's actual PreToolUse overwrite, not a historical identical command. Original title
and kind words remain the correspondence authority, and a lost reply keeps the one-call
claim. Use native non-daemon background execution for the wait; its initial return does
not invalidate the still-running invocation.
Fork provenance distinguishes pending current residency from delivery already
proved inside the intact native prefix and epoch. Those proved parent results
stay provenance-only; genuinely unknown, compacted or uncommitted delivery stays
required unresolved evidence in the child. A durable child Result alone does not
prove a successful wait or bell.

The trial interaction is idle-Send and explicit same-conversation reconnect; reading and
Refine do not wake the Manager. Native interrupt, mid-turn injection and live model switching
are not added here. Context keeps the native measured planning reference and advisory
preparation guidance, currently 0.90 with strong concern at 0.95. An explicit target is
echoed in both advisory fields; no context cutoff gates launch, Send or native self-fork.
Native compaction's requested 100 percent override still has no verified effective readback.
History archiving and Desk transcript-memory indexing remain outside this trial.

Fresh launches compose from disk. Native host changes need its documented warm activation;
browser-only Manager App changes (JS/CSS/HTML and Help content, with server-executing Python
unchanged) go live on a desktop and `/m` page reload from the newest locally published
`refs/remotes/origin/main` snapshot, while server-executing Python changes — and any browser or
NEXUS change paired with them — hold the startup page with a compact amber title-bar notice until
the App's guarded quiet restart (`transcription-pane/start.sh restart --max 1800`) runs, followed
by a reload. Confirm `git merge-base --is-ancestor <commit> <active_commit>` via `GET /api/pane-quiet`
(`companion_source` / `nexus_source` for server restarts; `page_source` for served browser assets)
before treating any Manager App change as live.

After those replacements the composer also checks a short residual watchlist: `OpenCode's own`,
`OpenCode gotcha`, the `subagent` tool, `manager-quick`, and `--fork-from`. New unsupported mechanics
can appear outside the five exact anchors. Results include `warnings`; prepare/launch/restart print
them plainly. The intentional closing native runtime is excluded, so today's composition is clean.
`compose_manager_prompt(strict=True)` or CLI `prepare --strict`, `launch --strict`,
`claude_restart.sh --strict` turns residual warnings into a refusal. This is a review watchlist,
not proof that arbitrary future OpenCode-only prose can always be recognized.

## Repository-owned Claude Code customizations

**This repository is the whole launch configuration.** `--setting-sources ""` excludes user,
project and local settings; strict MCP loads only our generated configuration. No script edits
`~/.claude` settings, memory, skills or login. Claude Code still owns its normal native transcripts
there, and administrative/account policy remains Claude's. Never use `--bare` or an API-key fallback.

Fresh launches read the settings and role policy below and compose today's prompt/MCP snapshots.
The host imports Python when it starts: changing host-side modules uses **`--warm`**,
retaining existing native processes. Repository JSON changes need only a fresh launch. Seat prompts
(`seat_prompt.py`) are composed by each short-lived CLI invocation, so their tool sentences also
apply to fresh seats without a host restart. Resume deliberately keeps
the stored prompt/settings/MCP **and original role policy**, with only the Workflowy URL token re-resolved
at resume time and its change journaled; old generations without a role policy
keep append/default tools. Native system-prompt snapshots persist on resume: to adopt a new
primary persona, open a fresh Manager. No manual setup or home-directory copy is needed.

| Customization | Why / repository authority | Switch back for a future fresh launch |
|---|---|---|
| Manager `system_prompt_mode:"replace"` → `--system-prompt-file` | `config/claude-headless-roles.json`, read by `launch.role_policy/build_launch`. The composed Manager is the persona, not an appendix after Claude's coding/automatic-compaction instructions. Billing tag + SDK identity remain. | Set **Manager** mode to `"append"`; no other role changes. |
| Seat roles: `conductor` replace; `worker`/`helper`/`base` append; all carry `[Bash,Read,Edit,Write,Grep,Glob,WebFetch,WebSearch,TaskStop]` and `disable_skills:true` | Same role file. Explicit lists make settled seats collectable (a `"default"` tool set is never collected); no Agent (no native grandchildren), no Monitor. Editing and web tools are available to every role without changing Conductor doctrine. Started through `scripts/oc_claude.py`. | Edit a role's entry for future fresh launches; resume retains its original list. `"default"` makes that role's processes ineligible for automatic collection. |
| Manager `tools:[Bash,Read,Edit,Write,Grep,Glob,WebFetch,WebSearch,TaskStop,Agent,SendMessage]` → `--tools` | Same role file. Explicitly restores WSL Grep/Glob, retains background Bash/TaskStop + all strict MCP tools and the native Manager quick agent; SendMessage steers the Manager's own native subagents (a running one at its next tool round, a finished one is resumed); `manager-quick` children list it in `disallowedTools`, and ListAgents stays out. `crossSessionInbound` is left at its default (Dan's ruling). Excludes AskUserQuestion, plan/cron/wakeup/worktree/Workflow/NotebookEdit/Skill. This controls availability, **not** permission preapproval; no `--allowedTools`. | Edit that list; `"default"` restores the native set but WSL can omit Grep/Glob. Do not substitute an allow-list. |
| Manager `disable_skills:true` → `--disable-slash-commands` | Same role file. Drops Skill and the skills catalog cleanly; does not disable background completion notifications or file expansion globally. | Set false and add Skill to the tools list if intentionally restoring calls. |
| `CLAUDE_CODE_MAX_MCP_DESCRIPTION_LENGTH="16384"` | `config/claude-headless-settings.json.env`; all eight Workflowy descriptions are sent whole instead of four being cut at 4096. | Remove to restore native default truncation (not recommended). |
| `ENABLE_TOOL_SEARCH="false"` | Same profile env; eager first-request schemas on Max, so the Manager's opening Workflowy availability check is meaningful. | Remove/set true only with a ToolSearch-aware runtime and a tool-set review; current opening check assumes eager tools. |
| `attribution:{commit:"",pr:""}`, `includeGitInstructions:false` | Same profile. No generated coauthor/model footer or conversation-start git-status reminder; honors the golden rule, does **not** turn off or configure cryptographic Git signing. | Remove/set native defaults to restore reminders/attribution intentionally. |
| Body-only doctrine + exact native replacements + WSL runtime + context overlay | `agents/agent/manager.md` read-only source; `scripts/claude_headless/manager.py`, `context.py`. Manager-controlled quick work uses native Agent with `manager-quick`; a job that rests on this conversation forks it with `oc.sh seat quick --fork-self` (below); Conductor-owned work that must outlive the conversation uses `oc.sh quick`. `--fork-from` names an OpenCode source only (no native-UUID `--fork-from`). Compaction stays off; handoff/baton follow doctrine under Dan's context watch. | Edit native replacements/runtime, never the installed copy; a drifted anchor skips that one replacement with a loud warning and fails the drift test, never refusing a launch. Do not restore missing-tool or automatic-summary promises. |
| Launch-local `manager-quick` definition → `--agents` file | `scripts/claude_headless/quick_agent.py` reads the ONE `quick-worker/AGENTS.md` and prepends native mechanics. `build_launch` regenerates private `agents.json` on every Manager launch/resume (a fork of a Manager carries the base's stored `agents.json` byte-identically); source and generated hashes recorded. `model:inherit`, **tools omitted** to inherit shell/file and Workflowy MCP tools; `disallowedTools:[Agent]` prevents native grandchildren. No project/global agent installation. | Change the one doctrine or native preamble, then launch a fresh process; never edit a per-run snapshot. Remove Agent from role tools to disable new calls. |
| `CLAUDE_CODE_FORK_SUBAGENT="0"` (`MANAGER_REQUEST_ENV`) | `scripts/claude_headless/launch.py`; set on every Manager generation (fresh or resumed) and recorded as `request_env`. Keeps Claude Code's own native fork subagent (Agent's `subagent_type:"fork"`, on by default in 2.1.302) off: the Manager's quick work goes through its own seat fork (`oc.sh seat quick --fork-self`, below) under the quota guard and seat cap. A fork of a Manager and its resumes re-apply the base's recorded value byte-identically, so its first call still reads the base from the prompt cache. | Change `MANAGER_REQUEST_ENV` in `launch.py` and restart the host; the value changes the Agent tool description on every request. |
| Residual OpenCode watchlist, optional `--strict`; composition preflight before every restart | `manager.py`, Manager launcher, `restart.py`. Exact anchors catch drift (a warning; the drift test fails); residual warnings catch new unsupported mechanics outside them. Restart checks/publishes before any host contact; only `--launch-manager` (or `--strict`) refuses on a composition that fails outright, preserving the exact composer error; a plain restart or `--resume` only warns. | Edit the short watchlist after review; omit strict to warn only. |
| Fixed readable latest prompt | `manager.publish_manager_prompt`, called by prepare, launch/resume and Host.launch for Managers. Atomic owner-only UTF-8 preview at `~/.local/state/opencode-companion/claude-headless/manager-prompt-latest.md`. Isolated host overrides write under their own state root. | Preview is diagnostic, not configuration: never edit it to change the persona. Source files remain authority. |
| `--thinking-display summarized` | Fixed `build_launch` argv, fresh/resume; native live summaries, display-only, not Refine/context. | Remove pair in code and restart host; old omitted summaries cannot be recovered. |
| `--setting-sources ""`, strict `--mcp-config`, Workflowy HTTP + bound context stdio, timeout3600000 | `launch.py`; dynamic WSL gateway/operator endpoint and environment-only broker token, no secret in argv/files. Context binding rotates per generation. | Code change + restart; widening settings/MCP sources is a new policy decision, not home-file setup. |
| Pinned Linux CLI; stream-json/verbose/replay/partial; host/manual stdio permissions; explicit model/effort/UUID | `launch.py`, host/controls. Logged allow-by-default original input, no persisted permissions; verified applied settings gate Send; exact same-UUID ownership on resume. | Review code + restart; never replace with bypass/dontAsk/bare or silent model/provider fallback. |
| Independent Max-only environment sanitization; removes the launching Claude's parent-session identity/messaging context, API/provider/helper/simple/bare/alternate-config/turn/budget overrides and `CLAUDE_CODE_DISABLE_BACKGROUND_TASKS` | `launch.sanitize_environment`; each child owns its runtime context, subscription auth remains native, background waiting stays enabled. No new host execution deadline. | Review sanitization code + restart; API fallback and background-disable are not supported rollbacks. |
| `autoCompactEnabled:false`, `idleCompaction:false`, `DISABLE_AUTO_COMPACT:"1"`; `autoMemoryEnabled:false`, `fastMode:false` | Settings profile + `_load_profile` invariants. No automatic/idle summary, hidden memory or fast-mode billing. | Enabling any invariant requires **both** code validation and profile/runtime review + restart; not a JSON-only supported toggle. |
| `CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS:"1"`, `DISABLE_CRON:"1"`; collector execution envelope | Maintained profile and `launch.py`: native state pushes include native-only completion/peer turns; native scheduler is disabled independently of offered tools. Monitor/hooks/auxiliary inference are not enabled. `launch.collector_envelope` and native effective settings/readback gate collection. | Enabling any excluded feature makes that process ineligible for automatic collection; review the native settlement contract first. |
| `bashOutputMaxChars:128000`, `MAX_MCP_OUTPUT_TOKENS:"200000"`, `CLAUDE_CODE_FILE_READ_MAX_OUTPUT_TOKENS:"200000"`, `CLAUDE_CODE_MAX_OUTPUT_TOKENS:"128000"` | Settings profile, larger useful deliveries. Native 500K-character/transport/model ceilings remain; NEXUS's catalog metadata is a separate server prerequisite. | Remove/change values in profile for future fresh launches; use windows/artifacts, never pretend limits disappear. |
| `API_TIMEOUT_MS`, `CLAUDE_STREAM_IDLE_TIMEOUT_MS`, `MCP_TIMEOUT`, `MCP_CONNECT_TIMEOUT_MS`, `CLAUDE_CODE_MCP_STARTUP_WAIT_MS`, `MCP_TOOL_TIMEOUT`, `CLAUDE_CODE_MCP_TOOL_IDLE_TIMEOUT`, `BASH_DEFAULT_TIMEOUT_MS`, `BASH_MAX_TIMEOUT_MS`, `CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS`, `CLAUDE_ASYNC_AGENT_STALL_TIMEOUT_MS`, `CLAUDE_CODE_WEBFETCH_DEADLINE_MS`, `CLAUDE_CODE_SESSIONEND_HOOKS_TIMEOUT_MS`, `CLAUDE_CODE_USER_DIALOG_TIMEOUT_MS` all `"3600000"`; `CLAUDE_CODE_GLOB_TIMEOUT_SECONDS:"3600"` | Profile env hour clocks. Native Bash background commands **do have their own timeout** (default 1 h / max 2 h on 2.1.299); bounded `seat wait --max 540` returns still running and its re-arm, exit 0 for a proven Manager and 2 for other callers. Host silence never kills, interrupts or resends. | Remove or change individual profile values for fresh launches; do not confuse native limits with host execution policy. |
| `API_FORCE_IDLE_TIMEOUT:"0"`, `CLAUDE_ENABLE_BYTE_WATCHDOG:"0"`, `CLAUDE_ENABLE_STREAM_WATCHDOG:"1"`, `CLAUDE_CODE_MCP_AUTO_BACKGROUND_MS:"0"` | Profile: separate body-idle/byte clocks off, parsed-event clock on, MCP auto-background off. **Bash** background stays on. | Remove/change individual profile values, retaining truthful deadline/output documentation. |
| `CLAUDE_CODE_RETRY_WATCHDOG:"1"`, `CLAUDE_CODE_MAX_RETRIES:"15"`; positive `CLAUDE_CODE_RETRY_WATCHDOG_MAX_WAIT_MS` absent/stripped | Profile + validation/sanitization; unbounded native capacity waiting, not infinite retry of auth/malformed/unknown errors. A usage-limit lockout (a rejected weekly window) is never waited out: the host ends that turn and halts the session (host doc, *Usage-limit lockout*), with no scheduled wake. | Positive wait cap or watchdog off requires explicit ruling and validation/sanitization change, not an inherited variable. |
| Native context qualification guard, shared role targets; silence threshold600s; one incident feed and one terminal recovery lineage | `context.py` + bound `claude_context_mcp.py`, `supervision.py`, `controls.py`; targets from `plugins/context-status.ts`. Exact tool-time occupancy UNKNOWN on2.1.299; every role reads the previous completed call (Dan's ruling D2, OpenCode parity), so seats are enabled. Silence is observation-only. | Silence threshold is operator configurable; changing context/financial/recovery/permission doctrine is a separate decision, not a cosmetic toggle. |

**Applying launch changes:** a fresh Manager uses today's prompt and role policy:

```sh
C=/mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion
bash "$C/scripts/claude_manager_headless.sh" launch --model claude-opus-5-5 --effort high
```

To replace every existing process with a deliberate account/snapshot maintenance operation, use
`bash "$C/scripts/claude_restart.sh" --close-idle` with the intended Manager options.
**From inside a Manager's own turn** (guarded mode refuses while that turn runs): queue it as the turn's
last action with `bash "$C/scripts/oc.sh" claude_restart --close-idle [--resume UUID | --launch-manager …]`
(plain restart), or `… --account LABEL --close-idle` (another login: the current Manager is notified).
A detached job prints **QUEUED** with its operation ID before returning. It retries every 15 s
only for typed pre-stop settlement/transition-lock holds, within its pre-stop queue
budget; permanent store/login/config failures end promptly. Unknown output or any possible
post-stop effect never authorizes another normal restart. Viable startup stays under observation
beyond that budget. The topmost Windows popup reports actual service, Manager and notice facts,
not an assumption from `--resume`. Log: `/tmp/opencode/oc_claude_restart.log`; the per-ID durable
receipt survives log replacement/lost popups.

Choose the returned live Manager row, verify ready/applied model and effort, then Send its
normal ignition. An explicit resume preserves the old conversation and primary snapshot, not a
new persona. `oc.sh session list` manages OpenCode sub-session pages; never pass a Claude UUID to
its OpenCode resolvers. Pane activation is independent: its server/static files do not require a
Claude host or OpenCode restart.

Scratch goes in `__repos/oc-scratch/opencode-companion/`, never inside a repository. Delete your own scratch when the job is done,
keeping only receipts a record cites; browser runners delete their own Chrome profiles.

## Commands

### Claude Max accounts: enroll once, switch deliberately

Account selection is explicitly commanded by **Dan or the Manager under his standing ruling
[ap:4Y02WI]**, never mechanical quota-triggered failover in the host. The on-demand weekly watch
procedure is [ap:XLM018]; the Manager judges headroom and burn and selects the default for
new work in the same turn while existing processes continue. Each login stays in its
native folder; account selection never copies credentials. Identify today's default with
`~/.local/bin/claude auth status --text`, then enroll each additional account in a WSL terminal.
Labels use lowercase letters, digits and hyphens; `third` below is only an example:

```sh
bash scripts/oc.sh claude_accounts enroll third --email '<third account email>'
# Any additional label gets ~/.claude-<label>; personal/work remain supported.
bash scripts/oc.sh claude_accounts list --json
bash scripts/oc.sh claude_accounts status --json
```

This runs native `auth login --claudeai` once with the extra `CLAUDE_CONFIG_DIR`, verifies the
approved email, and resolves the default login's label from its actual email in the registry.
An unlabelled default stays `default`, never a label inferred by elimination. The browser must approve
the intended account; `--email` merely pre-fills. Enrollment never logs out the default, changes
the selector or restarts anything.

**Renew before the early sign-in cutoff.** `oc.sh claude_accounts status --json` and
`oc.sh usage` show each folder's sign-in window separately from its quota meters.
The Claude host raises a topmost Windows popup and a notice to the Manager on duty
or inbox starting three days before the unchanged earlier cutoff. Both app headers
show the monthly warning in amber. `oc.sh managers` and
`oc.sh posture` keep showing the warning until the date moves. Follow the
[renewal steps in Workflowy](https://workflowy.com/#/a1b2c3d4e5f6) ([ap:MKM0TW]):

```sh
bash scripts/oc.sh claude_accounts login LABEL
```

Open the printed link in the browser signed into the intended account (a phone
browser works), then paste Anthropic's code only at the waiting prompt. The command
verifies that folder's stored Max login, never logs out or switches the default, and
does not restart anything. Read `claude_accounts status` again to see the new date.
The usage meter's zero-turn refresh only renews a short-lived access token; it
cannot move the sign-in cutoff. The pane's renewal button is not part of this CLI.

If a witnessed stored login expires anyway, the host can resume the failed conversation only,
on a different authorized login, leaving the default and healthy sessions alone. It sends a
short reconciliation message, never a copy of the input that failed. If no healthy peer can be
found or the resume fails, check that conversation's recovery receipt; it is not retried.
The Manager on duty or inbox receives one labelled outcome for the failed login grant.
Unknown readings do not trigger handoff, and quota exhaustion is a separate, manual path.
When a particular annual generation instead proves an authentication failure, that same
recovery path first tries verified monthly OAuth for its own account, then an authorized peer
if its monthly login is unusable. The duty notice tells Dan which happened or why the
conversation did not resume.

**Capture an annual setup token for an existing registered label.**

```sh
bash scripts/oc.sh claude_accounts setup-token LABEL
```

Open the link from that command in the intended browser account and paste the approval
code only into the hidden prompt. `setup-token` does not pin or verify the browser account.
The token is stored owner-only and is never displayed. `claude_accounts status --json`
reports `annual_enrollment` separately from the monthly sign-in: local mint time, an
estimated deadline 365 days later, and an opaque revision. `stored` confirms capture,
not account identity or successful model access. This command does not renew the monthly
sign-in, change the default for new work, or change the credential of any running process.
With the annual host code loaded, the next native generation for this account captures its
then-current annual revision. Monthly meter availability does not determine annual model auth.

Starting fourteen days before that estimate, the existing Windows popup and Manager notice
identify the named annual token separately from its monthly sign-in. Both app headers show a
violet warning whose faint glow grows each day. It flashes in the final 48 hours, or stays
bright and still with reduced motion. The daily visual steps do not repeat the popup or notice.
Choose **Renew annual token** on the named header, or use `setup-token LABEL` above.
Dismissal and monthly renewal do not clear the annual warning.

```sh
# Ordinary selection, including during the Manager's current turn:
bash scripts/oc.sh claude_accounts use work --json
```

This calls host `use_account`: no restart, fleet wait, end-turn, TaskStop, doorbell retirement
or wake notice. Desktop and phone Context offer **Use LABEL for new work**, mark **default for
new work**, and show **still running on …** separately; each session shows its actual login.
Status retains `active` as an alias and adds `default_for_new_work`, `running_accounts` and
`running_accounts_available`; unavailable inventory is not an empty fleet. Selection requires
no quota check or confirmation; quota informs judgment, not permission to select.

Fresh workers/seats/new Managers, ordinary seat forks and same-UUID resumes of ENDED non-forks capture the
new-work default account/revision for both guard and launch. A Manager self-fork instead follows its
recorded login with same-model weekly room (`--login`, below); its ended resumes follow the fork's own
recorded login under the same rule. This does not switch the default. An already-admitted launch keeps its capture across
a concurrent selector change or annual enrollment replacement. A launch that cannot capture
the annual credential reports a same-account monthly fallback and verifies it before spawn.
LIVE follow-ups, idle Send and native internal subagents stay on
their process's account. The global cap is unchanged. A default change is not a restart receipt
or session migration. Continue observing every account still in use.

Selection needs no restart.

#### Move everything now (restart) — separate maintenance

The full restart below moves existing processes too. Ordinary default selection does not invoke
it; its settlement, cancellation, observer retirement and receipts remain unchanged.

```sh
# Operator terminal, at a settled boundary:
bash scripts/claude_restart.sh --account work --close-idle
# From inside a Manager's turn: LAST action, then end the turn:
bash scripts/oc.sh claude_restart --account personal --close-idle
```

The separate guarded restart maintenance operation runs without a confirmation
dialog. It shows exact blocking owners/tasks/reasons, switching, starting/recovering, then active
only for the requested destination with verified ready service. Restored means the switch failed
but old service is ready; recovery-required carries the same-ID command. Selection's ring is
independent. Unknown stays query-only/reconcilable. Full restart is available even for the
current default, because other logins may still have running processes; historical zero-spawn
receipts from the older UI remain history only. Manager readiness and notice delivery have their own states.
Observation-only timers and session/socket doorbells are durably listed and ended automatically; their
deadlines do not pin the old login. Once the switch reaches its destination, the host tells each affected
program's current Conductor once which waits ended, and it re-arms its own (never a Manager; the Manager's
index keeps its own, standalone and unresolved waits). Genuine commands/tests/exports/edits/Agent work and uncertain
input/task/ownership evidence remain named holds, not disposable “timed work”.
A host crash in the sub-second window before an observer retirement's intentional-close reason
commits can bring a Conductor back for one small recovery turn; it creates no second writer and
never automatically continues a Manager.
Only enrolled labels reach the server, never paths, commands or credentials. The durable operation
is queryable after a lost reply/page reload; do not create another operation to recover a reply.

The registry is `~/.config/opencode-companion/claude-accounts.json` (email-to-label mapping and
enrolled directory paths, no secrets); the selector is
`~/.local/state/opencode-companion/claude-account.json` (directory, account identity, epoch).
Labels resolve against each folder's **actual native auth status**, so a later manual default
login change is not mistaken for the old label. A busy/refused restart never changes selection.
The transition serializes against new launches and commits a complete before-stop recipe in the
existing recovery record. Selection changes only after all native owners and the old host are
proved gone. A caught post-stop preparation/write failure reads the actual persisted selector:
verified old selection automatically restores old service, without retrying the failed target
plan or changing the epoch; this remains a **failed switch**, not Work active. An operation-stamped
committed target continues there, even if the write reply was lost; it is never implicitly rolled
back. Same-UUID Manager resume preserves stored choices and sends no original turn. Other
conversations reconnect lazily.

Every restart (warm, guarded or account switch) prints an operation ID and one `claude-restart/1`
receipt. After an interrupted/stopped transition, use that ID, not a new switch request:

```sh
bash scripts/claude_restart.sh --operations           # pending + newest 10 one-line summaries (--all, --json)
bash scripts/claude_restart.sh --status OPERATION-ID  # one operation's full claude-restart/1 receipt
bash scripts/claude_restart.sh --recover OPERATION-ID
```

Status/list are read-only and work with an absent or unbound host. Recover uses the stored
account, namespace and Manager policy; no hand-composed library rescue or resupplied UUID/model
is needed. Same-ID receipt replay cannot repeat a completed switch. A live exact replacement
holding `host.lock` stays **starting**, even beyond the old 120-second wait; missing socket or
elapsed time never permits a competing start. `--timeout` bounds pre-stop settlement/exit
observation, not viable reconstruction. A concrete dead/unusable start retains its obstacle and
same-ID recovery command. Selection, usable service, initialized/writable Manager, notice
delivery and publication remain separate receipt fields. Exit 0 requires ready service and
ready direct follow-up (current-Manager notice routing may remain pending); exit 1 can mean old
service restored after a failed switch or ready service with failed direct follow-up. Exit 3
means no host signal, not no partial idle/observer effects; cancellation is exit 4, observer
interruption 130, usage 2. Query exit 0 only means the query worked.

A recover or second warm refused during an unfinished operation reports that operation's recorded
effects, service state and status/recover commands. The refused request's empty effects are not proof
that the old host was never signalled or replaced.

Check any enrolled account's room without selecting it: `oc.sh usage --account ‹label› --json`
(for example, `third`). A bare label still means Claude; any provider accepts `--account P:LABEL`, or
`--provider P --account LABEL`. The focused JSON keeps today's raw reading and adds the normalized
`subscription`. Plain `oc.sh usage` shows every enabled subscription account in adapter order, and its
`--json` prints `subscriptions`, the full normalized snapshot (`oc.sh subscriptions snapshot [--provider P] [--all]`
prints a concise CLI JSON view of enabled accounts).
One `oc.sh usage --json` call, reading `subscriptions.accounts`, therefore replaces the watch's per-account
`--account` reads; its judgment is unchanged. The raw `claude`, `chatgpt`, `claude_accounts` and provider keys
remain for existing consumers. Claude's raw, census and normalized readings share one provider read per account.

A Claude login due for renewal gets one detached native zero-turn `/context` renewal per account: the call returns
immediately with that account's last-good reading marked stale and its true age, or `not available yet — refresh
triggered; retry in about a minute` with `retry_at`. A failed renewal has a short cooldown and an auth-needed/stale
error rather than another native call on every poll. `--refresh` remains the deliberate synchronous renewal;
`--refresh-only` forces only the primary read and never renews or triggers a background renewal. Unknown room stays
unknown, never zero or another account's number.

For a deliberate full restart, keep the affected program/current-Conductor and in-flight/wait list in its
ordinary session record, then queue this as the **last action of the turn**. The current host's full
account-switch path lists and retires its proven observation-only timers/doorbells itself:

```sh
bash scripts/oc.sh claude_restart --account work --close-idle
```

The current observer-aware host retains a master recovery index and one report per affected program,
including nested helpers and immediate parents. Workflowy publication and missing Manager/notice delivery
never hold switching. After verified service recovery, one durable notice is eligible for the current Manager,
and each affected program's current Conductor (either backend) gets its own notice from the host, once, and
re-arms its own wanted waits; the Manager reconciles what is left rather than independently resuming leaves. Partial stop/failure/reload/lost reply keeps the same receipts/pages.
Publication-uncertain capture is retained locally and reconciled by its stable AP-ID, never duplicated.
The exact host API and native no-wake boundary are in `claude-headless-host.md`.

New lifecycle requests retain one operation-keyed episode/message UUID before stop. An account
switch always notifies the current Manager (`--resume` / `--launch-manager` are for plain restarts;
`--notify-manager` is retired); a plain successful restart/resume sends no turn. A post-stop failure becomes eligible for its specific labelled
failure/recovery notice once usable service returns, including old-selector restoration or later
same-ID destination recovery. Pre-stop refusal/cancellation remains not due: it cannot infer that
the old account was exhausted. No Manager is invented when none is registered.

The current-Manager reconnect/readiness owner selects again before admission; it never races a
historical UUID resume on observer switches. Once Send might have been admitted, exact recipient,
generation, submitted bytes and UUID are retained and reconciled, never rewritten/retargeted/replayed.
Previously admitted legacy episodes keep their original exact receipts; no second legacy notice
is staged for a new lifecycle request. Labels distinguish `ACCOUNT SWITCH FAILED — SERVICE RESTORED`
from completion and `AUTOMATED RESTART RECOVERY`, each followed by “not a new message from Dan.”
New notices have a hard **4,096-byte UTF-8 ceiling**. They state requested/actual account and epoch,
failed phase/error (short first/latest errors), exit/readiness proofs, Manager state, receipt/observer/program
counts, master index, exact recovery/status commands and publication state; they never inline session maps
or operation dumps. Full evidence stays in the local operation record, available through `--status`; quota is
optional, not a recovery dependency. Scheduled/pending is not delivered; ACK is
transport delivery, never program success. The Manager reconciles actual work through current
Conductors on either backend, re-arms only wanted obligations and respects unrelated human HALTs.
No leaf, original turn or uncertain mutation is automatically replayed. Notice episodes retain their
exact defer/cancel controls.

The next queued restart/switch loads the updated code in its fresh restart job and replacement host.
An already-running host keeps its loaded notice code until its
next normal restart, including legacy switch notices. Previously retained/admitted notice
bytes are not rewritten or replayed by this cap.

#### Login folder is not cwd

Home, quick-worker and manager-sessions still use their original working directories. Their
project instructions and transcript buckets follow cwd. Repository-owned prompt, explicit
settings (`--setting-sources ""`), strict MCP and launch-local `--agents` files stay independent
of account selection; sanitization still strips any *inherited* `CLAUDE_CONFIG_DIR`, then injects
the trusted selection into both auth preflight and child launch. Launch records stamp account
label/identity/epoch. Usage and launch admission exclude other-account readings.

`~/.claude` is the canonical shared store. Each extra directory links **every existing
non-account child**: projects (including subagents, tool results and memory), file-history,
skills, plugins, settings.json, history.jsonl, paste-cache, session-env, sessions,
shell-snapshots, downloads and installation housekeeping; plans, todos, user agents/rules and
other non-account stores are linked when present. Missing canonical stores are not created by
enrollment. Links are checked again on switching to an extra account; an existing conflicting
history/config store is never hidden or overwritten. Native atomic replacement can replace a file
symlink; the next check reports a conflict rather than discarding user data (disposable cleanup/
updater stamps and the changelog cache are simply relinked). Directory links
(notably projects/file-history/plugins) keep native atomic writes inside the canonical store.

Backup artifacts (`*.bak`, `*.bak-*`, `*.backup.*`, editor `*~`) are not active stores: each
folder keeps its own untouched copies, even when their contents differ. The restart validates
the shared-store and preference plan read-only **before closing sessions or stopping the host**,
then applies it after the old host exits. A pre-existing store conflict therefore leaves the
working host available rather than stranding the Manager after shutdown.

Separate: `.credentials.json` and its `.oauth_refresh.lock` (the CLI's token-refresh lock
directory, often left behind empty), native `.claude.json`, account-state `backups/`,
telemetry/statsig, remote-settings and policy-limits caches. `cache/model-catalog` remains account-local;
`cache/changelog.md` is shared by link. Default deliberately keeps `CLAUDE_CONFIG_DIR` **unset**:
setting it to `~/.claude` would move account state from `~/.claude.json` to
`~/.claude/.claude.json`. Each extra folder's `.claude.json` retains its own OAuth identity and
feature/model caches. Ordinary selection's `prepare_shared_directory` skips all `.claude.json`
preference rewrites. Enrollment or full stopped maintenance may mirror canonical per-project trust,
allowedTools, external-include approvals and MCP preferences, plus a small whitelist of global
UI/install preferences. This is default-to-extra preference synchronization, not a shared
account-state file. The host's explicit policy remains authoritative; account/organization
managed policy can legitimately differ, and sharing history does not merge provider accounts.

#### Real enrolled-account acceptance (Manager + Dan, after merge/activation)

Repeat these checks for each non-default enrolled label, using it as B and the starting account as A.

1. Enroll the additional accounts and inspect `claude_accounts status --json`; check all actual
   emails and the active label. Restart the app at a quiet moment and reload desktop and phone.
   Run `python3 scripts/claude_account_acceptance.py --live --label EXTRA_LABEL` (the label held
   in the extra folder, not the default). This read-only check verifies real links/preferences
   and all three folders' launch parity; it does not replace the real native-turn checks below.
2. Record the current Manager UUID and its actual account. During harmless running work,
   use `bash scripts/oc.sh claude_accounts use B --json`; verify immediate default B,
   unchanged host/Manager generation, old process still on A, and no retired waits or notice.
   Launch a fresh test process and verify B. Close an idle test process normally, then resume
   its same UUID and verify B with preserved history/cwd and canonical transcript append.
3. For **each** cwd (`/home/daniel347x`, quick-worker and manager-sessions absolute paths),
   launch a Manager test conversation using `claude_manager_headless.sh launch --cwd DIR
   --model claude-sonnet-5-5 --effort low`. Record `launch.json`'s cwd and
   prompt/settings/MCP/agents SHA256 values under A; after B selection and normal idle close, resume those exact
   UUIDs and compare (unchanged Workflowy endpoint). Send a short marker under each account;
   confirm both appends in the **same inode/canonical file**, including access through
   `<extra>/projects/<encoded cwd>/<UUID>.jsonl`. Close these idle test conversations normally.
4. `oc.sh usage --json` and the launch guard must label B, not reuse A's high/old frames. The
   first real B response must succeed under native Max auth. Switch B→A with the same main
   test conversation after normal idle close; verify original/new history and account labels.
5. Exercise desktop and phone **Use LABEL for new work** (A→B→A), including reload after
   selection. Verify the default separately from **still running on …**, no fleet wait or
   host signal, and each session's actual login. No browser OAuth ceremony, confirmation,
   replayed message or host-decided rotation.
6. For the Manager-owned watch, select during its same turn with timers/doorbells still armed;
   verify continued observation of all accounts still in use and no switch-only program pause.
7. If separately exercising **Move everything now (restart)** maintenance, retain the full
   guarded settlement/cancel/same-ID recovery and optional notice checks above. Do not confuse
   its restart receipt with ordinary default selection or break a live host to test failure.

The scratch parity/native loopback acceptance is not a real-Max enrollment or UI activation
receipt. Real checks above remain operator work; build/test workers never run them.

### One weekly watch, every subscription

The on-demand Manager procedure [ap:XLM018] covers Claude and ChatGPT under [ap:4Y02WI] and
[ap:PMY39V], and now reads every subscription through the same one-call snapshot. First read
`oc.sh managers`: the primary runs its own check-in and
self-started quota loop only while **no selected watch has confirmed current coverage**.
`Watch:` / JSON distinguishes the selected page from starting, covering, overdue, stopped or
unknown health. A covering watch checks liveness and every subscription's quota; the primary keeps judgment
and action. On the bridge's factual notice, re-read coverage, stop only your own timers (Claude
`TaskStop`, OpenCode your own background shell), then acknowledge the current revision with
`oc.sh timer --coverage-ack REV`. Fallback means check at once and restore your own cadence,
not a fresh 45-minute delay; never revive `quota50.py`. Keep deliberately requested reminders
and a faster stall loop under its own owner. A quiet healthy watch costs no primary turn.
Timer/registration commands: [Watch coverage](REFERENCE.md#watch-coverage-and-the-primarys-check-in).

Without confirmed watch coverage, use one background timer, judged cadence and remaining-room/burn
check; recommendations are not hard thresholds. A Claude default switch uses
`bash scripts/oc.sh claude_accounts use LABEL --json` in the same turn; keep doorbells and
healthy programs running, keep your own quota timer only while no selected watch covers,
and observe every account still in use.
A GPT switch is `bash scripts/oc.sh chatgpt_accounts use LABEL`: it resolves the label through
`~/.config/opencode-companion/chatgpt-accounts.json`, activates that saved login once, waits for the
public available catalog to report `openai/gpt-6.1-sol-fast` in the service default Location, the
probe folder (`/tmp`, or `--directory PATH`) and every running session's Location, then requires one
low-effort exact-model `OK` turn through the live service and proxy. The named probe session is
deleted and no title turn runs; a cleanup failure names only that probe for removal and does not
undo a working login. Idle or newly opened Locations are not certified. Success reports
`LABEL ready: openai/gpt-6.1-sol-fast answered OK;
catalogs ready in N observed Locations (not an atomic fleet switch)`; any quota line it adds is a
cached historical reading (`oc.sh usage --provider chatgpt` reads fresh). If an activation fails
verification it activates the previous saved login again and verifies catalogs and that same model
turn there, exiting nonzero even when the restore verified; it reports an unverified restore, and
leaves a third-party selection it observed alone. `--timeout` (30 s) bounds each catalog settlement
pass, `--probe-timeout` (180 s) each probe, and the switch-back verification gets its own same
budgets; `--json` prints the record.
`chatgpt_accounts status [--timeout N] [--directory PATH] [--json]` is a read-only catalog check of
the active login (no switch, no model turn) and is not proof of a usable login. There is no OpenCode
restart and normally no program halt. Each new model/context resolution reads the active credential,
including within a running GPT turn; prepared/in-flight requests can keep their captured login.
Account/routing overlays reload asynchronously, so this is not an atomic overlap guarantee
(v2.0.24 source check [ap:J9DFW6], not live-wire proof). A genuine usage-limit request stuck in
proxy backoff (30 minutes, up to 2.5 hours with Retry-After) needs a targeted stop/interrupt and
same-piece reconciliation, not a fleet restart. `oc.sh seat info ses_ID` shows backoff and the last
API error; the procedure names the exact interrupt/resume path. Healthy work on either provider is
not stopped for the other provider's switch.

ChatGPT quota reads need independent file-backed Codex logins, not copied OpenCode tokens.
Map labels in `~/.config/opencode-companion/chatgpt-accounts.json`:

```json
{
  "personal": {"codex_home": "/home/daniel347x/.codex-personal", "opencode_credential_id": "PERSONAL_ID"},
  "work": {"codex_home": "/home/daniel347x/.codex-work", "opencode_credential_id": "WORK_ID"}
}
```

Dan enrolls each home with `cli_auth_credentials_store = "file"` in its `config.toml`, then
`CODEX_HOME=HOME codex login`, approving the intended ChatGPT account. Both OpenCode accounts
are enrolled once with Sign in with ChatGPT, each extra one through a private standalone server
(a second account signed in through the live service reuses the first one's app and is refused;
Workflowy runbook [ap:D8NOYW] § *ChatGPT accounts*); `opencode auth list --format json`
shows their saved IDs. The binding is operator-supplied, not a token-identity comparison.
`oc.sh usage --provider chatgpt --list-accounts --json` shows configured entries and actual
active OpenCode ID from the secret-free integration API. `chatgpt_accounts list --json` shows the
saved native logins beside that label mapping. `--provider chatgpt --json` reads
that active binding; add `--account work` or `--account chatgpt:work` for the other quota, with the
normalized `subscription` beside the unchanged raw `chatgpt`. Existing bare `--account work` alone still
means Claude. Per-home renewal state and account/binding-specific caches never pool credentials or stale
readings. Missing/unmapped/unreachable active status stays UNKNOWN. With no ChatGPT registry, plain usage
retains the default Codex-only reading, not a verified OpenCode match. Full enrollment/manual commands:
[ap:D8NOYW], *ChatGPT accounts*. Real A→B→A acceptance with new turns and active-ID/quota readback remains
operator work, not a synthetic-test claim.

### New Manager from the pane (no shell needed)

The pane's **＋ New Manager** runs exactly `claude_manager_headless.sh launch --model M --effort E`
through the running host (`transcription-pane/claude_launch.py` calls this launcher's `run_launch`),
names the conversation (display only) and selects it for Send once ready. If the host is not
running it is started first with `claude_host.py start`. A recorded warm restart or an already
owned `host.lock` is joined instead: New Manager waits for that host, keeping the staged UUID,
and never starts a competing replacement. The existing Manager keeps running
untouched and stays in the list. This is the way out whenever a conversation cannot be reconnected.

### The Manager's own quick workers

Capture a socket containing the complete bounded task as usual, then use **Agent**:
`subagent_type:"manager-quick", prompt:"Your socket is [ap:JOB]; read it in full and follow it.",
description:"Short job description", run_in_background:true`. The background option is
`run_in_background`, **not** OpenCode's `background`. Omit `model` to inherit this Manager's
current model; override only deliberately. Thinking effort is chosen by agent type (the call
cannot set it): `manager-quick` uses the session default; `manager-quick-medium`, `-high`,
`-xhigh` and `-max` are the same generated worker with the agent definition's `effort` field
(pinned 2.1.299 schema: low|medium|high|xhigh|max or an integer; a level the model lacks is
silently downgraded). An isolated loopback probe confirmed the child's requests carry
`output_config.effort: max` while the parent's carry its own `low`
(`scripts/fixtures/claude-agent-session-state-2.1.299.json`). Never use `general-purpose` or
another agent type for real work. Native subagents cannot start subagents. Authorized helpers are
`oc.sh seat quick --helper …` top-level sessions: helpers use the four DeepSeek pools by room left,
chosen at start: `quick-ds41go-flash` (DeepSeek on OpenCode Go), `quick-ds41ollama-flash` (Ollama Cloud Max),
`quick-ds41cmdcode-flash` (Command Code GOAT), `quick-ds41opendesign-flash` (Open Design Go Max),
coldest open posture band first, with ladder order breaking ties. A closed or wall pool is skipped while
another has room. `quick-ds41-flash` on OpenRouter and CAST's remaining steps [ap:DDXU5A] stay outage and
refusal fallbacks, including a later provider error, on the same socket.
An agent name alone no longer pins a pool: fixed-pool starts, including live proofs and tests, pass `--model`,
or a program's allocator line closes the other DeepSeek families.
This applies to quick helpers and seat helpers in every program, quick job, fork, forklift and
Manager-direct job. `quick-haiku55-high` (Claude Code on Max, a `cc-…` id collected with
`oc.sh seat wait`) is the exception for restricted/company-facing programs carrying `rule:no_chinese`
where no Chinese model may run; a job inspecting a restricted program from
outside is not part of it. Dan may change the default or name a different helper for a particular
program; never supply the native identity as `--parent-seat`. Work that must outlive the
conversation goes through the scripts (`oc.sh quick`, or `oc.sh seat quick --agent quick-opus55-‹level›`
as a top-level seat). **GPT speed has no default:** at each launch and steer, choose Fast (the
priority tier — 2 times Standard API pricing for GPT-6.1 Sol, with subscription points unmeasured) or ordinary non-Fast Sol at the
same thinking level, by the week's program load and the risk of running out of allotment before the
next reset. Pass `--worker-speed fast|standard` and, for a Sol Conductor, `--conductor-speed fast|standard`
explicitly; the quick launcher's Fast/xhigh fallback is mechanical, not the policy default. Change a
running program by steer; its Conductor changes its own speed at its next self-resume.

**A job that rests on this conversation: fork it.** For work that must carry the Manager's whole
conversation so far — its reading this turn included — the Manager forks itself with one background call
(Bash `run_in_background: true`, `timeout: 3600000`). Dan's names for it, "engage …", "fork it",
"forklift …", "fork boom", the Universal Engage tool and the Universal Program tool, all mean this one call,
and so do "run", "kick off", "launch" or "start" a program:

```sh
bash "$C/scripts/oc.sh" seat quick --fork-self [--forklift] [--doorbell none|auto|launch|program] [--variant V] [--model anthropic/M] [--login parent|default|LABEL] --row CODE --title '‹what›'
```

Nothing else goes in: no job text, no socket, no id. The fork is the conversation, so its job is what
was asked just before the call; its first message (`manager_fork_prompt`, one text for every fork) says it
is a fork doing one job for the Manager. The script finds the Manager from its own environment
(`CC_CONTEXT_EXECUTION_ID`; its `CC_CONTEXT_BINDING` proves the call to the host), and finds its own call
in the Manager's main-chain transcript by `--fork-self` and its exact `--title` (`manager_fork_call`), so
a `manager-quick` or native subagent, whose calls live in its own sidechain file, is refused. The fork
is an ordinary top-level `cc-…` worker holding the whole conversation (no cut, warm on the same model and login),
role worker in the Manager's cwd at its model and level (`--variant` changes only the fork's level,
cache kept), with its stored system prompt and agent definitions; it works by `quick-worker/AGENTS.md`.
`--model anthropic/M[#V]` runs it on another Claude model instead (e.g. `--model anthropic/claude-fable-5-2`),
at your level unless given: a cold cache, so its first call writes the whole conversation again.
A **fork** is a copy of this conversation, for a job that depends on what Dan explained and what you
read here: it saves the retelling and what retelling loses. **A warm, same-model fork costs nothing you
would not pay anyway.** Its calls read the same cached conversation your own calls would read if you
did the job here yourself, and branching does not break that cache (304 of 304 same-model, same-login
forks hit it on their first call; none of 5,527 later fork calls rewrote it; [ap:6A8WFV]). The only extra
cost is the forklift call itself and your short reply after it, well under one percent of a month, and
what it buys is the point: you are back with Dan at once while the fork works. **So whenever a job fits
a fork, fork it; never weigh the size of this conversation against it.** A fresh, focused worker is
still the better fit for long, self-contained work that needs little of this conversation, especially
on a cheaper model. Only three things make a fork cold, and each is said at launch: a different model
(`--model`), a different login or credential route, or a conversation idle for about an hour.

**Fork login:** `--login parent` is the default for a Claude self-fork, including a forklift. It keeps
the Manager's recorded login only for the same model, with that identity's latest recorded weekly
meter below 90% and at most 2 hours old, in a still-current window. The login is matched by identity, so a
label renamed since the Manager's launch (`default` → `personal` on enrollment) still matches. The fork also
takes the Manager's own credential route, its monthly sign-in or its annual token: Claude Code 2.1.330 renders
the same login's two routes as different request bytes (93 tokens apart in the tool definitions), so a fork on
the other route reads none of the Manager's cache. Missing or unusable evidence and a
model change take the new-work default. The call prints the chosen login, route and why. The meter read is
offline from `quota_readings` in the usage database (`OC_USAGE_DB` supported), not a network call.
`--login default` keeps ordinary default selection; `--login LABEL` deliberately chooses an enrolled,
logged-in Max login under the existing quota guard, without the parent-room heuristic. Invalid or
logged-out labels refuse before launch. Nothing changes the selector: fresh seats, helpers, Conductors,
programs a fork launches and non-fork resumes keep the default. Native seat/pre-pass forks use this
same affinity rule too; the Conductor's existing unknown-room exception remains. An ended fork follows its
own recorded login under the same room rule; a live fork stays on its process login. The 90% margin is
admission only, not a runtime spending limit. An older host without health `fork_login` keeps legacy
default selection with one line, never receives the new parameters, and needs a warm host restart to
activate affinity. OpenCode Manager forks refuse `--login` and are otherwise unchanged.

**What the fork may do.** It decides as it goes, on its own judgment: it does the job itself, runs a
boom, steers, follows up with a program Dan named or offers the request to one it chose (`oc.sh ask` with
`Offer from fork …`: the program may decline, and the request stays the fork's), and launches zero, one or
several quick programs; a full program only when Dan's words ask for one (PROGRAM ENGAGEMENT [ap:FWSV8B]).
`--forklift` is only a hint that his words ask for a program: the fork reads its launch group at once, its
`--row` defaults to `FORKLIFT.seed_launch`, and its labels and title say forklift; any fork may launch
without it. On any of Dan's names the Manager does zero preparation: one background call with a title
naming its part, a one-line "which title does what" for several, and back to Dan in under 15 s. Any check
the fork can do, the Manager does not. The one exception is a line before the call naming any ✋ item the
fork's job rests on.

**Its reads.** The first message goes at once, without waiting for any gather: the one text, the `always`
group (the quick worker's rules, carrying PLAN, THEN READ) and a menu of the held-back reads. The call
gathers the `routing` group (PARALLEL PROGRAMS [ap:8TRTVQ] with its two program views, and PROGRAM
ENGAGEMENT) and the `launch` group (posture, `oc.sh managers`, the codebook, QUICK PROGRAM's Manager part,
the Project Maps index, the shape library, the seed-advice rules, the seat ladders and the launch doctrine)
beside the start and saves each as a file (`oc_fork_packet`); inside the fork, `oc.sh seat fork-reads
[--group routing|launch|all]` waits for them and lists them. The launch doctrine (`launch_doctrine`) holds
what each launch obliges: the seed step, the program's own records (for a full program, its one Board-row
insert and its status-page entry), no other existing AP and no Residue, one foreground launch, and the
`RING:` line for one quick program. A real blocker means no launch; minor issues are mentioned, not a
launch gate. Every fork routes by PARALLEL PROGRAMS before it launches, engages a program, or edits code or
shared documentation, on its routing group's fresh views and the git overview it runs itself, never
conversation copies; the clause carries the mechanics, its three asks included. A reported STEERED pending
is not closed by the one-line relay and moves no launch to the Manager: an ordinary handover stays its
Conductor's even late (the Manager launches it only after telling that Conductor by steer that it is taking
it); after a permission ask the Manager launches from its ready line or says no, when the doorbell's 📥
line says (the inbox's batch, or that wake). Residue, curation, other steering and the rest of the Board
stay the primary Manager's.

**What comes back.** Before the first message, `fork_receipt` captures the fork's result Anchor Point
(`🍴 Result · ‹title›`; `🚜 Forklift · ‹title›` with the hint), tagged `sift-programs--expand`, holding one
stub line, `Created by … "‹title›" (‹fork id›).`, in the session Dock the cache shows for certain (a stamp
from the config must be the newest `Manager-Session-NNN` Dock; a deliberate `--session` may be older;
`NNN-x` is its sub-Dock). Its AP-ID ends the fork's announce line and the first message names it as the
place to write; a stub alone after the fork has ended means it died before reporting. No certain Dock, a
Workflowy error or 20 s without a reply prints one `⚠️ … not pre-created` line, and the fork creates its
own. On Claude the receipt is made before the launch, because the first message names it, and a launch
refused before the fork exists deletes it (an unknown outcome keeps it); on OpenCode it is made just after
the native fork. The fork ends with `oc.sh seat report`, which creates the `🗣️ For the human` child,
appends the linked report below the stub and prints a two-line receipt naming the receipt and human child
AP-IDs (not the report body); the fork ends with the result's AP-ID on line 1, then its report:
`ROUTE:` and one sentence of comparison, the `Worker: ‹id› · fork of Manager-Session-NNN (…)` line (the
fork's own id; `forklift of` with the hint), a Purpose paragraph per launch, the `Programs:` block (each
program engaged, resumed, created or declined, or `- none · ‹why›`; the command refuses a report without
it), the `For the human →` line, the rest, and a `RING:` line last when the bell reads one. When the fork
launched (`launched_conductors`: the Conductors whose `launched_by` is the fork), `seat report` retitles
its `🍴 Result` to `🚜 Forklift`. The Manager reads the result, quotes and links its child to Dan, relays a
reported route in one line without redoing reconnaissance, and adds every program on the `Programs:` lines
to its phrase table at once. A **fork boom** (Dan says "fork boom", with or without a hint) is a fork whose
job is the boom, titled `Boom · ‹what›`: Dan's hint, or else the conversation itself, is its material; it
chooses `--hint` or `--hint-file`, one boom or several, redirects each to a file, appends it byte-exact to
its `🍴 Result` (`node.append_note` with `text_file`) and finishes with `seat report --no-human`. With no
hint to draw on, the Manager runs a plain boom itself. An engage fork already at work on a very similar
topic may take the new request instead: `oc.sh ask ‹its id, from its report's Worker line› --max 540
--when-idle 300` with Dan's words, in the background, when it is not near its context limit and, for a
Claude fork, has been idle under about an hour (past that it starts cold and the saving erodes); otherwise
start a new fork. A re-used fork owns the request again and ends its reply with its `Programs:` lines.

**The call is its doorbell: one bell for every fork** (`fork_wait`; `forklift_wait` remains an alias). Its
start (the proof, the ready wait, the first message; normally under 10 s) runs before it waits, inside the
background task's 1 h ceiling, and only the Manager's own process ending (a guarded restart, a crash) stops
it unheard, as it stops every waiter today; the fork runs on, and `oc.sh seat info cc-… --tail 20000` reads
its result. It decides after the fork ends, by what the fork launched: nothing launched rings at once with
its final message whole (up to 20,000 characters), on any route (exit 0 for STEERED, WAITING or ASK DAN;
missing Results and unconfirmed launches stay non-zero); one full program rings at its launch; for one
quick program the default, `--doorbell auto`, obeys the fork's `RING:` line: `RING: NOW` rings at the
fork's end; `RING: AT END` waits, as `--doorbell program` does, for the program (the one whose
`launched_by` label names the fork) and rings once when it stops, the fork's final message first, ending
with `📌 result [ap:…]` from the root's `quick_state` (as does a Manager's `seat wait` on a quick
Conductor, whose final message it also prints whole); two or more programs ring once at the fork's end,
with every launch line. While the inbox agent covers, the AT END wait claims the stop from the inbox's
watch, so its batch never carries it too, and the stop is settled only once its own text is in the
Manager's native transcript, read from the call's output (the `<task-notification>` only points into /tmp;
`oc_call_receipt`); a call that ends first, or whose report is not read before its output is gone, leaves
it to the batch. AT END rings now, as before, with no inbox, or while any piece of that receipt does not
answer (`oc_seat.claim_identity`); no readable line rings now. `--doorbell launch` rings at the first
launch; `--doorbell none` rings nothing. Still running prints the re-arm (`oc.sh seat wait --fork cc-…
--max 3000`; `--forklift` is the older spelling) and exits 0 for a proven Manager; handed over also exits 0
and means stop here. Read the outcome, not just exit 0. Workers and internal waits retain 2 running and 9
handed over; genuine needs attention (4), UNKNOWN (5) and refused launches remain non-zero. Refused with
`Nothing started`: a caller that is not a Manager (a fork never forks), a call the transcript does not
hold, a Manager past 65% of its window (in an emergency, `--allow-high-context` on the same call forks
anyway, printing one `⚠️ forking at N% …` line; the refusal names the flag), 12 live forks of the same
Manager (counted under the seat start lock), a call that already made a fork, `--socket` (there is no
socket form; a Manager meeting this refusal has an old system prompt from before the merge, and a fresh
Manager Session has the new one); then the quota guard and seat cap. Run in the foreground by mistake, it
forks and returns with a warning instead of waiting. `--fork-from` remains OpenCode-only.

**Normal background outcomes.** Tell Dan the outcome in one plain line: the fork steered it; the program is
still running and its doorbell is re-armed; or the bell went to another Manager. Never report a normal call as
“failed”, “wasn't a failure”, or by its exit code. A Manager's text boom/search wait, pending `ask` answer,
mid-turn question deferral and known-busy `steer --queue` deadline also end cleanly; follow the printed re-arm.
Other callers and JSON keep their numeric protocol. Missing Results, other refusals, real attention and UNKNOWN
stay loud. These script changes need no host restart; composed prompt changes reach fresh Manager launches.

**The false "tasks stopped" notice.** Claude Code's resume scan reports every background launch with no
completion record as stopped, without checking that its process is alive, so a fork's copy of a live
conversation would be told the Manager's doorbells died. The host gives a fork's process, and only a fork's,
Claude Code's undocumented `CLAUDE_CODE_RESUME_SOURCE_ALIVE=<fork id>|<boundary>`, which limits that scan to rows
after the boundary and leaves what the model is sent, and so the cache, untouched. The boundary is taken once, just
before a fresh fork's process starts, stored on its record (`fork_boundary_at`) and reused on every resume, so a
fork still hears when its own tasks die; Claude Code strips the variable from its children. Nothing trusts a version:
once per binary, the first fork runs `claude_headless/fork_notice.py` `probe`, a sealed run of about 0.3 s (scratch
home, no login, no user message, so no model call) that must hide a launch before the boundary and report one after
it. A binary that fails, or anything uncertain, keeps today's behaviour: the notice, the first message's sentence
(which stays regardless, since it also covers the copied "you will be notified" text and a host without this), and
one `⚠️` line at launch and in `wait`/`info`. The same line appears if a notice reaches a fixed fork anyway
(`fork_notice_witness`). Host health's `fork_notice_proof` shows the current binary's verdict. A launch landing in the
moment a fork loads can still be reported; that is rare and harmless.

Native task completion is the doorbell; then read the socket's `## Result` and judge actual
postconditions. Do not launch a foreground waiting Agent or poll in a foreground Bash loop just
to collect it. After the Manager's launching turn ends, background work does **not** block pane
Send. Native `session_state` stays `running` (and flips to `requires_action` for the child's
auto-answered permission prompts) until the background work settles, so the host gate
(`host.own_turn_busy`) blocks only the Manager's **own** turn: a primary `system/init` opens it
(`primary_turn_open`), the primary `result` closes it; before any turn has closed the conservative
rule stays. The same probe showed native state `running` at the moment the second Send was
written, and the CLI answered it. Settings/recovery/unknown effects still retain their real
safety gates. **During the Manager's own turn, pane Send is a host steer:** a steer reaches a busy
Claude session at its next tool step; one long-running command delays it until that command ends
(receipt `queued`, then `delivered`). The pane's ■ Interrupt (beside Send) stops the Manager's
current turn.
Background work **does** block intentional stdin close and guarded host restart while the native
owner is live or unproved, which could lose it. Once exit and drains/ownership are proved settled,
stale retry/background markers are cleared, with their old values retained as incident evidence;
a resume never inherits them. Use Conductor-owned `oc.sh quick` for work that must outlive the Manager conversation.

Pinned **2.1.299** was exercised with its real CLI against a fully isolated synthetic loopback
provider/MCP (no subscription inference). It accepted the generated definition from a file,
inherited the selected model and MCP ping, removed Agent only from child tools, emitted
`system/task_started` (`task_type:local_agent,is_backgrounded:true`), `task_progress` and
`task_notification`, and automatically invoked the primary completion turn. A second parent
Send was replay-acknowledged/replied while the child call was held for six seconds. Native
`background_tasks_changed` replaces the running set. Completion turns have task-notification
origin and no human message UUID: never attribute them to another human Send. Committed selected
fixture: `scripts/fixtures/claude-agent-2.1.299.json`; private scratch receipt directory
`__repos/oc-scratch/opencode-companion/legacy/hc-manager-quick/research/probe-774d607a`. This is protocol proof, **not a real Max socket
job or production pane activation**; those are the next fresh-launch acceptance.

Child transcripts are `<native-project>/<parent-uuid>/subagents/agent-<agent-id>.jsonl` with
`.meta.json` type/description/call linkage. Child records use the **parent** sessionId plus
agentId/isSidechain, not a separate Claude UUID. The pane shows parent-labelled view-only rows
and follows transcript appends, while the Manager view shows its Agent call and native task
progress. `--forward-subagent-text` also preserves completed child frames in the host's raw feed;
the host isolates them from primary context/receipts/model. No child stream deltas were observed
in the pinned probe: live child visibility means appended messages/thinking/tool calls, not a
promise of token-by-token child output.

The child uses the same native CLI/account/inference path, not OpenCode or an API proxy. Launch
sanitization removes API-key/token/provider/base-URL overrides; the host requires native
`claude.ai/firstParty/max` authentication and initialization. Native list-price cost fields are
not paid API spend; Max quota is shared. Helpers explicitly dispatched into OpenCode are separate
and retain that runtime's billing. Refine's independent API billing is unchanged.

The inherited context callback is bound to the **primary** session, not the child. The native
preamble forbids treating it as the child's context; keep child work bounded and return a PARTIAL
early when needed. Manager-local native children do not qualify unattended Toolkit seats.

Activation: at Dan's settled boundary, `bash "$C/scripts/claude_restart.sh" --close-idle
--launch-manager --model <chosen-native-model> --effort <chosen-effort>` loads the new host and a
**fresh** Manager prompt/tool policy. Old-UUID resume preserves its old primary policy and cannot
enable missing Agent retroactively, though generated child doctrine is refreshed. Restart the
pane server at a Send/Refine-idle boundary and reload the **same** origin for child discovery/UI.
No worker performs these production actions. Small acceptance prompt after fresh launch:
**“Use Agent with manager-quick, run_in_background:true, on socket [ap:JOB]; return immediately
so we can keep talking, then read its Result when the completion notification arrives.”**

From WSL (stdlib Python only; the host socket is a POSIX Unix socket; from a Windows shell, prefix
with `wsl bash -lc "…"`):

```sh
bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/claude_host.sh start
bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/claude_manager_headless.sh prepare
bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/claude_manager_headless.sh launch \
  --model claude-opus-5-5 --effort high
bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/claude_manager_headless.sh resume \
  --uuid 3ae84e1e-0d58-47d4-97a9-6111eba2a11d
```

* **`prepare [--out FILE] [--strict]`** — compose/check and print `source_sha256`, `prompt_sha256`,
  `bytes`, `warnings` and `latest_prompt_path`; always atomically write the fixed owner-readable
  prompt at `~/.local/state/opencode-companion/claude-headless/manager-prompt-latest.md` (0600),
  and optionally write `--out` too. No host call, process or inference.
  Use it to pin or review a prompt revision before launching, and as the prompt-hash evidence for
  later units (e.g. native context qualification).
* **`launch --model M --effort E [--uuid U] [--cwd DIR] [--agent A] [--program P]
  [--socket-handle S] [--parent P] [--workflowy-url URL] [--strict]`** — compose/check/publish, then exactly one host
  `launch` with `role: Manager` and `resume: false`. Model and effort are required and explicit; a
  fresh canonical UUID is allocated unless `--uuid` gives an exact one (canonical or `cc-…`;
  prefixes, short forms and other spellings are refused). `--cwd` defaults to the manager-sessions
  folder; the provenance flags are optional. The launch is asynchronous: the host returns its
  registered record (`state: launching`/`initializing`) — readiness is read with
  `claude_host.sh call state`, never assumed from this command's exit.
* **`resume --uuid U`** — read host state for the host-owned UUID, then exactly one host `launch`
  with `resume: true`. The exact stored prompt snapshot (`prompt.md`, verified against the record's
  `prompt_sha256`) and the stored `cwd`/model/effort/role/provenance are used; nothing is
  recomposed, `--model`/`--effort` are not accepted. The Workflowy endpoint alone is re-resolved now
  (`WORKFLOWY_MCP_URL` then the WSL gateway); a recorded explicit operator URL stays explicit.
  Pre-source-marker snapshots are treated as dynamic; set `WORKFLOWY_MCP_URL` before resume if needed.
  Only that URL's JSON token may change, with old/new endpoint and hashes recorded; every other
  prompt/settings/MCP byte must match the stored snapshots. The stable preview is updated with that exact stored prompt, not today's
  newly composed prompt. All host Manager launches publish the exact launched text at the host's
  state root, including direct host API launches.

**Read the final text:** open
`~/.local/state/opencode-companion/claude-headless/manager-prompt-latest.md` in WSL (e.g. `less` or
an editor). It is the latest prepared/launched prompt, not an effective-settings receipt or proof
that launch succeeded; any later Manager prepare/launch can replace it. Per-run immutable prompt
snapshots remain the record of what each session launched with. Every restart composes/checks and
publishes **before** host contact. Plain restart/resume retains its warning-only policy;
fresh launch or explicitly requested strict mode refuses with the exact composer error.
Recover uses its stored recipe rather than recomposing an old Manager persona. Residual warnings
are shown before host contact; resume preserves the old prompt.

**Nothing is sent.** A turn is a separate explicit host action (`send`) with an exact message UUID
and generation. The launcher never sends, never re-sends and never answers for Dan, and every
success payload says `"sent": false`.

## Claude Code updates, known-good and rollback

Claude Code stays on automatic updates (Dan's ruling); `scripts/claude_version.sh` makes an update
safe to accept. From PowerShell, each a single line:

```powershell
wsl bash -lc "bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/claude_version.sh status"
wsl bash -lc "bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/claude_version.sh mark-good"
wsl bash -lc "bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/claude_version.sh rollback"
wsl bash -lc "bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/claude_version.sh unfreeze"
```

* **How updating works here:** `~/.local/bin/claude` is a symlink into
  `~/.local/share/claude/versions/<version>`; the host spawns through it (`launch.CLI`), so the
  symlink decides every new launch. The background updater runs in the **interactive** `claude`
  UI (at startup and periodically), not in the host's headless processes. It obeys
  `DISABLE_AUTOUPDATER` (process environment or the `env` block of `~/.claude/settings.json`),
  `DISABLE_UPDATES` and `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC`. `autoUpdates: false` in
  `~/.claude.json` is ignored on a native install while `autoUpdatesProtectedForNative` is true:
  the installer writes that pair itself to switch off the legacy npm updater. After an install it
  keeps the launcher's version, any version a running process locks, and the two newest others,
  and deletes the rest. `claude install <version>` re-downloads any published version.
* **`status`:** current version, versions on disk (current · known-good · running), the
  known-good record, who governs updates and the channel. (The host's idle-process collection pins
  no version: it checks each process's own native readback, see *Automatic collection*.)
* **`mark-good [VERSION] [--note …]`:** records the version (default: current) in
  `~/.local/state/opencode-companion/claude-code-known-good.json` with its sha256, and keeps a hard
  link of the binary in `claude-code-known-good/` beside it (the newest two good versions keep one),
  so the installer's pruning cannot take a known-good version away. `unmark VERSION` removes one.
* **`rollback [VERSION]`:** freezes first, then points the launcher at VERSION (default: the newest
  known-good version older than the current one; else the newest older version on disk), restoring
   it from the kept copy or with `claude install VERSION` if it is gone. New processes take that
   binary and trigger its automatic stdio check; **no host restart is required**. Running processes
   keep the binary they started with. To move them all now, use the guarded restart, not `--warm`.
   `--no-freeze` switches without freezing.
* **`freeze` / `unfreeze`:** set / remove `env.DISABLE_AUTOUPDATER = "1"` in
  `~/.claude/settings.json`, nothing else (the file is backed up to
  `settings.json.bak-claude-version-<time>` first; an `env` left empty is removed). After
  `unfreeze`, the next interactive `claude` start updates to the newest release.
* Every mutating command takes `--dry-run`. Refusals exit 3 and change nothing. Tests:
  `python3 -m pytest scripts/test_claude_version.py -q` (WSL; a scratch HOME, never the live install).
* **After any update, re-probe the root-search guard in a fresh session** before trusting the new
  version: a `grep -rn` at a repository root must be refused ([root-search-guard.md](root-search-guard.md),
  *Is it still working?*: the health read, then the one-command probe). While the delete guard is
  switched on (`oc.sh delete_guard mode`; it landed off), probe it too ([delete-guard.md](delete-guard.md),
  *Is it still working?*: a delete of a path that does not exist must be refused).

## Limitations and what is not claimed

* **Controls are host operations, not launcher flags:** `interrupt`, `set_model`, `apply_effort`,
  `apply_flag_settings` and `get_settings` have durable correlated receipts. Requested choices
  are never substituted for native `get_settings.applied` proof; a mismatch/pending operation blocks Send.
* **Native context:** the supervised Manager's `mcp__context__context_status` with no arguments
  reports measured input **as of its previous completed model call**, with timestamp/age, native
  window and shared role/launch target. UNKNOWN means no completed call yet in this generation;
  output/cumulative/local estimates are not occupancy. This does not qualify exact tool-time
  occupancy or unattended Toolkit seats. The child inherits the primary-bound callback but must
  not call it as its own measurement. Old sessions keep their original prompt/MCP snapshot.
* **Seats are the scripts':** Claude Code Conductors, workers, lead seats and helpers are started and
  managed by the `oc_*` scripts (`docs/claude-headless-host.md` § Seats through the oc_* scripts); the
  Manager reaches them through `oc.sh` with their own `cc-…` ids and never passes its own.
* **Nothing global:** the host writes only its private per-run state; the Max login, global Claude
  settings and OpenCode stay untouched. `map.refresh`, restarts and global settings are never this
  tool's job.
* **A live host is required** for `launch`/`resume`; after installation, required callers wait
  through a connection gap and disclose how to start/recover it. A lost reply remains query-only.
  `prepare` needs no host at all.

## Conversation and process lifecycle contract

**The pane targets conversations; a native process is their transport.** Selecting a registered
ended Manager still permits archived Refine. **Send** first reconnects that exact conversation,
shows **Reconnecting to ‹name› …**, waits for Max initialization/applied settings, rebinds the
editor to its new generation, then journals **one new Send**. Merely browsing/selecting never
launches. A collected row says **sleeping (reconnects on Send)**; a crash/manual close says ended.
Unmanaged history and other roles never gain pane reconnect authority.

The generation is the host-side delivery identity for one process incarnation: receipts and
controls retain the generation in which they were admitted. Claude Code's own conversation file
has no such run ID; resuming the same native UUID restores its conversation, not a new persona.

Server-side `POST /api/claude/reconnect` carries only existing target authority, exact execution ID
and expected generation; the browser supplies no launch paths, prompt or endpoint. Host
`reconnect(execution_id,generation)` serializes per conversation, reuses a live owner, or resumes
through the stored snapshot only after the old PID/start witness is absent, drains are settled and
the UUID lock is free. Ten concurrent reconnect requests produce one replacement process, not ten.
A reconnect carries no message: concurrent reconnects do not queue ten messages or promise they
all run at once. The pane and the host apply one rule (`settlement.reconnect_blockers`, stamped as
`reconnect_policy` on every host record): only a live, unknown or unproved owner, an unknown PID
identity or a recovery already in flight refuses, each with a plain reason and the way out. Once
the owner is proved gone, the dead generation's protocol/settings/infrastructure markers are
released and its uncertain inputs stop gating Send (still uncertain, never replayed), logged as one
`dead_generation_holds_released` incident; resume has always ignored those markers. A host older
than this rule still refuses on them, and the pane, reading that host's records, says so and
offers **＋ New Manager** instead of a reconnect that will fail. A missing/lost Send reply is still **query the original receipt,
never replay**; reconnect is not permission to repeat an uncertain semantic input.
Native `--resume` has no file for a never-messaged UUID. Only when the complete host journal proves
**no accepted message and no native turn ever occurred**, snapshot restoration uses `--session-id`
with that same UUID and original snapshots instead. This restores an empty registered conversation,
not a fresh persona or a fallback for deleted/lost worked history; any uncertainty forbids it.

### Host gaps: commands wait, observers stay bounded

Required launch, resume, steer and Send callers wait when
the host socket is missing or refuses a connection. There is **no elapsed cutoff on that
connect wait**. Command-line callers print at five seconds and every thirty seconds after
that, with the host start and recorded-operation recover commands. Ctrl-C ends the caller's
wait; it does not cancel or stop a worker. Generic connections never start a host. New
Manager retains its separate cold-start path and joins an existing warm start instead.

Transport retry covers only a failed **connect**, before any request byte could be written. Once a
write may have happened, the caller reads the **same** message receipt, control ID or
allocated launch UUID. It never sends another copy or allocates another worker to replace
an unanswered launch. A missing receipt after a lost reply means **UNKNOWN**, not “nothing
happened”. Keep the draft and inspect the original receipt before deciding what to do next.

An account-admission ticket is held only by the host that issued it. If a restart expires
it before launch/resume, the host's exact **pre-spawn refusal** proves nothing was created.
The caller queries the same UUID; only when no new generation exists does it take **one**
fresh admission and quota check and launch/resume that UUID on the post-gap default account.
A resume's old ended conversation is retained, not mistaken for missing history. A second
refusal reports; a lost or ambiguous reply only queries, never re-admits.

The launch-readiness observer keeps its existing one-hour budget. A Send/steer already
accepted by the host keeps its last durable receipt through a gap in the 120-second
acknowledgement watch; an expired watch returns that accepted receipt, not a failed Send.
`oc_seat wait`, socket doorbells, the boom and pane polls make fast attempts inside their
own existing budgets and show unavailable/UNKNOWN, never “worker failed”, idle or done just
because the host is away. Pane reads retain their twelve-second budget; Send/control
preflight and connect waiting do not consume it, and reconnect retains its sixty-second
response observer. Losing an HTTP response only starts receipt observation, never another
Send or cancellation of native work.

The App's Claude lists are snapshot reads, not host polls: one follower follows `changes`,
builds changed rows once and serves each tab's `since` token from its own change log.
During a warm host restart, it serves the last list with `host.state: not-answering`, then
`filling`, and diffs the refill without invalidating tab tokens. `host.rowsAsOf` is the last
complete follow; `stalled` means the App's reader is behind, not that the host is down.
Only the first fill waits for rows, Managers before the week. Exact `executionId` or `uuid`
lookups replace whole-list searches. Visible turn details retain `/api/claude/turns`; host
list replies do not read transcripts, even with `details=1`. Protocol: [ap:FVLKUJ].

An existing host connection refreshes its capability health after an observed gap. Paged
list cursors belong to one host incarnation: a stale continuation restarts the same
read-only selection once, discarding the old prefix. Event and receipt cursors remain
durable. Warm adoption must preserve the generation and context binding, so an open pane's
target still names the same process. New context helpers wait under the existing one-hour
MCP call budget; an old helper cannot acquire new code, so an in-gap call can report
UNKNOWN and its next call works with the unchanged binding. No cached count is called fresh.

A fixed background Manager fork has **no startup turn**. Its first input waits for native
idle/readiness, not a result that will never arrive. A host gap alone never releases that
fork's live-count slot or triggers another fork.

### Automatic collection: three hours of verified settlement, not silence

Every collection pass (default every **180 s**) checks every live process, each in its own task; a
process still being checked is skipped, so an eligible one closes within one cadence of reaching the
threshold however many are running. Default
settled threshold is **10,800 s / 3 h**, configurable before host start/serve with
`--collection-threshold SECONDS` and `--collection-cadence SECONDS`; health/state expose the
threshold, observed settled age and whether a check is in progress. The age uses a **monotonic**
clock and is never restored from a wall-clock timestamp after host/process restart. Native idle
with an explicitly known empty task level and all companion holds clear starts the span; native
non-idle/task work, any Send/control or native-only turn resets it. Suspend/silence is not work proof.
The first native initialize can omit the task level (2.1.299, 2.1.300): a repeat readback seeds an otherwise
idle generation's unknown level, starts its age only then, and never closes on that first observation.

At the boundary the host holds the same per-process Send gate, issues a journaled native
`initialize` on its owned stdin, and requires its correlated current-generation/PID response,
carrying a well-formed `claude_code_version`, to say **idle**, followed by its **fresh
`background_tasks_changed tasks:[]`** snapshot.
Cached emptiness, an old run's task notification or an earlier user result is insufficient.
It rechecks native activity and every shared close/restart hold immediately before EOF, and the
writer revokes an authorized close if observed work changes before actual EOF. The ordinary
stdout/stderr drains, PID witness and inherited lock prove exit; collection never signals/kills.
The durable close reason is **collected**, with settled age and both native proof cursors.

Holds include accepted inputs; native running/requires_action/queued turns; Bash/Agent/background
tasks; permission/dialog requests awaiting delivery; any native control reply; settings pending or
mismatched; native retry; recovery; infrastructure/protocol attention; and ownership uncertainty.
**Pending escalations are review requests, not native work:** they do not reset the settled age or
block collection, including incidents retained from an earlier generation. Their full evidence and
pending status survive collection in the durable incident feed; collection never resolves them.
One predicate serves direct `close_input`, collection and guarded restart: the automatic collector
keeps the other marker holds above; a deliberate operator close or guarded restart holds only on
work a close could lose and reports settings, escalation, protocol, financial and
pending-control markers instead (`settlement_advisories`, `reported_not_blocking` in the restart
report), and may close a `launch_blocked` process. Legacy
pre-state-push generations retain explicit operator-close compatibility only and are **never**
automatically collected. Missing, malformed, unsupported, wrong-PID, lost, changed or late
readback means **leave running**. A readback certificate is usable only within a 30 s observation
window; expiry abandons collection, never cancels the native request or adds a tool/reply deadline.

**No version pin; per-process capability proof** (`collection.collection_refusal`, the list is
`collection.NATIVE_PROOF`, also in host health as `collection_native_proof` with
`collection_gate: native_capabilities`). A process is collected on any Claude Code version once its
own generation shows: the qualified launch envelope; its effective-settings readback with
compaction/memory/fast mode `false`, no hooks, no auxiliary feature on, and an `env` block
reporting `DISABLE_CRON=1` and the session-state variable `1` (absent is a refusal, never a
default); at least one native `session_state_changed` push once it has run a turn
(`native_state_push_cursor`; initialize readbacks never set it); no unrecognised native system
subtype (`unknown_system_subtypes`; recorded for the collector only, never a Send/close/restart
hold); and the boundary readback above. Anything missing or malformed refuses **that process**,
leaves it running and says why: a `collection_refused` event once per change (state shows
`collection_refusal`), or a `collection_skipped` event naming the boundary failure. The
launch-time `claude --version` (`auth.cli_version`) and the readback's version
(`native_cli_version`) are recorded for diagnosis and gate nothing. Verified on 2.1.300
(scratch host, real Haiku processes) before the pin was removed.

**Execution envelope:** native cron is off (`DISABLE_CRON=1`), Monitor is not offered, setting
sources are empty and no hooks are configured, prompt suggestions/progress summaries/side questions
are not requested, automatic/idle compaction and automatic memory are off. Actual launch facts and
native effective settings are checked; any enabled/unverified excluded feature means do not collect.
Default/unknown tool policies are ineligible. Native state catches a **synthetic task-completion
reply after the task set has become empty**, not only replies to companion-accepted human UUIDs.
Native task terminals match **task_id + run_id** so an old notification cannot remove a newer run.

A host started inside a Claude tool call can inherit that caller's session context for its entire
lifetime. Every fresh launch, resume and fork strips `CLAUDECODE`, `CLAUDE_CODE_CHILD_SESSION`,
`CLAUDE_CODE_CHILD_NOTES_DIR`,
`CLAUDE_CODE_ENTRYPOINT`, `CLAUDE_CODE_EXECPATH`, `CLAUDE_CODE_MESSAGING_SOCKET`,
`CLAUDE_CODE_MESSAGING_TOKEN`, `CLAUDE_CODE_SESSION_ATTENDED`, `CLAUDE_CODE_SESSION_ID`,
`CLAUDE_EFFORT` and `CLAUDE_PID` before computing its envelope. These belong to the parent, not the
independently owned child; native Claude generates its own tool context. Only removed **names**
are recorded, never their values. They are not newly allowed feature gates: unknown feature
enablement still refuses collection, and all native settlement/readback requirements stay intact.
This strip applies to inheritance, not deliberate profile configuration: explicit profile values
remain as configured and collector-ineligible, without a new launch/resume refusal.
Existing processes retain their original launch envelope; a code update does not retroactively
qualify them. The guarded `--close-idle` restart uses operator settlement (not collector eligibility)
to close settled old owners, then the new host launches clean generations on deliberate resume/Send.

**Tooling rule:** use registered `run_in_background` Bash (including long `oc.sh seat wait`) and
registered background Agent work. **Never detach with `cmd &` or daemonize work in a foreground
Bash call.** Such children/external services are invisible to Claude's task registry and may outlive
native idle plus empty tasks. The native two-frame query has no atomic settlement/close lease;
companion admission and observed native events are gated/rechecked, but this is deliberately the
qualified execution-envelope contract, not a universal certificate for every native feature or
arbitrary detached/external work. Do not widen it without qualification.

### Event matrix and recovery playbook

| Event | Process/state/evidence | Continuation / what Dan sees |
|---|---|---|
| Pane reload, close or second tab | No native lifetime effect; private host logs/receipts continue. Same-origin browser journals retain original generation. | Reselect/revalidate the same conversation automatically; old uncertain operations remain query-only. Abrupt close can lose typing before the draft debounce. |
| Pane server restart | Reader refs/indexes/mailbox are rebuilt, host untouched. | Same conversation/process; exact scoped receipts survive opaque-handle reconstruction. Inspector needs another deliberate selection. |
| Fresh Manager launch | New native UUID/g1, today's prompt/profile/role/MCP snapshots, no user turn. | Select ready row; fresh instructions, separate conversation. |
| Same-UUID resume / Send reconnect | Old owner gone/free lock; new generation, same prompt/settings/role/history, URL-only endpoint migration, rotated context binding and regenerated child doctrine. | Reconnecting then normal; previous completed-call context starts unknown until a new call. No original Send replay. |
| Settled automatic collection | Fresh native idle/empty tasks + envelope + all holds clear, three-hour monotonic span; `end_session` on channels or EOF on pipes, then normal drain. | Sleeping, reconnects on next Send; transcripts/raw receipts are not deleted. |
| Explicit `close_input` | Shared settlement predicate under the Send gate; journaled `end_session` on channels or EOF on pipes. | Ended, reconnects on Send; input_close_queued alone is not exit proof. |
| Guarded host restart | Explicit operator quiescence; shared predicate, optionally authorized idle EOFs, all owner/witness checks, one witness-checked host SIGTERM/start. | Stopped conversations reconnect lazily on Send. Script is not a global concurrent-use maintenance lock. |
| Warm host restart, after installation | Host-only SIGTERM, writer drain, replacement and adoption from committed offsets. Channel generations keep native PID/UUID/generation/account/binding; pipes are interrupted, never adopted. | Adopted work carries on; required callers wait. No Manager end-turn requirement, continue or notice turn. Pipe recovery waits for proved exit. |
| Usage-limit lockout (weekly window rejected, overage refused) | The host ends the turn sleeping in its 429 retry with its own authorized interrupt (`cancel_queued`: queued messages are cancelled, their texts stay in the receipts), records `quota_halt` and one `quota_halt` incident for Dan, schedules no session continuation, and closes the process (old login) once it is provably idle. | Manual Send/account switching and `oc_seat resume` remain available. Nothing resumes by itself. Generic Manager crash, interrupt and restart continuation stays banned. |
| Proved stored sign-in expiry | Exact failed generation and grant; ordinary idle close or proved exit, then same UUID on one verified peer. No selector change. | Labelled reconciliation without replay; no peer or failed resume stays in the recovery journal. No healthy session is stopped. |
| Host loss while a channel owner lives | Every new host attempts adoption, whether departure was planned or a crash. | Same process and turn if adoptable; otherwise uncertain, no second writer. An undecodable row stays untouched and omitted, named in health/escalation; exact lookup raises. A good host can adopt once the row is repaired, or `kill <exact pid>` ends the child; readable records take the orphan recheck's ended path. |
| Host loss while a pipe owner lives | Pipes cannot be reattached; inherited UUID lock/PID witness may survive. Raw gaps and incomplete receipts remain uncertain. | Ownership unknown until proved exit and free lock; eligible workers then recover, but a Manager waits for deliberate Send. |
| Host loss with owners gone | Reconstruct exited records; retain raw reconciliation gaps and recovery lineage. | Idle conversations reconnect on Send. Eligible unfinished-input crash recovery is separate, uses one new generic continue, never the original text. |
| Native crash/OOM or descendant-held pipes | PID exit may precede stdout/stderr EOF; retain exited_draining/lock until drains settle. Unfinished effects/receipts uncertain. | Inspect incident/recovery. Once exit is proved, Send reconnects; uncertain inputs stay uncertain and are never replayed. |
| WSL shutdown / Windows reboot | Old boot witnesses vanish; durable host/native files remain, interrupted effects are not rolled back. | Start the independent host if absent; it never resumes every conversation at boot. First Send reconnects the selected settled conversation and re-resolves a dynamic gateway URL. |
| Sleep / suspend | No silence action; retained processes resume if WSL survived, otherwise shutdown path. | Observe native/network retry/error evidence. Monotonic settled age never replaces fresh boundary proof. |
| Workflowy daemon restart | Native MCP can disconnect/retry; active remote mutations can have unknown effects. | Reconnection/tool availability is not proof a prior write did not happen; inspect before repeating. |
| Native binary change | Existing processes keep their binary; the next generation triggers a credential-free identity-based stdio check, with no version pin or human step. | Pass selects channels; failure warns and uses pipes, never refuses launch. Existing channel generations remain adoptable. Collection still uses each process's separate capability proof. |
| Two programs / alternate state roots | Canonical host root + inherited UUID flock protect supported entry points. | Manual native resume/another state root is outside that namespace: never use it to bypass ownership guards. |

**After reboot/host loss:** save the draft; try normal pane observation. For a recorded stopped
restart/switch, use `claude_restart.sh --operations`, `--status ID`, then `--recover ID` first.
Without such a recipe, explicitly `claude_host.sh start` then health (never restart a surviving host). Inspect ownership,
raw gaps, prior receipts/recoveries/escalations; wait for real orphan witness/lock absence, not
silence. Select the exact registered conversation and Send a deliberate new message; if it cannot
reconnect/readiness is unproved, keep the draft and inspect the stated refusal. A new persona is a
fresh Manager launch, not old-UUID resume. Never delete a lock file to manufacture ownership.

**Standing agents are separate from that Manager reconnect.** The reboot script waits briefly for both
runtimes and a connected Workflowy tab, then runs `oc.sh standing ensure` to restore the inbox and allocator.
If the tab missed that wait, open it and run the command once. See [standing agent recovery](REFERENCE.md#standing-agent-seats-and-recovery).

**Retention:** collection reclaims only the settled OS process, not host DB/raw generations or native
JSONL/subagent files. Claude Code (2.1.300) runs its transcript sweep (default 30 days) only from
the interactive TUI, never under `-p`, and skips it under empty setting sources unless an enabled
source names `cleanupPeriodDays`. Fresh launches carry `cleanupPeriodDays: 3650`
(`launch.FORCED_PROFILE_SETTINGS`); older snapshots resume as stored, without it (the skip case).
The sweep deletes by mtime across the whole native tree, so the protection that matters is the
interactive `claude`: `cleanupPeriodDays` in `~/.claude/settings.json`. Host evidence is not an installed native
transcript backup/importer. No evidence pruning or backup/restore policy is introduced here.

## Installation and daily use

Routine host-code changes use `--warm`; they do not require parking programs,
ending this Manager's turn or restarting OpenCode. A fresh Manager is needed only when the intended
change is its primary prompt/launch snapshot, not merely host code.

1. **Workflowy is an independent service.** Its restart/update procedure is [ap:60JURN]. A
   planned daemon restart does not call for an OpenCode or Claude host restart. A changed catalog
   needs the affected client to refresh its connection/catalog; OpenCode can reload configuration
   without replacing its process. Do not add a cache clear or fleet restart to a pane deployment.
2. **Pane only**, WSL:

   ```sh
   C=/mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion
    bash "$C/transcription-pane/start.sh" restart
   ```

   Reload the SAME `http://127.0.0.1:9911` profile/origin; `localhost` is separate storage. Never clear
   site storage. Choose Claude in a full-width tab (leave Chrome's CodeNomad split view).
3. **Start/check the independent host explicitly**, then launch a new Manager using the commands
   above with explicit model/effort, e.g. `claude-sonnet-5-5/high` for an inexpensive first check.
   If a host already owns sessions, use it; do not start a competing host or restart it blindly.
   `health` verifies readiness of IPC, not native initialization. `launch` returns an execution ID
   `cc-UUID` and generation; `state` must show Max-confirmed ready and applied settings before Send.
    Select its **live Manager** row in the integrated viewer; this automatically targets Send/Refine,
    with **Use as Send / Refine target** as a fallback. Selecting sends
   nothing. For an existing registered Manager whose old owner is proved gone, **Send reconnects**
   that conversation; the operator alternative remains
   `bash "$C/scripts/claude_manager_headless.sh" resume --uuid EXACT-UUID`. Never select an unmanaged transcript
   and assume it has been adopted. Lost/unknown owner is an incident, not permission to replace it.
4. Dictate → Refine (existing independent API billing/settings) → Send (native Max inference).
   Read the exact replay ACK separately from accepted/started/completed/uncertain. Use native
   **Apply model / Apply thinking**, then inspect **effective** readback; these are not Refine
   controls or persistent global defaults. Wait keeps draft/no queue. Explicit Interrupt preserves
   partial effects and needs result/task settlement evidence. Reload/restart the pane at idle:
   CLI stdin/lifetime belongs to the independent host, not the browser.

### Live thinking and activity

At an idle pane Send/Refine boundary, save dictation externally, stop/start the pane using step 2
above, and reload the **same** `http://127.0.0.1:9911`. The selected host session now shows streamed
text, an expanded live thinking-summary disclosure above the reply (collapsible after), early tool
bars, and a ticking activity/last-event indicator. Stored summaries use the same disclosure.
The Thinking token count is the native display estimate, not measured context or billing.
Signatures, omitted and redacted bodies never become readable thinking. Result records are small
end-of-turn receipts, not another copy of the assistant reply. The left model/thinking badge says
**applied** only from native verified readback; otherwise **pending**. No OpenCode restart is needed.

Viewer changes use the existing host feed, but an already-running native process cannot gain a
new launch flag. Load changed host-side launch code with `--warm` after installation; then use a
new native process for the changed flag. Close only a settled conversation if preserving its UUID,
or open a fresh Manager. Use the guarded maintenance path above only when replacing every process.
Neither a slow turn nor a pane outage is evidence that a native owner has ended.

To preserve a settled, ended Manager's conversation, resume it explicitly:

```sh
bash "$C/scripts/claude_manager_headless.sh" resume --uuid "$UUID"
# Or deliberately start a new conversation instead:
bash "$C/scripts/claude_manager_headless.sh" launch --model claude-sonnet-5-5 --effort medium
```

Use the exact stopped host-owned UUID, not a transcript title or prefix. Resume keeps its stored
prompt/settings/non-URL MCP bytes and current verified model/effort; the new native process adds
`--thinking-display summarized`. Check the new generation's `launch.thinking_display_requested`,
ready state and applied readback, and select its live Manager row. Prior empty
thinking blocks stay unavailable; new nonempty summaries stream on subsequent turns. This switch
does not retrofit prompts/MCP, grant unattended seats, change Refine billing or enable paid overage.

Restart exit3 means refused before any host signal (some explicitly authorized idle EOFs may have
already happened); exit1 means inspect a failed restart/follow-up. `--timeout` bounds **observation**
waits only, never kills native work. If the host is genuinely absent use `claude_host.sh start`:
the restart script refuses an unreachable endpoint rather than guessing that no owner exists.

### Receipt, incident, resume and stop commands

Use private file-first JSON rather than prompt text/credentials in shell argv. Substitute only
the exact values returned by this host; example IDs elsewhere are not live authority.

```sh
C=/mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion
umask 077
Q="$HOME/.local/state/opencode-companion/claude-manager-review"
mkdir -p "$Q"
ID='cc-<exact-native-uuid>'
GEN=1 # use current state generation, not an assumed value
printf '{"execution_id":"%s"}\n' "$ID" > "$Q/state.json"
bash "$C/scripts/claude_host.sh" call state --file "$Q/state.json"
printf '{"execution_id":"%s","message_uuid":"%s"}\n' "$ID" '<pane-message-uuid>' > "$Q/receipt.json"
bash "$C/scripts/claude_host.sh" call receipt --file "$Q/receipt.json"
printf '{"execution_id":"%s","request_id":"%s"}\n' "$ID" '<pane-control-request-id>' > "$Q/control.json"
bash "$C/scripts/claude_host.sh" call control_receipt --file "$Q/control.json"
bash "$C/scripts/claude_host.sh" call incidents --file "$Q/state.json"
bash "$C/scripts/claude_host.sh" call recoveries --file "$Q/state.json"
```

Page incidents using the returned cursor while `has_more` is true; raw logs are private under
`~/.local/state/opencode-companion/claude-headless/<UUID>/gNNNNNN/`. Review result.errors,
permission denials/tool errors, pending escalations, recovery and background tasks; success/exit0
is not acceptance. To acknowledge an inspected incident: `resolve_incident` with execution_id,
incident_id and a nonempty disposition in a private JSON file. To cancel a still-scheduled recovery,
or disposition a blocked/completed one after inspection: `resolve_recovery` with execution_id,
recovery_id and disposition; it holds only on work a live owner may still be doing (a proved-gone
owner never holds it) and leaves the inputs as they are (`release_input` with `recovery_id` releases
them and dispositions the recovery with them). Claimed
uncertain operations are not cancelled/replayed by acknowledgement. Preserve exact original and
submitted text/UUID; a missing receipt or lost response means **query, never resend**. Browser keys
`pane_claude_send_v1` / `pane_claude_control_v1` index execution+generation-specific journal keys
with the same prefix. Old receipts remain visible/query-only and do not block a new Manager;
an unresolved receipt still prohibits blindly repeating its original Send/control. Preserve all
these keys; no automated erase/reset.

For a deliberate native interrupt outside the pane, use `call interrupt` with a private file
containing execution_id, generation, authority (e.g. `Dan explicit operator interrupt`),
cancel_queued:true and optional reason; inspect its request_id/control_receipt and result/tasks.
There is no silence-based kill or interrupt. Expiry recovery uses an already authorized peer;
it neither renews credentials nor changes the new-work default.

**Close only this idle Manager:** after receipts/background work are settled, write
`{"execution_id":"cc-UUID","generation":N}` privately, then
`bash "$C/scripts/claude_host.sh" call close_input --file /absolute/private/close.json`.
Read state until explicit exit/owner gone; `input_close_queued` is not proof. Resume later with the
same UUID/stored prompt/config. There is no stop-all command; normally leave the host running.
For host-code replacement after installation, use `oc.sh claude_restart --warm`; it keeps native
owners alive and verifies the host witness. To end all native processes, use the guarded path.
Disappearing IPC never proves the inherited native owner locks gone.

### Remaining live acceptance (after Dan's restart)

* New Max session: record actual CLI version, sanitized `claude.ai/firstParty/max` auth + native
  Max account, selected model/effort and applied readback/actual assistant model; verify no overage.
  Native `total_cost_usd` is a list-price estimate, **not paid API cost**. Prefer Haiku/Sonnet; one
  brief selected Opus Manager check remains open. No new U06 inference was run before activation.
* Verify all eight fresh Workflowy tools/list definitions carry integer
  `_meta["anthropic/maxResultSizeChars"]:500000`. Save an exact private baseline/hash of an
  authorized real 200–350 KB note (prior target [ap:CJM7EH]). Ask the new Manager for exactly one
  `mcp__workflowy__node` read with `max_lines:0,with_line_numbers:false`, no file/artifact/second
  reads; request INLINE/SPILLED plus unprompted latter-half/tail quotes. Pair by tool_use_id and
  compare **the entire baseline** inside native `user.message.content[]` model-facing tool_result,
  not stdout diagnostic `tool_use_result`, an inspector or an artifact. Keep private evidence,
  size/hash/auth/model/effort/catalog identity. Above native 500K chars use honest windows/artifacts.
* In the pane: Refine/Send, inspect long JSON/Readable/raw Copy, change model/thinking with readback,
  reload at idle, refuse worker/history Send, then return to OpenCode and check Send/Refine/inspection.
* Dan's short physical review: scan **forty input previews within one second**, click the standout
  call, read multiline JSON as a document, compare raw Copy, dictate while tools arrive, and check
  scroll/focus/density/3–5-line bars at his normal width. Automated fixtures are not this ergonomic proof.

## Verification (offline, no inference)

```sh
PYTHONDONTWRITEBYTECODE=1 /mnt/e/__daniel347x/__Dan_Root/__repos/workflowy-nexus-mcp-tools/.venv-wsl/bin/python -m pytest scripts/test_claude_headless_manager.py -q -p no:cacheprovider
```

The tests read the real doctrine file, exercise the launcher only through a recording fake client
and its pure builders, and start no process. They assert: no frontmatter; the composed body is the
source body with only the declared overrides; key doctrine lines survive; no terminal/Cockpit tokens
(`tmux`, `TUI`, `Arm`, `Release`, `Remote Control`, `/context`); explicitly bound native context with
unknown/stale refusal rather than a fabricated reading; the
native names and the intact `oc.sh` bridge with the no-native-UUID-fork rule; both hashes and the
override manifest; drift composes with the warning (strict refuses); that `launch` requires model/effort and calls only `launch`;
that `resume` uses the stored snapshot (and refuses a changed one or a non-Manager record) and never
substitutes today's prompt; that nothing ever calls `send`; and that `prepare` writes the prompt
without any host call. The file also passes on Windows Python (no POSIX imports), so the normal
Windows suite can collect it.
