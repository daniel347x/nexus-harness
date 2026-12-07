# Addressing, 3-backend holder liveness, and launcher paths — After U06

**Status:** Target architecture (Phase B after-diagram for `UnitSpec · U06 addresses, never instances · rev 1 · DRAFT`, `[ap:C7MJ6Y]`).
**Before-diagram (cleared by Takeoff Tower `[ap:Q6SMR7]`):** `docs/architecture/opc-addressing.md` (at `1fd0fa6f`, merged over `origin/main` `94b3851e` at `32a78d18`). On final build leg landing, this file replaces `docs/architecture/opc-addressing.md` in place and this temporary `-after.md` copy is deleted.
**Beacon tag:** `opc-addressing` (with `opc-engine`, `opc-engage`, `opc-program-core`, `opc-seat-lifecycle`, `opc-desk-delivery`, `opc-runtime-code`).
**Explicit seam (outside U06, never duplicated):** deferred sends as durable rows, obligation carryover across seal/handover (Case 2 `FYTPUR → X0TAAY`), fenced late rulings/deploy versions, and Docket's 3-runtime coverage belong to Docket (`[ap:T10QLX]`, `[ap:3X5TLR]`). Docket calls this engine's unified resolver and Meta liveness layer; no third resolver exists.

---

## 1. Unified engine address resolution (After U06)

Every stored or sent target is an **address** (`manager`, `role:<r>`, `program:[ap:P]`, `socket:[ap:S]`, or `session:<id>` with fallback), resolved in **one** engine module (`engine.seats.address.resolve`, backed by `Seats` + `Meta`). Instance IDs and old pages are accepted at the door only as records that resolve visibly to their current holder or Conductor. `Switchboard._resolve`, `oc_steer`, `oc_ask`, `batch`, and `oc_desk` all consume this one resolver.

```mermaid
flowchart TD
    subgraph PROD["Producers Emit Reusable Addresses (Never Bare Instance IDs)"]
        M_LINE["oc_managers.render + allocator/inbox line<br/>prints reusable role address (role:allocator, role:inbox) beside holder title<br/>(oc_seat.py fork prompt uses: oc.sh ask allocator)"]
        M_ID["oc_managers.identity_of<br/>Conductor reply: program:[ap:PROG]<br/>Worker/helper reply: socket:[ap:SOCK] (session:SID only if socketless)"]
        ST_OUT["oc_steer.run_standing / run_claude / run_agy / run_opencode<br/>prints reusable address (role:R, program:[ap:P], socket:[ap:S]) alongside delivery receipt"]
        B_OFF["batch._as_offered<br/>passes role:allocator directly to Desk (NO [ap:PAGE] materialization workaround)"]
        B_REP["batch.reply_target<br/>preserves role:, program:, socket: prefixes (legacy --sid mapped to session:SID)"]
    end

    subgraph CALLERS["Every Caller Enters One Seam"]
        STEER["oc_steer.run (oc.sh steer)<br/>accepts role, manager, program:, socket:, or record handle<br/>prints .redirect; no _agy_without_meta_feed"]
        ASK["oc_ask.ask -> oc_ask.resolve (oc.sh ask)<br/>same resolver as steer (Case 1 CLOSED: raw cc- of retired Allocator-127<br/>redirects visibly to current allocator; retired Conductor -> current Conductor)"]
        DESK["oc_desk.target_of -> steer_argv<br/>accepts socket:[ap:S] and offered role:allocator<br/>NO --sid --force branch"]
        SB["Switchboard._resolve<br/>thin 4-line delegate to address.resolve (duplicate resolver DELETED;<br/>no silent except-return-sid on unreadable Meta)"]
        DOCK["Docket [ap:T10QLX] (EXTERNAL SEAM)<br/>owns durable deferred rows + seal/handover transfer (Case 2)<br/>calls address.resolve + Meta at execution time"]
    end

    subgraph ONE["ONE Engine Address Resolver (engine/seats/address.py)"]
        RES["address.resolve(seats, address, meta=...) -> Resolved<br/>1. manager -> inbox if covering/starting else primary (delivery gated by policy.py)<br/>2. role:R / bare role -> Seats.holder(R)<br/>3. tenure_of(page or session) -> standing role current holder + .redirect<br/>4. program:[ap:P] / conductor:[ap:P] -> Meta acting_conductor (3 backends, no older row)<br/>5. socket:[ap:S] -> live worker on [ap:S] via Meta, else visible fallback to program Conductor<br/>6. session:ID / bare cc-/ses_/agy- -> Meta session: retired Conductor -> current Conductor;<br/>ended/forgotten worker -> program Conductor; live worker -> sid (address=socket:[ap:S])"]
    end

    subgraph DEL["Policy Gate & Once-Only Delivery"]
        POL["engine/seats/policy.py (config/delivery.toml)<br/>gates manager ingress (at once / batch / log only);<br/>Seats.deliver continues refusing literal manager"]
        DOOR["engine/door.py (Door.send / receipt / settle)<br/>+ runtime gates (claude_gate, agy_gate, OpenCode)<br/>3-backend exact receipts & handover re-delivery"]
    end

    M_LINE --> ASK
    ST_OUT --> ASK
    M_ID -->|"socket:[ap:S]"| B_OFF
    M_ID -->|"socket:[ap:S]"| B_REP
    B_OFF --> DESK
    B_REP --> STEER
    DESK --> STEER

    STEER --> RES
    ASK --> RES
    SB --> RES
    DOCK -.->|"future consumer"| RES

    RES -->|"manager ingress"| POL --> DOOR
    RES -->|"role / program / socket / live session"| DOOR
```

---

## 2. Three-backend holder and liveness reading (After U06)

Program Core (`Meta`) is the **sole** authority for both a program's current Conductor and session liveness across Claude (`cc-`), OpenCode (`ses_`), and Antigravity/Neon (`agy-`). `oc_view_now`, `oc_engage`, `oc_common`, `oc_managers`, `oc_optimizer`, `observer_recovery`, `allocator_actuation`, and `oc_registry` delete their 2-backend (`cc-` vs OpenCode) splits and respect Neon forget tombstones (`fd5a15d3`).

```mermaid
flowchart TD
    subgraph FEEDS["Three Live Runtime Backends + Records"]
        F_CC["Claude Host (cc-)"]
        F_OC["OpenCode Server (ses_)"]
        F_AGY["Antigravity / Neon Host (agy-)<br/>respects forgotten tombstones (fd5a15d3)"]
        F_WF["Workflowy Registry + Seals"]
    end

    subgraph META["Program Core / Meta (Sole 3-Backend Authority)"]
        M_PROG["Meta.program / _fresh_program<br/>tenures + 3-backend live map + members"]
        M_ACT["rules.acting_conductor -> rules.conductor_now<br/>LIVE / NOT_LIVE / SEALED / NO_ROW / UNKNOWN<br/>(2-backend rules.current_conductor DELETED)"]
        M_ST["Meta._state / _agy_state + seat_turn.turn_end<br/>3-backend phase & liveness"]
        M_CALL["Meta.calling_session + oc_switchboard._caller<br/>reads CC_CONTEXT_EXECUTION_ID, AGY_CONTEXT_EXECUTION_ID, OPENCODE_SESSION_ID"]
    end

    subgraph READERS["3-Backend Readers (Zero cc- vs OpenCode Splits)"]
        VN["oc_view_now.window_inventory / program_sessions / session_status / program_rows<br/>3-BACKEND Window: opencode + claude + antigravity<br/>independent source_status per backend; agy- members never queried in OpenCode DB<br/>(Case 4 CLOSED: Neon handovers [ap:2250HK] / [ap:04SI9L] never read stuck)"]
        ENG["oc_engage.conductor_card / build_card / workers_of / Rooms.reading<br/>Liveness ONLY from Meta acting_conductor (2-backend live_status DELETED)<br/>LIVE -> read turn phase + room on matching backend (cc-/agy-/ses_)<br/>OpenCode outage never marks a live Neon Conductor gone or unknown<br/>(Case 3 CLOSED: [ap:HP182G] / [ap:2250HK] show live + Neon workers)"]
        SIB["Sibling callers unified on rules.backend_of (3-backend):<br/>oc_common.current_conductor (agy- shim DELETED -> Meta)<br/>oc_managers._inbox_entry / inbox_conversation (unlocks agy- inbox)<br/>oc_optimizer.ring_conductor (routes agy- via run_agy / oc_steer)<br/>observer_recovery._route + ConductorNotices (clean agy- handling)<br/>allocator_actuation._steer_receipt + oc_registry.register"]
    end

    F_CC --> M_PROG
    F_OC --> M_PROG
    F_AGY --> M_PROG
    F_WF --> M_PROG
    M_PROG --> M_ACT
    M_PROG --> M_ST

    F_CC --> VN
    F_OC --> VN
    F_AGY --> VN
    M_PROG --> VN
    M_ACT --> ENG
    M_ST --> ENG
    VN --> ENG
    M_ACT --> SIB
```

---

## 3. Canonical launcher path in every prompt and printed command (After U06)

Every script that writes a reusable command into a prompt, socket, message, or terminal output resolves `scripts/oc.sh` and `scripts/oc_seat.sh` through `published_source.stable_entry(..., origin=__file__)`. Internal same-snapshot subprocess calls keep `HERE` for within-invocation code consistency. A static regression test guards against new snapshot-path leaks.

```mermaid
flowchart LR
    SNAP["Running script inside published snapshot<br/>/var/lib/opencode-companion/runtime/opencode-companion/SHA/scripts/*.py"]

    subgraph REUSE["Reusable Prompts, Sockets & Printed Commands"]
        W_ALL["oc_optimizer (compose_prompt, ring_text, fleet_brief, _wait_cmd)<br/>oc_engine (daily_brief incl. 95a5d8ae systemd path, main wait)<br/>Boom (oc_view_answer, oc_view_research, oc_view_find, oc_view_now, oc_view)<br/>oc_html.open_report, memory/claims._first_message,<br/>oc_launch, oc_quick, oc_relay, oc_allocator_plan, oc_archive_cut,<br/>conductor_bookkeeping, oc_ask.OC_SH"]
        SE["published_source.stable_entry('scripts/oc.sh' | 'scripts/oc_seat.sh', origin=__file__)"]
        CANON["Canonical checkout /mnt/e/.../opencode-companion/scripts/oc.sh<br/>(no .published-source.json -> source_entry.sh -> local refs/remotes/origin/main)"]
    end

    subgraph INTERNAL["Internal Same-Snapshot Subprocesses (Unchanged)"]
        SUB["subprocess.run(['bash', str(HERE / 'oc.sh'), ...])<br/>e.g. oc_optimizer.py:314, oc_desk.py:479, batch.LAUNCHER -> offer_wrapper.py<br/>stays pinned to parent's own snapshot for atomic consistency"]
    end

    SNAP --> W_ALL --> SE --> CANON
    SNAP --> SUB
```

---

## 4. Deletion-test summary (what U06 removes instead of layering)

| Removed / collapsed | Replaced by |
| --- | --- |
| `oc_engage.live_status` 2-backend (`cc-` else `opencode`) split + `Rooms.reading` 2-backend split | Meta `acting_conductor` liveness + 3-backend phase/room dispatch (`cc-` / `agy-` / `ses_`) |
| `oc_view_now` 2-backend `Window` / `session_status` / `program_sessions` / `program_rows` | 3-backend `Window` (`opencode`, `claude`, `antigravity`) with per-backend coverage |
| `Switchboard._resolve`'s duplicate resolver & `except Exception: return sid` | Single `engine.seats.address.resolve(..., meta=...)` |
| `engine.meta.rules.current_conductor` 2-backend body & `oc_common.current_conductor` `agy-` shim | Meta `acting_conductor` across all 3 backends |
| `oc_steer._agy_without_meta_feed` (pre-Piece-D shim) | Meta's live `HostAntigravity` feed |
| `oc_ask.resolve`'s raw-id bypass & `socket_rows`-before-`current_conductor` ordering | Unified `address.resolve` (same semantics as `oc_steer`) |
| `oc_managers.identity_of`'s `--sid` worker reply minting, `oc_desk.steer_argv`'s `--sid --force`, `batch.reply_target`'s `socket:` stripping, `batch._as_offered`'s `[ap:PAGE]` workaround | `socket:[ap:S]` replies + `role:allocator` pass-through to Desk |
| 6 sibling 2-backend splits (`oc_managers._inbox_entry`, `oc_optimizer.ring_conductor`, `observer_recovery._route`/`ConductorNotices`, `allocator_actuation._steer_receipt`, `oc_registry.register`, `meta.calling_session`/`oc_switchboard._caller`) | `rules.backend_of` 3-backend dispatch + `AGY_CONTEXT_EXECUTION_ID` |
| Snapshot-pinned `HERE`/`__file__`/`REPO` strings in 15 prompt/command writers + hardcoded checkout literals | `published_source.stable_entry(..., origin=__file__)` + static guard test |
| **Proposed `oc_seat` dispatch `{handle, revision}` check (CUT under deletion test)** | **Not built.** Scraping free-form prose `{handle, revision}` + Workflowy reads on every seat start adds fragile parsing and launch latency over live `node.read`, "that text wins", and Docket's typed revisions. |
