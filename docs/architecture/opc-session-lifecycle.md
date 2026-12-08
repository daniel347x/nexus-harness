# Session lifecycle and the Neon account switch

Beacon topic: `opc-session-lifecycle` (with Neon host nodes in `opc-neon-host`).
Contract authority: P2 `[ap:DSXMTG]` rev 2.5 / rev 2.6 (§3, §4.8.2, §5, §9.1).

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
