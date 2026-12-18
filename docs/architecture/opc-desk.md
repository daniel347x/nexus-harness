# The Desk: 5-minute intake flow, fresh run sessions, Grill Me, `oc-seat-cutoff`, and standing seats

**Beacon tags:** `opc-desk-delivery`, `opc-memory`, `opc-desk-rulings`.
**Related diagrams:** [agents and prompts](opc-agents-prompts.md) (`opc-agents-prompts`), [Desk rulings store](opc-desk-rulings.md) (`opc-desk-rulings`), [memory stores](opc-memory.md) (`opc-memory`), [return loop](opc-return-loop.md) (`opc-mail`), [addressing and identity](opc-addressing.md) (`opc-addressing`).
**Status:** Updated in place on `d2/followup-desk-size-build` (`[ap:S4URTW]` rev 2: bounded `DESK_M1_MAX_BYTES = 176_000` UTF-8 M1 composition with complete root+distinct-source minimal-frame reservation, fail-closed `_room_ok` root/source reads, shared live/`--dry-run` `_select_desk_feed`, and canonical `oc.sh room mail M-<id> --body` retrieval over `engine.sqlite3`; preserves `2a578068a` v4 flow, `[ap:9MIKSE]` prompt composition & provenance, and `default steer delivery` edge on line 17).

All Desk coordination runs through the one store (`engine.sqlite3`), the one read path (`Room`), and Dan's 5-minute `role:inbox -> role:desk -> role:primary` cadence (`[scheduled_seats]` in `config/seat_roles.toml`, `period_s = 300`). `role:desk` is a dispatcher only: every batch runs in a fresh `role=desk-run` session started through `U2-P5` + `X8`, bounded by `O22` deadline rings and landed `M3` `oc-seat-cutoff.{service,timer}` (Dan's 1-hour cutoff `[ap:MGS0KW]`). Answer revisions travel as ordinary messages with `supersedes`; removed retry rings, multi-hop revision chains, and stateful explanation lifecycles (`[ap:95BZJ7]`) do not exist.

## 1. The 5-minute `role:inbox -> role:desk -> role:primary` Desk flow (`§5.4`, F6 v4, `M3`, `O1`)

```mermaid
flowchart LR
    S1["bare --manager · current · inbox<br/>program reply · done/partial/waiting notice"] -- "Mail.send (X14 x14_scheduled_wake, Step 0 fail-closed)<br/>wake at:<next 5-min boundary>" --> IN["role:inbox<br/>period_s = 300 (seat_roles.toml)"]
    S2["--manager desk"] -- "Mail.send (X14 x14_scheduled_wake)<br/>wake at:<next 5-min boundary>" --> DK["role:desk (dispatcher only)<br/>period_s = 300 (seat_roles.toml)"]
    S3["--manager primary · halted/failed notice<br/>emergency stop"] -- "Mail.send: wake now" --> PR["role:primary (the Manager)"]

    IN -- "Desk.record_inbox_relay (desk,state; _is_ring_root)<br/>default steer delivery (X14 at:T) + desk_relays(inbox_relay, seq=1)" --> DK
    IN -- "Desk.record_inbox_relay --to primary<br/>steer + desk_relays(inbox_relay, seq=1)" --> PR
    IN -- "settles standing permission<br/>X18 x18_answer_custodian (unrelayed ask)" --> ANS["root.sender (answer)"]

    PC["oc_seat.prepare_launch_inputs() + _compose_system_prompt() + dispatch_two_tx()<br/>config/prompt_slots.toml (published snapshot) -> _start_engine_session() -> _resolve_prompt_source()<br/>config/claude-headless-roles.json: desk-run, desk-explain, desk-grill<br/>(zero sidecar body files; post-Tx1 body(sid) refusal leaves Tx2 uncommitted, bounded by 1h oc-seat-cutoff)"]

    DK -- "oc.sh desk run --from-messages M-... -> Desk.start_run (U2-P5 Tx1 + X8 x8_start_run in (desk,state) Tx2)<br/>cmd_run reads [ap:DGIFE2] verbatim + _room_ok(Room.message) for root &amp; distinct source<br/>shared _select_desk_feed (live &amp; --dry-run) + oc_desk.first_message (DESK_M1_MAX_BYTES = 176_000 UTF-8 B)<br/>reserves complete root+source minimal frame before bodies/previews; Header -> Desk Page -> Horizon -> Items -> Feed<br/>mode='desk-run' -> agy_desk_run / claude_desk_run (agents/memory/desk.md); OpenCode: system_prompt=None" --> PC
    PC -- "role=desk-run · row=MGR_TOOL.desk · M1 &lt;= 176,000 UTF-8 B<br/>every root &amp; distinct source present; omitted bodies set body=null, body_complete=false,<br/>body_preview + retrieve_body: oc.sh room mail M-&lt;id&gt; --body<br/>Neon: cwd=None + prompt_source · Claude: cwd=REPO + worker role_policy + prompt_source" --> W["fresh Desk run session W<br/>role=desk-run · sessions.prompt_source"]

    W -- "when body_complete=false or source_body_complete=false:<br/>oc.sh room mail M-&lt;id&gt; --body (canonical Room.message read)" --> ROOM["engine.sqlite3 via Room.message<br/>(sole complete Mail body store)"]
    W -- "more Manager turns if needed:<br/>oc.sh desk conversation" --> MT["manager_turns.desk_feed<br/>(Room + live/History)"]

    W -- "oc.sh desk rule --deliver answer (desk,state)<br/>idempotent Desk.commit_ruling + X18 4-case custodian check<br/>exit=ruled; foreground Level-5 ingest" --> ANS
    W -- "oc.sh desk ask-proxy (U2-P5, role=desk-grill, row=MGR_TOOL; Neon banned by oc_desk.grill=true)<br/>mode='desk-grill' via PC -> claude_desk_grill / agy_desk_grill (agents/memory/proxy.md)<br/>OpenCode: quick-* + published REPO/agents/memory/proxy.md M1 path · grill:run:round ask" --> PC
    PC -- "role=desk-grill · row=MGR_TOOL<br/>agents/memory/proxy.md (never desk.md or quick_worker_doctrine.md)" --> GRILL["Grill Me stand-in<br/>role=desk-grill · agents/memory/proxy.md"]
    W -- "oc.sh desk rule --deliver to-manager<br/>desk:ruling notice + desk_relays(ruling_to_manager)" --> PR
    W -- "oc.sh desk rule --deliver to-program<br/>desk:ruling steer + desk_relays(ruling_to_program)" --> PG["program:[ap:P] Conductor<br/>X18 sole ask custodian"]
    PG -- "oc.sh room answer (X18 custodian check)" --> ANS

    W -- "oc.sh desk finish -> Desk.finish_run (desk,state)<br/>escalates unruled items via desk_relays(escalate) + for_dan_json<br/>+ desk-cards:<run_id> notice to role:primary" --> PR
    DK -- "oc.sh desk explain --write-report | --start | --owed (also foreground from finish/run-close)<br/>Neon banned by oc_desk.explain=true · prepare_launch_inputs(mode='quick') before capture<br/>Desk.record_report_ap -> claude_quick_worker / OpenCode quick-* (bare writer model/effort resolved)" --> PC
    PC -- "role=desk-explain · row=MGR_TOOL.desk_report<br/>quick-worker doctrine (never desk.md or proxy.md)" --> EX["desk-explain worker<br/>role=desk-explain · report_ap"]

    DK -- "covered:M1 passed & state == open<br/>oc.sh desk run-close -> Desk.close_run (desk,state)<br/>state=superseded · exit!=NULL -> done + surviving desk-cards<br/>exit=NULL -> released · I-8 close W" --> DK
    PR -- "oc.sh desk fate -> Desk.record_fate (desk,state)<br/>close | confirm | overrule | wipe<br/>overrule/wipe sends superseding notice desk:fate:<id>:<rev>" --> PR
    PR -- "oc.sh desk relay -> Desk.relay_from_primary (desk,state)<br/>primary_relay | primary_revision steer (X14 at:T) + desk_relays(seq+1)" --> DK

    SW["oc-seat-cutoff.{service,timer} (M3 landed · pause-class)<br/>job:oc-seat-cutoff -> oc_engine.seat_cutoff<br/>X19 · Dan [ap:MGS0KW] 1 h cutoff"] -- "1 h after started_at: close_requested_by=job:oc-seat-cutoff<br/>fires covered:M1 + notice seat-cutoff:W -> role:primary" --> W
```

## 2. Shared launch-composition & provenance seam (`oc_seat.prepare_launch_inputs`)

All three v4 Desk fresh-launch callers (`scripts/engine/desk/store.py::Desk.start_run`, `scripts/oc_desk.py::cmd_ask_proxy`, and `scripts/oc_desk.py::cmd_explain`) route through `oc_seat.prepare_launch_inputs()` (over `_validate_engine_launch_choice`, `agent_catalog.require_agent`, and deepened `_compose_system_prompt`), forwarding `model`, `requested_model`, `variant`, `agent`, `cwd`, and `system_prompt` into `oc_seat.dispatch_two_tx()`. Fresh native `sessions.prompt_source` attestation remains solely in `oc_seat._start_engine_session()` → `_resolve_prompt_source()`.

| Route & mode (`config/memory.json`) | Antigravity / Neon | Claude Code | OpenCode |
|---|---|---|---|
| **`Desk.start_run`** (`role=desk-run`, `row=MGR_TOOL.desk`, `mode="desk-run"`, `seats.desk`: Neon `quick-neon-xhigh`, admitted for `role:desk`/`role:primary`) | Profile `agy_desk_run` (`agy_desk_preamble.md` + `agents/memory/desk.md` + `agy_quick_runtime.md`; zero `quick_worker_doctrine.md`), `cwd=None` (private `session_dir/workspace` + `.agents/hooks.json` preserved), published `sessions.prompt_source` (`NULL` if unpublished) | Profile `claude_desk_run` (`claude_desk_preamble.md` + `agents/memory/desk.md` + `claude_seat_runtime.md` + `claude_native_context_runtime.md`), `cwd=str(oc_seat.REPO)`, worker `role_policy("desk-run")` (`collector_envelope` eligible after warm Claude host restart), published `sessions.prompt_source` | `system_prompt=None`, `cwd=None`, `sessions.prompt_source=NULL` (honest); installed `quick_worker.md` delegates task authority to M1, where `first_message` cites published `Desk doctrine: <REPO>/agents/memory/desk.md` after `Desk page:` |
| **`oc_desk.cmd_ask_proxy`** (`role=desk-grill`, `row=MGR_TOOL`, `mode="desk-grill"`, `seats.proxy`: OpenCode `quick-sol61-xhigh`, Neon banned by `oc_desk.grill=true`) | Refused pre-dispatch by `background_seat_policy`; if ever policy-admitted: `agy_desk_grill` (`agents/memory/proxy.md` + `agy_quick_runtime.md`), `cwd=None`, published `sessions.prompt_source` | Profile `claude_desk_grill` (`claude_desk_grill_preamble.md` + `agents/memory/proxy.md` + `claude_seat_runtime.md` + `claude_native_context_runtime.md`), `cwd=str(oc_seat.REPO)`, worker `role_policy("desk-grill")`, published `sessions.prompt_source` | `system_prompt=None`, `cwd=None`, `sessions.prompt_source=NULL`; M1 cites absolute published `<REPO>/agents/memory/proxy.md` |
| **`oc_desk.cmd_explain`** (`role=desk-explain`, `row=MGR_TOOL.desk_report`, `mode="quick"`, `desk_reports.writer`: `"quick-sol61-xhigh"`, Neon banned by `oc_desk.explain=true`) | Refused pre-capture/pre-dispatch by `background_seat_policy`; if ever policy-admitted: existing `agy_quick_worker`, `cwd=None`, published `sessions.prompt_source` | Existing `claude_quick_worker` (quick-worker doctrine, never `desk.md` or `proxy.md`), `cwd=str(oc_seat.REPO)`, worker `role_policy("desk-explain")`, published `sessions.prompt_source`; validated before page capture | `system_prompt=None`, `cwd=None`, `sessions.prompt_source=NULL`; bare-string writer resolves exact `model` + `variant` via `agent_catalog` (`openai/gpt-6.1-sol#xhigh`) before page capture |

### 2.1 M1 transport budget & canonical Room retrieval seam (`oc_desk.first_message`)

| Seam | Owner | Verified behavior |
|---|---|---|
| **M1 UTF-8 ceiling & section order** | `scripts/oc_desk.py::first_message` | Enforces `DESK_M1_MAX_BYTES = 176_000` UTF-8 bytes (16 KB below Neon `agy` v1.6.0's 192,000-byte converted user-step ceiling) in strict order: Run Header → verbatim `[ap:DGIFE2]` Desk Page → `Horizon:` → Batch Summary + Every Item → `# Context for your judgment` (`feed`). |
| **Whole-frame reservation & smallest-first fill** | `scripts/oc_desk.py::first_message`, `_fit_serialized_preview` | Step 1 renders and verifies the complete mandatory minimal serialized frame reserving BOTH root AND every distinct non-empty `source_message` omission representation, warning, retrieval pointer, and JSON escaping before optional content spends remaining capacity via exact serialized UTF-8 deltas (smallest-first root bodies, eligible `<=1,500` B distinct source bodies, and binary-searched exact UTF-8 previews). Pathological mandatory-frame overflow fails closed with `DeskError(..., code="m1_budget_exceeded")` after Tx 1 / before Tx 2 (items remain unclaimed/retryable; existing 1-hour `oc-seat-cutoff` bounds idle Tx 1 session exit; zero duplicate preflight or placeholder identity). |
| **Fail-closed Room reads & canonical retrieval** | `scripts/oc_desk.py::{_preview_batch_items,cmd_run}` + `Room.message` / `oc.sh room mail M-<id> --body` | Both `--dry-run` and live `_compose_m1` read root and distinct `source_message` (`src_id != root_id`) fail-closed via `_room_ok` (zero silent `{}` fallback). Empty/null bodies remain `body_complete: true` (or omit `source_body*` for empty/null distinct sources); over-budget bodies emit `null` + `*_complete: false` + separate preview + `oc.sh room mail M-<id> --body` pointing straight to `engine.sqlite3` (zero sidecar body files; `Mail.send`/`MailWorker` stay lossless). |
| **Shared feed selection & pointer fallback** | `scripts/oc_desk.py::_select_desk_feed` -> `manager_turns.desk_feed` | Shared across `--dry-run` and live `_compose_m1`: leaves default `feed` untouched when within budget + `DESK_MIN_ITEMS_RESERVE_BYTES` (24 KB), otherwise re-selects through untouched `manager_turns.desk_feed` (preserving its character/entry/newest-entry/`per_turn` clipping contract). Exact UTF-8 enforcement lives solely in `first_message`, which emits `FEED_HEAD` + `oc.sh desk conversation --chars 60000 --sessions 2` (and separate `; for program-specific turns: oc.sh desk conversation --program "[ap:P]"` when batch programs exist) rather than slicing `feed` mid-string. |

## 3. Kept Desk features, standing-seat verbs (`O1`), read-only explain default, and retired machinery

- **Standing-seat lifecycle (`O1` landed in `scripts/oc_standing.py`, 6 kept verbs):** `oc.sh standing holder`, `hand-over`, `recover` (`oc-standing-recover.{service,timer}`), `stop` (`operations.standing_stand_downs`), `wait-on` (`operations.program_waits`, cleared on seal and non-sealing lead `--done` via `F8` `X7`/`X5`), and `oc.sh standing check-in` (`oc-check-in.{service,timer}`, 50-min timer sending `check-in:<INVOCATION_ID>` notice to `role:inbox`).
- **Delete-guard decisions (`G5`):** `role:desk` issues approved delete decisions through `oc.sh backup decide` (`scripts/backup/decisions.py`).
- **Read-only explanation default (`scripts/oc_desk.py:cmd_explain`):** `oc.sh desk explain DR-... [--json]` prints stored rulings from `Room.desk_history` without mutating state. Passing `--write-report`, `--start`, or `--owed` captures `report_ap` via `Desk.record_report_ap` when `NULL` and dispatches a `role=desk-explain` worker via `oc_seat.dispatch_two_tx` (`m1_key = desk-explain:<rid>` or `desk-explain:<rid>:again:<ts>`).
- **Desk wake (`oc.sh desk wake`):** schedules one `kind='ring'`, `wake='at:<epoch>'` message through `Mail.send` under the caller's attested `I-3` identity.
- **Removed/retired:** legacy Desk sweep service/timer, Docket, legacy batch/item and delivery tables, legacy Desk proxy tables, wake wrapper units, retry rings, stateful explanation claim/takeover machinery, and multi-hop answer-revision chains (`[ap:95BZJ7]`).
