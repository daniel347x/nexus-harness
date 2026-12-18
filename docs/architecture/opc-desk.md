# The Desk: 5-minute intake flow, fresh run sessions, Grill Me, `oc-seat-cutoff`, and standing seats

**Beacon tags:** `opc-desk-delivery`, `opc-memory`, `opc-desk-rulings`.
**Related diagrams:** [agents and prompts](opc-agents-prompts.md) (`opc-agents-prompts`), [Desk rulings store](opc-desk-rulings.md) (`opc-desk-rulings`), [memory stores](opc-memory.md) (`opc-memory`), [return loop](opc-return-loop.md) (`opc-mail`), [addressing and identity](opc-addressing.md) (`opc-addressing`).
**Status:** Replaced whole against merged `2a578068a` source (`scripts/engine/desk/{schema,store,fillers}.py` v4, `scripts/oc_desk.py`, `scripts/oc_standing.py`, `scripts/oc_engine.py`, `scripts/systemd/oc-{seat-cutoff,standing-recover,check-in}.{service,timer}`, `config/seat_roles.toml`, `config/standing_roles.toml`; `M3` `job:oc-seat-cutoff`, `O1` `oc_standing.py`, `[ap:95BZJ7]`, and `[ap:U2PV19]` applied); §1–§2 updated against `173201ba2` to document the current Before launch-composition and `prompt_source` omission across all three fresh Desk launch routes.

All Desk coordination runs through the one store (`engine.sqlite3`), the one read path (`Room`), and Dan's 5-minute `role:inbox -> role:desk -> role:primary` cadence (`[scheduled_seats]` in `config/seat_roles.toml`, `period_s = 300`). `role:desk` is a dispatcher only: every batch runs in a fresh `role=desk-run` session started through `U2-P5` + `X8`, bounded by `O22` deadline rings and landed `M3` `oc-seat-cutoff.{service,timer}` (Dan's 1-hour cutoff `[ap:MGS0KW]`). Answer revisions travel as ordinary messages with `supersedes`; removed retry rings, multi-hop revision chains, and stateful explanation lifecycles (`[ap:95BZJ7]`) do not exist.

## 1. The 5-minute `role:inbox -> role:desk -> role:primary` Desk flow (`§5.4`, F6 v4, `M3`, `O1`)

```mermaid
flowchart LR
    S1["bare --manager · current · inbox<br/>program reply · done/partial/waiting notice"] -- "Mail.send (X14 x14_scheduled_wake, Step 0 fail-closed)<br/>wake at:<next 5-min boundary>" --> IN["role:inbox<br/>period_s = 300 (seat_roles.toml)"]
    S2["--manager desk"] -- "Mail.send (X14 x14_scheduled_wake)<br/>wake at:<next 5-min boundary>" --> DK["role:desk (dispatcher only)<br/>period_s = 300 (seat_roles.toml)"]
    S3["--manager primary · halted/failed notice<br/>emergency stop"] -- "Mail.send: wake now" --> PR["role:primary (the Manager)"]

    IN -- "Desk.record_inbox_relay (desk,state; _is_ring_root)<br/>delivery='queue' steer (X14 at:T) + desk_relays(inbox_relay, seq=1)" --> DK
    IN -- "Desk.record_inbox_relay --to primary<br/>steer + desk_relays(inbox_relay, seq=1)" --> PR
    IN -- "settles standing permission<br/>X18 x18_answer_custodian (unrelayed ask)" --> ANS["root.sender (answer)"]

    BYP["Omitted by all 3 Desk routes (CURRENT BEFORE)<br/>oc_seat._validate_engine_launch_choice()<br/>oc_seat._compose_system_prompt()<br/>0 Desk/Grill profiles in config/prompt_slots.toml<br/>no desk-* keys in config/claude-headless-roles.json"]
    DTX["oc_seat.dispatch_two_tx() -> _start_engine_session()<br/>CURRENT BEFORE: receives system_prompt=None, prompt_source=None, cwd=None<br/>skips _resolve_prompt_source() -> sessions.prompt_source=NULL"]
    BYP -. "bypassed" .-> DTX

    DK -- "oc.sh desk run -> Desk.start_run (U2-P5 Tx1 + X8 x8_start_run in (desk,state) Tx2)<br/>_is_ring_root filter; seats.desk=Neon quick-neon-xhigh; M1 embeds desk_page only (no desk.md)<br/>system_prompt=None, prompt_source=None, cwd=None + covered:M1 ring" --> DTX
    DTX -- "role=desk-run · row=MGR_TOOL.desk" --> W["fresh Desk run session W (role=desk-run)<br/>Neon (live): 0-byte system-prompt.txt, prompt_source=NULL, no desk.md<br/>Claude: Host.launch refuses invalid_argument (missing cwd, system_prompt)<br/>OpenCode: quick-* agent, prompt_source=NULL, M1 omits desk.md"]

    W -- "oc.sh desk rule --deliver answer (desk,state)<br/>idempotent Desk.commit_ruling + X18 4-case custodian check<br/>exit=ruled; foreground Level-5 ingest" --> ANS
    W -- "oc.sh desk ask-proxy (U2-P5, role=desk-grill, row=MGR_TOOL; Neon banned by oc_desk.grill=true)<br/>seats.proxy=OpenCode quick-sol61-xhigh; system_prompt=None, prompt_source=None, cwd=None<br/>M1 cites bare relative agents/memory/proxy.md only · grill:run:round ask + covered ring" --> DTX
    DTX -- "role=desk-grill · row=MGR_TOOL" --> GRILL["Grill Me stand-in (role=desk-grill)<br/>OpenCode (live): quick-sol61-xhigh, prompt_source=NULL, relative proxy.md in M1 only<br/>Claude: Host.launch refuses invalid_argument (missing cwd, system_prompt)<br/>Neon (if admitted): 0-byte system-prompt.txt, prompt_source=NULL"]
    W -- "oc.sh desk rule --deliver to-manager<br/>desk:ruling notice + desk_relays(ruling_to_manager)" --> PR
    W -- "oc.sh desk rule --deliver to-program<br/>desk:ruling steer + desk_relays(ruling_to_program)" --> PG["program:[ap:P] Conductor<br/>X18 sole ask custodian"]
    PG -- "oc.sh room answer (X18 custodian check)" --> ANS

    W -- "oc.sh desk finish -> Desk.finish_run (desk,state)<br/>escalates unruled items via desk_relays(escalate) + for_dan_json<br/>+ desk-cards:<run_id> notice to role:primary" --> PR
    DK -- "oc.sh desk explain --write-report | --start | --owed (also foreground from finish/run-close)<br/>reads Room.desk_explanations_active (report_ap IS NULL); Desk.record_report_ap; Neon banned by oc_desk.explain=true<br/>desk_reports.writer='quick-sol61-xhigh' (bare string) -> requested_model=None, variant=None, system_prompt=None, cwd=None" --> DTX
    DTX -- "role=desk-explain · row=MGR_TOOL.desk_report" --> EX["desk-explain worker (role=desk-explain · report_ap, never pre_c7_report)<br/>OpenCode (live): model=None -> inherits opencode.json default, prompt_source=NULL<br/>Claude: Host.launch refuses invalid_argument (cwd, model, effort, system_prompt None)<br/>Neon (if admitted): missing model/effort, 0-byte system-prompt.txt, prompt_source=NULL"]

    DK -- "covered:M1 passed & state == open<br/>oc.sh desk run-close -> Desk.close_run (desk,state)<br/>state=superseded · exit!=NULL -> done + surviving desk-cards<br/>exit=NULL -> released · I-8 close W" --> DK
    PR -- "oc.sh desk fate -> Desk.record_fate (desk,state)<br/>close | confirm | overrule | wipe<br/>overrule/wipe sends superseding notice desk:fate:<id>:<rev>" --> PR
    PR -- "oc.sh desk relay -> Desk.relay_from_primary (desk,state)<br/>primary_relay | primary_revision steer (X14 at:T) + desk_relays(seq+1)" --> DK

    SW["oc-seat-cutoff.{service,timer} (M3 landed · pause-class)<br/>job:oc-seat-cutoff -> oc_engine.seat_cutoff<br/>X19 · Dan [ap:MGS0KW] 1 h cutoff"] -- "1 h after started_at: close_requested_by=job:oc-seat-cutoff<br/>fires covered:M1 + notice seat-cutoff:W -> role:primary" --> W
```

## 2. Current Before launch-composition & provenance seam (verified at `173201ba2`)

All three v4 Desk fresh-launch callers (`scripts/engine/desk/store.py::Desk.start_run`, `scripts/oc_desk.py::cmd_ask_proxy`, and `scripts/oc_desk.py::cmd_explain`) bypass `scripts/memory/seats.py`, `oc_seat._validate_engine_launch_choice`, and `oc_seat._compose_system_prompt`, calling `oc_seat.dispatch_two_tx` directly with `system_prompt=None`, `prompt_source=None`, and `cwd=None`. Because `system_prompt is None`, `oc_seat._start_engine_session` omits `system_prompt` and skips `_resolve_prompt_source()`.

| Route & config (`config/memory.json`) | Missing launch inputs | Antigravity / Neon | Claude Code | OpenCode |
|---|---|---|---|---|
| **`Desk.start_run`** (`role=desk-run`, `row=MGR_TOOL.desk`, `seats.desk`: Neon `quick-neon-xhigh`, Neon admitted when caller is `role:desk`/`role:primary`) | `system_prompt=None`, `prompt_source=None`, `cwd=None`, no `_validate_engine_launch_choice`; `first_message` embeds `workflowy.desk_page` only (never cites `agents/memory/desk.md`) | **Live:** writes 0-byte `system-prompt.txt`, sends `systemPrompt.append=""`, records `sessions.prompt_source=NULL`; `agents/memory/desk.md` never reaches seat | `Host.launch` refuses `invalid_argument` (`cwd, system_prompt` missing); `"desk-run"` absent from `config/claude-headless-roles.json` (falls to `"default"`) | Runs `quick-*` agent with `sessions.prompt_source=NULL`; M1 omits `agents/memory/desk.md` |
| **`oc_desk.cmd_ask_proxy`** (`role=desk-grill`, `row=MGR_TOOL`, `seats.proxy`: OpenCode `quick-sol61-xhigh`, Neon banned by `oc_desk.grill=true`) | `system_prompt=None`, `prompt_source=None`, `cwd=None`, no `_validate_engine_launch_choice`; M1 cites bare relative `PROXY_AGENT_DOC` (`agents/memory/proxy.md`) only | Refused by `background_seat_policy`; if ever admitted, 0-byte `system-prompt.txt` and `prompt_source=NULL` | `Host.launch` refuses `invalid_argument` (`cwd, system_prompt` missing; plus `model, effort` on string spec); `"desk-grill"` absent from `claude-headless-roles.json` | **Live:** runs `quick-sol61-xhigh` with `sessions.prompt_source=NULL`; `agents/memory/proxy.md` only cited as relative path in M1 |
| **`oc_desk.cmd_explain`** (`role=desk-explain`, `row=MGR_TOOL.desk_report`, `desk_reports.writer`: bare string `"quick-sol61-xhigh"`, Neon banned by `oc_desk.explain=true`) | `system_prompt=None`, `prompt_source=None`, `cwd=None`, no `_validate_engine_launch_choice`; bare string leaves `_resolve_seat_spec` with `requested_model=None`, `variant=None` | Refused by `background_seat_policy`; if ever admitted, missing `model`/`effort`, 0-byte `system-prompt.txt`, `prompt_source=NULL` | `Host.launch` refuses `invalid_argument` (`cwd, model, effort, system_prompt` all `None`); `"desk-explain"` absent from `claude-headless-roles.json` | **Live:** `oc_create_session` receives `model=None` and silently falls back to `config/opencode.json` default instead of agent's `#xhigh`; `sessions.prompt_source=NULL` |

## 3. Kept Desk features, standing-seat verbs (`O1`), read-only explain default, and retired machinery

- **Standing-seat lifecycle (`O1` landed in `scripts/oc_standing.py`, 6 kept verbs):** `oc.sh standing holder`, `hand-over`, `recover` (`oc-standing-recover.{service,timer}`), `stop` (`operations.standing_stand_downs`), `wait-on` (`operations.program_waits`, cleared on seal and non-sealing lead `--done` via `F8` `X7`/`X5`), and `oc.sh standing check-in` (`oc-check-in.{service,timer}`, 50-min timer sending `check-in:<INVOCATION_ID>` notice to `role:inbox`).
- **Delete-guard decisions (`G5`):** `role:desk` issues approved delete decisions through `oc.sh backup decide` (`scripts/backup/decisions.py`).
- **Read-only explanation default (`scripts/oc_desk.py:cmd_explain`):** `oc.sh desk explain DR-... [--json]` prints stored rulings from `Room.desk_history` without mutating state. Passing `--write-report`, `--start`, or `--owed` captures `report_ap` via `Desk.record_report_ap` when `NULL` and dispatches a `role=desk-explain` worker via `oc_seat.dispatch_two_tx` (`m1_key = desk-explain:<rid>` or `desk-explain:<rid>:again:<ts>`).
- **Desk wake (`oc.sh desk wake`):** schedules one `kind='ring'`, `wake='at:<epoch>'` message through `Mail.send` under the caller's attested `I-3` identity.
- **Removed/retired:** legacy Desk sweep service/timer, Docket, legacy batch/item and delivery tables, legacy Desk proxy tables, wake wrapper units, retry rings, stateful explanation claim/takeover machinery, and multi-hop answer-revision chains (`[ap:95BZJ7]`).
