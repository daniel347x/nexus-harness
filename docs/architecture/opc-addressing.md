# Addressing, identity attestation, and 3-engine process liveness

**Beacon tags:** `opc-addressing`, `opc-mail`, `opc-marks`, `opc-room-api`.
**Related diagrams:** [data map](opc-data-map.md) (`opc-data-map`), [session lifecycle](opc-session-lifecycle.md) (`opc-session-lifecycle`), [seat lifecycle](opc-seat-lifecycle.md) (`opc-seat-lifecycle`), [return loop](opc-return-loop.md) (`opc-mail`), [Desk](opc-desk.md) (`opc-desk-delivery`), [Boom](opc-boom.md) (`opc-boom`), [tripwire](opc-tripwire.md) (`opc-tripwire`).
**Status:** Drafted against locked Destination 2 contracts at `d2/part2 @ 51fe65433` (tree `2d81d715f86ea29a8df7520d7019a8fa7fcab99d`): Core LOCK `[ap:ZOOST3]` (`§3.1`, `§5.4`), `2b/2c` `[ap:N7O6W2]`, `4a` `[ap:H3D8XE]` (`scripts/engine/msg/vocab.py`), `8b-addr` `[ap:22G3A3]` (`scripts/engine/mark/addresses.py`), `8c` (deleted `engine/meta/**` and `engine/seats/address.py`), `4e` (Switchboard deleted), `chrsw-b` `[ap:G9N051]` (`SO_PEERPIDFD` option 77 alone + P1 `[ap:NT5SPK]`), and Dan `[ap:HAOAN5]`. Pending `10d` final source-edge check against merged `d2/part2` tip.

Every address, caller identity, seat lookup, and liveness check routes through one strict syntax layer and one read path (`Room` over `engine.sqlite3`). No module derives an engine from a session-id prefix (`cc-`, `agy-`, `ses_`), redirects a landed socket or retired Conductor, walks a process tree to guess the caller, or probes a shadow table.

## 1. Closed message recipient grammar and Room lookup doors

```mermaid
flowchart LR
    subgraph VOCAB["Canonical Message Addressing · scripts/engine/msg/vocab.py (4a)"]
        R_STAND["4 standing seats<br/>role:primary · role:inbox<br/>role:desk · role:allocator"]
        R_PROG["program:[ap:<CORE>]<br/>uppercase bracketed AP handle<br/>via anchor_ids.parse_handle"]
        R_SESS["exact bare session_id<br/>no whitespace · no colon<br/>refuses retired 'manager' alias"]
        PARSE["parse_recipient(recipient)<br/>pure syntax only · zero prefix engine guess"]
        ENV["Closed envelope sets<br/>kind: steer | ask | answer | ring | notice | carry<br/>delivery: steer | queue<br/>wake: None | now | at:<T> | covered:<id> | gone:<seat>:<holder>"]
    end

    subgraph ROOM["One Read Path · scripts/engine/room.py (I-4, bounded core indexes)"]
        R_SEAT["Room.seat(seat)<br/>UNIQUE sessions(seat) WHERE holds_seat = 1<br/>-> held | no_holder"]
        R_SNUM["Room.seat_by_number(seat, n)<br/>indexed by sessions(seat, seat_number)<br/>(post-Core reader for --manager NNN)"]
        R_SID["Room.session(S)<br/>exact PK sessions(id) ONLY<br/>returns 40 non-secret core cols<br/>(excludes binding_sha256)"]
        R_PREF["Room.session_by_prefix(prefix)<br/>PK range seek<br/>ambiguous_prefix on > 1"]
        R_OPEN["Room.open_sessions(...)<br/>filters by engine, role, parent,<br/>socket, program, prompt_source"]
        R_CHAIN["Room.session_chain(ids) (I-15)<br/>OpenCode parentID chain -> first rowed<br/>{id, role, program, parent, socket} | no_row"]
    end

    subgraph STORE["engine.sqlite3 · state module"]
        SESS[("sessions table<br/>id · engine · seat · seat_number<br/>holds_seat · program · socket<br/>pid · pid_start · boot_id · generation")]
    end

    R_STAND --> PARSE
    R_PROG --> PARSE
    R_SESS --> PARSE
    PARSE --> R_SEAT
    PARSE --> R_SID
    ENV -. "validated on Mail.send" .-> SESS
    R_SEAT --> SESS
    R_SNUM --> SESS
    R_SID --> SESS
    R_PREF --> SESS
    R_OPEN --> SESS
    R_CHAIN --> SESS
```

## 2. The one identity rule (`I-3`) and OS liveness (`I-9`)

```mermaid
flowchart TB
    subgraph AGENT["Agent Callers · engine/identity.py + engine/state/sessions.py"]
        ENV_VAR["Process env (exactly ONE non-empty):<br/>CC_CONTEXT_EXECUTION_ID |<br/>AGY_CONTEXT_EXECUTION_ID |<br/>OPENCODE_SESSION_ID"]
        SID_FN["session_identity(environ)<br/>refuses no_identity / several_identities<br/>zero fallback · zero process-tree walk"]
        CHK["check_caller(tx, sid, env) inside write tx<br/>row exists · close_requested_at IS NULL<br/>Claude/Neon: generation + sha256(binding) == binding_sha256<br/>refuses: no_session_row | close_requested | stale_generation | binding_mismatch"]
        HOLDS["holds(tx, sid, seat) inside BEGIN IMMEDIATE<br/>serializes seat-scoped acts against seating"]
    end

    subgraph NON_AGENT["Non-Session Callers · kernel & cgroup attestation (I-3 / I-13)"]
        CGRP["attested_unit('/proc/self/cgroup')<br/>reads own process 0::/system.slice/<unit>.service<br/>requires initial ns /proc/self/ns/cgroup == cgroup:[4026531835]<br/>rejects session env beside listed unit -> not_attested"]
        PEER["attested_peer_unit(sock, required_act) [packet-chrsw-b]<br/>Unix socket kernel SO_PEERPIDFD ALONE: getsockopt(SOL_SOCKET, 77)<br/>(zero SO_PEERCRED + pidfd_open fallback)<br/>checks /proc/self/fdinfo/<fd> Pid: while holding pidfd<br/>P1 [ap:NT5SPK]: I-13 NEVER lists a unit whose children run agent shells"]
        TOML[("config/field_ownership.toml<br/>declared job:<unit> & app:<unit> acts<br/>unlisted act -> act_not_listed")]
        PEERS_USE["Host peer callers:<br/>job:oc-tripwire (interrupt_all)<br/>job:oc-login-watch (use_account)<br/>job:oc-session-recover (recovery resume -> X20)"]
    end

    subgraph LIVE["OS Process Liveness · I-9"]
        PROC["/proc/<pid>/stat start_ticks + /proc/sys/kernel/random/boot_id<br/>compared against stored (pid, pid_start, boot_id)"]
        OUT_LIVE["Claude & Neon: alive | gone | not known<br/>OpenCode: 'not known' (live turn list shown only, never decides)"]
    end

    ENV_VAR --> SID_FN --> CHK --> HOLDS
    CGRP --> TOML
    PEER --> TOML
    PEER --> PEERS_USE
    PROC --> OUT_LIVE
```

## 3. Explicit-engine mark addresses (`scripts/engine/mark/addresses.py`)

`MarkAddressKind` defines five closed syntax kinds parsed strictly by `parse_mark_address` using `anchor_ids.try_parse_handle` and `session_ids.parse_session_id`:

| `MarkAddressKind` | Canonical wire form | Syntax rule |
|---|---|---|
| `PROGRAM` | `program:[ap:<CORE>]` | Bracketed uppercase AP handle (`[A-Z0-9]{3,16}`); bare UUIDs refused (`MarkAddressError`). |
| `SESSION` | `session:<canonical_id>` | Validated by `session_ids.parse_session_id`; **zero** prefix-to-engine inference. |
| `TURN` | `turn:<session_id>@<tail>` | Session id plus turn locator; engine is never derived from session-id prefix. |
| `VIEW` | `view:vw_<hex>` | Matches `^vw_[0-9a-f]{8,37}$`. |
| `MODEL` | `model:<provider>/<model>` | Exact provider/model token; validated against explicit `ENGINES = ("claude", "antigravity", "opencode")` where an engine token appears. |

**Deleted addressing paths (zero successors):**
- `engine/seats/address.py` (landed-socket redirect, retired-Conductor redirect, `ResolveStatus.LANDED`), `engine/meta/**` (`calling_session`, `caller_identity`, `Room.me`, `Room.resolve`, `Room.socket`), and Switchboard (`engine/switchboard/**`).
- Prefix engine guessers (`is_claude_handle`, `is_agy_handle`, `backend_of_sid`, `parse_legacy_view_key`, `legacy_view_id`).
- `host.sqlite3` tombstone/session-table lookups and any ambient caller override (`--by`, `--via`, default actor names).
