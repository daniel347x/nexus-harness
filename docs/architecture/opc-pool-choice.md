# DeepSeek pool choice: `choose_seat` (b1), `background_seat_policy`, `K2 L1` `pool_read`, and `F3` `X1` gates

**Beacon tag:** `opc-pool-choice`.
**Related diagrams:** [seat allocator](opc-allocator.md) (`opc-allocator`), [provider policy and billing](opc-provider-billing.md) (`opc-provider-billing`), [Claude seats](opc-claude-seats.md) (`opc-claude-seats`).
**Status:** Replaced whole against merged `2a578068a` source (`scripts/oc_seat_posture.py` `choose_seat`, `scripts/oc_seat.py` `_walk_choose_seat_and_start` / `_merge_pool_read`, `scripts/background_seat_policy.py`, `scripts/engine/alloc/fillers.py` `A5`, `scripts/allocator_providers.py`, `scripts/oc_usage_api.py`, `scripts/oc_usage_{go,ollama,cmdcode,opendesign}.py`, `scripts/oc_running_accounts.py`, `config/allocator-providers.json`; `A3`/`A4`, `A6`, `K1`, `K2 L1`, and `[ap:95BZJ7]` applied).

All DeepSeek helper and standing-seat pool selection runs through **one** chooser, `oc_seat_posture.choose_seat` (**option (b1)**), driven at launch by `oc_seat._walk_choose_seat_and_start` (`K2 L1`). At the start act it evaluates Dan's Neon background ban strictly through `background_seat_policy`, reads candidate pools' live provider usage directly through stateless `oc_usage_api` adapters (`A3`/`A4`), ranks open pools by live room left (ladder order breaking ties), validates any `--after-refusal` error through `F3`, merges `choice.pool_read` with `--after-refusal` metadata (`_merge_pool_read`), and forwards immutable `sessions.pool` and `sessions.pool_read` into `F3` `X1(phase="record")` — with zero global-closure table, zero background-session table, and zero cached band table.

## 1. The one `(b1)` chooser: background policy, stateless live usage (`A3`/`A4`), and `K2 L1` / `F3` `X1` admission

```mermaid
flowchart TD
    START["Pooled start act (scripts/oc_seat.py _walk_choose_seat_and_start · K2 L1)<br/>helper · standing seat · worker · fork<br/>arguments: ladder · role · program | programless · parent ·<br/>standing_role · --after-refusal (optional)"]

    BG["background_seat_policy.check_launch & neon_allowed<br/>validates own Classification(standing_role, row, launcher) +<br/>one-hop parent/source seat & row from Room against<br/>config/allocator-providers.json background_work (zero DB table;<br/>refuses neon_forbidden_for_background on antigravity)"]

    FILT["Candidate rules (Room + config/allocator-providers.json)<br/>program exclusions · Room.allocator(program).closed_families ·<br/>background/concurrent Neon admission · explicit refused entries<br/>OpenRouter retains its declared pool identity for downstream F3 admission;<br/>R5 meter comparison applies to consecutive same-model/same-effort DeepSeek pool groups"]

    LIVE["Stateless live provider usage read per candidate pool AT THE ACT (A3/A4 · R5, b1)<br/>oc_usage_api.read_provider -> oc_usage_{go,ollama,cmdcode,opendesign}.py<br/>(zero meter cache · zero oc_usage_wake · zero chatgpt_readiness)"]

    FAIL{"Provider read failed<br/>or partial answer?"}
    NK["Pool standing = not known (fail closed)<br/>excluded from ranking for this start · oc_seat emits meter-read failure notice<br/>(ZERO fallback to open-row counts or cached pace)"]

    PICK["Single-mechanism R5 spread<br/>rank open pools by live room left (ladder order breaks ties)<br/>returns SeatChoice(agent, pool, pool_read)"]

    MERGE["oc_seat._merge_pool_read (K2 L1)<br/>merges choice.pool_read + --after-refusal metadata without dropping either<br/>forwards pool_read into pre-native start & F3 X1"]

    X1G["F3 X1 gate (scripts/engine/alloc/fillers.py)<br/>Antigravity: engine.neon_gate.require_open<br/>OpenCode: _resolve_opencode_pool · Desk D-368 OpenRouter preflight ·<br/>Kimi R17 pool_start_gate over sessions_open_pool_idx (pool_at_limit)"]

    REC["F3 X1 record (OpenCode mode='start' ONLY)<br/>writes immutable sessions.pool + sessions.pool_read<br/>inside enclosing 'state' tx (ZERO alloc table writes)"]

    REF{"Confirmed pre-effect refusal?<br/>validate_after_refusal_error:<br/>AFTER_REFUSAL_TYPED_ERROR_TYPES |<br/>provider.* HTTP 402/429 |<br/>provider.* HTTP 400 structured code"}
    NEXT["At-most-once-per-rung move-on: retry choose_seat excluding refused pool<br/>(refuses after_refusal_not_confirmed on unconfirmed error;<br/>NEVER retries an ambiguous accepted start)"]
    DONE["Session started on chosen pool<br/>running-account display: oc_running.collect_running -> Room.running_sessions<br/>supplied rows -> oc_running_accounts.pool_map (A6)"]

    START --> BG --> FILT --> LIVE --> FAIL
    FAIL -- "yes" --> NK
    FAIL -- "no (valid answer)" --> PICK --> MERGE --> X1G --> REC --> REF
    REF -- "yes (confirmed pre-effect)" --> NEXT --> FILT
    REF -- "no" --> DONE
```

## 2. Invariants and retired mechanisms (`A3`/`A4`, `A6`, `K2 L1`, `[ap:95BZJ7]`)

- **One chooser (`choose_seat`, b1) & `K2 L1` forwarding:** `scripts/oc_seat_posture.py` is the sole seat-choice seam (`scripts/oc_posture.py` stays a read-only live display); `scripts/oc_seat.py` (`_walk_choose_seat_and_start`, `_merge_pool_read`) drives at-most-once-per-rung move-on and forwards the complete `pool_read` snapshot into `sessions.pool_read`.
- **One background-ban module (`scripts/background_seat_policy.py`):** validates every supplied own, parent, and source identifier without short-circuiting on every engine; carried/unrecorded `None` parents admit Neon (`[ap:95BZJ7]`).
- **Typed `--after-refusal` confirmation (`scripts/engine/alloc/fillers.py:validate_after_refusal_error`):** admits move-on solely on `AFTER_REFUSAL_TYPED_ERROR_TYPES`, `provider.*` HTTP `402`/`429`, or `provider.*` HTTP `400` matching `allocator_providers.extract_structured_refusal_code`.
- **Removed/retired:** `oc_usage_wake.py`, `chatgpt_readiness.py`, derived band tables, cached pace fallbacks, open-session-count fallbacks, global-closure and background-session tables (`[ap:95BZJ7]`), and prefix/name background-role heuristics.
