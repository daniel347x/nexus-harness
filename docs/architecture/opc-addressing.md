# Addressing, 3-backend holder liveness, and launcher paths

**Status:** Current architecture at commit `28dab6a91` (originally promoted from `docs/architecture/opc-addressing-after.md` on `U06-L3`, then reconciled to W2-B/W2-C Mail, W6-Engine-Typed `Room.policy`/`Room.program_sensitivity`, disk-backed `adapters/agy_transcript.py`, `ResolveStatus.LANDED`, and CLI engagement/view readers).
**Beacon tags:** `opc-addressing` and `opc-engage` (§6, CLI program engagement & named CLI view readers — separate from the Manager App View controller in [opc-view.md](opc-view.md)), with `opc-engine`, `opc-program-core`, `opc-seat-lifecycle`, `opc-desk-delivery`, `opc-runtime-code`, `opc-room-api`, `opc-mail`, and `opc-boom` ([diagram](opc-boom.md)).
**Explicit seam (outside U06, never duplicated):** deferred sends as durable rows, obligation carryover across seal/handover (Case 2 `FYTPUR → X0TAAY`), fenced late rulings/deploy versions, and Docket's 3-runtime coverage belong to Docket (`[ap:T10QLX]`, `[ap:3X5TLR]`). Docket calls this engine's unified resolver and Meta liveness layer; no third resolver exists.

---

## 1. Unified engine address resolution

### Five stdlib identity codecs (H19)

Five zero-dependency codecs are the only parsers and formatters for every identity the engine stores, sends or
reads; each exposes a JSON-serializable `grammar_descriptor()` for the App's metadata route (`H20 / H-Surface`).
Nothing else spells an AP handle, a runtime session id, a Manager-Session id, a Desk/Memory id or a logical
address with its own regex.

| Codec | Sole authority for | Exports |
|---|---|---|
| `scripts/anchor_ids.py` | Workflowy / Anchor Point handles | `HANDLE_KINDS` (`ap`, `uuid`, `uuid8`), `Handle`, `parse_handle`, `try_parse_handle`, `ap_core`, `find_ap_citations`, `own_ap`, `grammar_descriptor` |
| `scripts/session_ids.py` | runtime session and execution ids (`cc-`, `agy-`, `ses_`) | `BACKENDS`, `SessionRef`, `parse_session_id` (a bare UUID is refused), host-ingress-only `prefix_claude_host_uuid`, `parse_agy_id`, `parse_agy_prefix`, `parse_input_id`, `backend_of`, `grammar_descriptor` |
| `scripts/engine/seats/address.py` | the eight logical addresses (`program`, `socket`, `role`, `manager`, `dan`, `session`, `turn`, `view`) | `AddressKind`, `Address`, `parse_address`, `format_address`, `grammar_descriptor`, `RESOLVE_REASON_CODES`, `Resolved.reason_code`, `resolve` |
| `scripts/manager_session_ids.py` | Manager-Session ids (`Manager-Session-390-b`) | `ManagerSessionId`, `parse_manager_session`, `extract_from_dock_name`, `import_historical_title`, `grammar_descriptor` |
| `scripts/memory/ids.py` | Desk / Memory ids (`DR`, `CLM`, `DK`, `CW`) | `MEMORY_ID_KINDS`, `parse_id`, `find_ids`, `format_id`, `format_run_id`, calendar-day validation, unbounded `\d{3,}` suffixes, `grammar_descriptor` |

`engine/msg/vocab.py:parse_recipient` and `engine/mark/addresses.py:validate_subject` keep their own error types
(`InvalidRecipient`, `MarkAddressError`) and delegate the grammar to `address.parse_address`, so every producer and
consumer admits exactly the same address spellings.

Every stored or sent target is an **address** (`manager`, `role:<r>`, `program:[ap:P]`, `socket:[ap:S]`, or `session:<id>` with fallback), resolved in **one** engine module (`engine.seats.address.resolve`, backed by `Seats` + `Meta`). Instance IDs and old pages are accepted at the door only as records that resolve visibly to their current holder or Conductor. `Switchboard._resolve`, `oc_steer`, `oc_ask`, `batch`, and `oc_desk` all consume this one resolver.

W1-A's branch adds defaulted `Resolved.holder_state`, `holder_phase`,
`holder_state_at`, `holder_state_source` and `end_reason`. `LIVE` continues to mean
a deliverable or resumable holder, not a running process: a closed Conductor remains
`LIVE` and displays `closed (resumable)`. An ended newest bound tenure yields
`NOT_LIVE`, no target session and its own ended provenance, never an older holder.
Missing lifecycle or silent source evidence is `UNKNOWN`, not idle or live.
Fresh socket absence is answer-only `ended` with `fresh_socket_gone`, never closed.
For sockets, `engine.seats.address._resolve_socket` (`scripts/engine/seats/address.py:558-655`) now distinguishes landed legs: an open leg stays `LIVE` and resumable, while a landed leg redirects an owned socket to its program's open Conductor or returns `ResolveStatus.LANDED` (`session=None`, `:58, :647`) for a standalone/no-redirect socket and is never woken. `LIVE` target selection is not proof that a runtime Send gate will admit the message.

```mermaid
flowchart TD
    subgraph PROD["Producers Emit Reusable Addresses (Never Bare Instance IDs)"]
        M_LINE["oc_managers.render + allocator/inbox line<br/>prints reusable role address (role:allocator, role:inbox) beside holder title<br/>(oc_seat.py fork prompt uses: oc.sh ask allocator)"]
        M_ID["oc_managers.identity_of<br/>stores canonical address in who[reply]: program:[ap:PROG] / socket:[ap:SOCK] / session:SID<br/>(oc_steer._reply_hint formats runnable 'oc.sh steer ...' prose tails; ZERO --sid minted)"]
        ST_OUT["oc_steer.run_standing / run_claude / run_agy / run_opencode<br/>prints reusable address (role:R, program:[ap:P], socket:[ap:S]) alongside delivery receipt"]
        B_OFF["batch._as_offered<br/>passes role:allocator directly to Desk (NO [ap:PAGE] materialization workaround)"]
        B_REP["batch.reply_target<br/>preserves role:, program:, socket: prefixes (legacy program+sid+socket -> socket/session + fallback_program)"]
    end

    subgraph CALLERS["Every Caller Enters One Seam"]
        STEER["oc_steer.run (oc.sh steer)<br/>positional manager/role:primary/role:inbox -> run_manager (policy.py);<br/>non-Manager targets -> Seats.resolve(..., meta, fresh=True) then _enqueue_target.<br/>W2-B: every target commits ONE Mail row (Mail.send; when='now' default, --queue/--when idle = 'idle')<br/>behind Mail.require_live() (exit 75 before the cutover flip); ZERO native send, zero CLI queue loop"]
        ASK["oc_ask.ask -> oc_ask.resolve (oc.sh ask)<br/>--wait-on bypasses resolve (exact receipt sid+mid);<br/>fresh ask uses Seats.resolve(..., meta, fresh=True) then Mail.send(kind='ask', when='now') behind require_live;<br/>answer is Mail.answer(M) or the own-turn boundary, first settlement wins, QA in msg_records;<br/>send_claude/send_agy/send_opencode, ask_dir and ledger_save are retired<br/>(Case 1 CLOSED: raw cc- or session:cc- of retired Allocator-127 redirects visibly)"]
        DESK["oc_desk.target_of -> steer_argv<br/>accepts socket:[ap:S] and offered role:allocator; carries fallback_program<br/>NO --sid --force branch.<br/>W2-B: desk rule/finish commit their Desk rows + msg_messages (kind='ruling') in ONE ('desk','msg') tx;<br/>delivery reads engine.desk.{message_key,delivery_valid,project_delivery_state,mirror_mail};<br/>DeliverySeam, cmd_deliver and desk-wakes/*.sh retired (--when idle opt-in; oc.sh desk wake --at)"]
        SB["Switchboard._resolve + an INJECTED mail.send wake (zero engine.msg import here, Guard 2) + Watches.step;<br/>typed sb_watches owner/target, typed sb_switch after_kind/return_source, typed sb_commitments seat/model pins; _deferred_wakes and the Digest writes retired; sb_unsettled_episodes carries a durable idle-unsettled<br/>escalation (QUIET_GRACE 600 s, +1800 s Conductor notice in ('sb','msg'), +3600 s or absent holder -> Manager)"]
        DOCK["Docket [ap:T10QLX] (EXTERNAL SEAM)<br/>owns durable deferred rows + seal/handover transfer (Case 2)<br/>calls Seats.resolve + Meta at execution time"]
        ROOM["Room.resolve / holder / program (W1-A branch)<br/>oc.sh room: read-only facade over existing owners<br/>uniform coverage, as_of and stale reasons; UNKNOWN exits 5"]
    end

    subgraph ONE["ONE Engine Address Resolver (engine/seats/address.py)"]
        RES["parse_address -> AddressKind (program, socket, role, manager, dan, session, turn, view), zero bare UUIDs; format_address round-trips<br/>Seats.resolve(address, meta=..., fresh=..., index_only=..., fallback_program=...) -> Resolved; every non-LIVE branch carries one closed Resolved.reason_code (RESOLVE_REASON_CODES, 22)<br/>Real ResolveStatus Enum (default UNRESOLVED; LIVE iff session is not None)<br/>1. manager -> role inbox/primary (delivery gated by policy.py)<br/>2. role:R / bare role -> Seats.holder(R)<br/>3. strip session: prefix -> tenure_of(page/session) -> standing holder + .redirect<br/>4. program:[ap:P] / conductor:[ap:P] -> Meta.program(fresh/index_only) acting_conductor (3 backends, newest only)<br/>5. socket:[ap:S] -> Meta.socket(fresh/index_only, fresh overlaid onto indexed rows so ended/tombstoned B never revives A):<br/>any silent backend -> UNKNOWN (subset never routes to potentially superseded A); conflicting programs -> CONFLICT from the structured problem['code'] == 'conflicting_programs' (zero English-prose match);<br/>newest session ONLY -> LIVE / UNKNOWN / ended fallback to program Conductor<br/>6. session:ID / bare id -> Meta.session(fresh/index_only): socket set -> delegate to Step 5;<br/>program set + unreadable registry/UNKNOWN -> UNKNOWN (never falls through to LIVE sid);<br/>Conductor (current or retired) -> Step 4 canonicalized to program:[ap:P];<br/>socketless non-Conductor ended -> program Conductor (or fallback_program); live standalone -> session:ID"]
    end

    subgraph DEL["Policy Gate & the Mail Custody Edge"]
        POL["engine/seats/policy.py (config/delivery.toml)<br/>gates manager ingress (at once / batch / log only)"]
        MAILC["engine.msg.Mail + MailWorker<br/>one durable msg_messages row per send, require_live (exit 75 pre-flip)<br/>MailWorker is the only native sender; Door.send_prepared / Door.look"]
        DOOR["engine/door.py (send_prepared / look / receipt)<br/>+ runtime gates (claude_gate, agy_gate, OpenCode)<br/>3-backend exact receipts & handover re-delivery.<br/>W2-C: Door.send survives ONLY for the retained sb: wake act (actions.py:161, settled by Switchboard.settle);<br/>Door.settle, guard=, Seats.deliver and address.deliver/elsewhere are deleted<br/>engine_once carries typed owner_module / intent_kind / target_key (Step 8 trigger)"]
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
    ROOM --> RES

    RES -->|"manager ingress"| POL --> MAILC
    RES -->|"role / program / socket / live session"| MAILC
    MAILC --> DOOR
```

### W2-B batch reply separation & live-producer Mail cutover (fail-closed until W2-C)

```mermaid
flowchart LR
    MGR["Manager Batch Reply<br/>room batch settle / batch._settle<br/>(atomic offer_wrapper.py exit.json)"]
    TX_ENQ["ONE Store.write(('seats','msg')) tx<br/>OUTBOX_WRITES + injected mail.send(..., tx=tx)"]
    SBR["seats_batch_replies<br/>(batch_id, item_id) + idx(message_id)<br/>reply_state='answered_enqueued'"]
    ITEM_A["seats_items[n]<br/>state='answered' (exits queue.OPEN forever)"]
    ITEM_U["seats_items[n] (unanswered, message_id IS NULL)<br/>unanswered_asked += 1 (held=0)<br/>cap MAX_UNANSWERED_REASKS=3 → stalled_unanswered<br/>(queue.RETAIN_UNTIL_CLEARED until dismiss/requeue)"]
    MSG["msg_messages (M)<br/>key=batch:B:item:n:hash · program=[ap:P]<br/>(W2-A 30d body / 90d row retention)"]
    MW["MailWorker + Mail.step (5 s)"]
    LIVE["LIVE / SEND_BUSY retry<br/>or LANDED program→Conductor<br/>or pending(waiting_for='no_live_holder')"]
    RET["Standalone NOT_LIVE → Mail.settle<br/>extra_modules=('seats',), mirror_fn=batch.on_mail_returned<br/>1 ('msg','seats') tx: returned + delivery_returned<br/>+ 1 notice (inline answer + room mail M --body within 30d)"]
    MGR -->|"parsed answer line"| TX_ENQ
    MGR -->|"genuinely no answer line"| ITEM_U
    TX_ENQ --> SBR & ITEM_A & MSG
    MSG --> MW
    MW -->|"program-owned or live"| LIVE
    MW -->|"standalone landed"| RET
```

Every live producer now commits one message row in the same transaction as its own state; `MailWorker` is the only native sender, and the cutover row `msg_counters.cutover_state` keeps every migrated sender fail-closed (`exit 75`) until W2-C flips it. A Manager's batch reply and its item's answer are separated: an answer line enqueues once (never a second batch), a genuinely answerless reply counts once toward `MAX_UNANSWERED_REASKS` and then stalls for a human.

---

## 2. Three-backend holder, liveness and Room reader boundary

Program Core (`Meta`) is the **sole** lifecycle and holder authority across Claude (`cc-`), OpenCode (`ses_`), and Antigravity/Neon (`agy-`), and `Room` (`engine.room.Room`, opened through `oc_meta.open_room()` / `oc_meta.room_holder()`) is the single read facade behind the CLI and host session/program/turn readers. `oc_freeze.live_sessions` is strictly `Room`-backed: sessions, assessments, coverage and the holder come from `Room` plus `oc_meta._room_typed_coverage`, the `CF-20` durability cut-holds (including `incident_unpersisted`) apply before any ended/gone verdict, and it makes zero private `oc_claude`/`oc_agy`/`oc_client.oc_running_shells` calls. `Meta` reads standing role names from the configured TOML via stdlib `tomllib` at import and inspects attached `Seats` declarations dynamically in `Meta._holds` without importing `Seats` (H02). The legacy `engine.meta.rules.current_conductor` and `oc_common.current_conductor` shims have zero remaining production callers and stay in place strictly for deferred P6 deletion under the restart-first gate.

```mermaid
flowchart TD
    subgraph FEEDS["Three Live Runtime Backends + Records"]
        F_CC["Claude Host (cc-)"]
        F_OC["OpenCode Server (ses_)"]
        F_AGY["Antigravity / Neon Host (agy-)<br/>respects forgotten tombstones (fd5a15d3)"]
        F_WF["Workflowy Registry + Seals"]
    end

    subgraph META["Program Core / Meta + Room Facade (Sole 3-Backend Authority)"]
        M_PROG["Meta.program / Meta.socket / Meta.session (*, fresh=False, index_only=False)<br/>H02 dynamic TOML roles (stdlib tomllib, zero Seats import);<br/>fresh=True overlays native reads on indexed rows; index_only=True is strict SQLite-only;<br/>durable meta_program_truth overlays the program row, meta_leg_landings the leg"]
        M_ACT["rules.acting_conductor -> rules.conductor_now<br/>LIVE / NOT_LIVE / SEALED / NO_ROW / UNKNOWN<br/>(deferred P6 current_conductor shims have zero production callers)"]
        M_ST["card/1 session_card.phase -> rules.session_state<br/>closed is resumable (never running), ended is not, silent or missing card is UNKNOWN"]
        M_ROOM["Room (scripts/engine/room.py) via oc_meta.open_room / room_holder<br/>paged sessions(provider=, prefix=) with typed model/provider/agent<br/>program / socket / tenures / holder / session<br/>+ policy(P) over prog_records(program_config), program_sensitivity over meta_program_truth,<br/>leg over meta_leg_landings, and active_conductor_blocker(P, caller);<br/>uniform typed coverage, as_of, stale reasons & one-way Room.turns (+tool_states) -> conversation"]
    end

    subgraph READERS["Room-Backed CLI & Host Readers (P1–P4; Native Supplements by Exact SID)"]
        HOST["P1 Host & Fork Currency:<br/>observer_recovery.resolve_current_conductor (cold stdlib off-loop) · ConductorNotices.prepare<br/>oc_seat (conductor_of, start_conductor_fork, return forks) · oc_manager_fork · oc_meta.compare"]
        VN["P2 Engagement, NOW, Running & Preflight:<br/>oc_engage · oc_view_now · oc_preflight · oc_doorbells<br/>NOW preserves known Room status across optional metadata failures; Room unknown projects as null<br/>oc_running.collect_running: fully paged Room.sessions(running=True)<br/>incomplete pages or cyclic cursors remain UNKNOWN<br/>typed model/provider/agent/account; exact Room parents for ownership only<br/>switchboard admission._running shares the Room-only running envelope"]
        P3["P3 Boom, Peek, Search & Telemetry Selection:<br/>oc_meta · oc_peek --sid (Room.session + literal-prefix Room.sessions)<br/>oc_search · oc_telemetry · oc_view_run · oc_view_sources<br/>stallwatch/wake.sh: Room.sessions(provider=openai) + Room.turns(tool_states)<br/>(rich peek copies stay on oc_claude_view.conversation — never recursive into Room)"]
        P4["P4 Seal, Freeze, Launch, Turn, Standing, Managers, Sessions, Optimizer & Relay:<br/>oc_seal.quiescence · oc_freeze.live_sessions (Room + assessment only; zero private 3-runtime calls) · oc_launch.self_resume_predecessor (5c6a11a8 intact)<br/>seat_turn._room_turn/read_state (TurnEnd untouched) · oc_standing.read_session · oc_strands.busy_sessions<br/>oc_managers (read_conversations, caller_identity; read_standing stays on W1-C Seats.health)<br/>oc_sessions · oc_optimizer.program_facts/_records (Room.policy) · oc_relay (find_session + Neon multi-candidate receipts)"]
    end

    F_CC --> M_PROG
    F_OC --> M_PROG
    F_AGY --> M_PROG
    F_WF --> M_PROG
    M_PROG --> M_ACT
    M_PROG --> M_ST
    M_ACT --> M_ROOM
    M_ST --> M_ROOM

    M_ROOM --> HOST
    M_ROOM --> VN
    M_ROOM --> P3
    M_ROOM --> P4
```

W1-F3 moves program policy and the launch blocker behind the same facade; W6-Engine-Typed makes the typed
`prog_records(kind='program_config')` row the policy authority. `Room.policy(P, fresh=,
index_only=)` reads that row alone — zero live Workflowy HTTP in every mode — and fails closed (`not_indexed`
before `prog_meta['engine_typed_migrated_at']`, `stage_config_missing` when the migrated store has no config row);
`oc_policy` and `oc_records_check --sync-mirrors` write only the one-way StageConfiguration pointer or root
`policy` island. Nothing falls back to a root stub or a historical seed, and `lines_cap` stays on
`Room.allocator(P)`. `Room.active_conductor_blocker(P,
caller_session)` is the one launch predicate (7 rules over 36 cells; retired tenures drain, unknown coverage fails
closed), replacing `oc_preflight`'s private `oc_agy.state`/`socket_occupied`/`oc_claude.status` busy probes and
`oc_launch`'s `agy_busy_rows`/`claude_busy_rows`/`stopped_background_warning`. Groups 1–7 read policy through
`Room.policy`; `oc_running` deletes `read_running_roots` and verifies through context-free `verify_running_roots`;
`oc_optimizer.running_programs` reads SQLite directly in-process.

`Room.open` uses `Store.reader()` without migration or a write transaction.
Index-only program resolution also reads the local seal ledger, never Workflowy,
runtime IPC or History, so a sealed program has no live holder and a local reopen
is visible immediately. `oc.sh room --fresh` refreshes source-backed questions;
the strictly indexed `sessions`, `tenures` and `changes` verbs reject it with
`invalid_argument` and exit 2 rather than silently serving stale rows.
`Room.program`, `sessions`, `tenures`, `socket` and `turns` default to 20 rows and
accept larger explicit limits with cursors; CLI readers drain every cursor page
and preserve all page envelopes so degraded coverage or `incomplete` floors are
never masked. `Room.changes` follows event IDs with default 100 and a retention
`reset` flag. Turns use only the existing three-runtime `oc_claude_view.conversation` router in one direction (`Room.turns -> conversation`, never recursive); unreadable copies produce `copy_unavailable`, not an empty transcript, and full bodies require `--body`. Note two cross-layer reverse imports inside `scripts/engine/room.py`: `Room.turns` delegates to `oc_claude_view.conversation`, and `_read_permanent_questions` (`room.py:538`) dynamically imports `oc_view_cache.ROOT` to read `questions/*.json` directly from disk. Lossless complete-copy readers (`oc_view.history`, `oc_view_reports.report_messages`, `oc_view_story._native_messages`, `oc_view_now.newest_messages`, `oc_peek.run`, `oc_search.messages`/`claude_rows`) keep their existing owners; note two distinctions often misgrouped here:
- `oc_view_answer.read_conversation` (`oc_view_answer.py:494-506`) is its own three-branch prefix dispatcher (`is_agy_handle -> oc_claude_view.agy_messages`, `is_claude_handle -> oc_claude_view.messages`, else `oc_client.oc_messages`) that **bypasses `oc_claude_view.conversation`** and therefore has no History/full-original fallback (Neon errors become `AnswerError("unavailable: ...")`).
- `oc_engage.Rooms.reading` (`oc_engage.py:223-251`) is **not** a conversation reader: it measures context room (indexed `Room.session(sid)` for Claude/Neon; `oc_client.oc_recent_messages` for OpenCode).
`oc_managers.read_standing` (W1-C single `Seats.health` evaluator), `oc_posture`'s H2.6 Neon quota meter, `oc_launch.earlier_conductor`'s `5c6a11a8` no-input-death predicates, and specialized maintenance owners (`oc_seal_status.sealed_now`, `oc_pause`, `oc_registry`, `oc_unbog`, `oc_uncaptured`, plus untouched legacy shims `oc_inbox_agent` / `oc_allocator_agent`) keep their existing owners.
The existing `oc.sh` auto-dispatch discovers `oc_room.py`; no launcher change is needed.
K1's `operator_force_closed` card latch reads `ended` / `force_closed`, never a
resumable holder until explicit operator reopen clears it. Manager App (`transcription-pane`)
migration and P6 deletion of the two unused `current_conductor` shims remain separate units;
branch commits are not live until integrated to `origin/main` and loaded by their resident owners.

---

## 3. Canonical launcher path in every prompt and printed command

Every script that writes a reusable command into a prompt, socket, message, or terminal output resolves `scripts/oc.sh` and `scripts/oc_seat.sh` through `published_source.stable_entry(..., origin=__file__)`. Internal same-snapshot subprocess calls keep `HERE` for within-invocation code consistency. A static regression test guards against new snapshot-path leaks. Two content-root constants remain literal checkout paths compiled into code (outside the printed-command guard): `oc_view_cache.SCRATCH` (`scripts/oc_view_cache.py:31`) and `oc_view_find.SCRATCH` (`scripts/oc_view_find.py:54`).

```mermaid
flowchart LR
    SNAP["Running script inside published snapshot<br/>/var/lib/opencode-companion/runtime/opencode-companion/SHA/scripts/*.py"]

    subgraph REUSE["Reusable Prompts, Sockets & Printed Commands"]
        W_ALL["oc_optimizer (compose_prompt, ring_text, fleet_brief, _wait_cmd)<br/>oc_engine (daily_brief incl. 95a5d8ae systemd path, main wait)<br/>Boom (oc_view_answer, oc_view_research, oc_view_find, oc_view_now, oc_view)<br/>oc_html.open_report, memory/claims._first_message,<br/>oc_launch, oc_quick, oc_relay, oc_allocator_plan, oc_archive_cut,<br/>conductor_bookkeeping, oc_ask.OC_SH / OC_ASK"]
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

## 4. Deletion-test summary (what U06 removed instead of layering)

| Removed / collapsed | Replaced by |
| --- | --- |
| `oc_engage.live_status` 2-backend (`cc-` else `opencode`) split + `Rooms.reading` 2-backend split | Meta `acting_conductor` liveness + `Rooms.reading` still branches two ways (`backend_of(sid) in ("claude", "antigravity")` -> indexed `Room.session` vs OpenCode -> `oc_recent_messages`, `oc_engage.py:225-249`) |
| `oc_view_now` 2-backend `Window` / `session_status` / `program_sessions` / `program_rows`, plus `oc_running.collect_running` OpenCode-early-return / Claude-only join & `oc_running_accounts.build_running_json` `cc-` else `opencode` | 3-backend `Window` (`opencode`, `claude`, `antigravity`) + 3-backend `collect_running` / `build_running_json` surviving OpenCode outage for live Neon/Claude |
| `Switchboard._resolve`'s duplicate resolver & `except Exception: return sid` | Single `engine.seats.address.resolve(..., meta=...)` |
| `engine.meta.rules.current_conductor` 2-backend body & `oc_common.current_conductor` `agy-` shim | Meta `acting_conductor` across all 3 backends |
| `oc_steer._agy_without_meta_feed` (pre-Piece-D shim) | Meta's live `HostAntigravity` feed |
| `oc_ask.resolve`'s raw-id bypass & `socket_rows`-before-`current_conductor` ordering | Unified `address.resolve` (same semantics as `oc_steer`) |
| `oc_managers.identity_of`'s `--sid` worker reply minting, `oc_desk.steer_argv`'s `--sid --force`, `batch.reply_target`'s `socket:` stripping, `batch._as_offered`'s `[ap:PAGE]` workaround | `socket:[ap:S]` replies + `role:allocator` pass-through to Desk |
| 6 sibling 2-backend splits (`oc_managers._inbox_entry`, `oc_optimizer.ring_conductor`, `observer_recovery._route`/`ConductorNotices`, `allocator_actuation._steer_receipt`, `oc_registry.register`, `meta.calling_session`/`oc_switchboard._caller`) | `rules.backend_of` 3-backend dispatch + `AGY_CONTEXT_EXECUTION_ID` |
| Snapshot-pinned `HERE`/`__file__`/`REPO` paths in 15 prompt/command writers + hardcoded checkout literals | `published_source.stable_entry(..., origin=__file__)` + static guard test |
| **Proposed `oc_seat` dispatch `{handle, revision}` check (CUT under deletion test)** | **Not built.** Scraping free-form prose `{handle, revision}` + Workflowy reads on every seat start adds fragile parsing and launch latency over live `node.read`, "that text wins", and Docket's typed revisions. |
| `oc_view_now.newest_messages` `return []` Antigravity stub & `program_detail` busy-worker bare `except: newest = ""` (U06-L5) | `oc_claude_view.agy_messages` (backward-paged `oc_agy.events_tail_until`) + explicit `latestError` / `· messages unavailable` |
| `oc_view_answer.read_conversation` hard `AnswerError("unavailable")` Antigravity stub & `oc_view_run._members_now` 2-backend split (U06-L5) | `oc_claude_view.agy_messages` (wrapping real errors) & 3-backend `oc_agy.select` + `_agy_card_status` |
| 2-backend (`cc-` else OpenCode) message routing in `oc_claude_view.conversation`, `oc_view_story._native_messages` / `_round_lead_in`, `oc_view.history` / `run_selected` (`rc=0` on failed `--sid`), `oc_view_reports.report_messages`, `oc_peek._after_steer`, and `oc_search.messages` (U06-L5) | Shared `oc_agy` + `oc_claude_view` stored `events` v2 adapter (`antigravity:` History keying, lazy `tool_step`, honest non-zero `--sid` errors); `oc_common.resolve_session_id` refusal kept for OpenCode-only callers |
| `oc_agy.info` silent `(SeatError, OSError)` swallow on `--tail > 0` (U06-L5) | `turn_reply` + backward-paged `events_tail_until` wake-up/fallback with explicit `(tail unavailable: <reason>)` |
| W2-B's queue, ledger and delivery owners: `DeliverySeam` (+ `engine/desk/delivery.py`), `oc_desk.cmd_deliver`, `Desk.resolve_legacy_delivery`, `oc_steer.claude_queue`/`agy_queue`/`dispatch_hook`/`resolve_conductor`, `oc_ask.ask_dir`/`ledger_save`/`send_claude`/`send_agy`/`send_opencode`/`busy_refusal`, `Switchboard._deferred_wakes`, the `Digest` writers, `oc_switchboard._claims_authority`, `doorbells/*.json`, `desk-wakes/*.sh`, `seats.batch._held_until`/`relay_retry_at`/`_relay_one`, `oc_inbox_agent.relay_send`, `oc_strands.Ledger`/`OpenCode.send`; **W2-C then deletes the A4 remainder** (`Seats.deliver`, `address.deliver`, `address.elsewhere`, the four-file `OnceCancelled`/`guard=` chain, `Door.settle`, `sb_digest` SQL, `engine/desk/migrate.py`) | one durable `msg_messages` row per send (`Mail.send` behind `Mail.require_live()`), `MailWorker` as the only native sender, `sb_watches` for doorbell waits and Switchboard wakes, `engine.desk.mirror_mail` + `batch.on_mail_returned` for the Desk and Seats mirrors, `msg_records` for a question's Q&A, and the 7-pair `OUTBOX_WRITES` outbox — fail-closed behind `msg_counters.cutover_state` until the W2-C atomic flip to `(1,'live')` |

---

## 5. Where a live Neon session is still missed or not reached (ground truth at `28dab6a91`)

One resolver (`engine.seats.address.resolve`) and one liveness authority (Meta) serve every sender and program-level reader; W2-B/W2-C retired `claude_queue`/`agy_queue` onto `Mail`/`MailWorker`; and the host's retired `events`/`tool_step` RPCs were replaced by the pure on-disk Neon adapter `scripts/adapters/agy_transcript.py` (`read_session`, `tool_step`, `read_synthetic_steps`), called by `oc_agy.py:257-281` and `oc_claude_view.py:846-849` (zero `agy_reads.events_page`/`tool_step_read` remain at `28dab6a91`). Two classes of gaps remain at `28dab6a91`: smaller 2-backend lookup/parentage/cache/caller-identity splits, and the omitted-Stop turn-state defect. Qualified parked background waits are supported by the current send path. This section records today's behavior; it is not a target design.

```mermaid
flowchart LR
    subgraph FOUND["Finds the live holder through Meta / address.resolve"]
        ENG["oc.sh engage: conductor_card, build_card (see §6)"]
        NOW["oc.sh view (NOW): window_inventory, program_rows"]
        RUNNING["oc.sh view --running: collect_running"]
        SENDERS["steer, ask, Desk rulings, Switchboard wakes: address resolved at delivery"]
        HOLD["Held sends (W2-B/W2-C): Mail.send(when='idle') -> MailWorker<br/>re-resolves logical address at delivery (claude_queue &amp; agy_queue retired)"]
    end

    subgraph SHIPPED_READERS["3-backend conversation &amp; turn readers (on-disk adapters/agy_transcript.py + Claude JSONL + opencode.db)"]
        PEEK["oc.sh peek (incl. --wait-steer): reads agy- via oc_claude_view / adapters.agy_transcript;<br/>oc_common.resolve_session_id intentionally keeps its OpenCode-only agy- safety refusal"]
        SEARCH["oc.sh search: reads antigravity: History keys via oc_agy / oc_claude_view"]
        BOOM["boom readers: oc_view_now.newest_messages, oc_view_story, oc_view.history, oc_view_reports,<br/>oc_view_answer.read_conversation (3-prefix bypass, no History fallback), oc_view_run._members_now"]
        TEL["oc_telemetry context growth &amp; oc_agy.info --tail (turn_reply + events_tail_until -> agy_transcript)"]
    end

    subgraph REMAINING["Remaining 2-backend lookup, parentage, cache &amp; caller-identity splits at 28dab6a91"]
        PARENT["Parentage &amp; seat lookup: oc_common.children_of (cc- only, misses Neon workers' parent_seat);<br/>oc_seat.cmd_fork &amp; fork_claude --parent-seat, quick_result, own_session_id, --then-start; oc_doorbells:714 target"]
        CACHE["Telemetry cache &amp; formatting: oc_telemetry.cache_sources / cache_source_removed (OpenCode &amp; Claude only);<br/>short_sid truncates agy- to 7 hex"]
        CALLER["Caller-identity env splits (omit AGY_CONTEXT_EXECUTION_ID):<br/>oc_view_run.py:588-594,623,1421-1423 &amp; oc_view_find.py:1024-1031 (consequence: Neon asker -> unknown -> DAN_ASKERS -> stored as Dan!);<br/>oc_session, oc_tripwire (oc_managers.py:335-336 now has all 3 keys)"]
        RELAY["Tracked relay/bookkeeping &amp; profiler follow-ups: oc_relay, conductor_bookkeeping (_latest_input, _handoff_native_evidence), claude_headless/observations.py"]
    end

    subgraph ADMISSION["Target selection, lifecycle, occupancy and Send admission are separate"]
        SELECT["address._resolve_socket (address.py:558-655): open leg -> LIVE;<br/>landed leg -> redirects owned socket to open Conductor or returns LANDED (session=None)"]
        BG["Qualified Neon parked wait after Stop(fullyIdle=False): own_turn=idle;<br/>NEON_BG_PROMPT_SUPPORTED = True; consumed inputs + bg work can admit via may_send;<br/>wake/retry/readiness/currency gates still apply; multi-RPC preserves running tasks"]
        SEPARATE["Lifecycle can be waiting and socket writer exclusion remains occupied;<br/>neither implies Send refusal"]
        OMIT["Omitted Stop: completed planner/PostInvocation alone leaves own_turn=running;<br/>may_send refuses own_turn; a final reply without Stop can mark unknown, not idle"]
    end

    META["Meta (sole 3-backend holder and liveness authority) + address.resolve"] --> FOUND
    DISKADAP["On-disk adapters: scripts/adapters/agy_transcript.py + Claude JSONL + opencode.db<br/>(+ host agy_reads.turn_reply_page reading transcript_full.jsonl directly)"] --> SHIPPED_READERS
    META --> SELECT
    HOLD -->|"idle-turn admission check"| BG
    BG --> SEPARATE
    HOLD -->|"no Stop idle witness"| OMIT
```

| Surface | At `28dab6a91` | Owner of what remains |
| --- | --- | --- |
| `engage`, NOW view, `view --running` | Meta/Room 3-backend reading; Neon-only programs listed | none (see §6 for `oc_engage` fresh/indexed mix & uncaught `company_facing`) |
| Sends and held sends across a handover | W2-B/W2-C retired `claude_queue`/`agy_queue`: a held send is one `Mail.send(when='idle')` row and `MailWorker` performs the native send and its retry, re-resolving the address at delivery | none |
| `peek`, `search`, boom message readers, telemetry context growth, `seat info` turns | 3-backend via `scripts/adapters/agy_transcript.py` (`oc_agy.py:257-281`, `oc_claude_view.py:846-849`) + `agy_reads.turn_reply_page`; host `events`/`tool_step` RPCs are deleted; `oc_common.resolve_session_id` intentionally keeps its OpenCode-only `agy-` safety refusal | `oc_view_answer.read_conversation` bypasses `oc_claude_view.conversation` (no History fallback) |
| A held send to a Neon holder in a background wait | qualified idle-turn waits admit through `may_send` with `NEON_BG_PROMPT_SUPPORTED = True`, consumed inputs and background work, even while an RPC keeps the episode open; wake/retry/readiness/currency still gate admission | current multi-RPC send path and CF-32 reply bounds; see `opc-session-lifecycle.md`, *Send admission* |
| A completed model turn whose Stop hook was omitted | own turn stays running after planner completion / `PostInvocation`, so `may_send` refuses `own_turn`; a later final reply without Stop may mark unknown, never idle | `Runtime.hook` remains the only hook that sets own-turn idle; no secondary completion transition exists |
| A socket's newest session has a landed Result | `address._resolve_socket` (`address.py:558-655`) redirects owned landed sockets to the program's open Conductor or returns `ResolveStatus.LANDED` (`session=None`); an open leg stays `LIVE` | runtime and caller delivery gates remain separate |
| Remaining 2-backend lookup, parentage, cache & caller-identity splits (`oc_common.children_of`, `oc_telemetry.cache_sources` / `cache_source_removed` / `short_sid`, `oc_seat.cmd_fork` / `fork_claude` / `quick_result` / `own_session_id` / `--then-start`, `oc_doorbells:714`, `AGY_CONTEXT_EXECUTION_ID` omitted in `oc_view_run.py:588-594,623,1421-1423` / `oc_view_find.py:1024-1031` / `oc_session` / `oc_tripwire`) | two-backend (`cc-` / OpenCode only); omitting `AGY_CONTEXT_EXECUTION_ID` in Boom makes Neon askers `unknown`, which `DAN_ASKERS` counts as Dan (`oc_view_cache.py:170`) | `oc_managers.py:335-336` already reads all 3 keys; remaining sites tracked under Unit 9 |
| `oc_relay` (`find_session`, `first_input_witness`) | 3-backend Room + Neon durable multi-candidate receipts | other relay/bookkeeping/profiler sites stay tracked separately |
| Out-of-E4 bookkeeping & profiler sites (`conductor_bookkeeping`, `claude_headless/observations.py`) | two-backend | explicitly tracked follow-ups |
| A new prefix split elsewhere | H19's C23 static guards in `scripts/test_engine_guards.py` forbid a local AP, session, Manager-Session or Desk/Memory id regex in every H19-migrated file and `prefix_claude_host_uuid` outside `scripts/claude_headless/` | unguarded outside H19-migrated files |

---

## 6. CLI program engagement (`opc-engage`) and named CLI view readers

**Scope boundary:** this section covers the **CLI** view and engagement readers (`scripts/oc_engage.py`, `scripts/oc_view.py:load_program`/`program_records`, `scripts/oc_view_now.py:window_inventory`). It is NOT the Manager App's NEXUS View page (`opc-view` / [opc-view.md](opc-view.md)). `oc_engage` owns **no store, writer, lock, poll, or cache** and has zero Python module importers (invoked only via `oc.sh engage` by humans/agents/forks).

```mermaid
flowchart LR
    subgraph CLI_VIEW["Named CLI View Readers (Separate from App View opc-view.md)"]
        ENG["oc.sh engage (scripts/oc_engage.py)<br/>main() -> read_program() -> inventory() -> build_card()<br/>Pure projections: state_of() + moves_of() (9 moves)<br/>Zero own store/writer/lock/cache"]
        VIEW["oc.sh view [ap:PROG] (scripts/oc_view.py)<br/>load_program(:1190-1362): live node.read + children + ledger regex + newest_tagged<br/>program_records(:799-867): seed.skyview, newest sessions[] Briefs, Room stage_config_handle,<br/>note YAML quick_state (even when Room answered), silent Room policy swallow<br/>read_program_records_bounded(:1048-1054): throwaway python -c 15 s subprocess"]
        NOW["oc.sh view (NOW) (scripts/oc_view_now.py)<br/>window_inventory(:740-746): Room cohorts + direct opencode.db (?mode=ro 2 s, HTTP fallback)<br/>Nulls window.room['room'] when self-opened (unowned handle convention)"]
    end

    subgraph SOURCES["Upstream Sources Read by oc_engage (Mixed Fresh + Indexed!)"]
        WF["Workflowy cache-only scry (read_root -> parse_root YAML)<br/>+ fallback wf.read_note on seal pointer (sealed_now)"]
        RM_IDX["Room (index_only=True):<br/>Room.program + Room.policy (SILENTLY swallowed -> note fallback!)<br/>Room.tenures (fail-closed + rows_error)<br/>Room.card / owed(actor=dan) / reports (CardsNotMigrated escapes)<br/>Room.decisions(open_only) / decision(id) · Room.session (Claude/Neon context &amp; drift)"]
        RM_FRESH["Room (fresh=True, index_only=False):<br/>main(:944-955) paged room.program(ap, sessions=True, fresh=True)<br/>Live host/RPC overlay mixed with index_only reads for same program"]
        OC_MSG["oc_client.oc_recent_messages (OpenCode context room only)"]
        BOOM_Q["oc_view_cache.Cache(uuid).questions(limit=5) (swallowed -> asked_error)"]
        SENS["oc_view_research.company_facing(ap, uuid)<br/>UNCAUGHT in main(:733,:956-957): SensitivityUnreadableError crashes whole CLI!"]
    end

    ENG --> WF & RM_IDX & RM_FRESH & OC_MSG & BOOM_Q & SENS
    ENG --> NOW
    VIEW --> WF & RM_IDX
    NOW --> RM_IDX
```

- **State precedence (`oc_engage.state_of`, `:478-513`):** archived root → sealed → quick state (`quick_state` YAML) → open formal Room decision or Dan-owned open typed Owed (`owed_question`, never root-prose fallback) → Conductor status (`running`/`attention`/`unknown`/`closed resumable`/`no live conductor`).
- **Nine-move policy table (`oc_engage.moves_of`, `:516-633`, rank `MOVES` `:76`):** `read · ask · boom · tell · follow-up · offer · resume · reopen · new`. Prints `[ap:PROG]` only while the Conductor is live and root unarchived, else session ID (`:526`); `tell`/`offer` require a live Conductor; `resume` requires no live Conductor and suggests `model`/`variant` from the newest tenure row (`:408-410`) or placeholders (`:536-537`); `reopen` requires sealed + live root.
- **Honest gaps in `oc_engage.py`:** (1) mixes `index_only=True` (`read_program`, `_room_tenures`, `Rooms.reading`) with `fresh=True` (`main:944-955`) for the same program; (2) `read_program` (`:171-172`) silently swallows `Room.program`/`Room.policy` failures to `{}` (falling back to note `kind` and silently losing `policy.job`); (3) `build_card` (`:733`) calls `company_facing()` with no `try`, so `SensitivityUnreadableError` aborts the entire `oc.sh engage` run instead of marking one program unknown; (4) `_worker_status` (`:292-300`) reaches into `window.room["room"]`, which `oc_view_now.window_inventory` (`:740-746`) nulls when self-opened.

Sources: `scripts/anchor_ids.py:HANDLE_KINDS,Handle,parse_handle,try_parse_handle,ap_core,find_ap_citations,grammar_descriptor`;
`scripts/session_ids.py:BACKENDS,SessionRef,parse_session_id,prefix_claude_host_uuid,parse_agy_id,parse_agy_prefix,parse_input_id,backend_of,grammar_descriptor`;
`scripts/manager_session_ids.py:ManagerSessionId,parse_manager_session,extract_from_dock_name,import_historical_title,grammar_descriptor`;
`scripts/memory/ids.py:MEMORY_ID_KINDS,parse_id,find_ids,format_id,format_run_id,grammar_descriptor`;
`scripts/engine/seats/address.py:AddressKind,Address,parse_address,format_address,grammar_descriptor,RESOLVE_REASON_CODES,resolve`;
`scripts/engine/msg/vocab.py:parse_recipient`; `scripts/engine/mark/addresses.py:validate_subject`;
`scripts/engine/room.py`; `scripts/engine/meta/__init__.py`; `scripts/oc_meta.py`;
`scripts/claude_headless/observer_recovery.py`; `scripts/claude_headless/conductor_notice.py`;
`scripts/oc_engage.py:conductor_card,build_card`; `scripts/oc_view_now.py:window_inventory,program_sessions,agy_inventory,program_rows,newest_messages`;
`scripts/oc_running.py:collect_running`; `scripts/oc_preflight.py`; `scripts/oc_steer.py:run,run_manager,run_note,_enqueue_target` (`agy_queue`/`claude_queue` retired onto `Mail`/`MailWorker` by W2-B);
`scripts/seat_turn.py:_room_turn,read_state,follow`; `scripts/oc_standing.py:read_session`;
`scripts/oc_agy.py:events_tail_until,turn_reply,info`; `scripts/oc_claude_view.py:conversation,agy_messages`;
`scripts/oc_common.py:resolve_session_id,children_of`; `scripts/oc_peek.py:select_sessions,_after_steer`;
`scripts/oc_search.py:of_program,messages`; `scripts/oc_telemetry.py:Inventory,cache_sources,cache_source_removed,short_sid`;
`scripts/oc_seat.py:conductor_of,start_conductor_fork,cmd_state,cmd_info,cmd_fork,fork_claude,quick_result,own_session_id`;
`scripts/oc_manager_fork.py`; `scripts/oc_doorbells.py`; `scripts/oc_seal.py:quiescence`;
`scripts/oc_freeze.py:live_sessions`; `scripts/oc_launch.py:self_resume_predecessor`; `scripts/oc_strands.py:busy_sessions`;
`scripts/oc_managers.py:read_conversations,caller_identity,read_standing`; `scripts/oc_sessions.py`;
`scripts/oc_optimizer.py:program_facts`; `scripts/oc_relay.py:find_session,first_input_witness`;
`scripts/oc_view_run.py`; `scripts/oc_view_sources.py`; `scripts/oc_view_find.py`; `scripts/oc_session.py`;
`scripts/oc_tripwire.py`; `scripts/session_card.py:may_send`;
`scripts/engine/seats/address.py:_resolve_socket`;
`scripts/claude_headless/antigravity.py:Runtime.hook,Native.send,Native.prompt_response`;
`scripts/oc_agy.py:socket_occupied`.
