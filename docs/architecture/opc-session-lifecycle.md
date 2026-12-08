# Session lifecycle: Send admission, delivery, and the Neon account switch

Beacon topic: `opc-session-lifecycle` (with Neon host nodes in `opc-neon-host`, caller gates in
`opc-seat-lifecycle` and `opc-claude-seats`, OpenCode delivery in `opc-opencode-sessions`).
Contract authority: P2 `[ap:DSXMTG]` rev 2.5 / rev 2.6 (§3, §4.8.2, §5, §9.1).
This describes existing behavior on `main`, not a target design.

## Send admission and delivery across the three runtimes

A message reaches a session through one of three runtime paths. Only Neon's passes
through `card/1`'s `session_card.may_send`; Claude's host applies its own record gate,
and OpenCode admits every prompt into its native inbox.

```mermaid
flowchart TD
  subgraph CALLERS["Senders"]
    STEER["oc_steer.run: resolves the address once (Seats.resolve), then run_claude / run_agy / run_opencode"]
    QUEUE["--queue hold: claude_queue polls the host each lap; agy_queue follows the holder's card; each re-resolves the logical address after every hold and admits with no hold since its last resolution"]
    ASK["oc_ask.ask: same gates; --when-idle revalidates the target"]
    DOOR["engine Door.send: ClaudeAdapter / AgyAdapter (always only_if_idle) / OpenCodeAdapter"]
  end

  subgraph CLAUDE["Claude Code (cc-)"]
    CG["oc_steer.claude_gate on the host record: open (idle, or own turn closed with background tasks) · steer (own turn open) · resume (process ended) · wait · refuse"]
    CS["NativeSession.send: only_if_idle refuses own_turn (own_turn_busy: primary_turn_open), pending_input, wake_due, retry; a steer is never only_if_idle"]
    CQ["Claude Code native queue: a steer joins the open turn at its next tool step"]
    CIN["stdin stream-json user message"]
  end

  subgraph NEON["Neon / Antigravity (agy-)"]
    AG["oc_steer.agy_gate: Manager opt-in, ownership, durability, readiness, then antigravity.idle_blocker"]
    IB["antigravity.idle_blocker: card_writer.neon_card(record) then session_card.may_send(card, only_if_idle=True); wake_pending None is read as none for a Send"]
    MS["session_card.may_send rule 5: turn not idle OR episode open -> own_turn; rule 6: pending_inputs -> pending_input"]
    NS["Native.send: idle_blocker again in the command lock; pending_inputs non-empty raises 'another exact input is unresolved' even without only_if_idle"]
    NP["Native.prompt: own_turn=running, active_response=rpc id; one ACP session/prompt"]
    STOP["Stop hook: own_turn=idle, fully_idle=payload.fullyIdle; active_response untouched"]
    RESP["Native.prompt_response (the correlated reply only): active_response=None; receipt responded; pending_inputs cleared once consumed and responded"]
    EXIT["Native.exited: owner=gone, so process.state=absent; pending RPC futures fail, and Native.prompt's error path clears active_response and sets terminal_error;<br/>the receipt is never marked responded; may_send rule 3 then answers resume"]
    INJ["PreInvocation hook: Delivery.prepare returns injectSteps userMessage (used today only for retained tool results)"]
  end

  subgraph OPENCODE["OpenCode (ses_)"]
    OP["oc_client.oc_prompt: POST /api/session/ID/prompt, delivery steer (next step boundary) or queue (after the turn); always admitted, 200 is the inbox item"]
  end

  STEER --> CG
  QUEUE --> CG
  QUEUE --> AG
  ASK --> CG
  ASK --> AG
  DOOR --> CG
  DOOR --> AG
  DOOR --> OP
  STEER --> OP
  CG -->|"open / resume"| CS --> CIN
  CG -->|"steer"| CQ
  AG --> IB --> MS
  MS -->|"ok"| NS --> NP
  MS -->|"own_turn / pending_input: caller waits (--queue) or gives up"| QUEUE
  NP -->|"per P2 §3.5 and one live record: the RPC stays open across Stop(fullyIdle=False) waits and wake turns"| STOP
  STOP -->|"the correlated RPC reply (no earlier than fullyIdle=True, per the same records)"| RESP
  STOP -.->|"or the process exits instead: no reply"| EXIT
  STOP -.->|"fullyIdle=False: episode stays open (active_response set)"| MS
  NP -.->|"each model step"| INJ
```

| Fact | Claude (`cc-`) | Neon (`agy-`) | OpenCode (`ses_`) |
| --- | --- | --- | --- |
| Who decides admission | `own_turn_busy` and the host's own checks in `NativeSession.send`; caller `claude_gate` | `session_card.may_send` over `neon_card`, through `idle_blocker`; caller `agy_gate` | OpenCode's server admits; `run_opencode`'s own refusals are policy (an idle worker), never turn state |
| A mid-turn message | admitted as a steer (native queue, next tool step) | refused `own_turn` | admitted (`delivery: steer`, next step boundary) |
| A background wait after the model's turn | admitted (`primary_turn_open` is false, so the episode is closed) | refused `own_turn`: `active_response` keeps `episode.state == 'open'` until the outer `session/prompt` answers or the process exits | admitted |
| A second input while one is unanswered | a steer joins the turn | refused (`pending_input`, and `Native.send` raises) | queued |
| The refusal's words | `own_turn` names the open turn | `own_turn`: "the native session is working on its own turn", also during a background wait | none |

**The open Neon episode.** `card_writer.neon_card` opens `episode` while `active_response`
is set or any input is pending (P2 §3.5); `Native.prompt` sets `active_response` and only
`Native.prompt_response` clears it (so does a failed RPC in `Native.prompt`, and
`Runtime.reconstruct` for an unwritten receipt; an exited process instead reads
`process.state == 'absent'`, which `may_send` rule 3 answers with a resume before rule 5). When `agy acp` does not answer the outer `session/prompt` until the session is
fully idle, a Neon session that waits on background work keeps its episode open, and `may_send` rule 5 refuses it `own_turn`, while P2 §3.3 rule 10
says background tasks admit a Send. `agy_gate`'s `has_background_work` branch ("its own
turn is closed, waiting in the background") is therefore reached only when the episode
has already closed. `session_card.may_send`'s beacon and docstring now say so ("background
work admits a Send only when the episode is closed"); their former wording, "background work
admits a Send", held for Claude and OpenCode cards but not for a Neon card in a background wait.

**Evidence for the response timing:** no code or measurement in this repository; P2 §3.5
(citing the Neon Conductor program `[ap:2TH7E9]` and RECON class 5, which adds that the RPC
can stay open even after `Stop(fullyIdle=True)` when a reply is unanswered) and one live
record in the engine addendum `[ap:G50516]` (a build Conductor with `active_response` and a
pending input open while two background tasks ran, 12-07). The host's code proves only that
`active_response` clears at the RPC's answer or failure (and at reconstruction for an unwritten
receipt).

**What is not measured on `main`:** whether `agy acp` accepts a second `session/prompt`
while the first is open; the host never tries (`Native.send`'s `pending_inputs` check).
The one host path into a running Neon turn is the `PreInvocation` hook's `injectSteps`,
which fires only when the model starts a step, so it cannot reach a session that is
waiting idle on background work.

Sources: `scripts/session_card.py:may_send`; `scripts/claude_headless/card_writer.py:neon_card`;
`scripts/claude_headless/antigravity.py:idle_blocker,Native.send,Native.prompt,Native.prompt_response,Runtime.hook`
(the `Stop` and `PreInvocation` branches); `scripts/claude_headless/agy_delivery.py:Delivery.prepare`;
`scripts/claude_headless/host.py:own_turn_busy,NativeSession.send`;
`scripts/oc_steer.py:claude_gate,_claude_gate,agy_gate,agy_queue,claude_queue,run_opencode`;
`scripts/oc_client.py:oc_prompt`; `scripts/engine/door.py:ClaudeAdapter,AgyAdapter,OpenCodeAdapter`.

## The per-generation `source` row: its writers and its readers

Each Neon generation has one `agy_records` row of kind `source`, keyed by execution and
generation: the native transcript reference (`path`, `artifact_root`, `native_session_id`)
and what the host has observed of it (`offset`, `prefix_sha256`, `last_step`, `ok`,
`pending`, `prefix_ok`, `reconciled`, `continuity_lost`, `reason`). Rows are never deleted
while the execution's records stand, so every superseded generation keeps its row.

```mermaid
flowchart LR
  subgraph WRITERS["Writers (unchanged ledger append/update; rows retained until P4 N1 forget)"]
    OBS["Transcript.observe -> observed (path, native_session_id, offset, prefix)"]
    UNAV["Transcript.unavailable -> unavailable (prefix_ok=False / continuity_lost, pathful or pathless)"]
    ATTACH["reconcile_history_on_attach -> observed (seeded) | awaiting_hook (pathless, offset=0) | unavailable"]
  end
  SRC["agy_records kind=source (execution, generation)"]
  CLS["Writer-owned total classifier: agy_context.classify_source (§5.3a, N11)<br/>-> corrupt | unavailable | observed | awaiting_hook"]
  subgraph HOST_READERS["Host-internal readers (unchanged in H4.2; zero host restart)"]
    CARD["neon_card / card_body / collector / observer / delivery: current generation only"]
    MULTI["host multi-gen scans: skip offset==0 / <=capture_base_offset"]
  end
  subgraph EXT_READERS["External / cross-generation readers"]
    USAGE["oc_usage_neon.read_calls (H4.2): calls classify_source; enforces generation-independent possible_generations witness<br/>(fails closed on corrupt, any possible gen with continuity_lost, or possible gen lacking intact observed g'>=gen;<br/>zero-work pathless attaches benign)"]
    CONV["History & U06-L5 conversation readers: read native rows & events (never source rows)"]
  end
  OBS --> SRC
  UNAV --> SRC
  ATTACH --> SRC
  SRC --> CARD
  SRC --> MULTI
  SRC --> CLS --> USAGE
```

- **A pathless row is a normal state, not damage.** A generation attached with no prior
  hook reference, or whose attach found the prior transcript lost or replaced, starts
  pathless (`Transcript.unavailable` copies the new generation's default row, which has no
  `path`); one with no prior reference gains a path at its first hook; a generation closed or superseded
  before that hook keeps its pathless row for good.
- **One total writer-owned classifier (`agy_context.classify_source`, P2 §5.3a, N11).**
  Host-internal single-generation and capture-chain readers keep their scoped reads unchanged.
  External cross-generation readers (`oc_usage_neon.read_calls`) classify every `source` row
  exclusively through `agy_context.classify_source` (`corrupt` → `unavailable` before `observed` →
  `observed` → `awaiting_hook` → `corrupt` catch-all) and enforce the generation-independent
  `possible_generations` completeness witness: failing closed on any `corrupt` row, any
  submitted generation with `continuity_lost=True` (current or superseded), or any submitted
  generation lacking intact `observed` coverage at `g' >= gen`, while treating zero-work
  pathless attaches as benign.
- History's Neon adapter and the conversation readers do not read `source` rows; they read
  stored `native` rows and host `events`.

Sources: `scripts/claude_headless/agy_context.py:SourceStatus,classify_source,Transcript.source,Transcript.unavailable,Transcript.observe`;
`scripts/claude_headless/agy_lifecycle.py:reconcile_history_on_attach`;
`scripts/claude_headless/card_writer.py:neon_card`; `scripts/claude_headless/agy_delivery.py`,
`collector.py`, `agy_observer_worker.py`, `antigravity.py` (`agy_get('source', …)` and `agy_records('source', …)` call sites);
`scripts/oc_usage_neon.py:read_calls`.

## Neon account switch, start gate, and machine quiet reading

Every Neon generation and every `agy usage` quota read passes through one host-owned spawn section (`Runtime.spawn_lock`). No caller compares accounts, and no script invokes `agy` directly (N10).

```mermaid
flowchart TD
  subgraph CARD["scripts/session_card.py — card/1"]
    SC["card/1: account, may_send rule 3 (account_unknown for unstamped absent Neon), may_close, settled, phase"]
  end

  subgraph HOST["Claude host core loop (antigravity.py, host.py, store.py)"]
    STARTS["launch, fork, resume, load: every new Neon generation"]
    ADMIT["Runtime.admit_generation: start gate + login_account() (id_token_email -> subscriptions.json -> SHA-256 identity) + stamp check"]
    NOWRITE["Refusal writes nothing: neon_gate_closed, account_unknown, account_mismatch; login_changed also latches gate closed"]
    SPAWN["Native.setup spawn section under Runtime.spawn_lock: re-admit, durably write record.account before exec, then channels.spawn / spawn_pipes"]
    INIT["initialize: run check_login_structure + binary program-name check on unseen agy version"]
    READY["Ready re-read before first input: re-read login_account(); mismatch ends setup with no input written"]
    SETUPF["Failed or refused setup: close_task.run from terminate, decider collector ref setup_refused:code (no_process before exec)"]
    SENDS["Native.send on a live generation: duplicate lookup first, then verify_send_account() before writing any receipt"]
    GATE["antigravity neon_gate (status | close | open) & drain: writes lifecycle.neon_gate under spawn_lock, bumps epoch"]
    QREAD["antigravity quota_read: spawns agy usage --json --log-file under spawn_lock; waits off loop; decodes google.rpc.ErrorInfo VALIDATION_REQUIRED with validation_url"]
    HEALTH["health.lifecycle.neon: gate, host_closed, login_account, login_check, local validation_required, live sessions"]
  end

  subgraph MACHINE["Machine process table (census.py, worker thread)"]
    QUIETR["census.agy_processes: one pass over /proc/*/comm (all users, exact agy) and host-user /proc/*/fd (login file + deleted + inode); login file stat start/end"]
    QANS["health(neon_quiet=True) or oc.sh neon_switch quiet (10 s fallback without host): yes, no, or unknown"]
  end

  subgraph STORE["host.sqlite3"]
    META["meta table: lifecycle.neon_gate {state, epoch, account, at, decider, reason}"]
    RECS["agy_records / agy_cards: record.account, generation_history[].account, card1.account, inherited input outcome=unknown"]
  end

  subgraph CLI["Operator & meter callers"]
    SW["scripts/oc_neon_switch.py (oc.sh neon_switch): quiet, check (JSON keys + agy binary name), drain, gate status|close|open"]
    METER["oc_usage_neon (H2.6): calls antigravity quota_read; drain outgoing save and open first-read hooks"]
  end

  STARTS --> ADMIT
  ADMIT -->|"admitted"| SPAWN
  ADMIT -->|"refused"| NOWRITE
  SPAWN -->|"refused under spawn_lock"| SETUPF
  SPAWN -->|"spawned"| INIT --> READY
  READY -->|"mismatch or unknown"| SETUPF
  SENDS -->|"stamp identity vs login_account()"| ADMIT
  GATE -->|"one-use epoch-bound token"| QREAD
  GATE --> META
  ADMIT --> META
  SPAWN --> RECS
  RECS --> SC
  QUIETR --> QANS
  GATE -->|"switch / login_changed / activation open"| QUIETR
  SW --> GATE
  SW --> QANS
  METER --> QREAD
  GATE --> HEALTH
  QREAD -->|"local validation_required state"| HEALTH
```

## Key invariants

- **One account reader (`antigravity.login_account`):** reads `id_token_email` by JSON key from the Neon login file (retrying once after 100 ms for a mid-write file), lowercases it, hashes it to a 16-hex SHA-256 `identity`, and maps it through `subscriptions.json` to `neon:<label>`. Never reads, logs, hashes, or returns the `token` object or raw email address. All comparisons use `identity`, never `label` (R2-1).
- **One durable start gate (`meta['lifecycle.neon_gate']`):** created closed on H2's first start (`reason='activation'`, `decider='collector'`, `epoch=1`; R2-3). Survives warm restarts and `SIGKILL`. Unannounced login changes while open refuse `login_changed` and latch the gate closed; per-call unreadable logins refuse `account_unknown` without latching an open gate (N4).
- **One spawn lock (`Runtime.spawn_lock`):** serializes `Native.setup` exec, `neon_gate` mutations, `drain`'s close, and `quota_read`'s `Popen`. Once `neon_gate close` or `drain` returns, no previously admitted generation or queued quota read can spawn a new `agy` process.
- **One machine-wide quiet reading (`census.agy_processes`):** answers `yes` only when the `/proc` scan is complete (no `hidepid`, no `comm` error, no host-user `fd` error), zero processes of any user have `comm == 'agy'`, zero host-user processes hold the login file (including `(deleted)` and inode matches), and the login file did not change during the scan. `oc.sh neon_switch quiet` falls back to `census.agy_processes()` locally if the host does not answer within 10 seconds, exiting `0` only on `yes`.
- **Switch-open verification (d4, A1–A2):** an open onto a new account (or from `activation` or `login_changed`) checks quiet (`not_quiet`), enrolled login identity (`account_not_expected`), and a fresh `quota_read` through an in-memory one-use epoch-bound token requiring exit 0 and the `Gemini Models` group with both `5h` and `weekly` `remaining_fraction` and `reset_time` (`quota_unread`), or typed `google.rpc.ErrorInfo` `VALIDATION_REQUIRED` carrying `validation_url` in local state only (`validation_required`).
