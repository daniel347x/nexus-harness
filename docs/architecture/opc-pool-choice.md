# DeepSeek pool choice: `choose_seat` (b1), `background_seat_policy`, and `F3` `X1` gates

**Beacon tag:** `opc-pool-choice`.
**Related diagrams:** [seat allocator](opc-allocator.md) (`opc-allocator`), [provider policy and billing](opc-provider-billing.md) (`opc-provider-billing`), [Claude seats](opc-claude-seats.md) (`opc-claude-seats`).
**Status:** Reconciled against joined `346e1db56` source (`scripts/oc_seat_posture.py` `choose_seat`, `scripts/background_seat_policy.py`, `scripts/engine/alloc/fillers.py` `A5`, `scripts/allocator_providers.py`, `config/allocator-providers.json`; `[ap:95BZJ7]` removals applied). Consumer-pending for `10d`: `A3`/`A4` provider meter cleanup and retirement of legacy wake/readiness modules.

All DeepSeek helper and standing-seat pool selection runs through **one** chooser, `oc_seat_posture.choose_seat` (**option (b1)**). At the start act it evaluates Dan's Neon background ban strictly through `background_seat_policy`, reads candidate pools' live provider usage directly, ranks open pools by live room left (ladder order breaking ties), validates any `--after-refusal` error through `F3`, and records immutable `sessions.pool` and `sessions.pool_read` via `F3` `X1(phase="record")` — with zero global-closure table, zero background-session table, and zero cached band table.

## 1. The one `(b1)` chooser: background policy, candidate filter, live usage, and `F3` `X1` admission

```mermaid
flowchart TD
    START["Pooled start act (helper · standing seat · worker · fork)<br/>arguments: ladder · role · program | programless · parent ·<br/>standing_role · --after-refusal (optional)"]

    BG["background_seat_policy.check_launch & neon_allowed (Desk D-728)<br/>validates own Classification(standing_role, row, launcher) +<br/>one-hop parent/source seat & row from Room against<br/>config/allocator-providers.json background_work (zero DB table;<br/>refuses neon_forbidden_for_background on antigravity)"]

    FILT["Candidate pool filter (from Room + config/allocator-providers.json)<br/>4 DeepSeek pools: opencode-go · ollama · cmdcode · opendesign<br/>excludes: program/session excluded_families (maker family on every engine) ·<br/>OpenRouter cash rungs (cash_route_closed at C7 [ap:IS1M0D]) ·<br/>already-refused pool confirmed by validate_after_refusal_error"]

    LIVE["Live provider usage read per candidate pool AT THE ACT (R5, b1)<br/>oc_usage_go · oc_usage_ollama · oc_usage_cmdcode · oc_usage_opendesign<br/>(A3/A4 meter adapter cleanup pending 10d)"]

    FAIL{"Provider read failed<br/>or partial answer?"}
    NK["Pool standing = not known (fail closed)<br/>excluded from ranking for this start<br/>(ZERO fallback to open-row counts or cached pace)"]

    PICK["Single-mechanism R5 spread<br/>rank open pools by live room left (ladder order breaks ties)<br/>returns chosen agent, pool, pool_read"]

    X1G["F3 X1 gate (scripts/engine/alloc/fillers.py)<br/>Antigravity: engine.neon_gate.require_open<br/>OpenCode: _resolve_opencode_pool · Desk D-368 OpenRouter preflight ·<br/>Kimi R17 pool_start_gate over sessions_open_pool_idx (pool_at_limit)"]

    REC["F3 X1 record (OpenCode mode='start' ONLY)<br/>writes immutable sessions.pool + sessions.pool_read<br/>inside enclosing 'state' tx (ZERO alloc table writes)"]

    REF{"Confirmed pre-effect refusal?<br/>validate_after_refusal_error:<br/>AFTER_REFUSAL_TYPED_ERROR_TYPES |<br/>provider.* HTTP 402/429 |<br/>provider.* HTTP 400 structured code"}
    NEXT["Caller retries choose_seat excluding refused pool<br/>(refuses after_refusal_not_confirmed on unconfirmed error;<br/>NEVER retries an ambiguous accepted start)"]
    DONE["Session started on chosen pool"]

    START --> BG --> FILT --> LIVE --> FAIL
    FAIL -- "yes" --> NK
    FAIL -- "no (valid answer)" --> PICK --> X1G --> REC --> REF
    REF -- "yes (confirmed pre-effect)" --> NEXT --> FILT
    REF -- "no" --> DONE
```

## 2. Invariants and retired mechanisms

- **One chooser (`choose_seat`, b1):** `scripts/oc_seat_posture.py` is the sole seat-choice seam (`oc.sh posture` stays a read-only live display).
- **One background-ban module (`scripts/background_seat_policy.py`):** validates every supplied own, parent, and source identifier without short-circuiting on every engine; carried/unrecorded `None` parents admit Neon (`[ap:95BZJ7]`).
- **Typed `--after-refusal` confirmation (`scripts/engine/alloc/fillers.py:validate_after_refusal_error`):** admits move-on solely on `AFTER_REFUSAL_TYPED_ERROR_TYPES`, `provider.*` HTTP `402`/`429`, or `provider.*` HTTP `400` matching `allocator_providers.extract_structured_refusal_code`.
- **Removed/retired:** derived band tables, cached pace fallbacks, open-session-count fallbacks, global-closure and background-session tables (`[ap:95BZJ7]`), and prefix/name background-role heuristics.
