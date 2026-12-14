# The Series Relay — SQLite Authority (`engine.sqlite3`), Live Workflowy Reads, Polling Waits, Piece Checks & C2 Guard

**Beacon tag:** `opc-relay-series` (Slice Catalog `[ap:C11LLO]`).
Related tags: `opc-engine`, `opc-room-api`, `opc-program-core`, `opc-basic`.
Not covered here: the proxy's `oc_relay_marker` module (outside this slice).
Neighbouring diagrams keep their own depth: [Program Core](opc-program-core.md),
[seat lifecycle](opc-seat-lifecycle.md), [data map](opc-data-map.md), and [stores](opc-stores.md).

**Drawn from:** committed `opencode-companion` base `075bed7ddebd05bf6a65d8e3f07fefa5e48645fa` (P1 `[ap:5LYP3Z]` merged at `b8eda16c1`; source facts only, not an attestation of code loaded by resident processes or of any planned After migration). This page describes what the committed code actually does — including its SQLite `relay` module, every remaining live Workflowy note/title/format-1/2 read, detached owner polling/stall loops, `returns.jsonl` projection, `ShellOwners` event subscription, and unmigrated P1 transition call sites — and proposes no new mechanism.

**Scope:** Series Relay state inside `engine.sqlite3` (one of 9 kept modules in `Store.MODULES`, `"relay"`, 16 physical `relay_*` tables + `relay_meta`), `RelayStore` CAS writer and `Room.relay_*` readers, structured CLI submission verbs (`land`, `piece-check submit`, `audit finder-complete|verdict`) alongside the remaining live Workflowy note/title/format-1/2 readers and recovery scans, detached `owner` polling/stall loops, `plugins/relay-leg-guard.ts` (`Room.relay_roots` + in-memory `ShellOwners` event stream), `scripts/relay_file_records.py` immutable format-3 JSON evidence on disk, and the P1 (`fcb2fe560`) transition seam (`Room.relay_status` on `engine.state.process.read_process` vs unmigrated `proc_witness` / `owner_alive` / `tx.event` call sites).

---

## 1. Series Relay components, `engine.sqlite3` (`relay`) authority, live Workflowy reads, and external boundaries

`scripts/engine/store.py:MODULES` holds 9 kept modules (`engine`, `state`, `seats`, `desk`, `alloc`, `mark`, `prog`, `relay`, `warm`; `"relay"` owns the `relay_` prefix via `scripts/engine/relay/`).
All series, standing-line, piece, leg, attempt, unstarted-leg, hand-up, evaluation,
delegated piece-check phase/record, audit, work-order, test-run, acceptance-recording, and
series-order state lives in `engine.sqlite3` gated on `relay_meta.migrated_at` (`exit 75` pre-cutover;
`~/.local/state/opencode-companion/relay/<CORE>.json` + `.lock` retired to one-time
`oc.sh relay migrate` input only, handling production `relay-series/1` snapshots fail-closed).
`RelayRun` (`scripts/oc_relay.py:2046–2056`) opens writable `Store.open()` by default (not `Store.reader()`) and reads snapshots over `self.store` via `read_series`.
While `row_l2` and `run_audit_pair` consume committed structured submissions (`relay_leg_handups`, `relay_audits`, `relay_piece_checks`), the committed implementation does **not** treat Workflowy as strictly one-way and has **not** retired all live note/title reads: arming, resume, `L1`/`C1`, `retained_artifacts`, `register_series_artifacts`, piece-check landing (`_land_check`), capture/publication recovery across formats 1/2/3, and format-2 `evaluation_check_selection` still read live Workflowy notes and scan children by title or YAML identity (inventoried in §4).

```mermaid
flowchart TB
    subgraph CLI["CLI &amp; Detached Owner (scripts/oc_relay.py &amp; scripts/relay_piece_checks.py)"]
        CMD["oc.sh relay<br/>start · wait (1 s SQLite poll) · status · seats · resume · cancel · prescreen · migrate<br/>Structured verbs: land · piece-check submit · audit finder-complete|verdict<br/>(RelayRun opens writable Store.open(); pre-migration writes exit 75;<br/>SeriesStore JSON+lock deleted; parse_addendum kept unused on disk)"]
        POLL["Detached owner() &amp; Runtime polling / probes<br/>spawn_owner (snapshot-relative oc.sh) · wait_leg/wait_back/wait_auditor (5 s loops)<br/>resume_leg (daemon thread + 5 s stall poll) · stall (Claude JSONL / OC API + oc_relay_marker)<br/>ledger (oc.sh usage_db build + RO SQLite) · process_owners (OC /api/debug/location &amp; /api/shell, swallows errors)"]
        PROC["Process liveness at P1 base (075bed7dd)<br/>Room.relay_status &amp; oc_room._t3_lines -&gt; engine.state.process.read_process (owner_process)<br/>UNMIGRATED lazy imports of deleted proc_witness.{proc_witness,witness_matches}:<br/>RelayStore.{owner_is_alive,current_owner_witness}, oc_relay.spawn_owner,<br/>migrate._legacy_owner_alive, return_lanes._series_owner_alive"]
    end

    subgraph STORE["engine.sqlite3 · module 'relay' (9 kept Store.MODULES · 16 tables + relay_meta)"]
        RS["relay_series (unit_ap · worktree/scratch · nullable branch/base/head + credited_head · cancel/ruling/round_mode/plan_*/cast_* · prescreen/report/audit recovery · outcome/interim · owner_pid/start/boot_id) + relay_meta"]
        RP["relay_standing_lines (S1..Sn) · relay_pieces (risk='low' -&gt; route IS NULL | risk='high' -&gt; decide|tests-first|frontier; state incl. 'retired'; reopened_check_ap; UPSERT-only refresh)"]
        RL["relay_legs (socket_ap · role · status · session_id · own_sessions_json · destructive_ruling_findings · git_*/git_acceptance/facts_* · BACK/first_input/stall) · relay_leg_attempts · relay_unstarted_legs<br/>relay_leg_handups (authored step_up / doubts / flag_detail) · relay_leg_refs · relay_evaluations (pending/history + git_integrity/receipts_*/facts_* + format-3 locators)"]
        RC["relay_piece_check_phases · relay_piece_checks (socket/application · action: release|reopen|escalate|not_applied · staged observation_{value,published,error} · ON DELETE RESTRICT)"]
        RA["relay_audits (socket_ap · slot_phase/first_input · verdict: GO|AMEND|NO-GO; conf: high|medium|low) · relay_work_order_items"]
        RT["relay_test_runs · relay_acceptance_recordings (arming|P0|rerecorded) · relay_series_orders (reopen|hand_up|stop|flag + check_ap/flag_id/landing_stop/data_json/step_up_json)"]
        ROOM["Room.relay_{series,status,legs,audit,roots,pieces,standing_lines,handups,evaluations,piece_checks,test_runs,snapshot} (O(1) SQL)<br/>Room.relay_status emits three-value owner_process (no owner_alive)<br/>oc.sh room relay status|legs|audit|roots|pieces|standing-lines|handups|evaluations|piece-checks|test-runs"]
        RS --> RP & RL & RC & RA & RT
        RL --> RC
        RS & RP & RL & RC & RA & RT --> ROOM
    end

    subgraph EVIDENCE["Live Workflowy Reads, External Readers, C2 Guard &amp; Disk Evidence"]
        RTAD["Runtime adapters: Room.socket · first_input_witness() · git · oc_usage_db · oc_dev_artifacts"]
        SBCB["Live Relay Callers (via Room.relay_status)<br/>return_lanes.py (_series_state, _series_owner_alive -&gt; checks absent owner_alive then deleted proc_witness)<br/>conductor_bookkeeping.py (relay_return_evidence; reconcile_start checks absent owner_alive)<br/>relay_piece_checks._observe -&gt; appends in_series_piece_check to conductor-bookkeeping/&lt;CORE&gt;/returns.jsonl"]
        GUARD["plugins/relay-leg-guard.ts<br/>relayRoots -&gt; bash oc.sh room relay roots --session &lt;legID&gt; --json (5 s bound; fails closed on rm -r / git branch|push --delete)<br/>ShellOwners/watchShells subscribes to OC shell.{created,exited,deleted} events in memory for kill-ownership"]
        FILES["SCRATCH/relay/&lt;CORE&gt;/* (immutable format-3 JSON artifacts via relay_file_records.write_artifact)<br/>Referenced by evidence_file/evidence_sha256 / artifact_path/artifact_sha256"]
        WF["Workflowy Pages (READ + WRITE — NOT strictly one-way)<br/>• Live operational reads: L1 leg socket (read_landing), C1 standing prompt (sha256),<br/>  _land_check checker socket (read_landing), validate_start &amp; prepare_resume_inputs,<br/>  retained_artifacts &amp; register_series_artifacts (title scan + listed_roots),<br/>  format-2 evaluation_check_selection (YAML facts)<br/>• Capture/publication recovery: title-substring &amp; YAML-identity child scans<br/>  (capture_recovering fmt 2/3, prepare_next, write_report/publish_compact_report,<br/>  ensure_evidence_home, publish_evidence_item, _capture_check, _capture_application)<br/>• Read-before-append/edit guards on leg/audit/report/application notes"]
    end

    CMD -->|"Store.write('relay')<br/>(unmigrated tx.event calls at 075bed7dd)"| RS
    CMD --> POLL & PROC & RTAD
    ROOM -->|"Room.relay_status (self.store / Store.reader)"| SBCB
    ROOM -->|"oc.sh room relay roots --json"| GUARD
    CMD <-->|"live reads, title/YAML recovery scans &amp; renders"| WF
    POLL <-->|"L1/C1/_land_check reads &amp; appends"| WF
    RL & RT -.->|"path + sha256"| FILES
```

---

## 2. Owner loop, C1–C17 landing gate, delegated piece checks & series close

```mermaid
flowchart TD
    ST["start() · validate_start()<br/>reads series children (parse_leg_header), standing prompt (parse_piece_block/standing_lines),<br/>audit Dock children (title_role + slot tokens), piece-check ruling/contract windows;<br/>commits relay_* rows; register_series_artifacts (title scan + read/append);<br/>reads/appends leg 1 hand-up instruction; spawns detached owner()"] --> OWN["owner(): claims owner witness (unmigrated proc_witness);<br/>one leg at a time via RelayStore CAS &amp; Room.relay_snapshot"]
    OWN --> NEXT["prepare_next() · next_seat()<br/>reads relay_pieces (P0 or route=='frontier' -&gt; implementer; low/route NULL -&gt; step-down);<br/>recovers lost leg capture by title substring + parse_leg_header"]
    NEXT -->|"all done or cap"| CLOSE["close_series() · build_prescreen()<br/>reads relay_test_runs &amp; relay_evaluations · stages format-3 blind+open JSON (SHA-256);<br/>capture_recovering (fmt 3 key scan / fmt 2 title+prefix multipart)"]
    NEXT -->|"next leg prepared"| RUN["start_with_fallback() / defer_step_up()<br/>records relay_leg_attempts + session_id/own_sessions_json (or archives to relay_unstarted_legs);<br/>adopts via first_input_witness; polls 5 s wait_leg() + stall()"]
    RUN --> LAND["Leg calls oc.sh relay land -&gt; commits relay_leg_handups + relay_leg_refs<br/>(--step-up · --doubts · --flag-detail)<br/>owner() ALSO reads live leg socket note &amp; live standing prompt note (1 s retry on read error)"] --> GATE["landing_check(): fixed table L1/L2/C1..C17<br/>L1 reads live socket note (read_landing == 'result') · L2 reads committed relay_leg_handups<br/>C1 reads live standing prompt (sha256) · C2 destructive_scan (+ process_owners) · C10 · C14a<br/>commits relay_evaluations, relay_test_runs &amp; credit_landing; publishes format-2/3 evidence"]
    GATE -->|"BACK (1 retry)"| BACK["send_back() / observe_back()<br/>reads/appends leg socket note; resume_leg (daemon thread + 5 s stall) or 5 s wait_back()"] --> GATE
    GATE -->|"credited"| OWN
    GATE -->|"C14a held + delegation armed"| PC["relay_piece_checks.advance_piece_checks()<br/>_capture_check (title scan + readback) -> start -> 5 s wait_leg -> _land_check:<br/>if no committed verdict, reads live checker note (read_landing) -> no_report OR appends follow-up + resume_leg;<br/>_observe appends in_series_piece_check to returns.jsonl;<br/>_finish_phase applies cheap reopens via RelayStore.apply_resume CAS"]
    PC -->|"continued"| OWN
    PC -->|"escalated / stop"| STOP["Journaled stop in relay_series (Conductor woken)<br/>resume(): prepare_resume_inputs re-reads standing prompt note;<br/>commit_resume -> RelayStore.apply_resume CAS"]
    CLOSE --> AUDIT["run_audit_pair()<br/>fill_audit_slots reads/edits audit sockets; wait_auditor polls 5 s wait_leg + appends instruction;<br/>finder commits finder-complete -> adjudicator commits verdict (GO|AMEND|NO-GO + work_order_items)"]
    AUDIT --> REP["write_report() / publish_compact_report() · complete_report_links()<br/>stages format-3 report JSON + evidence item; title-substring + note readback recovery;<br/>reads deferred report note before appending Superseded by"]
```

---

## 3. Authoritative inventory of SQLite tables, CLI verbs, guard & evidence (`075bed7dd`)

| File | Symbol / surface | Actual committed behavior at `075bed7dd` |
|---|---|---|
| `scripts/engine/relay/schema.py` | `SCHEMA_NAME = "relay"`, 16 physical `relay_*` tables + `relay_meta` | Owns `relay_series`, `relay_standing_lines`, `relay_pieces` (`(risk='low' AND route IS NULL) OR (risk='high' AND route IN ('decide','tests-first','frontier'))`, `state` incl. `'retired'`, `reopened_check_ap`), `relay_legs`, `relay_leg_attempts`, `relay_unstarted_legs`, `relay_leg_handups`, `relay_leg_refs`, `relay_evaluations`, `relay_piece_check_phases`, `relay_piece_checks` (`prepared\|followup\|resolved`, `action: release\|reopen\|escalate\|not_applied`, singular staged `observation_{value_json,published,error}`, `ON DELETE RESTRICT` on `relay_pieces`), `relay_audits` (`GO\|AMEND\|NO-GO`, `high\|medium\|low`), `relay_work_order_items`, `relay_test_runs`, `relay_acceptance_recordings` (`arming\|P0\|rerecorded`), and `relay_series_orders` (zero opaque state blobs, zero SQL `json_extract`). |
| `scripts/engine/relay/store.py` | `RelayStore` | Sole typed CAS writer inside `Store.write("relay")` over the 16 relay tables + O(1) 1-CTE `load_series_snapshot`; enforces `relay_meta.migrated_at` (`exit 75` pre-cutover). **P1 transition seam at `075bed7dd`:** `owner_is_alive` (`:548`) and `current_owner_witness` (`:555`) still lazily import deleted `proc_witness.{witness_matches,proc_witness}`, and 16 mutators (`:637..1708`) still call removed `tx.event(...)`. |
| `scripts/engine/relay/migrate.py` | `oc.sh relay migrate` | Quarantined one-time offline fail-closed importer from legacy `~/.local/state/opencode-companion/relay/*.json` + `.lock` into the 16 relay tables + `relay_meta.migrated_at`. **P1 transition seam at `075bed7dd`:** `_legacy_owner_alive` (`:314`) still lazily imports deleted `proc_witness.witness_matches`, and `migrate` (`:2090`) still calls removed `tx.event(...)`. |
| `scripts/oc_relay.py` · `scripts/relay_piece_checks.py` | `start`, `validate_start`, `owner`, `wait`, `seats`, `cancel`, `resume`, `prepare_resume_inputs`, `landing_check`, `record_submission` (`land`, `piece-check submit`, `audit finder-complete\|verdict`), `advance_piece_checks`, `_land_check`, `wait_auditor`, `write_report`, `publish_compact_report`, `evaluation_check_selection`, `build_prescreen`, `capture_recovering`, `retained_artifacts`, `register_series_artifacts` | Structured submissions commit to `relay_leg_handups` / `relay_piece_checks` / `relay_audits` / `relay_test_runs`, and `SeriesStore` JSON+lock files and raw `/proc/<pid>/stat` `process_start` are gone (`parse_addendum` at `:374` remains on disk unused). However, live Workflowy note/title/format-1/2 reads, polling waits (`wait_leg`, `wait_back`, `resume_leg`, `wait_auditor`, `wait_run`), `Runtime.stall` / `ledger` / `process_owners`, and `returns.jsonl` appends remain active (§4). `RelayRun` opens writable `Store.open()`, and `spawn_owner` (`:2081, :2085`) launches snapshot-relative `oc.sh` and imports deleted `proc_witness.proc_witness`. |
| `scripts/engine/room.py` · `scripts/oc_room.py` | `Room.relay_{series,status,legs,audit,roots,pieces,standing_lines,handups,evaluations,piece_checks,test_runs,snapshot}`, `oc.sh room relay ...` | Read-only O(1)-query batched SQL views over `Store.reader()` enforcing `RelayStore.require_migrated` upfront on every method including `Room.relay_roots`. **P1-migrated at `075bed7dd`:** `Room.relay_status` (`room.py:3969–3997`) calls `engine.state.process.read_process` and emits three-value `owner_process` (`alive` \| `gone` \| `not known`; no `owner_alive` boolean); `oc_room._t3_lines` (`:2886`) prints `owner <owner_process>`. |
| `scripts/engine/switchboard/return_lanes.py` · `scripts/conductor_bookkeeping.py` | `_series_state`, `_series_owner_alive`, `ReturnLanes._relay`, `relay_return_evidence`, `BookkeepingRuntime.reconcile_start` | Read `Room.relay_status` (zero JSON fallback; `return_lanes._relay` reuses Switchboard's `self.store`, `conductor_bookkeeping` opens `Store.reader()`). **P1 transition seam at `075bed7dd`:** `_series_owner_alive` (`return_lanes.py:590, 595`) checks absent `state["owner_alive"]` and falls back to deleted `proc_witness.witness_matches`; `reconcile_start` (`conductor_bookkeeping.py:8679`) checks `state.get("owner_alive") is True` against P1's `owner_process`. |
| `scripts/relay_file_records.py` | `write_artifact(path, payload) -> {"file","bytes","sha256"}`, `file_locator`, `read_locator` | Canonical immutable format-3 JSON artifact staging under `SCRATCH/relay/<CORE>/` verified by SHA-256 (referenced from `relay_evaluations`, `relay_leg_handups`, `relay_series.{report,prescreen}_artifact_*`, and `relay_test_runs`). |
| `plugins/relay-leg-guard.ts` | `relayRoots`, `ShellOwners`, `watchShells`, `commandRefusal`, `relayScope`, `setupRelayLegGuard` | Uses `loadStampRows()` / `loadLifecycleCommands()` for scope/service rules and calls `bash <stableEntry("scripts/oc.sh")> room relay roots --session <legID> --json` (5 s bound; zero JSON directory reads, zero `bun:sqlite`), failing closed on recursive `rm` / `git branch\|push --delete` if roots cannot be verified. Retains in-memory `ShellOwners` / `watchShells` (`:267–311`) subscribing to OpenCode `shell.{created,exited,deleted}` events for kill-ownership checks. |

---

## 4. Honest Before ledger: remaining live Workflowy reads, polling waits, swallows & P1 seams (`075bed7dd`)

### A. Live Workflowy note, title, and format-1/2/3 readers still active at `075bed7dd`

| Mechanism | File & lines (`075bed7dd`) | What the committed code actually reads and decides |
|---|---|---|
| Leg landing & standing-prompt checks (`L1`, `C1`) | `oc_relay.py:1254–1259, 1315–1321, 5031–5050` | `owner()` reads the live leg socket note (retrying on read failure in a 1 s loop) and the live standing prompt note before calling `landing_check()`. `row_l1` requires `oc_landing.read_landing(note).state == "result"` (else stops `crashed`); `row_c1` checks live `prompt_sha256(note)`. Only `row_l2` uses committed `relay_leg_handups`. (`parse_addendum` at `:374` stays on disk unused.) |
| Piece-check landing branch & follow-up (`_land_check`) | `relay_piece_checks.py:910–949` | When `_committed_verdict(record)` is `None`, reads the live checker socket note (`runtime.read(record["socket"])`) and branches on `oc_landing.read_landing(note).state != "none"`: no marker records `no_report` failure; marker present without prior follow-up appends `## Relay · PIECE CHECK submission follow-up` to the socket note and runs `runtime.resume_leg(...)`. |
| Retained & registered development artifacts | `oc_relay.py:2984–2988, 2997–3021, 3030–3089` | `retained_artifacts` and `register_series_artifacts` call `runtime.sealed_program`, scan program children by title (`oc_dev_artifacts.development_list`), read the Development artifacts note (`runtime.read`), and parse `oc_dev_artifacts.listed_roots(note)`. `register_series_artifacts` swallows write failures into a warning; `retained_artifacts` catches per-program exceptions into `listed = None` / `unknown` and skips invalid `path_key` rows. |
| Arming & resume Workflowy parsing | `oc_relay.py:2719–2780, 5489–5491`; `relay_piece_checks.py:127–195` | `validate_start` scans series children (`parse_leg_header` for leg 1), reads the standing prompt (`parse_piece_block`, `standing_lines`, `prompt_sha256`), and scans audit Dock children using `oc_seat.title_role(name, note)` + literal slot tokens (`‹relay:base›`, `‹relay:head›`, `‹relay:prescreen›`). `validate_piece_check_arming` reads the piece-check ruling and contract line windows; `_purpose` best-effort reads program/SkyView notes swallowing `Exception`. `prepare_resume_inputs` re-reads and re-parses the live standing prompt note. |
| Format-1/2/3 title & note capture-recovery scans | `oc_relay.py:3391–3444, 3760–3765, 4029–4038, 4871–4880, 5946–5980`; `relay_piece_checks.py:767–778, 1009–1018` | `capture_recovering` (`:5946`, default `record_format=2`): format 3 scans every parent child's note for `prescreen_summary_key`; format 2 matches children by title substring (`if title in child["name"]:`), reads notes, warns on keyless orphans, and completes partials via `capture_in_parts`. `prepare_next` (`:4871`), `write_report` (`:3760`, fmt 1), `publish_compact_report` (`:4029`, fmt 2/3), `_capture_check` (`:767`), and `_capture_application` (`:1009`) match series children by title substring and read notes back for equality/header checks. `find_evidence_home` (`:3396`) and `publish_evidence_item` (`:3426`) scan every child's note for `relay_evidence` / `relay_record` YAML keys (+ format-2 multipart prefix completion). |
| Format-2 evaluation YAML read (`evaluation_check_selection`) | `oc_relay.py:4041–4080` | Format 3 reads disk JSON via `file_records.read_locator(locator)`; format 2 (no `locator["file"]`) calls `runtime.read(receipt)` and parses `yaml_form(note, "facts")`; format 1 (no `receipt`) returns `status: "legacy"`. |
| Read-before-append / edit idempotency checks | `oc_relay.py:3470, 3578, 3617, 4165, 4270, 4393, 4658`; `relay_piece_checks.py:572` | Live `runtime.read` before appending/editing leg 1 hand-up instruction (`start`), format-1 evaluation YAML (`append_evaluation_facts`), compact evaluation (`publish_compact_evaluation` — reads `note_text`, unused for departures), audit slot token replacement (`fill_audit_slots`), auditor structured-return instruction (`wait_auditor`), `Superseded by` line (`complete_report_links`), BACK notice (`observe_back`), and `## Not applied` (`_not_applied`). |

### B. Polling waits, stall heuristics, external projections, swallows & P1 seams (`075bed7dd`)

| Mechanism | File & lines (`075bed7dd`) | What the committed code actually does |
|---|---|---|
| Detached owner seat & auditor polling loops | `oc_relay.py:2364–2430, 4210–4333, 5239–5262` | `Runtime.wait_leg` polls `oc_seat.wait_any(sid, max_s=5)` in a loop; `Runtime.resume_leg` spawns a daemon thread running `oc_seat.cmd_resume` while polling `Runtime.stall` every 5 s; `Runtime.wait_back` polls `do_wait`/`oc_claude.wait` (5 s) then inspects OpenCode turn count or Claude `last_input_uuid`; `wait_auditor` polls `wait_leg` (5 s) + `unknown_minutes` `wait_mapping`; `wait_run` polls SQLite every 1 s (`sleep(min(1, ...))`). |
| Stall heuristic, ledger subprocess & OpenCode shell owner probe | `oc_relay.py:2432–2465, 2498–2521, 2604–2633` | `Runtime.stall` reads Claude JSONL transcripts or OpenCode `/api/session*` + `own_shells` + `oc_relay_marker` against `stall_minutes`. `Runtime.ledger` invokes `oc.sh usage_db build --since <started>` in a subprocess then opens `usage.sqlite` RO. `Runtime.process_owners` queries OpenCode `/api/debug/location` and `/api/shell`, swallowing `Exception` (`:2519`). |
| `returns.jsonl` side projection (`_observe`) | `relay_piece_checks.py:583–645` | Stages `observation_value` on `relay_piece_checks` and appends `in_series_piece_check` rows to `~/.local/state/opencode-companion/conductor-bookkeeping/<CORE>/returns.jsonl` via `conductor_bookkeeping.observe_return`, catching `Exception` into `observation_error` for later retry. |
| Guard in-memory shell-event subscription | `plugins/relay-leg-guard.ts:267–311` | `ShellOwners` / `watchShells` subscribes to `ctx.event.subscribe({ types: ["shell.created", "shell.exited", "shell.deleted"] })` to map PIDs to `sessionID` for kill-ownership checks; errors clear the map. |
| Unmigrated P1 (`fcb2fe560`) call sites at `075bed7dd` | `engine/relay/store.py:548, 555, 637..1708`; `oc_relay.py:2081, 2085`; `engine/relay/migrate.py:314, 2090`; `return_lanes.py:590, 595`; `conductor_bookkeeping.py:8679` | P1 rebuilt `Store.MODULES` to 9 modules, removed `Tx.event`/`RELAY_KINDS`, deleted `proc_witness.{proc_witness,witness_matches}`, and migrated `Room.relay_status` (`room.py:3987`) + `oc_room._t3_lines` to `engine.state.process.read_process` (`owner_process`). The named relay/caller sites still lazily import deleted `proc_witness.*`, call removed `tx.event(...)`, or read absent `owner_alive` (`spawn_owner` also invokes snapshot-relative `oc.sh`). Recorded honestly here; migration belongs to Unit 8 build, not curation. |

### C. Retired drift seams & preserved policies verified on disk

1. **Retired:** `SeriesStore` JSON+lock live files (`oc.sh relay migrate` one-time input only); live YAML/prose verdict/work-order/runner scrapers (`verdict_title`, `work_order_count`, `RUNNER_*`, `parse_piece_check`); raw `/proc/<pid>/stat` `process_start`.
2. **Authored hand-up columns (`relay_leg_handups`):** `step_up TEXT NULL`, `doubts TEXT NOT NULL DEFAULT ''`, and `flag_detail TEXT NOT NULL DEFAULT ''` committed by `RelayStore.record_handup` (`none` → SQL `NULL` for `step_up`), consumed directly by addendum and stronger-seat paths without evaluation overlay or note fallback. `RelayStore.apply_resume` commits plan/leg re-entry and explicit reopen clearing in one CAS.
3. **Preserved policies:** immutable format-3 disk evidence by SHA-256 (`relay_file_records.py`); positive first-input adoption witness (`classify_found_start` via `Room.socket` + `first_input_witness`); C2 guard in `relay-leg-guard.ts` scoped to metadata-identified relay legs/helpers via `Room.relay_roots`; format-1/2 historical read compatibility alongside default `record_format = 3`.
