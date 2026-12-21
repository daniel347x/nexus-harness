# Addressing, identity attestation (`I-3`/`I-13`/`SO_PEERPIDFD`), `Room` lookup doors, and 3-engine liveness

**Beacon tags:** `opc-addressing`, `opc-mail`, `opc-marks`, `opc-room-api`, `opc-engage`.
**Related diagrams:** [data map](opc-data-map.md) (`opc-data-map`), [session lifecycle](opc-session-lifecycle.md) (`opc-session-lifecycle`), [seat lifecycle](opc-seat-lifecycle.md) (`opc-seat-lifecycle`), [return loop](opc-return-loop.md) (`opc-mail`), [Desk](opc-desk.md) (`opc-desk-delivery`), [Boom](opc-boom.md) (`opc-boom`), [tripwire](opc-tripwire.md) (`opc-tripwire`).
**Status:** §§1–3 replaced whole against merged `2a578068a` source (`scripts/engine/msg/vocab.py`, `scripts/engine/room.py`, `scripts/engine/identity.py`, `scripts/engine/state/{schema,sessions}.py` v10 (`sessions` 51 cols incl. step-10 `app_act`, `Room.session` 50 non-secret cols), `scripts/engine/mark/{addresses,store}.py`, `scripts/mark_files.py`, `scripts/manager_session_ids.py`, `scripts/claude_headless/{host,antigravity}.py`, `config/field_ownership.toml`; `C0`, `K1`, `O1`, `O4`, `H4 C2b`, and `H6` applied). §4 (`opc-engage` After, Track 1) updated against `scripts/oc_engage.py`, `scripts/engine/room.py` (unchanged), and `scripts/oc_view_cache.py` (`38d5b2e59` next-pause delivery and `eb3bf2071` move wording preserved; `_ask_lines_from_room` maps `Room.active_answer_for` `not_found` to `active_answer = None` while every other Room error and malformed `ok=True` non-mapping payload raises `RuntimeError`).
**Caller-attestation baseline:** The §2 `check_caller` park refusal describes unpublished `d2/followup-close-integration` at `01c60d583`, not published main. Any park blocks a caller's act even though idle remains logically open for routing.

Every address, caller identity, seat lookup, and liveness check routes through one strict syntax layer and one read path (`Room` over `engine.sqlite3`, `135` public methods). No module derives an engine from a session-id prefix (`cc-`, `agy-`, `ses_`), redirects a landed socket or retired Conductor, walks a process tree to guess the caller, or probes a shadow table.

## 1. Closed message recipient grammar and `Room` lookup doors (`state` v10 · `K1`)

```mermaid
flowchart LR
    subgraph VOCAB["Canonical Message Addressing · scripts/engine/msg/vocab.py"]
        R_STAND["4 standing seats<br/>role:primary · role:inbox<br/>role:desk · role:allocator"]
        R_PROG["program:[ap:<CORE>]<br/>uppercase bracketed AP handle<br/>via anchor_ids.parse_handle"]
        R_SESS["exact bare session_id<br/>no whitespace · no colon<br/>refuses retired 'manager' alias<br/>(manager_session_ids.py: pure syntax only, O1)"]
        PARSE["parse_recipient(recipient)<br/>pure syntax only · zero prefix engine guess"]
        ENV["Closed envelope sets (vocab.py)<br/>kind: steer | ask | answer | ring | notice | carry<br/>kind='answer' routes via messages.resolve_answer_target to recorded sessions.seat when seated (following handoffs; sealed programs return sealed), else exact sender<br/>delivery: steer | queue<br/>Mail.send parse_wake: None | now | at:<T> | covered:<id><br/>(core internal wake adds gone:<seat>:<holder>)"]
    end

    subgraph ROOM["One Read Path · scripts/engine/room.py (I-4 · 135 public methods)"]
        R_SEAT["Room.seat(seat) & Room.seat_latest_number(seat)<br/>UNIQUE sessions(seat) WHERE holds_seat = 1<br/>-> held | no_holder"]
        R_SNUM["Room.seat_by_number(seat, n)<br/>indexed by sessions(seat, seat_number)<br/>(for --manager NNN / NNN-x)"]
        R_SID["Room.session(S)<br/>exact PK sessions(id) ONLY<br/>projects 50 non-secret columns (incl. app_act; excludes binding_sha256),<br/>owes_work, live display & §3.3 shows"]
        R_PREF["Room.session_by_prefix(prefix)<br/>PK range seek<br/>ambiguous_prefix on > 1"]
        R_OPEN["Room.running_sessions(...)<br/>filters by engine, role, parent, socket, program,<br/>programs, prompt_source, login, pool"]
        R_CHAIN["Room.session_chain(ids) (I-15)<br/>OpenCode parentID chain -> first rowed<br/>{id, role, program, parent, socket} | no_row"]
    end

    subgraph STORE["engine.sqlite3 · state module (schema v10)"]
        SESS[("sessions table (51 cols incl. app_act)<br/>id · engine · seat · seat_number · holds_seat<br/>program · socket · parent · pool · pool_read<br/>pid · pid_start · boot_id · generation")]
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

## 2. The one identity rule (`I-3`), kernel `SO_PEERPIDFD` peer attestation (`H4 C2b`/`H6`), and OS liveness (`I-9`)

```mermaid
flowchart TB
    subgraph AGENT["Agent Callers · engine/identity.py + engine/state/sessions.py"]
        ENV_VAR["Process env (exactly ONE non-empty):<br/>CC_CONTEXT_EXECUTION_ID |<br/>AGY_CONTEXT_EXECUTION_ID |<br/>OPENCODE_SESSION_ID"]
        SID_FN["session_identity(environ)<br/>refuses no_identity / several_identities<br/>zero fallback · zero process-tree walk"]
        CHK["check_caller(tx, sid, env) inside write tx<br/>row exists · close_requested_at IS NULL · parked_reason IS NULL<br/>any park (idle or everyday) -> caller_parked<br/>Claude/Neon: generation + sha256(binding) == binding_sha256<br/>refuses: no_session_row | close_requested | caller_parked | stale_generation | binding_mismatch"]
        HOLDS["holds(tx, sid, seat) inside BEGIN IMMEDIATE<br/>serializes seat-scoped acts against seating"]
    end

    subgraph NON_AGENT["Non-Session Callers · kernel & cgroup attestation (I-3 / I-13 / H4 C2b / H6)"]
        CGRP["attested_unit('/proc/self/cgroup')<br/>reads own process 0::/system.slice/<unit>.service<br/>requires PID 1's cgroup namespace at /proc/self/ns/cgroup:<br/>the kernel's initial one, or the root boot pin /run/oc-cgroup-ns-pin/init-cgroup-ns<br/>rejects session env beside listed unit -> not_attested"]
        PEER["attested_peer_unit(sock, required_act)<br/>Unix socket kernel SO_PEERPIDFD ALONE: getsockopt(SOL_SOCKET, 77)<br/>(zero SO_PEERCRED + pidfd_open fallback)<br/>checks /proc/self/fdinfo/<fd> Pid: while holding pidfd<br/>P1 [ap:NT5SPK]: I-13 NEVER lists a unit whose children run agent shells"]
        TOML[("config/field_ownership.toml<br/>41 [[non_session_actors]] (app:oc-manager-app + 40 job:*)<br/>unlisted act -> act_not_listed")]
        PEERS_USE["Host peer callers (Claude host.py + Neon antigravity.py · H4 C2b / H6):<br/>attested_job_start=True launches · job:oc-tripwire (interrupt_all)<br/>job:oc-login-watch (use_account) · job:oc-session-recover (session_recover)<br/>app:oc-manager-app (App door acts)"]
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

## 3. Explicit-engine mark addresses (`engine/mark/{addresses,store}.py` & `mark_files.py`, `O4`)

`MarkAddressKind` defines five closed syntax kinds parsed strictly by `parse_mark_address` using `anchor_ids.try_parse_handle` and `session_ids.parse_session_id`. `O4` deleted `scripts/engine/mark/migrate.py` and `scripts/oc_marks.py`, leaving `engine/mark/store.py` (7 `mark_*` tables in `engine.sqlite3`) and `scripts/mark_files.py` (fail-closed `read_document` classification `absent`/`ok`/`unreadable`/`unparseable`, preservation, and WSL-lock publication):

| `MarkAddressKind` | Canonical wire form | Syntax rule |
|---|---|---|
| `PROGRAM` | `program:[ap:<CORE>]` | Bracketed uppercase AP handle (`[A-Z0-9]{3,16}`); bare UUIDs refused (`MarkAddressError`). |
| `SESSION` | `session:<canonical_id>` | Validated by `session_ids.parse_session_id`; **zero** prefix-to-engine inference. |
| `TURN` | `turn:<session_id>@<tail>` | Session id plus turn locator; engine is never derived from session-id prefix. |
| `VIEW` | `view:vw_<hex>` | Matches `^vw_[0-9a-f]{8,37}$`. |
| `MODEL` | `model:<provider>/<model>` | Exact provider/model token; validated against explicit `ENGINES = ("claude", "antigravity", "opencode")` where an engine token appears. |

**Deleted addressing paths (zero successors):**
- `engine/seats/address.py` (landed-socket redirect, retired-Conductor redirect), `engine/meta/**`, `engine/switchboard/**`, `engine/mark/migrate.py`, and `scripts/oc_marks.py`.
- Prefix engine guessers (`is_claude_handle`, `is_agy_handle`, `backend_of_sid`, `parse_legacy_view_key`, `legacy_view_id`).
- `host.sqlite3` tombstone/session-table lookups and any ambient caller override (`--by`, `--via`, default actor names).

## 4. Program engagement reader (`oc.sh engage` · `opc-engage`)

`scripts/oc_engage.py` gives a fork or Manager one read-only look at a program through the named `Room` readers below plus the local Boom question cache (`oc_view_cache.Cache(uuid).questions()`), with zero Workflowy YAML/tag scraping and zero prefix engine inference. The number of reads varies with the selected program / lead targets and returned asks. Idle, background and mid-turn workers can be asked through native next-pause delivery; only the shared G7 evaluator's `refuse` state closes context-based ask / offer choices, while advisory strong-landing and handoff lines do not. `moves_of` emits canonical `OC_SH` commands (`room program-meta set --exclusions`, `room reopen`, `launch --resume --model ... --variant ...`, `quick ... --exclusions`).

```mermaid
flowchart LR
    CLI["oc.sh engage [ap:P] [--all] [--json]<br/>scripts/oc_engage.py (read-only)"] --> RP["read_program(room, handle)"]

    subgraph ROOM_E["Room (I-4 · scripts/engine/room.py)"]
        R_PROG["Room.program(ap, live=True)<br/>not_found -> {handle, error}"]
        R_KIND["Room.program_kind(ap)<br/>not_recorded | no_program -> 'not recorded'"]
        R_DISP["Room.recipient_disposition('program:<ap>', delivery='steer', live=True)<br/>not_found -> {handle, error}"]
        R_SEAT["Room.seat('program:<ap>')<br/>Room.running_sessions(program=ap, live=True)"]
        R_CRD["Room.card(ap) (not_found -> None)<br/>Room.owed(state='open') · Room.reports(include_briefs=True)"]
        R_MSG["Room.messages(to='program:<ap>' | lead, kind='ask', newest=True, limit=5)"]
        R_ANS["Room.active_answer_for(mid) (room.py:2504 · UNCHANGED)<br/>no answer row -> ok=False, code='not_found'"]
        R_BOOM["Room.resolve_boom_program(ap)<br/>not_found | invalid_argument -> uuid=None"]
    end

    RP --> R_PROG & R_KIND & R_DISP & R_SEAT & R_CRD & R_BOOM
    RP --> ASKS["_ask_lines_from_room + _is_not_found<br/>scripts/oc_engage.py"]
    ASKS --> R_MSG
    ASKS --> R_ANS
    R_ANS -->|"ok=False, code='not_found'"| ABS["active_answer = None<br/>ordinary unanswered ask row"]
    R_ANS -->|"ok=True, data=Mapping"| ANS["active_answer = dict(data)<br/>formatted with answer #id (state)"]
    R_ANS -->|"any other error or malformed ok=True non-mapping"| ERR["_check_room / malformed guard -> RuntimeError<br/>zero swallow"]

    RP --> BC["build_card(look)<br/>conductor_card · workers_of (idle|background|mid-turn askable)<br/>owed_question · state_of · moves_of (9 moves)"]
    BC -. "when uuid recorded" .-> CACHE["oc_view_cache.Cache(uuid).questions(limit=5)"]
```

- **Consistent `Room.active_answer_for` absence handling across all three callers:** `scripts/oc_engage.py` (`_ask_lines_from_room` + `_is_not_found`), `scripts/oc_peek.py:114–127` (`_check_reply`), and `scripts/engine/desk/store.py:279–285` (`_active_answer_in_tx`) all map `Room.active_answer_for` `code == "not_found"` to unanswered absence (`None`) without altering `Room.active_answer_for`, while propagating real errors (`corrupt_answer_chain`, `unknown_coverage`, `stale_build`, `invalid_argument`, `store_unreadable`) and rejecting malformed `ok=True` non-mapping payloads with `RuntimeError`.
