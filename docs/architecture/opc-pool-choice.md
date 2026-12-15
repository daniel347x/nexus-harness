# DeepSeek pool choice: `choose_seat` (b1) by live room left at the start act

**Beacon tag:** `opc-pool-choice`.
**Related diagrams:** [seat allocator](opc-allocator.md) (`opc-allocator`), [provider policy and billing](opc-provider-billing.md) (`opc-provider-billing`), [Claude seats](opc-claude-seats.md) (`opc-claude-seats`).
**Status:** Drafted against locked Destination 2 contracts at `d2/part2 @ 51fe65433` (tree `2d81d715f86ea29a8df7520d7019a8fa7fcab99d`): Unit 6 LOCK `[ap:HC042L]` (`U6-P4` `choose_seat` (b1)) and F1+F3 LOCK `[ap:8F4HCI]`. Pending `10d` final source-edge check against merged `d2/part2` tip.

All DeepSeek helper and standing-seat pool selection runs through **one** chooser, `oc_seat_posture.choose_seat` (**option (b1)**). At the start act it reads each candidate pool's live provider usage answer directly, selects the pool with the most room left (ladder order breaking ties), and records the chosen `sessions.pool` and `sessions.pool_read` in `engine.sqlite3`. There is no cached band table, no background sampler feeding the chooser, and no runtime fallback to open-session counts.

## 1. The one `(b1)` chooser: live provider usage, closures, background policy, and pre-effect move-on

```mermaid
flowchart TD
    START["Pooled start act (helper · standing seat · worker · fork)<br/>arguments: ladder · role · program | programless · parent ·<br/>--standing-role · --after-refusal (optional)"]

    BG["background_seat_policy.resolve & check_launch<br/>reads config/allocator-providers.json background_work exact table<br/>+ Room.session(parent) / fork source & alloc_session_background<br/>(zero prefix/name heuristics; Neon skipped when background=True)"]

    FILT["Candidate pool filter (from Room + config/allocator-providers.json)<br/>4 DeepSeek pools: opencode-go · ollama · cmdcode · opendesign<br/>excludes: alloc_global_closures · program/session excluded_families<br/>(maker family on every engine, R10) · cash rungs (closed at C7 [ap:IS1M0D]) ·<br/>already-refused pool on --after-refusal"]

    LIVE["Live provider usage read per candidate pool AT THE ACT (R5, b1)<br/>oc_usage_go · oc_usage_ollama · oc_usage_cmdcode · oc_usage_opendesign<br/>(Open Design bound strictly to OpenCode's key;<br/>strict status/null/boolean/range guards; zero cache/flock/backoff/wake)"]

    FAIL{"Provider read failed<br/>or partial answer?"}
    NK["Pool standing = not known (fail closed)<br/>excluded from ranking for this start<br/>(ZERO fallback to open-row counts or cached pace)"]

    PICK["Single-mechanism R5 spread<br/>rank open pools by live room left (ladder order breaks ties)<br/>returns SeatChoice(agent, pool, pool_read)"]

    REC["X1 F3 record in start transaction<br/>writes sessions.pool + sessions.pool_read<br/>(and alloc_session_background when resolved)"]

    REF{"Named pre-effect refusal<br/>before session exists?"}
    NEXT["Caller retries choose_seat with --after-refusal <pool><br/>(moves on ONLY on named pre-effect refusal;<br/>NEVER retries an ambiguous accepted start)"]
    DONE["Session started on chosen pool"]

    START --> BG --> FILT --> LIVE --> FAIL
    FAIL -- "yes" --> NK
    FAIL -- "no (valid answer)" --> PICK --> REC --> REF
    REF -- "yes (pre-effect)" --> NEXT --> FILT
    REF -- "no" --> DONE
```

## 2. Invariants and deleted machinery

- **One chooser (`choose_seat`, b1):** `oc_seat_posture.py` is the sole seat-choice seam (`oc.sh posture` remains a read-only live display).
- **Strict fail-closed pool meters:** `parse_go` requires a recognized status; `parse_ollama` enforces null/boolean/range guards; `oc_usage_opendesign` reads only the answer bound to OpenCode's key; zero `"main"` account defaults.
- **Deleted whole:** derived bands, `pick_standing`, `posture_lines`, `next_open`, `open_pool_counts` fallback (`b2`), `oc_usage_wake.py`, meter caches/flocks/backoffs/read-time renewals, and prefix/name background-role heuristics.
