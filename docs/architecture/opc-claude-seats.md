# Claude seats: start admission, quota and cap sources, self-fork invocation proof, and host control paths

**Beacon tags:** `opc-claude-seats`, `opc-fork-lane`.
**Related diagrams:** [Conductor fork lane and Manager fork reports](opc-fork-lane.md) (`opc-fork-lane`, `opc-engine`),
[Claude host sessions](opc-claude-host-sessions.md) (`opc-claude-host-sessions`),
[provider policy and billing](opc-provider-billing.md) (`opc-provider-billing`),
[data map](opc-data-map.md) (`opc-data-map`).

**Drawn from:** committed `opencode-companion` baseline `28dab6a910b22852c71fc774cf05a14f3e9d78cb` (source facts only, not an
attestation of code loaded by resident processes). This page describes the current code honestly — including every
present label read, heuristic, lock file, grace window, cache, and transcript search — and proposes no new mechanism.

## 1. Claude start admission: quota, seat cap, host frames, and OAuth usage cache

```mermaid
flowchart TD
    subgraph CALL["1. Client start and follow-up entry (scripts/oc_claude.py)"]
        START["oc_claude.start / follow_up<br/>validates launch args &amp; host capabilities"]
        SLOCK["oc_backend.start_lock(host)<br/>client flock: &lt;sock_dir&gt;/seat-start.lock (120 s budget)"]
        GAP["oc_claude._admission_after_gap<br/>retries attempt() once only on non-lost ADMISSION_MISSING<br/>after querying host state to prove no generation exists"]
        ADMIT["oc_claude.account_admission<br/>IPC admit_account -&gt; Host.admit_account / bind_account<br/>in-memory one-use admission_id ticket<br/>(selected default or fork parent affinity; released in finally)"]
        PRE["optional precheck(host) inside start_lock<br/>(oc_seat.fork_precheck for self-forks, runs BEFORE quota_guard)"]
    end

    subgraph CFG["2. Settings &amp; role registries"]
        OCFG["scripts/.oc_config.json (live: claude_max_seats=50)<br/>env OC_CLAUDE_MAX_SEATS / OC_CLAUDE_QUOTA_SEVEN_DAY win<br/>oc_backend.DEFAULTS: claude_max_seats=5, seven_day=0.97"]
        SRT["config/seat_roles.toml via seat_roles.py<br/>SEAT_ROLES = worker, helper, base<br/>excluded_from_cap_fork_sources = conductor"]
        LOADS["oc_backend.load_settings()"]
        OCFG --> LOADS
    end

    subgraph FRAMES["3. Host rate-limit frame path (claude_headless/host.py &amp; catalog/)"]
        RLE["NativeSession.project: typ == 'rate_limit_event' (host.py:1931-1943)<br/>annual gate: skips if annual_initialize not accepted or financial_route_attention<br/>writes 5 fields onto per-session record in host.sqlite3 sessions:<br/>last_rate_limit_info, _cursor, _at = wall-clock time.time(),<br/>_account = record.account, _generation = self.generation<br/>(system/init with apiKeySource != none clears all 5 on annual; :1870-1874)"]
        CARD["Catalog record_hook -&gt; cards table (cards_by_quota index)<br/>rules.quota_group + cards.quota_columns (quota_at, quota_seq, quota_ok)"]
        QASK["catalog.questions.quota (ask_quota)<br/>top 4 newest timed frames per stored login identity &amp; legacy group<br/>+ top 4 own-gen frames &amp; bindings/any_ready per annual (label, revision)<br/>(older host without questions: full default-window list_all fallback)"]
        QROWS["oc_backend.quota_rows(host) + _annual_terms / _annual_witnesses"]
        RLE --> CARD --> QASK --> QROWS
    end

    subgraph OAUTH["4. Shared cached OAuth reader (scripts/oc_usage.py)"]
        QUSAGE["oc_backend._quota_usage(account, now)<br/>calls oc_usage.claude_usage(account, now)<br/>SWALLOWS any Exception -&gt; {ok: False}"]
        SHCACHE["oc_usage._shared_claude_usage<br/>flock + JSON cache: claude-usage/&lt;sha256(identity)&gt;.json<br/>CLAUDE_TTL=120 s · CLAUDE_MIN_GAP=30 s · BANKED_TTL=3600 s<br/>shared 429 backoff (120..1800 s) · stale last_good retained"]
        CLOGIN["oc_usage.claude_login (renew=False on guard path)<br/>reads &lt;config_dir&gt;/.credentials.json claudeAiOauth"]
        READU["oc_usage._read_claude_usage<br/>GET api.anthropic.com/api/oauth/usage (windows + extra_usage)<br/>GET ...?cedar_ember=1&amp;skip_spend=1 (banked resets)<br/>(primary 429 skips resets GET)"]
        QUSAGE --> SHCACHE --> CLOGIN
        SHCACHE --> READU
    end

    subgraph GUARD["5. Quota &amp; cap decision (oc_backend.quota_guard :1496-1584)"]
        SNAP{"annual credential_binding?"}
        STSNAP["quota_snapshot (stored OAuth)<br/>picks max (last_rate_limit_at, cursor_seq) matching _frame_account/_frame_belongs_to<br/>LEGACY GUESS: unattributed frame counts for unset default epoch 0<br/>iff last_rate_limit_at &gt;= claude_login_time (.credentials.json mtime)<br/>HEURISTICS: no frame -&gt; known=False (admits);<br/>resetsAt &lt;= now -&gt; util 0.0; unknown status -&gt; warn &amp; not exhausted"]
        ANSNAP["_annual_guard_snapshot -&gt; oc_usage.account_usage -&gt; _with_annual_meter<br/>prefers fresh (&lt;120 s) monthly OAuth meter, else _annual_quota_snapshot<br/>(same label/revision/gen/account, 0 &lt; at &lt;= now, age &lt; 120 s, no _annual_failure;<br/>stale or reset-passed annual frames read unknown, never 0.0)"]
        EXTRA["oc_backend.extra_usage_entitlement(snap, reading, now)<br/>joins fresh same-login OAuth extra_usage with native overage<br/>120 s fresh_frame window (CLAUDE_TTL); fresh native out_of_credits stops paid work"]
        QDEC["Quota verdict:<br/>• support = role != 'manager' &amp; labels.row == 'RESEARCH.explain'<br/>  (subscription-only: checks meter windows, forbids overage &amp; 5h&gt;=100%, never warns-through)<br/>• ordinary new seat: weekly &lt; 0.97 &amp; not exhausted, OR extra_usage_covers_limit<br/>• follow_up (non-support): weekly high only warns; refused only on disabled/exhausted overage<br/>• refusal -&gt; journal_guard_refusal (seat-refusals.jsonl, swallows errors) -&gt; EXIT_QUOTA (6)"]
        CAP["Client seat cap check (quota_guard:1579-1583)<br/>oc_backend.busy_sessions(host) = list_all(live=True, summary=True) + seat_busy<br/>counted_seat: role in SEAT_ROLES &amp; not conductor_fork(labels)<br/>if role in SEAT_ROLES &amp; not conductor_fork(labels) &amp; len(busy) &gt;= cap:<br/>  seat_cap_refusal -&gt; journal_guard_refusal -&gt; EXIT_CAP (7)"]
        SNAP -- "no (stored OAuth)" --> STSNAP --> EXTRA --> QDEC
        SNAP -- "yes (annual OAuth)" --> ANSNAP --> EXTRA
        QDEC --> CAP
    end

    subgraph HOST["6. Host launch lock &amp; preconditions (oc_claude.py &amp; host.py)"]
        LPRE["oc_claude.launch_preconditions<br/>if health.launch_preconditions:<br/>seats_below=cap (if enforce_quota &amp; role in SEAT_ROLES &amp; not conductor_fork(labels))<br/>socket_idle=socket (if socket_guard)"]
        HLOCK["Host.launch (host.py:4504) under asyncio Host.launch_lock + launch_gate<br/>catalog.launch.check_launch reads host.sqlite3 cards:<br/>• socket_idle: busy=1 &amp; socket=? &amp; role!='Manager'<br/>• seats_below: busy=1 &amp; role in SEAT_ROLES minus catalog.launch.conductor_fork(card)<br/>refuses LaunchRefused(SEAT_CAP | SOCKET_BUSY) before spawn"]
        LREF["oc_claude.launch_refusal<br/>translates SEAT_CAP by re-reading busy_sessions -&gt; seat_cap_refusal (exit 7)<br/>translates SOCKET_BUSY via busy_on_socket (exit 1)"]
        SPAWN["Spawn Claude generation &amp; wait_ready / deliver<br/>(self-fork uses _start_manager_fork_input)"]
        LPRE --> HLOCK
        HLOCK -- "LaunchRefused" --> LREF
        HLOCK -- "admitted" --> SPAWN
    end

    START --> SLOCK --> GAP --> ADMIT --> PRE --> SNAP
    LOADS --> QDEC & CAP & LPRE
    SRT --> CAP & LPRE & HLOCK
    QROWS --> STSNAP & ANSNAP
    QUSAGE --> STSNAP & ANSNAP & QDEC
    CAP --> LPRE
```

### Who decides a Claude start, from which inputs, and where each input comes from

| Decision | Decider (`file:symbol`) | Inputs read today | Where each input comes from |
|---|---|---|---|
| Serializing concurrent starts | `oc_backend.start_lock`, then `Host.launch` (`launch_lock`) | File flock `<sock_dir>/seat-start.lock`; host `asyncio.Lock` `Host.launch_lock` + `accounts.launch_gate` | Client-side lock file beside `host.sock` (120 s timeout) plus host-side in-process lock |
| Login & credential route | `oc_claude.account_admission` → `Host.admit_account` / `Host.bind_account` | Selected default (`accounts.capture_selection`) or fork base record (`accounts.capture_fork_account`), annual enrollment metadata | Host memory ticket (`Host.account_admissions`), `~/.claude` selector files, `host.sqlite3` base record |
| Thresholds (`claude_max_seats`, `claude_quota_seven_day`) | `oc_backend.load_settings` | `OC_CLAUDE_MAX_SEATS`, `OC_CLAUDE_QUOTA_SEVEN_DAY` (env wins) → `scripts/.oc_config.json` (live `claude_max_seats: 50`, no `claude_quota_seven_day`) → `DEFAULTS` (`5`, `0.97`) | Process environment, local JSON config file, hardcoded `DEFAULTS` (docstring still says "At most 5 seats") |
| Quota utilization & exhaustion (stored OAuth) | `oc_backend.quota_guard` → `quota_snapshot` | `quota_rows(host)` (`ask_quota` top 4 timed frames per login group, or `list_all` fallback); `claude_login_time` (`.credentials.json` mtime) for unattributed frames | Per-session `last_rate_limit_*` fields written on `rate_limit_event` in `host.sqlite3` `sessions` / `cards` (stamped with host wall-clock `time.time()` on read) |
| Quota utilization (annual OAuth) | `oc_backend._annual_guard_snapshot` → `oc_usage.account_usage` → `_with_annual_meter` | Monthly OAuth cached reading if `< 120 s`, else `_annual_quota_snapshot` over same-label/revision/generation/account host frames (`< 120 s`), plus `known_login_expiry` | `claude-usage/<sha256>.json` cache + `host.sqlite3` `sessions` / `cards` + annual enrollment metadata |
| Extra-usage entitlement & `RESEARCH.explain` support check | `oc_backend.extra_usage_entitlement` & `quota_guard` | `labels.row == "RESEARCH.explain"`, `_quota_usage` → `oc_usage._shared_claude_usage` (`CLAUDE_TTL = 120 s` flock cache over `GET /api/oauth/usage`), native frame `overageStatus` / `overageDisabledReason` / `isUsingOverage` (120 s freshness) | Caller launch labels, disk cache in `$XDG_STATE_HOME/opencode-companion/claude-usage/`, live HTTPS OAuth endpoint (coalesced), host frame fields |
| Global Claude seat cap (client + host) | `oc_backend.quota_guard` (client) and `catalog.launch.check_launch` (host, when `health.launch_preconditions`) | Client: `busy_sessions(host)` (`list live=True` + `rules.is_busy`), `counted_seat` (`role in SEAT_ROLES` and `not conductor_fork(labels)`). Host: `SELECT sid, card FROM cards WHERE busy=1 AND role IN SEAT_ROLES` filtered by `catalog.launch.conductor_fork(card)` | `host.sqlite3` `cards` / live session records + `config/seat_roles.toml` (`worker`, `helper`, `base`; excludes `labels.fork_source == "conductor"`) |
| Follow-up admission | `oc_claude.follow_up` | `quota_guard(..., follow_up=True, exclude=eid)`; `owner == "gone"` runs `account_admission` + `host.call("resume")` (no `preconditions`); live-ready path uses `process_account(record)` and passes `labels` only when `row == "RESEARCH.explain"` | `host.sqlite3` record + same `quota_guard` path (weekly quota only warns unless `RESEARCH.explain` or overage disabled/exhausted) |
| Refusal journal | `oc_backend.journal_guard_refusal` | Exit 6 (`quota`) and exit 7 (`seat_cap`) refusals | Appends JSONL to `~/.local/state/opencode-companion/seat-refusals.jsonl` (skipped under pytest; swallows all `Exception`) |

---

## 2. Self-fork invocation proof, Manager fork count, and host `control_request` split

```mermaid
flowchart TD
    subgraph DOORS["1. Self-fork invocation proof (scripts/oc_seat.py &amp; oc_manager_fork.py)"]
        ENTRY["Self-fork callers:<br/>• Manager: oc_seat.start_manager_fork (cc- / agy- / ses_)<br/>• Conductor: oc_seat.start_conductor_fork (cc- / agy- / ses_)<br/>  (Conductor first gates on conductor_fence.require_conductor_hold<br/>   via index-only Room.holds, then tries _manual_transfer)"]

        CCPROOF["Claude leg: oc_seat.manager_fork_call (transcript search)<br/>• reads record.native_transcript_path_expected JSONL tail<br/>  FORK_TAIL_WINDOWS = 1 MiB -&gt; 8 MiB -&gt; 64 MiB (_fork_call_blocks)<br/>• matches main-chain assistant Bash shell words (--fork-self/--title or --self/--return/--note)<br/>• filters age &lt;= FORK_CALL_MAX_AGE_S (600 s); skips claimed_fork_calls(host) label scan<br/>• polls every 0.25 s up to FORK_CALL_WAIT_S (120 s);<br/>  older (&gt;2 s) or undated match settles FORK_CALL_SETTLE_S (5 s)<br/>• scans &lt;stem&gt;/subagents/*.jsonl to reject subagent calls<br/>• returns (entry_uuid, tool_use_id, background) -&gt; stamped ONLY as labels!<br/>• Host.fork_base verifies generation-wide CC_CONTEXT_BINDING &amp; forks live base<br/>  via --resume BASE --fork-session (does NOT seek to entry_uuid)"]

        AGYPROOF["Neon leg:<br/>• Manager (_start_manager_fork_agy): host-bound per-invocation witness!<br/>  env AGY_CONTEXT_TOOL_CALL_ID + AGY_CONTEXT_TOOL_CALL_BINDING<br/>  -&gt; oc_agy.call(host, 'fork_call') -&gt; Runtime.bound -&gt; manager_fork_call(native_witness=...)<br/>  (exact original_args.CommandLine check only; NO transcript search, NO age/settle)<br/>• Conductor (_start_conductor_fork_agy): does NOT call manager_fork_call;<br/>  uses AGY_CONTEXT_BINDING + call key 'agy:' + last_input_uuid"]

        OCPROOF["OpenCode leg (oc_manager_fork.start / start_conductor):<br/>• call_proof: own_shell walks kernel parent PIDs vs GET /api/shell<br/>• checks shell command words, polls oc_recent_messages(20)/oc_messages<br/>  for matching shellID (or foreground command + 2 s start tolerance)<br/>• waits for settled assistant step + next-message fork boundary 'before'"]

        ENTRY -- "Claude (cc-)" --> CCPROOF
        ENTRY -- "Neon (agy-)" --> AGYPROOF
        ENTRY -- "OpenCode (ses_)" --> OCPROOF
    end

    subgraph MCOUNT["2. Manager fork count &amp; one-fork-per-call check (MAX_LIVE_MANAGER_FORKS = 12)"]
        FPRE["oc_seat.fork_precheck(me, call, cap=12 or None, beside)<br/>• Claude: runs inside oc_backend.start_lock before quota_guard (reads fork_rows)<br/>• Neon: runs inside oc_manager_fork.start_lock(me) (reads oc_agy.select('parent', me))<br/>• OpenCode: oc_manager_fork.start checks inside start_lock(me) (reads oc_sessions)<br/>• Conductor door (cap=None): fills 'beside' list (informational only)<br/>• Duplicate check: scans rows for labels.fork_call == call (plus claims JSON on agy-/ses_)"]

        LIVEF["oc_seat.live_manager_forks(host, manager, rows) — branches by ID prefix:<br/>• cc- (Claude): fork_rows(window_days=(UNSENT_GRACE+60)/86400); forked_from==manager;<br/>  counts if seat_busy(r) OR (no last_input_uuid &amp; age &lt; oc_claude.UNSENT_GRACE = 3900 s)<br/>  UNLESS marker file &lt;sock&gt;.failed-fork-inputs/&lt;eid&gt; exists (touched by<br/>  _start_manager_fork_input on proved pre-admission refusal, ignored once last_input_uuid set)<br/>• agy- (Neon): parent selector rows with forked_from==manager &amp; oc_agy.socket_occupied(r)<br/>• ses_ (OpenCode): oc_manager_fork.live_forks = in oc_status() OR pending_start<br/>  (fork_launch_pending within UNSENT_GRACE) OR non-empty oc_inbox(id)"]

        LAUNCHF["Both Claude Manager &amp; Conductor self-forks launch with role='worker'<br/>differentiated only by immutable labels (fork_source: manager vs conductor,<br/>kind: manager_fork vs conductor_fork, fork_call, fork_entry)"]

        CCPROOF --> FPRE
        AGYPROOF --> FPRE
        OCPROOF --> FPRE
        FPRE --> LIVEF --> LAUNCHF
    end

    subgraph HOSTCTL["3. Claude host control_request: TWO SEPARATE PATHS (claude_headless/host.py)"]
        CR["NativeSession.project: typ == 'control_request' (host.py:1607, :1688)<br/>calls NativeSession.permission(event, text, cursor) (:2127)"]
        SPLIT{"request['subtype'] (:2130)"}

        subgraph HOOKPATH["Path A: PreToolUse SDK hooks (deny or {} ONLY — NO updatedInput)"]
            INIT["INITIALIZE_HOOKS (host.py:83-89, sent at launch initialize):<br/>1. 'root-search-guard': matcher Bash|Grep|Glob (timeout 3600 s)<br/>2. 'retired-conductor-guard': matcher mcp__workflowy__{node,anchor,tag}"]
            HCB["NativeSession.hook_callback (host.py:2288-2351)<br/>reads tool_use_id = request.tool_use_id or hook_input.tool_use_id (:2313)<br/>• RETIRED_CONDUCTOR_HOOK -&gt; retired_conductor_hook (Room fence, deny-only)<br/>• ROOT_SEARCH_HOOK (PreToolUse) -&gt; cwd from hook_input (None if other Bash in flight<br/>  or adopted_turn) -&gt; judge_root_search -&gt; Bash delete_guard;<br/>  caches tool_use_id in root_search_hooked (max 1024); updates root_search_witness"]
            HRESP["hook_response(rid, denial) (host.py:122-127)<br/>deny -&gt; {hookSpecificOutput: {hookEventName: 'PreToolUse', permissionDecision: 'deny', ...}}<br/>allow/no opinion -&gt; {} (NEVER emits updatedInput; binds no tool-call env)"]
            INIT -. "registered at initialize" .-> HCB
            HCB --> HRESP
        end

        subgraph PERMPATH["Path B: Permission requests (can_use_tool — WHERE updatedInput LIVES)"]
            PERM["NativeSession.permission (host.py:2132-2235)<br/>• if tool_use_id not in root_search_hooked: fallback judge_root_search / delete_guard (cwd=None)<br/>• if workflowy_tool &amp; readiness required &amp; capability None:<br/>  spawns async workflowy_permission (:2255) to probe daemon initialize, then re-enters<br/>• Workflowy splice (:2187-2196): extracts lexical member_raw(text, 'request', 'input'),<br/>  workflowy_invocations.prepare + .input splices invocation_id -&gt; updated_input_raw<br/>  (denies with upstream_outcome_unknown if recovery unsupported)"]
            PRESP["control_response (:2206-2217)<br/>deny -&gt; {behavior: 'deny', message: ...}<br/>allow -&gt; {behavior: 'allow', updatedInput: &lt;updated_input_raw&gt;}"]
            PERM --> PRESP
        end

        OTHER["Any other control_request subtype:<br/>protocol_attention=True + unsupported_control_request escalation (unanswered)"]

        CR --> SPLIT
        SPLIT -- "subtype == 'hook_callback'" --> HCB
        SPLIT -- "subtype == 'can_use_tool'" --> PERM
        SPLIT -- "anything else" --> OTHER
    end
```

## 3. Current guesses, label reads, locks, grace windows, caches, and searches (at `28dab6a91`)

Every non-first-class mechanism in this area, stated plainly:

- **Busy predicate instead of open count:** the seat cap (`oc_backend.quota_guard` and `catalog.launch.check_launch`) and Claude `live_manager_forks` count `seat_busy` (`catalog.rules.is_busy`: unknown ownership, launching/initializing, pending inputs/recovery, pushed `native_session_state`, background tasks/unsettled, retry, queued turns, wake pending) over the host's live list or `cards` table.
- **Label reads deciding policy:**
  - `oc_backend.conductor_fork(labels)` and `catalog.launch.conductor_fork(card)` exclude Conductor forks from the seat cap by reading `labels.fork_source` against `config/seat_roles.toml` (`"conductor"`), because both Manager and Conductor self-forks launch with `role="worker"`.
  - `oc_backend.quota_guard` identifies subscription-only report writers by reading `labels.row == "RESEARCH.explain"` (`oc_claude.follow_up` passes `labels` for `RESEARCH.explain` on both live and resume paths, and for `conductor_fork` on the resume path only).
  - `oc_seat.fork_precheck` and `claimed_fork_calls` enforce one-fork-per-call on Claude by scanning `labels.fork_call` across `fork_rows(host)` (and `oc_seat.fork_precheck` identifies `beside` forks by `labels.fork_source == "conductor"`).
- **Lock files and sidecar files:**
  - `oc_backend.start_lock`: client-side `flock` on `<host.socket_path.parent>/seat-start.lock` (120 s budget), separate from `Host.launch_lock`.
  - `oc_manager_fork.start_lock`: per-Manager `<state>/manager-forks/<manager>.lock` + `<manager>.json` claims file (used by OpenCode and Neon Manager self-forks).
  - `oc_claude._fork_input_failure`: `<sock_dir>/<sock_name>.failed-fork-inputs/<eid>` marker file releasing an unsent Claude Manager fork's live-count slot before `UNSENT_GRACE` expires.
  - `oc_backend.journal_guard_refusal`: appends to `~/.local/state/opencode-companion/seat-refusals.jsonl` and silently swallows any `Exception`.
- **Host frame storage & quota heuristics:**
  - `NativeSession.project` stores `last_rate_limit_info` on each session's `host.sqlite3` record stamped with host read wall-clock `time.time()` (`last_rate_limit_at`); `quota_snapshot` picks the max `(last_rate_limit_at, cursor_seq)` across sessions (no provider event timestamp, so backlog/restart read order can invert recency).
  - **Legacy unattributed frame rule (`quota_snapshot:1074-1078`):** a frame naming no account counts for the unset default login (`_is_unset_default`, epoch 0) when `last_rate_limit_at >= claude_login_time(selected)` (`~/.claude/.credentials.json` `st_mtime`).
  - **Passed window = 0.0 (`quota_snapshot:1092-1093`):** stored OAuth frames whose `resetsAt <= now` report `0.0` utilization (annual frames report unknown/`None`).
  - **Unknown status = allowed (`quota_snapshot:1096-1102`):** unrecognised `status` strings warn and pass.
  - **No frame = admit:** `known: False` warns and admits ordinary seats (only `RESEARCH.explain` also checks current OAuth meter windows).
  - **120-second cache & freshness window (`CLAUDE_TTL = 120`):** `oc_backend._quota_usage` reads the shared flock-coalesced disk cache (`oc_usage._shared_claude_usage`, `CLAUDE_TTL = 120 s`, 429 backoff 120–1800 s) and swallows all `Exception` into `{"ok": False}`; `extra_usage_entitlement` and `_annual_quota_snapshot` treat native frames as fresh only for `CLAUDE_TTL = 120 s`.
  - **Settings defaults & env overrides:** `oc_backend.DEFAULTS` (`claude_max_seats = 5`, `claude_quota_seven_day = 0.97`) and env overrides (`OC_CLAUDE_MAX_SEATS`, `OC_CLAUDE_QUOTA_SEVEN_DAY`) sit around `scripts/.oc_config.json` (live `claude_max_seats: 50`).
- **Grace windows & transcript search (self-fork path):**
  - `oc_claude.UNSENT_GRACE = 3900.0 s` (`READY_BUDGET + 300 s`): holds unsent Claude Manager forks (and OpenCode `fork_launch_pending` forks) in the live count for 65 minutes unless cleared by the failure marker or first input.
  - `oc_seat.manager_fork_call` (Claude leg): polls the Manager/Conductor JSONL transcript tail (`1 / 8 / 64 MiB`) every `0.25 s` up to `120 s`, ignores entries older than `600 s`, settles matches older than `2 s` for `5 s`, skips tool IDs found in `labels.fork_call`, and scans `<stem>/subagents/*.jsonl` to reject subagent calls.
- **Two separate `control_request` paths on the Claude host:** `NativeSession.hook_callback` (`host.py:2288`, reading `tool_use_id` at `:2313`) answers PreToolUse SDK hooks via `hook_response` (`:122-127`, deny or `{}` only — never `updatedInput`), whereas `updatedInput` rewriting (`:2187-2215`) lives solely in `NativeSession.permission` for `subtype == "can_use_tool"` (Workflowy invocation splicing).
