# Headless native Manager — launch, pane Send and operation

This is the pane-independent Manager seat's operator surface: a deterministic **body-only Manager
prompt** for the persistent Claude host (composed declaratively through `scripts/prompt_composer.py`
and `config/prompt_slots.toml`), and a **thin launcher** (`scripts/claude_manager_headless.sh`)
for case-4 cold bootstrap of `role:primary` (`launch` and `prepare` only; resuming an ended session
goes through `oc.sh seat resume` or the Manager App). It composes text and submits one exact host
request; it runs no inference, starts no process of its own, sends no message and installs nothing
global. The Manager App (`oc-manager-app.service`, serving desktop V1 and V2 in-process) provides
live viewing and registered Manager Send/controls. The host provides correlated `interrupt`,
`apply_effort`, `apply_flag_settings`, `get_settings` and `get_context_usage` with native applied
readback (no in-place model switch); see [host contracts](claude-headless-host.md). Launch alone
never starts a model turn.

## Restart the host, not the conversation

`bash scripts/oc.sh claude_restart` (or `bash scripts/claude_restart.sh`) replaces host code
synchronously while a Manager on channels and its tools keep running — no Manager end-turn or
fleet-quiet requirement. The driver (`scripts/claude_headless/restart.py`) records the operation in
`host.sqlite3` `restart_operations` under `<state_root>/restart.lock`, stops the old host with
verified pidfd SIGTERM, spawns the successor, and waits on its ready pipe. Adoption runs at every
host start, including after a crash: FIFO input and append-file output belong to the operating
system, so the replacement resumes reading the same process at committed offsets. The Manager keeps
its UUID, generation, account, actual credential and context bindings, and current turn. It receives
**no automatic continue, resume or notice turn** because the host changed.

Required launch/Send/steer calls wait through a host connection gap. Pane polls and an old
context child can briefly report unavailable/UNKNOWN; a lost Send reply is reconciled from its
original receipt, never sent again. The [host-gap contract](#host-gaps-commands-wait-observers-stay-bounded)
describes the separate observation budgets.

Pipe generations are **pipe, interrupted**, never adopted. Host exit closes their pipes: an idle
CLI ends, while a busy one can finish its current tool before a later tool meets the transport's
false refusal and stops. Eligible non-Manager work recovers only after proved exit; a Manager waits
for Dan's deliberate Send. A long background command can keep its old pipe CLI alive, so a fallback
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

Source: `agents/prompts/manager.md` — the frontmatter-free Manager doctrine shared with the
catalog-rendered OpenCode primary agent. `scripts/claude_headless/manager.py::compose_manager_prompt`
composes the native version declaratively through `scripts/prompt_composer.py` and
`config/prompt_slots.toml` (12 declared profiles across Claude, Antigravity/Neon, and OpenCode;
`claude_manager` for Claude Code, `agy_manager` for Antigravity, with zero hand-coded English
adaptation anchors):

* **Declarative slots.** Every OpenCode-specific mechanic inside `agents/prompts/manager.md` is
  marked by `@slot` / `@end` spans declared in `config/prompt_slots.toml` and substituted with its
  Claude-native fragments: native Workflowy tool names and connection reporting, `context_status`
  bound explicitly to `mcp__context__context_status` with no arguments, Claude Code's native `Read`
  limits and saved-result handling, and native `Grep`/`Glob` tool descriptions.
* **Native runtime and context overlay.** The `claude_manager` profile appends the Claude Manager
  runtime overlay (`agents/prompts/overlays/claude_manager_runtime.md`) and the shared native
  context binding overlay. It keeps the `oc.sh` dispatch bridge for Conductors, workers, and quick
  seats, states explicitly that a native Claude session UUID (`cc-…`) never goes through OpenCode's
  fuzzy `ses_` resolvers, and notes that whole-conversation Manager self-forks use
  `oc.sh seat quick --fork-self` while `--fork-from` stays OpenCode-only. Every `context_status`
  report also carries a separate current `clock` in UTC and `America/New_York`, including when
  occupancy is unknown; usage `as_of` remains the older completed-call timestamp.
* **Everything else is the shared doctrine, unchanged** — the Manager role, Workflowy doctrine, the
  Toolkit, and guardrails — validated across all 12 profiles by
  `prompt_composer.check_all_profiles()`.

The composer returns the text plus its evidence (`source_path`, `source_sha256`, `kind`, `profile`,
`runtime`, `doctrine_source`, `sources`, `slots_applied`, `overrides`, `prompt_sha256`, `bytes`,
`warnings`, `drifted`, `drift`). Composition is deterministic. Slot drift never refuses a live
launch: a faulted slot keeps its source text and emits a loud `PROMPT SLOT DRIFT` warning to stderr
and the launch record, while `strict=True` (or `prepare --strict` / `launch --strict`) raises
`prompt_composer.PromptSlotError` on a slot fault or `PromptCompositionError` on residual
OpenCode-only prose. An empty doctrine raises `ValueError`.

### Native Neon Manager composition

`claude_headless.manager.compose_agy_manager_prompt()` composes the same `agents/prompts/manager.md`
doctrine through the declarative `agy_manager` profile in `config/prompt_slots.toml` for
Antigravity's `systemPrompt.append` interface. Its opening preamble overrides the native coding
persona without claiming replace-mode support; the slot fragments adapt Workflowy discovery,
context, large-result delivery, and file-search mechanics; and the closing runtime uses
`mcp_workflowy_*`, `mcp_context_context_status`, `run_command`, `manage_task`, absolute project
paths from the isolated launch workspace, script-started workers, and `oc.sh seat quick --fork-self`.
It installs no second persona file and defines no native subagents.

The result includes the source and prompt hashes, byte count, applied slots, drift warnings, and
`doctrine_source` for the native launch. Drift warns by default; `strict=True` is the explicit
composition check. The native host stores `role: "Manager"` in `engine.sqlite3`, while a Manager
fork runs as `role: "manager_fork"`. Host execution `agy-UUID` and native conversation identity stay
separate. The ordinary `oc.sh seat quick --fork-self` entry uses that native fork with its
inherited-read packet, Result, and Mail ring wake. Fork provenance distinguishes pending current
residency from delivery already proved inside the intact native prefix and epoch; proved parent
results stay provenance-only, while unknown, compacted, or uncommitted delivery stays required
unresolved evidence in the child.

Interaction is idle-Send and explicit same-conversation resume (`oc_seat.resume_session`; `Unit 3 H6`
and `Unit 9 B1 C3` seams pending final changed-dependency check); reading and Refine do not wake
the Manager. Native interrupt, mid-turn injection, and live model switching are not added for Neon
(honest `not_available` per Cut 6 `[ap:CDRNX9]`). Context keeps the native measured planning
reference and advisory preparation guidance (0.90 target, 0.95 strong concern); no context cutoff
gates launch, Send, or native self-fork. Native compaction's requested 100 percent override still
has no verified effective readback.

Fresh launches compose from disk (recording `sessions.prompt_source` from the bound published
snapshot; `Unit 3 H6` prompt-carrier seam pending final changed-dependency check). Native host
changes use `oc.sh claude_restart`. Browser-only Manager App changes (JS/CSS/HTML and Help content,
with server-executing Python unchanged) go live on a desktop and `/m` page reload from the newest
locally published `refs/remotes/origin/main` snapshot, while server-executing Python changes — and
any browser or NEXUS change paired with them — hold the startup page with a compact amber title-bar
notice until the App restarts (`bash transcription-pane/start.sh restart`, which verifies quiet via
`pane_quiet.py` and restarts `oc-manager-app.service`), followed by a reload. Confirm
`git merge-base --is-ancestor <commit> <active_commit>` via `GET /api/pane-quiet`
(`companion_source` / `nexus_source` for server restarts; `page_source` for served browser assets)
before treating any Manager App change as live (`Unit 9 B1 C3` App seam pending final
changed-dependency check).

After slot substitution, `prompt_composer` checks its residual OpenCode watchlist (`OpenCode's own`,
`OpenCode gotcha`, the `subagent` tool, `--fork-from` outside the intentional runtime note). Results
include `warnings`; `prepare` and `launch` print them plainly, and `compose_manager_prompt(strict=True)`
or CLI `prepare --strict` / `launch --strict` turns residual warnings into a refusal. This is a
review watchlist, not proof that arbitrary future OpenCode-only prose can always be recognized.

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
| Manager `tools:[Bash,Read,Edit,Write,Grep,Glob,WebFetch,WebSearch,TaskStop]` → `--tools` | Same role file (`config/claude-headless-roles.json`). Explicitly restores WSL Grep/Glob, retains background Bash/TaskStop and all strict MCP tools. Native subagent tools (`Agent`, `SendMessage`) are excluded (retired by Dan's four cuts `[ap:U2PV19]`; Manager quick work runs through top-level `oc.sh seat quick --agent` or whole-conversation `oc.sh seat quick --fork-self`). Also excludes AskUserQuestion, plan/cron/wakeup/worktree/Workflow/NotebookEdit/Skill. Controls availability, **not** permission preapproval; no `--allowedTools`. | Edit that list; `"default"` restores the native set but WSL can omit Grep/Glob. Do not substitute an allow-list. |
| Manager `disable_skills:true` → `--disable-slash-commands` | Same role file. Drops Skill and the skills catalog cleanly; does not disable background completion notifications or file expansion globally. | Set false and add Skill to the tools list if intentionally restoring calls. |
| `CLAUDE_CODE_MAX_MCP_DESCRIPTION_LENGTH="16384"` | `config/claude-headless-settings.json.env`; all eight Workflowy descriptions are sent whole instead of four being cut at 4096. | Remove to restore native default truncation (not recommended). |
| `ENABLE_TOOL_SEARCH="false"` | Same profile env; eager first-request schemas on Max, so the Manager's opening Workflowy availability check is meaningful. | Remove/set true only with a ToolSearch-aware runtime and a tool-set review; current opening check assumes eager tools. |
| `attribution:{commit:"",pr:""}`, `includeGitInstructions:false` | Same profile. No generated coauthor/model footer or conversation-start git-status reminder; honors the golden rule, does **not** turn off or configure cryptographic Git signing. | Remove/set native defaults to restore reminders/attribution intentionally. |
| Declarative body-only doctrine + slot fragments + WSL runtime + context overlay | `agents/prompts/manager.md` + `config/prompt_slots.toml` (`claude_manager` profile), composed by `scripts/prompt_composer.py` / `scripts/claude_headless/manager.py`. Manager-controlled quick work uses top-level `oc.sh seat quick --agent …` or `oc.sh quick`; a job that rests on this conversation forks it with `oc.sh seat quick --fork-self` (below). `--fork-from` names an OpenCode source only (no native-UUID `--fork-from`). Compaction stays off; handoff follows doctrine under Dan's context watch. | Edit the prompt source or slot fragments, never an installed snapshot; a faulted slot warns loudly and fails `prompt_composer.check_all_profiles()`. Do not restore missing-tool or automatic-summary promises. |
| `CLAUDE_CODE_FORK_SUBAGENT="0"` (`MANAGER_REQUEST_ENV`) | `scripts/claude_headless/launch.py`; set on every Manager generation (fresh or resumed) and recorded as `request_env` alongside `config/claude-headless-roles.json`'s exclusion of native subagent tools (`Unit 3 H6` `host.py`/`launch.py` prompt-carrier seam pending final changed-dependency check). Keeps Claude Code's native fork subagent off: Manager conversation forks use `oc.sh seat quick --fork-self` under the quota guard and seat cap. A fork of a Manager and its resumes re-apply the base's recorded `request_env` byte-identically so its first call reads the base from the prompt cache. | Change `MANAGER_REQUEST_ENV` in `launch.py` and run `oc.sh claude_restart`. |
| Residual OpenCode watchlist, optional `--strict`; `prompt_composer.check_all_profiles()` | `prompt_composer.py`, `manager.py`, `claude_manager_headless.py`. Slot faults emit `PROMPT SLOT DRIFT`; residual warnings catch unsupported OpenCode prose; `strict=True` (or `--strict`) refuses with the exact composer error. | Edit the short watchlist after review; omit `--strict` to warn only. |
| Fixed readable latest prompt | `manager.publish_manager_prompt`, called by `prepare`, `launch`, and `Host.launch` for Managers. Atomic owner-only UTF-8 preview at `~/.local/state/opencode-companion/claude-headless/manager-prompt-latest.md`. Isolated host overrides write under their own state root. | Preview is diagnostic, not configuration: never edit it to change the persona. Source files remain authority. |
| `--thinking-display summarized` | Fixed `build_launch` argv, fresh/resume; native live summaries, display-only, not Refine/context. | Remove pair in code and restart host; old omitted summaries cannot be recovered. |
| `--setting-sources ""`, strict `--mcp-config`, Workflowy HTTP + bound context stdio, timeout3600000 | `launch.py`; dynamic WSL gateway/operator endpoint and environment-only broker token, no secret in argv/files. Context binding rotates per generation. | Code change + restart; widening settings/MCP sources is a new policy decision, not home-file setup. |
| Pinned Linux CLI; stream-json/verbose/replay/partial; host/manual stdio permissions; explicit model/effort/UUID | `launch.py`, host/controls. Logged allow-by-default original input, no persisted permissions; verified applied settings gate Send; exact same-UUID ownership on resume. | Review code + restart; never replace with bypass/dontAsk/bare or silent model/provider fallback. |
| Independent Max-only environment sanitization; removes the launching Claude's parent-session identity/messaging context, API/provider/helper/simple/bare/alternate-config/turn/budget overrides and `CLAUDE_CODE_DISABLE_BACKGROUND_TASKS` | `launch.sanitize_environment`; each child owns its runtime context, subscription auth remains native, background Bash tasks stay enabled. No new host execution deadline. | Review sanitization code + restart; API fallback and background-disable are not supported rollbacks. |
| `autoCompactEnabled:false`, `idleCompaction:false`, `DISABLE_AUTO_COMPACT:"1"`; `autoMemoryEnabled:false`, `fastMode:false` | Settings profile + `_load_profile` invariants. No automatic/idle summary, hidden memory or fast-mode billing. | Enabling any invariant requires **both** code validation and profile/runtime review + restart; not a JSON-only supported toggle. |
| `CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS:"1"`, `DISABLE_CRON:"1"`; collector execution envelope | Maintained profile and `launch.py`: native state pushes include native-only completion/peer turns; native scheduler is disabled independently of offered tools. Monitor/hooks/auxiliary inference are not enabled. `launch.collector_envelope` and native effective settings/readback gate collection. | Enabling any excluded feature makes that process ineligible for automatic collection; review the native settlement contract first. |
| `bashOutputMaxChars:128000`, `MAX_MCP_OUTPUT_TOKENS:"200000"`, `CLAUDE_CODE_FILE_READ_MAX_OUTPUT_TOKENS:"200000"`, `CLAUDE_CODE_MAX_OUTPUT_TOKENS:"128000"` | Settings profile, larger useful deliveries. Native 500K-character/transport/model ceilings remain; NEXUS's catalog metadata is a separate server prerequisite. | Remove/change values in profile for future fresh launches; use windows/artifacts, never pretend limits disappear. |
| `API_TIMEOUT_MS`, `CLAUDE_STREAM_IDLE_TIMEOUT_MS`, `MCP_TIMEOUT`, `MCP_CONNECT_TIMEOUT_MS`, `CLAUDE_CODE_MCP_STARTUP_WAIT_MS`, `MCP_TOOL_TIMEOUT`, `CLAUDE_CODE_MCP_TOOL_IDLE_TIMEOUT`, `BASH_DEFAULT_TIMEOUT_MS`, `BASH_MAX_TIMEOUT_MS`, `CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS`, `CLAUDE_ASYNC_AGENT_STALL_TIMEOUT_MS`, `CLAUDE_CODE_WEBFETCH_DEADLINE_MS`, `CLAUDE_CODE_SESSIONEND_HOOKS_TIMEOUT_MS`, `CLAUDE_CODE_USER_DIALOG_TIMEOUT_MS` all `"3600000"`; `CLAUDE_CODE_GLOB_TIMEOUT_SECONDS:"3600"` | Profile env hour clocks. Native Bash background commands **do have their own timeout** (default 1 h / max 2 h on 2.1.299); seat wakes use first-class Mail rings (`oc.sh ring`) rather than long shell wait loops. Host silence never kills, interrupts or resends. | Remove or change individual profile values for fresh launches; do not confuse native limits with host execution policy. |
| `API_FORCE_IDLE_TIMEOUT:"0"`, `CLAUDE_ENABLE_BYTE_WATCHDOG:"0"`, `CLAUDE_ENABLE_STREAM_WATCHDOG:"1"`, `CLAUDE_CODE_MCP_AUTO_BACKGROUND_MS:"0"` | Profile: separate body-idle/byte clocks off, parsed-event clock on, MCP auto-background off. **Bash** background stays on. | Remove/change individual profile values, retaining truthful deadline/output documentation. |
| `CLAUDE_CODE_RETRY_WATCHDOG:"1"`, `CLAUDE_CODE_MAX_RETRIES:"15"`; positive `CLAUDE_CODE_RETRY_WATCHDOG_MAX_WAIT_MS` absent/stripped | Profile + validation/sanitization; unbounded native capacity waiting, not infinite retry of auth/malformed/unknown errors. A usage-limit lockout (a rejected weekly window) is never waited out: the host ends that turn and halts the session (host doc, *Usage-limit lockout*), with no scheduled wake. | Positive wait cap or watchdog off requires explicit ruling and validation/sanitization change, not an inherited variable. |
| Native context qualification guard, shared role targets; silence threshold 600s; one incident feed and one terminal recovery lineage | Bound `scripts/claude_context_mcp.py`, `controls.py`; targets from `plugins/context-status.ts`. Exact tool-time occupancy is unknown; every role reads the previous completed call (Dan's ruling D2, OpenCode parity), so seats are enabled. Silence is observation-only. | Silence threshold is operator configurable; changing context/financial/recovery/permission doctrine is a separate decision, not a cosmetic toggle. |

**Applying launch changes:** when no live Manager holds `role:primary`, case-4 cold bootstrap launches a fresh primary with today's composed prompt and role policy:

```sh
C=/mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion
bash "$C/scripts/claude_manager_headless.sh" launch --model anthropic/claude-opus-5-5 --effort high --number <N>
```

To replace host code while live sessions keep running, run `bash "$C/scripts/oc.sh" claude_restart`
(synchronous warm restart over `host.sqlite3` `restart_operations`; `--status ID` and `--operations`
inspect records read-only). To close open Claude/Antigravity sessions whose core `sessions.owes_work`
reads false through I-8 `oc_seat.cmd_close`, run `bash "$C/scripts/oc.sh" claude_restart --close-covered`.
To change the default Claude Max login for new work, run
`bash "$C/scripts/oc.sh" claude_accounts use LABEL --json` (`account-switch [ap:UC8EUD]` seam
pending final changed-dependency check).

Choose the returned live Manager row, verify ready/applied model and effort, then Send its
normal ignition. An explicit resume (`oc.sh seat resume`) preserves the old conversation and primary
snapshot, not a new persona. `oc.sh session list` manages OpenCode sub-session pages; never pass a
Claude UUID to its OpenCode resolvers. Pane activation is independent: its server/static files do
not require a Claude host or OpenCode restart.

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

This calls host `use_account`: no restart, fleet wait, end-turn, TaskStop, or wake notice (note:
`account-switch [ap:UC8EUD]` running-line seam pending final changed-dependency check). Desktop and
phone Context offer **Use LABEL for new work**, mark **default for new work**, and show **still
running on …** separately; each session shows its actual login. Status retains `active` as an alias
and adds `default_for_new_work`, `running_accounts` and `running_accounts_available`; unavailable
inventory is not an empty fleet. Selection requires no quota check or confirmation; quota informs
judgment, not permission to select. (The App's account-switch cancel endpoint was cut by Dan
`[ap:CDRNX9]`; only the switch itself stays.)

Fresh workers/seats/new Managers, ordinary seat forks, and same-UUID resumes of ended sessions
capture the new-work default account/revision from `Room.login_selection()`. An already-admitted
launch keeps its capture across a concurrent selector change or annual enrollment replacement. A
launch that cannot capture the annual credential reports a same-account monthly fallback and
verifies it before spawn. Live follow-ups and idle Send stay on their process's account. The global
cap is unchanged. A default change is not a restart receipt or session migration. Continue
observing every account still in use.

Selection needs no restart.

#### Closing covered sessions and host restarts — separate maintenance

`oc.sh claude_accounts use LABEL --json` switches the login for new work without restarting the
host or ending live sessions. When you also want to close covered idle sessions or restart the
Claude host process itself, use the explicit host maintenance commands (`scripts/claude_restart.sh`
and `scripts/oc_claude_restart.py`):

```sh
# Close open Claude/Antigravity sessions whose core sessions.owes_work reads false (via I-8 oc_seat.cmd_close):
bash scripts/oc.sh claude_restart --close-covered --json
# Synchronous warm host restart (adopts channel generations; answers from the ready pipe):
bash scripts/oc.sh claude_restart
# Offline host.sqlite3 compaction (optionally followed by --warm restart):
bash scripts/oc.sh claude_restart --compact-store [--warm] [--host-already-stopped]
# Read-only operation history from host.sqlite3 restart_operations:
bash scripts/oc.sh claude_restart --operations [--all] [--json]
bash scripts/oc.sh claude_restart --status OPERATION-ID
```

The restart driver (`scripts/claude_headless/restart.py`) records each operation in `host.sqlite3`
`restart_operations` under `<state_root>/restart.lock` (`planned` → `stopping_old` → `old_stopped`
→ `starting_new` → `completed` | `failed_uncertain`), using verified pidfd SIGTERM and the
successor's ready pipe with zero polling loops or recovery-replay flags. A crashed operation is
simply rerun as a new operation; earlier non-terminal rows never block a new run. Note:
`account-switch [ap:UC8EUD]` and `Unit 3 H6` seams on account-switch orchestration and host launch
remain `pending final changed-dependency check`.

The account registry is `~/.config/opencode-companion/claude-accounts.json` (email-to-label mapping
and enrolled directory paths, no secrets); the active selection is stored in `engine.sqlite3` and
read through `Room.login_selection()`. Labels resolve against each folder's **actual native auth
status**, so a later manual default login change is not mistaken for the old label. Same-UUID
resume (`oc.sh seat resume`) preserves stored choices and sends no original turn.

Check any enrolled account's room without selecting it: `oc.sh usage --account ‹label› --json`
(for example, `third`). A bare label still means Claude; any provider accepts `--account P:LABEL`, or
`--provider P --account LABEL`. The focused JSON keeps today's raw reading and adds the normalized
`subscription`. Plain `oc.sh usage` shows every enabled subscription account in adapter order, and its
`--json` prints `subscriptions`, the full normalized snapshot (`oc.sh subscriptions snapshot [--provider P] [--all]`
prints a concise CLI JSON view of enabled accounts).
One `oc.sh usage --json` call, reading `subscriptions.accounts`, therefore replaces per-account
`--account` reads; its judgment is unchanged. The raw `claude`, `chatgpt`, `claude_accounts` and provider keys
remain for existing consumers. Claude's raw, census and normalized readings share one provider read per account.

A Claude login due for renewal gets one detached native zero-turn `/context` renewal per account: the call returns
immediately with that account's last-good reading marked stale and its true age, or `not available yet — refresh
triggered; retry in about a minute` with `retry_at`. A failed renewal has a short cooldown and an auth-needed/stale
error rather than another native call on every poll. `--refresh` remains the deliberate synchronous renewal;
`--refresh-only` forces only the primary read and never renews or triggers a background renewal. Unknown room stays
unknown, never zero or another account's number.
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
   --model anthropic/claude-sonnet-5-5 --effort low --number <N>`. Record `launch.json`'s cwd and
   prompt/settings/MCP SHA256 values under A; after B selection and normal idle close, resume those exact
   UUIDs (`oc.sh seat resume`) and compare (unchanged Workflowy endpoint). Send a short marker under each account;
   confirm both appends in the **same inode/canonical file**, including access through
   `<extra>/projects/<encoded cwd>/<UUID>.jsonl`. Close these idle test conversations normally.
4. `oc.sh usage --json` and the launch guard must label B, not reuse A's high/old frames. The
   first real B response must succeed under native Max auth. Switch B→A with the same main
   test conversation after normal idle close; verify original/new history and account labels.
5. Exercise desktop and phone **Use LABEL for new work** (A→B→A), including reload after
   selection. Verify the default separately from **still running on …**, no fleet wait or
   host signal, and each session's actual login. No browser OAuth ceremony, confirmation,
   replayed message or host-decided rotation.
6. Select during a Manager turn while Mail rings and active programs are running;
   verify continued observation of all accounts still in use and no switch-only program pause.
7. If separately exercising `--close-covered` and `oc.sh claude_restart`, check `restart_operations`
   via `--status ID` / `--operations`. Do not confuse a host restart with ordinary default selection
   or break a live host to test failure.

The scratch parity/native loopback acceptance is not a real-Max enrollment or UI activation
receipt. Real checks above remain operator work; build/test workers never run them.

### One weekly watch, every subscription

The on-demand Manager procedure [ap:XLM018] covers Claude and ChatGPT under [ap:4Y02WI] and
[ap:PMY39V], and reads every subscription through the same one-call snapshot. First read
`oc.sh managers` (`scripts/oc_managers.py`, strictly read-only over `Room` plus live systemd and
auth status — every failed or unavailable read renders visibly as `not known (<reason>)`). Standing
roles (`role:inbox`, `role:desk`, `role:allocator`) are inspected and managed through
`oc.sh standing holder|hand-over|recover|stop|wait-on|check-in`, and the scheduled check-in timer
(`oc-check-in.timer` → `oc.sh standing check-in`) notifies `role:inbox` on cadence. Never revive
`quota50.py`; when a reminder is needed, arm a first-class Mail ring with `oc.sh ring --at <time>`.
See [Reference](REFERENCE.md#standing-agent-seats-and-recovery).

A Claude default switch uses `bash scripts/oc.sh claude_accounts use LABEL --json` in the same turn;
keep healthy programs and Mail rings running, and observe every account still in use (`account-switch
[ap:UC8EUD]` seam pending final changed-dependency check).
A GPT switch is `bash scripts/oc.sh chatgpt_accounts use LABEL` (R18 3-step act with **no
verification turn**, per `[ap:95BZJ7]`): it resolves the label through
`~/.config/opencode-companion/chatgpt-accounts.json`, runs an observational `GET /api/integration`
preflight, activates that saved credential in OpenCode, and confirms the active selection via live
`GET /api/integration`, returning `verification: "switched_not_verified"` (the next real model turn
proves the login; lost replies stay `not_known` with no auto-retry or rollback).
`chatgpt_accounts status [--json]` is a read-only check of the live OpenCode selection and R11
login evidence. There is no OpenCode restart and normally no program halt. Each new model/context
resolution reads the active credential, including within a running GPT turn; prepared/in-flight
requests can keep their captured login. Account/routing overlays reload asynchronously, so this is
not an atomic overlap guarantee (v2.0.24 source check [ap:J9DFW6], not live-wire proof). A genuine
usage-limit request stuck in proxy backoff (30 minutes, up to 2.5 hours with Retry-After) needs a
targeted stop/interrupt and same-piece reconciliation, not a fleet restart. `oc.sh seat info ses_ID`
shows declared `Room.session` fields; healthy work on either provider is not stopped for the other
provider's switch.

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

The Manager App's **＋ New Manager** starts a fresh Manager session through the running host (if the
host is absent it starts it via `claude_host.sh start`, joining any existing `host.lock`), names the
conversation, and selects it for Send once ready (`Unit 9 B1 C3` and `Unit 3 H6` seams pending final
changed-dependency check). The existing Manager keeps running untouched and stays in the list. This
is the way out whenever a conversation cannot be resumed.

### The Manager's quick workers and self-forks

Native subagent spawning is **retired** (Dan's four cuts `[ap:U2PV19]`): `config/claude-headless-roles.json`
excludes `Agent` and `SendMessage` from `Manager` tools, and every seat runs as an ordinary
top-level session registered in `engine.sqlite3` and observed through `oc.sh room` / `oc.sh ring`.

**Top-level quick workers and helpers (`oc.sh seat quick --agent` / `oc.sh quick`):** capture a
socket containing the complete bounded task, then start a top-level session:

```sh
bash "$C/scripts/oc.sh" seat quick --agent quick-opus55-high --socket "[ap:JOB]" [--no-wait]
# Quick helper under a lead/worker session:
bash "$C/scripts/oc.sh" seat quick --agent quick-ds41go-flash --socket "[ap:JOB]" --helper --parent-seat ‹SID› [--no-wait]
```

Helpers choose among the four DeepSeek subscription pools **by room left** through Unit 6's one pool
chooser (`scripts/oc_seat_posture.py::choose_seat`): `quick-ds41go-flash` (OpenCode Go),
`quick-ds41ollama-flash` (Ollama Cloud Max), `quick-ds41cmdcode-flash` (Command Code GOAT), and
`quick-ds41opendesign-flash` (Open Design Go Max), with ladder order breaking ties; a closed or
wall pool is skipped while another has room. `quick-ds41-flash` on OpenRouter and CAST's remaining
steps `[ap:DDXU5A]` stay outage and refusal fallbacks (pass `--after-refusal SID` on a retry to skip
a confirmed refused pool). Passing `--model` pins a fixed pool explicitly. `quick-haiku55-high`
(or freestanding `--no-chinese`, which records `excluded_families=['rule:no_chinese']`) is the
exception for restricted/company-facing programs (for example, any program carrying `rule:no_chinese`,
where no Chinese model may run; a job inspecting such a program from outside is not part of
it). For a quick program that must outlive the Manager conversation, use `oc.sh quick`. **GPT speed
has no default:** choose Fast or Standard explicitly by the week's program load (`--worker-speed
fast|standard`, `--conductor-speed fast|standard`). After starting a seat, arm a Mail ring on its M1
message with `oc.sh ring --on M-<n>` and read state through `oc.sh room` / `oc.sh seat info <SID>`
(zero background shell wait loops).

**A job that rests on this conversation: fork it (`oc.sh seat quick --fork-self`).** For work that
must carry the Manager's whole conversation so far — its reading this turn included — the Manager
forks itself with one top-level seat call:

```sh
bash "$C/scripts/oc.sh" seat quick --fork-self [--variant V] [--model anthropic/M] [--before <msgID>] [--override-context] [--row CODE] --title '‹what›'
```

The fork is an ordinary top-level session (`role: manager_fork`) holding the Manager's whole
conversation (warm on the same model and login; `--variant` changes only the thinking level with
cache kept, while `--model anthropic/M` starts on another Claude model with a cold cache). The
script attests the caller via I-3 (`--before <msgID>` is required on OpenCode self-forks and on
OpenCode `--fork-from`, per locked R22), enforces `fork_context_limit` unless `--override-context`
is passed (locked R9), and stays within the configured live-fork cap (`max_live_manager_forks`).
`oc_fork_packet` gathers the fork's reading packets into its first message and saved files, and the fork lands
its Result through `oc.sh seat report` (creating the `🗣️ For the human` child and reporting the
`Programs:` block). Wakes back to the Manager arrive via first-class Mail rings (`oc.sh ring` /
`oc.sh room`), never background shell wait loops. On Claude, a fork's first message waits for native
idle/readiness, and background work does **not** block pane Send once the Manager's own turn closes
(`host.own_turn_busy`); during the Manager's own turn, pane Send queues a host steer, and the pane's
**■ Interrupt** stops the current turn (`Unit 3 H6` and `Unit 9 B1 C3` seams pending final
changed-dependency check).

An engage fork already at work on a very similar topic may take a follow-up request with
`oc.sh ask ‹its id› --file F` (or `oc.sh steer --sid ‹its id› --asks --file F`) while open and within its context budget;
otherwise start a new fork. Note that Dan's cuts (`[ap:U2PV19]`, `[ap:CDRNX9]`) retired steer
offers, fallback-program routing, and inline steer notes (keep `oc.sh ask` offers and
`oc.sh steer --asks`, with next-pause delivery by default and `--queue` only when explicit), and core-closed Manager sessions (`close_requested_at IS NOT NULL`)
refuse `target_closed` rather than continuing (Cut 3 `[ap:CDRNX9]`; open/page-closed `NNN-x`
sub-sessions and reopening `🔚` pages stay).

**Launcher commands (`claude_manager_headless.sh`):** from WSL (stdlib Python only; the host socket
is a POSIX Unix socket; from a Windows shell, prefix with `wsl bash -lc "…"`):

```sh
bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/claude_host.sh start
bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/claude_manager_headless.sh prepare
bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/claude_manager_headless.sh launch \
  --model anthropic/claude-opus-5-5 --effort high --number <N>
```

* **`prepare [--out FILE] [--strict]`** — compose/check the `claude_manager` profile and print
  `source_path`, `source_sha256`, `prompt_sha256`, `prompt_source`, `bytes`, `warnings`, `drifted`,
  and `latest_prompt_path`; atomically writes the owner-readable preview at
  `~/.local/state/opencode-companion/claude-headless/manager-prompt-latest.md` (0600), and
  optionally writes `--out` too. No host call, process, store read, or inference.
* **`launch --model M --effort E [--number N] [--first-input TEXT | --first-input-file FILE]
  [--uuid U] [--cwd DIR] [--agent A] [--program P] [--socket-handle S] [--parent P]
  [--workflowy-url URL] [--store-path PATH] [--strict]`** — case-4 cold bootstrap of `role:primary`.
  Checks `Room.seat("role:primary")` before any host call (refusing `primary_already_seated` when a
  live holder exists), normalizes `--model` via `oc_backend.canonical_model_id`, composes and
  publishes the prompt, submits one host `launch` with `role: Manager` and zero label stamps, and
  binds `role:primary` through `engine.state.sessions.seat` (`caller=None, env={}`) with `--number`
  and `seat_input`. A fresh canonical UUID is allocated unless `--uuid` gives an exact canonical UUID
  (or `cc-…`). `--cwd` defaults to the `manager-sessions` folder.
* **Resuming an ended session:** `claude_manager_headless.sh` has no `resume` subcommand (removed in
  U3-P10); resume an open, process-gone session through `oc.sh seat resume <SID>` or the Manager
  App's Send/resume path (`Unit 3 H6` prompt-carrier seam pending final changed-dependency check).

**Read the final text:** open
`~/.local/state/opencode-companion/claude-headless/manager-prompt-latest.md` in WSL (e.g. `less` or
an editor). It is the latest prepared/launched prompt, not an effective-settings receipt or proof
that launch succeeded; any later Manager prepare/launch can replace it. Per-run immutable prompt
snapshots remain the record of what each session launched with.

**Nothing is sent by `claude_manager_headless.sh launch`:** it records `seat_input` on the seat bind
and returns `"sent": false`; actual turns are delivered through the host `send` path (`oc-engine.service`
or the Manager App).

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

* **Controls are host operations, not launcher flags:** `interrupt`, `apply_effort`,
  `apply_flag_settings`, `get_settings`, and `get_context_usage` (`Host.CONTROL_VERBS`; no in-place
  model switch — switching model uses a new generation via `resume_model` / `oc.sh seat resume`).
  Requested choices are never substituted for native `get_settings.applied` proof; a
  mismatch/pending operation blocks Send.
* **Native context:** the supervised Manager's `mcp__context__context_status` with no arguments
  reports measured input **as of its previous completed model call**, with timestamp/age, native
  window and shared role/launch target. UNKNOWN means no completed call yet in this generation;
  output/cumulative/local estimates are not occupancy. Old sessions keep their original prompt/MCP
  snapshot.
* **Seats are the scripts':** Claude Code Conductors, workers, lead seats and helpers are started and
  managed by the `oc_*` scripts (`docs/claude-headless-host.md` § Seats through the oc_* scripts); the
  Manager reaches them through `oc.sh` with their own `cc-…` ids and never passes its own.
* **Nothing global:** the host writes only its private per-run state; the Max login, global Claude
  settings and OpenCode stay untouched. `map.refresh`, restarts and global settings are never this
  tool's job.
* **A live host is required** for `launch`/`resume`; required callers wait through a connection gap
  and disclose how to start it. A lost reply remains query-only. `prepare` needs no host at all.

## Conversation and process lifecycle contract

**The pane targets conversations; a native process is their transport.** Selecting a registered
ended Manager still permits archived Refine. On **Send** to an open session whose recorded process
is `gone` (`close_requested_at IS NULL`), the App's `POST /api/claude/reconnect` (and
`POST /api/claude/control` with `operation="resume_model"`) validates the `Room.session(sid)` row
(`generation`, `close_requested_at IS NULL`, `process == 'gone'`, Claude or Antigravity engine) and
delegates to **`oc_seat.resume_session`** (host-side `Host.reconnect` is deleted; `Unit 3 H6` and
`Unit 9 B1 C3` seams pending final changed-dependency check). Merely browsing/selecting never
launches. Core-closed Manager sessions (`close_requested_at IS NOT NULL`) refuse rather than
continuing (Cut 3 `[ap:CDRNX9]`; open/page-closed `NNN-x` sub-sessions and reopening `🔚` pages
stay). Unmanaged history and other roles never gain pane resume authority.

The generation is the host-side delivery identity for one process incarnation: receipts and
controls retain the generation in which they were admitted. Claude Code's own conversation file
has no such run ID; resuming the same native UUID restores its conversation, not a new persona.
A missing/lost Send reply is still **query the original receipt, never replay**; resuming is not
permission to repeat an uncertain semantic input. Native `--resume` has no file for a never-messaged
UUID; only when the journal proves no accepted message and no native turn ever occurred does
snapshot restoration use `--session-id` with that same UUID and original snapshots instead.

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
The boom and pane polls make fast attempts inside their own existing budgets and show
unavailable/UNKNOWN, never “worker failed”, idle or done just because the host is away. Pane reads
retain their twelve-second budget; Send/control preflight and connect waiting do not consume it.
Losing an HTTP response only starts receipt observation, never another Send or cancellation of
native work.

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
qualify them. To close covered idle sessions through I-8 `oc_seat.cmd_close`, use
`oc.sh claude_restart --close-covered`, then launch or resume clean generations on deliberate
`oc.sh seat resume` / Send.

**Tooling rule:** use registered `run_in_background` Bash for background commands (wakes between
seats use `oc.sh ring`, never long shell wait loops). **Never detach with `cmd &` or daemonize work
in a foreground Bash call.** Such children/external services are invisible to Claude's task registry
and may outlive native idle plus empty tasks. The native two-frame query has no atomic
settlement/close lease; companion admission and observed native events are gated/rechecked, but this
is deliberately the qualified execution-envelope contract, not a universal certificate for every
native feature or arbitrary detached/external work. Do not widen it without qualification.

### Event matrix and recovery playbook

| Event | Process/state/evidence | Continuation / what Dan sees |
|---|---|---|
| Pane reload, close or second tab | No native lifetime effect; private host logs/receipts continue. Same-origin browser journals retain original generation. | Reselect/revalidate the same conversation automatically; old uncertain operations remain query-only. Abrupt close can lose typing before the draft debounce. |
| Pane server restart | Reader refs/indexes/mailbox are rebuilt, host untouched. | Same conversation/process; exact scoped receipts survive opaque-handle reconstruction. Inspector needs another deliberate selection. |
| Fresh Manager launch | New native UUID/g1, today's prompt/profile/role/MCP snapshots, no user turn. | Select ready row; fresh instructions, separate conversation. |
| Same-UUID resume (`oc.sh seat resume` / App Send) | Old owner gone/free lock; new generation, same prompt/settings/role/history, URL-only endpoint migration, rotated context binding. | Resuming then normal; previous completed-call context starts unknown until a new call. No original Send replay. |
| Settled automatic collection | Fresh native idle/empty tasks + envelope + all holds clear, three-hour monotonic span; `end_session` on channels or EOF on pipes, then normal drain. | Sleeping, resumes on next Send; transcripts/raw receipts are not deleted. |
| Explicit `oc.sh seat close` / `close_session` | Core I-8 close via `oc_seat.cmd_close` and host `close_session`. | Closed (`close_requested_at` set); core-closed Managers refuse continuation (`target_closed`, Cut 3 `[ap:CDRNX9]`). |
| Warm host restart (`oc.sh claude_restart`) | Synchronous pidfd SIGTERM, writer drain, replacement, ready-pipe wait, and adoption from committed offsets. Channel generations keep native PID/UUID/generation/account/binding; pipes are interrupted, never adopted. | Adopted work carries on; required callers wait. No Manager end-turn requirement, continue or notice turn. Pipe recovery waits for proved exit (`oc-session-recover.timer`). |
| Usage-limit lockout (weekly window rejected, overage refused) | The host ends the turn sleeping in its 429 retry with its own authorized interrupt (`cancel_queued`: queued messages are cancelled, their texts stay in the receipts), records `quota_halt` and one `quota_halt` incident for Dan, schedules no session continuation, and closes the process (old login) once it is provably idle. | Manual Send/account switching and `oc.sh seat resume` remain available. Nothing resumes by itself. Generic Manager crash, interrupt and restart continuation stays banned. |
| Proved stored sign-in expiry | Exact failed generation and grant; ordinary idle close or proved exit, then same UUID on one verified peer. No selector change. | Labelled reconciliation without replay; no peer or failed resume stays in the recovery journal. No healthy session is stopped. |
| Host loss while a channel owner lives | Every new host attempts adoption, whether departure was planned or a crash. | Same process and turn if adoptable; otherwise uncertain, no second writer. An undecodable row stays untouched and omitted, named in health/escalation; exact lookup raises. A good host can adopt once the row is repaired, or `kill <exact pid>` ends the child; readable records take the orphan recheck's ended path. |
| Host loss while a pipe owner lives | Pipes cannot be reattached; inherited UUID lock/PID witness may survive. Raw gaps and incomplete receipts remain uncertain. | Ownership unknown until proved exit and free lock; eligible workers then recover, but a Manager waits for deliberate Send. |
| Host loss with owners gone | Reconstruct exited records; retain raw reconciliation gaps and recovery lineage. | Open idle conversations resume on Send. Eligible crashed-session recovery runs through `oc-session-recover.timer`. |
| Native crash/OOM or descendant-held pipes | PID exit may precede stdout/stderr EOF; retain exited_draining/lock until drains settle. Unfinished effects/receipts uncertain. | Inspect incident/recovery. Once exit is proved, open conversations resume on Send; uncertain inputs stay uncertain and are never replayed. |
| WSL shutdown / Windows reboot | Old boot witnesses vanish; durable host/native files remain, interrupted effects are not rolled back. | `start_after_reboot.sh` starts services, the Claude host, and `oc-standing-recover.service`; it never resumes every conversation at boot. First Send resumes the selected open conversation and re-resolves a dynamic gateway URL. |
| Sleep / suspend | No silence action; retained processes resume if WSL survived, otherwise shutdown path. | Observe native/network retry/error evidence. Monotonic settled age never replaces fresh boundary proof. |
| Workflowy daemon restart | Native MCP can disconnect/retry; active remote mutations can have unknown effects. | Reconnection/tool availability is not proof a prior write did not happen; inspect before repeating. |
| Native binary change | Existing processes keep their binary; the next generation triggers a credential-free identity-based stdio check, with no version pin or human step. | Pass selects channels; failure warns and uses pipes, never refuses launch. Existing channel generations remain adoptable. Collection still uses each process's separate capability proof. |
| Two programs / alternate state roots | Canonical host root + inherited UUID flock protect supported entry points. | Manual native resume/another state root is outside that namespace: never use it to bypass ownership guards. |

**After reboot/host loss:** save the draft; try normal pane observation. Inspect recorded restart
operations with `oc.sh claude_restart --operations` and `--status ID`, and explicitly start a
missing host with `claude_host.sh start` then `claude_host.sh call health` (never restart a
surviving host blindly; a crashed restart operation is simply rerun as a new operation). Inspect
session state via `oc.sh room session <ID>` / `oc.sh seat info <ID>`. Select the exact registered
open conversation and Send a deliberate new message; if it cannot resume, keep the draft and
inspect the stated refusal. A new persona is a fresh Manager launch, not old-UUID resume. Never
delete a lock file to manufacture ownership.

**Standing agents are separate from Manager resume.** `scripts/start_after_reboot.sh` starts
`oc-engine.service`, `oc-manager-app.service`, `oc-payload-proxy.service`, OpenCode, the Claude
host, the Windows Workflowy daemon, and **`oc-standing-recover.service`** (`oc.sh standing recover`).
Check or manage standing roles (`role:inbox`, `role:desk`, `role:allocator`) with
`oc.sh standing holder|hand-over|recover|stop|wait-on|check-in`. See
[standing agent recovery](REFERENCE.md#standing-agent-seats-and-recovery).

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
   `cc-UUID` and generation; inspect `oc.sh room session cc-UUID` / `oc.sh seat info cc-UUID` before
   Send. Select its **live Manager** row in the integrated viewer; this automatically targets
   Send/Refine, with **Use as Send / Refine target** as a fallback. Selecting sends nothing. For an
   existing registered open Manager whose old owner is proved gone, **Send resumes** that
   conversation (`oc_seat.resume_session`); the CLI alternative is
   `bash "$C/scripts/oc.sh" seat resume cc-EXACT-UUID`. Never select an unmanaged transcript and
   assume it has been adopted. Lost/unknown owner is an incident, not permission to replace it.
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

To preserve an open, ended Manager's conversation, resume it explicitly through `oc.sh seat resume`:

```sh
bash "$C/scripts/oc.sh" seat resume "cc-$UUID"
# Or, when no live Manager holds role:primary, cold-bootstrap a fresh Manager:
bash "$C/scripts/claude_manager_headless.sh" launch --model anthropic/claude-sonnet-5-5 --effort medium --number <N>
```

Use the exact stopped host-owned `cc-UUID`, not a transcript title or prefix. Resume keeps its
stored prompt/settings/non-URL MCP bytes and current verified model/effort; the new native process
adds `--thinking-display summarized`. Select its live Manager row once ready. Prior empty thinking
blocks stay unavailable; new nonempty summaries stream on subsequent turns. This switch does not
retrofit prompts/MCP, grant unattended seats, change Refine billing or enable paid overage.

If the host is genuinely absent use `claude_host.sh start`: the restart script (`oc.sh claude_restart`)
refuses an unreachable endpoint rather than guessing that no owner exists (use
`--compact-store --host-already-stopped` only when compacting a stopped store).

### Inspection, control, resume and close commands

Use `oc.sh room` / `oc.sh seat` for all session and Mail state reads, and `claude_host.sh call` ONLY
for the operator allowlist in `scripts/claude_host.py` (`health`, `interrupt`, `interrupt_all`,
`apply_effort`, `apply_flag_settings`, `get_settings`, `get_context_usage`, `use_account`,
`account_status`, `neon_gate`, `drain`, `quota_read`; direct session routes like `launch`, `resume`,
`send`, and `close_session` are refused on `claude_host.sh call` with `direct_route_refused`). Use
private file-first JSON rather than credentials in shell argv:

```sh
C=/mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion
ID='cc-<exact-native-uuid>'
bash "$C/scripts/oc.sh" room session "$ID" --json
bash "$C/scripts/oc.sh" seat info "$ID"
printf '{}\n' | bash "$C/scripts/claude_host.sh" call health
```

Raw per-generation logs live under `~/.local/state/opencode-companion/claude-headless/<UUID>/gNNNNNN/`.
Preserve exact original and submitted text/UUID; a missing receipt or lost response means **query,
never resend**. Browser keys `pane_claude_send_v1` / `pane_claude_control_v1` index
execution+generation-specific journal keys with the same prefix. Old receipts remain visible/query-only
and do not block a new Manager; an unresolved receipt still prohibits blindly repeating its original
Send/control. Preserve all these keys; no automated erase/reset.

For a deliberate native interrupt outside the pane, use `oc.sh seat cancel "$ID" --note-file F` with the actual reason in F, or
`claude_host.sh call interrupt` with a private JSON file containing `execution_id`, `generation`,
`authority` (e.g. `Dan explicit operator interrupt`), `cancel_queued: true`, and optional `reason`.
There is no silence-based kill or interrupt.

**Close an open session:** use Core I-8 `bash "$C/scripts/oc.sh" seat close "$ID"` (or
`oc.sh claude_restart --close-covered` for open Claude/Antigravity sessions whose `sessions.owes_work`
reads false). Normally leave the host running; for host-code replacement run
`oc.sh claude_restart` (synchronous warm restart). Disappearing IPC never proves inherited native
owner locks gone.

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
bash scripts/run_tests.sh scripts/test_claude_headless_manager.py
```

The tests read the real `agents/prompts/manager.md` doctrine file through `prompt_composer`, exercise
the launcher (`prepare` and case-4 cold-bootstrap `launch`) only through a recording fake client and
pure builders, and start no process. They assert declarative slot composition across `claude_manager`
and `agy_manager`, key doctrine line survival, explicitly bound native context with unknown/stale
refusal rather than a fabricated reading, `launch` refusing `primary_already_seated` and calling
only `launch` + `sessions.seat`, `"sent": false`, and `prepare` writing the prompt without any host
call.
