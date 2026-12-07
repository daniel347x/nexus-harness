# Addressing, holder liveness across backends, and launcher paths

**Beacon tag:** `opc-addressing`, with related slices `opc-engine` (keeper, Meta, Switchboard, standing Seats),
`opc-program-core` (Conductor bindings and registry history), `opc-seat-lifecycle` (`seat_turn` 3-backend lifecycle;
[diagram](opc-seat-lifecycle.md)), `opc-desk-delivery` (inbox batch and Desk start; [diagram](opc-desk.md)),
`opc-engage` (`oc.sh engage`), and `opc-runtime-code` (published snapshots; [diagram](opc-runtime-code.md)).
**Drawn from:** `origin/main` at `24ff7a1a` (Takeoff-cleared baseline `1fd0fa6f`; merged over `1af7ab6c`, with scoped
Landing Tower round-2 ground-truth correction adding `oc_view.py:1493-1501` → `oc_running.py` / `oc_running_accounts.py`
for the Case 4 `--running` / `--json` / `--records` routes). This is the architecture as it is today, faults included;
it draws no planned fix.
**Scope:** (1) every path that turns a target or reply route into a delivery across standing roles, programs, worker
sockets, raw sessions, Desk rulings, and scheduled wakes; (2) every reader that decides a program's current Conductor
and session liveness across Claude (`cc-`), OpenCode (`ses_`), and Antigravity/Neon (`agy-`); and (3) how scripts
emit `oc.sh` / `oc_seat.sh` launcher paths into prompts, messages, and reusable commands.
**Explicit seam (outside U06):** deferred sends as durable rows, obligation transfer across seal/handover, fenced late
rulings/deploy versions, and Docket's three-runtime coverage live in Docket (`[ap:T10QLX]`, follow-up `[ap:3X5TLR]`).

---

## 1. Senders, reply routes, and target resolvers today

Today there is **no single address resolver**. Standing-role redirects live in `engine.seats.address.resolve`, a second
address resolver lives in `Switchboard._resolve`, lane 2 bypasses `_resolve` for `acting_conductor`, `oc_steer` has its
own `standing_role` + `resolve_conductor` chain (with no `socket:` target resolution), `oc_ask.resolve` bypasses both
`Seats.resolve` and Meta, `oc_managers.identity_of` mints `--sid` reply routes for every worker/helper, `oc_desk`
forwards `--sid … --force` and refuses `role:`, and ad-hoc systemd timers outside the repository hardcode one
`oc.sh steer "[ap:PROG]"` target.

```mermaid
flowchart TD
    subgraph PROD["Producers of Stored or Printed Targets"]
        M_LINE["oc_managers.render + oc_allocator_agent.line / oc_inbox_agent.line<br/>prints raw cc-/ses_/agy- session IDs on Allocator:/Inbox: lines<br/>(oc_seat.py fork prompt tells forks to copy that id)"]
        M_ID["oc_managers.identity_of<br/>Conductor reply: oc.sh steer [ap:PROG]<br/>Worker/helper reply: oc.sh steer [ap:HOME] --sid SID (RAW INSTANCE)"]
        ST_OUT["oc_steer.run_standing / run_claude / run_agy / run_opencode<br/>prints raw holder.session / sid, never a reusable role/socket address"]
        B_OFF["batch._as_offered<br/>stored item keeps role:allocator; offered Desk copy gets oc.sh steer [ap:PAGE]<br/>(adapter workaround because oc_desk rejects role:; oc_steer still redirects the page)"]
        EXT_T["Ad-hoc systemd timer (outside repo)<br/>desk-wake-FYTPUR-20261209.timer + FYTPUR-20261209.sh.orig<br/>(.orig hardcoded [ap:FYTPUR]; Manager-374 hand-edited .sh to [ap:X0TAAY])"]
        LOCAL_T["oc_timer.main (oc.sh timer)<br/>local time.sleep in caller's own shell instance"]
    end

    subgraph CLI["CLI and Desk Entry Points"]
        STEER["oc_steer.run (oc.sh steer)"]
        ASK["oc_ask.ask -> oc_ask.resolve (oc.sh ask)"]
        DESK["oc_desk.target_of -> steer_argv / cmd_rule"]
        RELAY["batch._relay_one -> oc_inbox_agent.relay_send"]
        MGR_CLI["oc_steer.run_manager -> oc_managers.resolve_target / current_target"]
    end

    subgraph RES["Fragmented Resolvers"]
        SEATS["engine.seats.address.resolve + deliver<br/>Resolves manager, role:R, standing page/session -> current holder + .redirect<br/>Leaves program:, socket:, unknown cc-/ses_/agy- unresolved (never reads Meta)<br/>deliver refuses non-role (including literal manager)"]
        S_COND["oc_steer.resolve_conductor (runs AFTER standing_role)<br/>Program -> Meta acting_conductor (+ legacy _agy_without_meta_feed)<br/>Explicit --sid (non-standing) -> BYPASSES Meta/currency (hits retired Conductor or ended worker)<br/>ZERO socket:[ap:S] target resolution (--socket only places --record AP)"]
        ASK_RES["oc_ask.resolve<br/>1. Raw cc-/ses_/agy- -> RETURNED VERBATIM (no Seats.resolve, no Meta)<br/>2. No role names (allocator/inbox/role:R/manager)<br/>3. oc_seat.socket_rows BEFORE oc_common.current_conductor<br/>(old standing page or ended worker socket hits old instance)"]
        SB_RES["Switchboard._resolve (SECOND engine resolver)<br/>conductor:[ap:P] -> meta.program.conductor<br/>session:ID -> program Conductor only on ended+program; unread/error returns ID<br/>manager / role:R -> seats.resolve"]
        RL_DEL["return_lanes.deliver<br/>Bypasses _resolve; calls acting_conductor on fresh Meta view"]
    end

    subgraph FAIL["Observed Failure Modes and Adapter Seams Today"]
        F1["FAULT - Case 1: oc.sh ask cc-0b902e77-...<br/>resumes/asks retired Allocator-127 instead of redirecting to current allocator"]
        F2["FAULT - Case 2: desk-wake-FYTPUR-20261209.sh.orig<br/>would exit 1 on SEALED [ap:FYTPUR], retry 6x600s, drop silently<br/>(deferred rows + seal carryover belong to Docket [ap:T10QLX])"]
        F3["FAULT - Worker Desk ruling / inbox relay<br/>sends --sid SID --force to an ended/retired worker instance;<br/>batch.reply_target also strips socket: prefix so bare [ap:S] fails as program root"]
        F4["ADAPTER WORKAROUND - Desk allocator offer<br/>batch._as_offered puts [ap:PAGE] in offered copy (stored item keeps role:allocator);<br/>oc_steer.standing_role still redirects to current holder (no stale-holder delivery fault)"]
    end

    M_LINE --> ASK
    ST_OUT --> ASK
    M_ID -->|"oc_steer.run_inbox stores who[reply]"| B_OFF
    M_ID -->|"stored on inbox item"| RELAY
    B_OFF --> DESK
    DESK -->|"appends --sid SID --force; refuses role:"| STEER
    DESK -.-> F3
    B_OFF -.-> F4
    RELAY -->|"forwards --sid SID"| STEER
    RELAY -->|"role: -> Seats.deliver"| SEATS
    EXT_T -->|"oc.sh steer [ap:FYTPUR]"| STEER
    EXT_T -.-> F2

    STEER -->|"--manager"| MGR_CLI
    MGR_CLI --> SEATS
    STEER -->|"standing_role()"| SEATS
    STEER -->|"non-standing"| S_COND
    S_COND -.-> F3

    ASK --> ASK_RES
    ASK_RES -.-> F1

    SB_RES --> SEATS
```

**Verified gaps on the addressing surface:**
- **Case 1 (`[ap:KHPR2J]`):** `oc_ask.resolve` (`scripts/oc_ask.py:316`) accepts any `cc-`/`ses_`/`agy-` verbatim without consulting `Seats.resolve` or Meta, accepts no role names (`allocator`, `inbox`, `manager`, `role:…`), and calls `oc_seat.socket_rows` before `oc_common.current_conductor`, so asking a retired standing session or page reaches the retired instance. Meanwhile `oc_managers.render` (via `oc_allocator_agent.line` / `oc_inbox_agent.line`), `oc_steer.run_standing`, and `oc_seat.py:3651` encourage copying raw session IDs instead of role addresses. (By contrast, `oc_steer.run:1980` calls `standing_role(args.sid or args.program)` **before** `resolve_conductor`, so steering a retired standing holder by old page OR explicit `--sid` already redirects via `Seats.resolve`.)
- **Case 2 (`desk-wake-FYTPUR-20261209.timer` / `FYTPUR-20261209.sh.orig`):** created ad-hoc outside the repository (`~/.local/state/opencode-companion/desk-wakes/`, armed 2026-12-06 by Desk-311 `DK-20261206-141749` for `2026-12-09 14:10 UTC`); `.orig` hardcoded `oc.sh steer "[ap:FYTPUR]"`, which would exit 1 on `SEALED`, retry 6×600 s, and drop silently (Manager-Session-374 manually retargeted `FYTPUR-20261209.sh` to `[ap:X0TAAY]` on 2026-12-07). Owning deferred sends as durable rows across seal/handover is Docket's seam (`[ap:T10QLX]`), while U06 owns the target-addressing rule it calls.
- **No `socket:[ap:S]` target resolution in `oc_steer`, and prefix loss in `batch.reply_target`:** `engine/seats/address.py:137`, `batch.reply_target:162`, and `oc_desk.target_of:125` all parse `socket:`, but `batch.reply_target` strips the `socket:` prefix before relay (`return route.split(":", 1)[1], None`), and `oc_steer` has zero `socket:` target lookup (`--socket` only places `--record` APs). Bare `[ap:S]` therefore reaches `resolve_conductor` as a program root and fails `no sessions registry rows` instead of finding the worker or falling back to its program's Conductor.
- **Worker replies mint `--sid` instances; Desk allocator offer is an adapter workaround:** `oc_managers.identity_of:342` sets `who["reply"] = f'oc.sh steer "{home}" --sid {sid}'` for every worker, lead seat, helper, and non-Conductor session; `oc_steer.run_inbox:2353` stores that verbatim; `oc_desk.steer_argv:451` emits `--sid <sid> --force`; `oc_steer.resolve_conductor:703` honors explicit `--sid` for non-standing sessions without checking Meta or tenure currency. Separately, `batch._as_offered:654-675` leaves the stored inbox item as `role:allocator` and puts the holder's `[ap:PAGE]` only into the Desk offer copy because `oc_desk.steer_argv:442` refuses `role:`; when steered, `oc_steer.standing_role` still redirects any tenure's page to the current allocator, so that path has no stale-holder delivery failure today — only redundant page-syntax coupling across the Desk seam.
- **Duplicate engine resolvers:** `engine.seats.address.resolve` only resolves standing roles; `Switchboard._resolve` (`scripts/engine/switchboard/__init__.py:750`) separately resolves `conductor:[ap:P]`, `session:<id>` (returning `sid` unchanged when `meta.session(sid)` raises or reads `UNKNOWN`), and `manager`/`role:<r>`; `return_lanes.deliver` bypasses both to call `acting_conductor` directly.

---

## 2. Holder and liveness reading across three backends today

Program Core (`Meta`) already ingests all three backends (`HostClaude`, `ServerOpenCode`, `HostAntigravity`) and
computes 3-backend Conductor status in `rules.conductor_now` / `rules.acting_conductor`. However, multiple downstream
readers still discard Meta's liveness or branch on **`cc-` vs OpenCode**, dropping Antigravity/Neon (`agy-`) sessions.

```mermaid
flowchart TD
    subgraph FEEDS["Three Live Runtime Backends"]
        F_CC["Claude Host (cc-)<br/>HostClaude feed"]
        F_OC["OpenCode Server (ses_)<br/>ServerOpenCode feed"]
        F_AGY["Antigravity / Neon Host (agy-)<br/>HostAntigravity feed"]
        F_WF["Workflowy Registry + Seals<br/>WorkflowyRecords feed"]
    end

    subgraph META["Meta (3-Backend Authority)"]
        M_PROG["Meta.program + _fresh_program<br/>tenures + 3-backend live map + members"]
        M_ACT["rules.acting_conductor -> rules.conductor_now<br/>LIVE / NONE / SEALED / UNKNOWN across cc-, ses_, agy-"]
        M_ST["Meta._state / _agy_state<br/>3-backend per-session state"]
        M_CALL["Meta.calling_session + oc_switchboard._caller<br/>FAULT: reads CC_CONTEXT_EXECUTION_ID and OPENCODE_SESSION_ID only<br/>(omits AGY_CONTEXT_EXECUTION_ID)"]
    end

    subgraph ENG["oc.sh engage + oc.sh view / --running Paths (Cases 3 & 4)"]
        VN["oc_view_now.window_inventory + program_sessions + session_status + program_rows<br/>2-BACKEND ONLY (bare oc.sh view): window.claude + window.sessions (OpenCode)<br/>ZERO antigravity source; Case 4 bare view reads Neon handovers as stuck"]
        RUN["oc_view.run (--running / --json / --records) -> oc_running.collect_running<br/>+ oc_running_accounts.build_running_json (L263: claude if cc- else opencode)<br/>OpenCode /api/session/active first (early error return if down), joins Claude only,<br/>NEVER reads Antigravity/Neon (Case 4 --running route blind to Neon)"]
        E_BUILD["oc_engage.build_card<br/>every = window.claude + window.sessions<br/>Neon Conductors and Neon workers OMITTED from every"]
        E_CARD["oc_engage.conductor_card<br/>1. Gets LIVE from acting_conductor(view)<br/>2. Overwrites status via live_status(window, session=None, sid=agy-...)"]
        E_LIVE["oc_engage.live_status<br/>claude = sid.startswith(cc-)<br/>source = claude if claude else opencode"]
        E_ROOM["oc_engage.Rooms.reading<br/>if cc- else oc_recent_messages (no agy- branch)"]
        F_ZOMBIE["FAULT - Case 3 & Case 4:<br/>engage returns gone ('no longer on the OpenCode server') on LIVE agy- Conductor;<br/>bare view marks Neon handover stuck; --running omits live Neon completely"]
    end

    subgraph SIB["Sibling 2-Backend Splits Discovered in Source"]
        S_RULE["rules.current_conductor (2-backend: claude else on_server)<br/>wrapped by oc_common.current_conductor with inline oc_agy.state shim"]
        S_INBOX["oc_managers._inbox_entry / inbox_conversation<br/>backend = claude if cc- else opencode<br/>(makes oc_steer.run_inbox antigravity branch unreachable)"]
        S_OPT["oc_optimizer.ring_conductor<br/>if backend == claude: run_claude else: run_opencode"]
        S_OBS["observer_recovery._route + conductor_notice.ConductorNotices<br/>only cc- and ses_; ValueError on agy-"]
        S_ACT["allocator_actuation._steer_receipt<br/>claude if cc- else opencode if ses_ else None"]
        S_REG["oc_registry.register<br/>backend = claude if cc- else opencode"]
    end

    F_CC --> M_PROG
    F_OC --> M_PROG
    F_AGY --> M_PROG
    F_WF --> M_PROG
    M_PROG --> M_ACT
    M_PROG --> M_ST

    F_CC --> VN
    F_OC --> VN
    F_CC --> RUN
    F_OC --> RUN
    RUN --> F_ZOMBIE
    VN --> E_BUILD
    M_PROG -->|"view.members"| E_BUILD
    M_ACT -->|"returns LIVE for agy-"| E_CARD
    E_BUILD -->|"session=None for agy-"| E_CARD
    E_CARD --> E_LIVE
    E_CARD --> E_ROOM
    E_LIVE --> F_ZOMBIE
```

**Verified gaps on the liveness surface:**
- **Case 3 (`[ap:HP182G]`, `[ap:2250HK]`):** `oc_engage.conductor_card` (`scripts/oc_engage.py:274-296`) receives `LIVE` from Meta's `acting_conductor(view)`, then discards it by calling `live_status(window, session=None, sid="agy-…")`. Because `oc_view_now.window_inventory` has only `claude` + `opencode`, `every` in `build_card` omits every `agy-` session, and `live_status` (`oc_engage.py:225-232`) splits `claude if sid.startswith("cc-") else "opencode"`. When OpenCode inventory is `ok`, this reports `"gone · no longer on the OpenCode server"`, closing `ask`/`tell`/`offer`, switching `follow-up` to `resume`, and opening `resume` on a live Neon Conductor. When OpenCode inventory is unavailable (`window.source_status["opencode"] != "ok"` or `window is None`), `live_status` reports `"unknown · the OpenCode server did not answer in full"`, closing `ask`, `tell`, `follow-up`, `offer`, and `resume`. In the same file, `Rooms.reading` (`oc_engage.py:189-203`) also falls through to `oc_recent_messages` for `agy-`, and `workers_of` omits Neon workers entirely.
- **Case 4 (`[ap:U3R37B]`, two real entry routes):** (a) Bare `oc.sh view` enters `oc_view_now.run_now` → `window_inventory` / `program_sessions` / `program_rows` (2-backend `claude` + `opencode` only, omitting `agy-`, querying `agy-` IDs in OpenCode SQLite, and selecting `e.conductors[-1]`), marking Neon handovers (`[ap:2250HK]`, `[ap:04SI9L]`) `✋ stuck`. (b) `oc.sh view --running`, `--running --json`, and `--running --records` (`scripts/oc_view.py:1493-1501`) enter `oc_running.collect_running` (`scripts/oc_running.py:315-365`) + `oc_running_accounts.build_running_json` (`scripts/oc_running_accounts.py:221-296`), which call OpenCode `/api/session/active` first (returning `{"error": ...}` early if OpenCode fails), join Claude live states only, never read Antigravity/Neon, and hardcode `"backend": "claude" if sid.startswith("cc-") else "opencode"` at `oc_running_accounts.py:263` (and OpenCode proxy checks for non-`cc-` in `lean_row:215`).
- **Legacy conductor wrapper:** `engine/meta/rules.py:720` (`current_conductor`) checks only `claude` vs OpenCode `on_server`; `oc_common.py:383` (`current_conductor`) patches around it with a direct `oc_agy.state` call, and `oc_steer.py:664` still keeps the pre-Piece-D `_agy_without_meta_feed` shim.
- **Sibling 2-backend splits:** `oc_managers._inbox_entry` & `inbox_conversation` (`L567, 596`), `oc_optimizer.ring_conductor` (`L1510`), `claude_headless/observer_recovery._route` (`L89`) & `conductor_notice.py` (`L192, 214`), `allocator_actuation._steer_receipt` (`L173`), `oc_registry.register` (`L849`), and caller detection in `engine/meta/__init__.py:2709` (`calling_session`) and `oc_switchboard.py:54` (`_caller`) which omit `AGY_CONTEXT_EXECUTION_ID`.

---

## 3. Prompt and printed-command launcher paths today

Inside a materialized runtime snapshot (`/var/lib/opencode-companion/runtime/opencode-companion/<SHA>/`),
`.published-source.json` exists beside `scripts/oc.sh`, so executing `<snapshot>/scripts/oc.sh` **bypasses
`source_entry.sh` and pins `<SHA>` permanently**. The canonical checkout (`/mnt/e/…/opencode-companion/scripts/oc.sh`)
has no `.published-source.json`, so it always re-enters `source_entry.sh` to the latest published `origin/main`.
`published_source.stable_entry("scripts/oc.sh", origin=__file__)` resolves that canonical checkout from any snapshot or
worktree, but most prompt and printed-command writers still embed `HERE / "oc.sh"`, `Path(__file__).with_name("oc.sh")`,
or `REPO / "scripts/oc.sh"`.

```mermaid
flowchart LR
    SNAP["Running script inside published snapshot<br/>/var/lib/opencode-companion/runtime/opencode-companion/SHA/scripts/*.py"]

    subgraph GOOD["Stable Entry (Re-enters Current Published main)"]
        SE["published_source.stable_entry(scripts/oc.sh, origin=__file__)<br/>Used today by: oc_engine.LAUNCHER, oc_engine.unit_text,<br/>oc_optimizer._render_unit (systemd units only)"]
        CANON["Canonical checkout<br/>/mnt/e/.../opencode-companion/scripts/oc.sh<br/>(no .published-source.json -> execs source_entry.sh -> latest origin/main)"]
    end

    subgraph LEAK["Snapshot-Pinned Writers (Embed HERE / __file__ / REPO into Prompts or Printed Commands)"]
        W_OPT["oc_optimizer.py: LAUNCHER (L53), SEAT_SCRIPT (L503),<br/>compose_prompt (L966 Tower [ap:0CNNI8], L1004 clock),<br/>ring_text (L1462), fleet_brief (L1650), _wait_cmd (L1048)"]
        W_BOOM["Boom writers:<br/>oc_view_answer.prepare_answer (L333)<br/>oc_view_research.prepare_research (L514, L668) & trim_research (L1650)<br/>oc_view_find.find_prompt (L565) & wait_on_line (L931)<br/>oc_view_now.wait_on_line (L1427) & oc_view.py (L1487)"]
        W_OTHER["Other prompt / command emitters:<br/>oc_html.open_report (L558, L560, L573)<br/>oc_engine.daily_brief & main (L1712-1729, L1995)<br/>memory/claims._first_message (L567)<br/>oc_launch.rerun_command (L603), oc_quick.relaunch_command (L435)<br/>oc_relay.py (L3008, L4434), oc_allocator_plan.py (L3120)<br/>oc_archive_cut.py (L1046), conductor_bookkeeping.py (L5499, L6718)"]
        PINNED["Pinned snapshot command<br/>/var/lib/opencode-companion/runtime/.../SHA/scripts/oc.sh<br/>(.published-source.json present -> STUCK ON OLD SHA)"]
    end

    subgraph HC["Hardcoded Checkout Literal (Not stable_entry)"]
        ASK_LIT["oc_ask.OC_SH (L108), memory/claims.py (L568)<br/>hardcoded /mnt/e/.../opencode-companion/scripts/oc*.sh"]
    end

    SNAP --> SE --> CANON
    SNAP --> W_OPT --> PINNED
    SNAP --> W_BOOM --> PINNED
    SNAP --> W_OTHER --> PINNED
    ASK_LIT -.-> CANON
```

*(Note: internal same-snapshot child subprocess calls like `subprocess.run(["bash", str(HERE / "oc.sh"), ...])` or
P3 E3.1's `batch.LAUNCHER` passed to `offer_wrapper.py` stay consistent with their parent process's commit; the fault
above is writing a snapshot path into prompts, sockets, messages, or printed commands that outlive the current
invocation.)*

---

## 4. Curated `opc-addressing` beacon inventory

Every symbol below carries `opc-addressing` (either newly beaconed or added alongside its existing topic tag) with
comments describing today's exact behavior at `24ff7a1a`:

| Concern | File | Symbols | Current role / fault |
| --- | --- | --- | --- |
| Standing-role resolver | `scripts/engine/seats/address.py` | `resolve`, `deliver` | Redirects standing roles & tenures via `seats_tenures`; leaves `program:`/`socket:`/sessions unresolved; `deliver` refuses `manager` & non-roles. |
| Standing-seat facade | `scripts/engine/seats/__init__.py` | `Seats` | Engine facade wrapping `address.resolve`/`deliver` and standing duties. |
| Inbox batch routing | `scripts/engine/seats/batch.py` | `reply_target`, `_as_offered`, `_relay_one` | `reply_target` parses legacy `--sid` and strips `socket:` prefix before relay; `_as_offered` puts `[ap:PAGE]` only in the Desk offer copy (stored item keeps `role:allocator`; `oc_steer` still redirects); `_relay_one` forwards `--sid` on relay. |
| Switchboard resolvers | `scripts/engine/switchboard/__init__.py` | `_resolve`, `_wake` | Second engine resolver (`conductor:`, `session:`, `manager`, `role:`); delivers wakes. |
| Return-lane delivery | `scripts/engine/switchboard/return_lanes.py` | `deliver` | Bypasses `_resolve`; resolves current Conductor via fresh `Meta` + `acting_conductor`. |
| Steer CLI | `scripts/oc_steer.py` | `standing_role`, `run_standing`, `resolve_conductor`, `run`, `run_manager`, `run_inbox` | Routes roles vs programs vs `--sid`; explicit `--sid` bypasses Meta; no `socket:` target lookup; prints raw session IDs; `run_inbox` stores `who["reply"]` and its `antigravity` branch is blocked by `_inbox_entry`. |
| Ask CLI | `scripts/oc_ask.py` | `resolve`, `ask` | Case 1: passes `cc-`/`ses_`/`agy-` verbatim; no role/`manager` support; checks `socket_rows` before `current_conductor`. |
| Manager identity & state | `scripts/oc_managers.py` | `identity_of`, `current_target`, `resolve_target`, `render` | `identity_of` mints `--sid` worker replies; `_inbox_entry`/`inbox_conversation` split `cc-` vs `opencode`; `render` prints raw standing session IDs. |
| Desk target & argv | `scripts/oc_desk.py` | `target_of`, `steer_argv` | Parses inbox reply routes; refuses `role:`; appends `--sid … --force` to worker rulings. |
| Local timer | `scripts/oc_timer.py` | `main` | Local `time.sleep` timer bound to caller's shell instance (contrast out-of-repo Case 2 systemd wake & Docket). |
| Meta 3-backend rules | `scripts/engine/meta/rules.py` | `conductor_now`, `acting_conductor`, `current_conductor` | `conductor_now`/`acting_conductor` are 3-backend; legacy `current_conductor` drops `antigravity`. |
| Meta views & caller | `scripts/engine/meta/__init__.py` | `Meta.program`, `_state`, `_agy_state`, `calling_session` | 3-backend views/state; `calling_session` omits `AGY_CONTEXT_EXECUTION_ID`. |
| Legacy CLI conductor | `scripts/oc_common.py` | `current_conductor` | Wraps 2-backend `rules.current_conductor` with an inline `oc_agy.state` shim. |
| Engage liveness | `scripts/oc_engage.py` | `Rooms.reading`, `live_status`, `conductor_card`, `build_card` | Case 3: discards Meta's `LIVE` for `agy-` via 2-backend `window` + `live_status` (`cc-` else `opencode`); `Rooms.reading` & `workers_of` omit `agy-`. |
| NOW window inventory | `scripts/oc_view_now.py` | `program_sessions`, `window_inventory` | 2-backend (`claude` + `opencode`) inventory feeding `oc_engage` and bare `oc.sh view` (NOW). |
| Running view routes | `scripts/oc_running.py`, `scripts/oc_running_accounts.py` | `collect_running`, `session_pool`, `build_running_json` | Case 4 `--running` / `--json` / `--records` route: OpenCode `/api/session/active` early-return, Claude-only join, zero `agy-` read, and hardcoded `claude if cc- else opencode` backend field. |
| Sibling 2-backend splits | `scripts/oc_optimizer.py`, `scripts/claude_headless/observer_recovery.py`, `scripts/claude_headless/conductor_notice.py`, `scripts/allocator_actuation.py`, `scripts/oc_registry.py` | `ring_conductor`, `_route`, `ConductorNotices`, `send_steer`, `register` | Routing, receipt, and registry paths that split `cc-` vs OpenCode and drop or reject `agy-`. |
| Canonical launcher entry | `scripts/published_source.py` | `stable_entry` | One canonical resolver mapping snapshot/worktree files to checkout `scripts/oc.sh`. |
| Snapshot-path writers | `scripts/oc_optimizer.py`, `scripts/oc_view_answer.py`, `scripts/oc_view_research.py`, `scripts/oc_view_find.py`, `scripts/oc_html.py`, `scripts/oc_engine.py`, `scripts/memory/claims.py` | `compose_prompt`, `ring_text`, `fleet_brief`, `prepare_answer`, `prepare_research`, `trim_research`, `find_prompt`, `open_report`, `daily`, `cmd_claims_run` | Primary prompt and command writers embedding `HERE`/`__file__`/`REPO` snapshot paths (plus secondary command printers listed in §3). |
