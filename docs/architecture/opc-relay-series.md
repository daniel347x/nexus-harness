# The Series Relay — State Store, Landing Checks, Piece Checks & Scrapers (Current State)

**Beacon tag:** `opc-relay-series` (Slice Catalog `[ap:C11LLO]`).
Related tags: `opc-engine`, `opc-room-api`, `opc-program-core`, `opc-basic`.
Not covered here: the proxy's `oc_relay_marker` module (outside this slice).
Neighbouring diagrams keep their own depth: [Program Core](opc-program-core.md),
[seat lifecycle](opc-seat-lifecycle.md), [data map](opc-data-map.md), and [stores](opc-stores.md).

**Drawn from:** committed `origin/main` at `c7d57c6eb9ba0a3c35333d1cff6c30c40ff127e8` (tree
`3cf368bad4eb606e8cf34e2819c6b9bd455775e7`). This page describes what the codebase actually does
today — per-series JSON+lock files (`SeriesStore`, outside `engine.sqlite3`), raw `/proc/<pid>/stat`
owner checks, live YAML fence and prose scrapers for piece plans, standing lines, addenda, piece
checks, audit titles, WorkOrders, and test runners, alongside immutable format-3 evidence files on
disk and the OpenCode relay-leg guard plugin. It draws no unbuilt future architecture.

---

## 1. Current Series Relay components, storage, and external boundaries

Today `scripts/engine/store.py:MODULES` lists 11 modules (`engine`, `seats`, `meta`, `sb`, `desk`,
`alloc`, `mark`, `msg`, `strand`, `dk`, `prog`) — **`"relay"` does not exist in `engine.sqlite3`**.
Every series' operational state lives in one private JSON + `.lock` pair under
`~/.local/state/opencode-companion/relay/<CORE>.json` (schema `"relay-series/1"`), owned by a
detached `oc.sh relay --owner [ap:CORE]` process identified via `/proc/<pid>/stat` field 19.

```mermaid
flowchart TB
    subgraph CLI["CLI Entry Points (scripts/oc_relay.py · 6,152 L)"]
        CMD["oc.sh relay<br/>start · wait · status · resume · cancel<br/>seats · prescreen · evidence · artifacts<br/>(internal detached: --owner [ap:CORE])"]
    end

    subgraph STATE["Private Per-Series JSON + Lock Store (Outside engine.sqlite3)"]
        SS["SeriesStore (L1587): ~/.local/state/opencode-companion/relay/&lt;CORE&gt;.json<br/>+ &lt;CORE&gt;.lock (fcntl.flock LOCK_EX dual-written journal)<br/>schema='relay-series/1' · revision counter · legs/done/spills/pending/audit/piece_checks"]
        PID["process_start(pid) (L1660) · owner_alive() (L1669)<br/>Reads /proc/&lt;pid&gt;/stat field 19 (starttime only; NO boot_id)"]
    end

    subgraph SCRAPERS["Live Workflowy YAML &amp; Prose Scrapers"]
        PLAN["parse_piece_block() (L164): YAML pieces: fence<br/>standing_lines() (L239): S1..Sn regex + [binding]"]
        ADD["parse_leg_header() (L266): YAML series_leg:<br/>parse_addendum() (L339): newest ## Result YAML addendum (&lt;=1500 chars)"]
        PCHK["relay_piece_checks.py:parse_piece_check() (L48)<br/>PIECE CHECK · &lt;piece&gt; · &lt;verdict&gt; · &lt;reason&gt; outside fences"]
        AUD["findings_complete() (L3589) · verdict_title() (L3596: ⚖️ GO|AMEND conf:)<br/>work_order_count() (L3602: children / numbered lines / headings)"]
        TEST["prescreen_runner_excerpt() (L5714)<br/>RUNNER_TOTAL_LINE · RUNNER_FAILURE_LINE · RUNNER_FAILURE_NAME_LINE"]
    end

    subgraph EVIDENCE["Runtime Adapters, Guard Plugin &amp; Format-3 Evidence"]
        RT["Runtime (L1688): Room.socket find_session() · first_input_witness()<br/>WorkflowyHTTP · git · oc_usage_db ledger"]
        GUARD["plugins/relay-leg-guard.ts:setupRelayLegGuard (L396)<br/>Reads ~/.local/state/.../relay/*.json roots; refuses C2 commands in legs/helpers"]
        FILES["SCRATCH/relay/&lt;CORE&gt;/* (immutable format-3 JSON artifacts)<br/>scripts/relay_file_records.py:write_artifact · file_locator · read_locator (SHA-256)"]
        WF["Workflowy Series Root · Leg Sockets · Evidence Dock · Pre-screen · Series Report"]
    end

    CMD <--> SS
    CMD --> PID
    CMD --> RT
    WF -->|"read &amp; re-parse"| PLAN & ADD & PCHK & AUD
    TEST --> WF
    RT <--> WF
    RT -->|"stage immutable files"| FILES
    SS -.->|"read-only roots"| GUARD
```

---

## 2. Owner loop, C1–C17 landing gate, delegated piece checks & series close

```mermaid
flowchart TD
    ST["start() (L3083)<br/>validate_start() · register_series_artifacts()<br/>spawn_owner() detached"] --> OWN["owner() (L4231): one leg at a time"]
    OWN --> NEXT["prepare_next() (L4181)<br/>next_seat() (L417): ready transitive deps, stop at check:'after'"]
    NEXT -->|"all done or cap"| CLOSE["close_series() (L3904)<br/>build_prescreen() (L5894) -&gt; stage/publish format-3 blind+open JSON"]
    NEXT -->|"next leg prepared"| RUN["start_with_fallback() (L4033) / defer_step_up() (L4141)<br/>classify_found_start() adopts only via first_input_witness"]
    RUN --> GATE["landing_check() (L1514): fixed table C1..C17<br/>(C2 destructive_scan · C10 test_integrity_delta · C14a row_c14a)<br/>build_facts() · append_evaluation_facts()"]
    GATE -->|"BACK (1 retry)"| BACK["send_back() (L3971) / observe_back()"] --> GATE
    GATE -->|"credited"| OWN
    GATE -->|"C14a held + delegation armed"| PC["relay_piece_checks.advance_piece_checks() (L699)<br/>piece_check_packet() -&gt; parse_piece_check() -&gt; _observe() (returns.jsonl)<br/>_finish_phase() applies cheap reopens via resume_legs"]
    PC -->|"continued"| OWN
    PC -->|"escalated / stop"| STOP["Journaled stop (Conductor woken)<br/>resumed via oc.sh relay resume (L4886)"]
    CLOSE --> AUDIT["run_audit_pair() (L3804)<br/>finder (findings_complete) -&gt; adjudicator (verdict_title + work_order_count)"]
    AUDIT --> REP["write_report() (L3227) · complete_report_links() (L3867)"]
```

---

## 3. Ground-truth inventory of live scrapers, YAML grammars & enums (`@c7d57c6eb`)

| File | Symbol / regex (line) | Exact live `@c7d57c6eb` contract / scraped grammar |
|---|---|---|
| `scripts/oc_relay.py` | `parse_piece_block` (`L164–236`) | Parses fenced `pieces:` YAML from standing prompt. Live enums: `risk in ("low", "high")` (**no `'medium'`**); `route is None` when `risk == "low"`, else `route in ("decide", "tests-first", "frontier")` (**no `'cheap'`**); `check in (None, "after")`; `series.push in ("required", "none")`. |
| `scripts/oc_relay.py` | `standing_lines` (`L239–253`) | Scans unfenced standing-prompt prose with `^\s*(?:[-*]\s+)?\[?(S\d+)\]?(?::\|\s\|[.·])\s*(.*)$`; marks `binding = "[binding]" in match[2]`. |
| `scripts/oc_relay.py` | `ROLES` (`L256–260`), `parse_leg_header` (`L266–295`) | Parses fenced `series_leg:` YAML. Live roles: `"step-down implementer"`, `"step-up implementer"`, `"implementer"` (mapped to `STEP_DOWN_IMPLEMENTER`, `STEP_UP_IMPLEMENTER`, `IMPLEMENTER`). |
| `scripts/oc_relay.py` | `parse_addendum` (`L339–415`) | Uses `oc_landing.read_landing` to locate the newest `## Result`, then parses fenced `addendum:` YAML (`<= 1,500` chars). Live enums: `landing in ("next", "continues", "blocked", "done")` (**uses `'next'`, not `'partial'`**); `confidence in ("high", "medium", "low")` (**uses `'medium'`**); `flag in ("none", "question", "contract", "scope", "failure")`. |
| `scripts/oc_relay.py` | `SeriesStore` (`L1587–1658`), `state_root` (`L1583`), `validate_start` (`L2392–2408`) | Persists `schema: "relay-series/1"`, `revision`, `record_format` (`1` legacy / `2` stored / `3` default file-backed), `plan`, `cast`, `legs`, `done`, `reopened`, `spills`, `pending`, `addenda`, `flags`, `piece_checks`, `audit`, `prescreen`, `ownerPid`, `ownerStart` in `<CORE>.json` + dual-written `<CORE>.lock`. |
| `scripts/oc_relay.py` | `process_start` (`L1660`), `owner_alive` (`L1669`), `spawn_owner` (`L1673`) | Checks `/proc/<pid>/stat` field 19 (`starttime`) directly (not `proc_witness`, no `boot_id`, rejects zombie `'Z'`). |
| `scripts/oc_relay.py` | `landing_check` (`L1514`), `destructive_scan` (`L622`), `test_integrity_delta` (`L1146`), `row_c14a` (`L1480`) | Runs fixed check table (`C1..C17`, `C3a`, `C14a`, `L1`, `L2`, `W`, `W2`, `F`): C2 shell scan, C10 Python AST + lexical test-integrity delta, C14a piece-check hold gate. |
| `scripts/oc_relay.py` | `findings_complete` (`L3589`), `verdict_title` (`L3596`), `work_order_count` (`L3602`) | Scrapes finder `## Findings` + `## Coverage` headings; scrapes adjudicator title with `⚖️\s+(GO\|AMEND)\b.*?\bconf:\s*(high\|med\|low)\b` (**uses `'med'`, omits `NO_GO`**); counts `WorkOrder` children, numbered `^\d+[.)]` lines, or structured headings. |
| `scripts/oc_relay.py` | `RUNNER_TOTAL_LINE` (`L5704`), `RUNNER_FAILURE_LINE` (`L5707`), `RUNNER_FAILURE_NAME_LINE` (`L5711`), `prescreen_runner_excerpt` (`L5714`) | Scrapes pytest / Node TAP / browser-check totals and failure names out of raw stdout/stderr lines for pre-screen summaries. |
| `scripts/relay_piece_checks.py` | `CHECK_MENU` (`L32`), `LINE_RE` (`L33–35`), `parse_piece_check` (`L48–81`), `advance_piece_checks` (`L699`), `_observe` (`L656`), `_finish_phase` (`L1044`) | Parses exactly one unfenced `PIECE CHECK · <piece> · (accept\|repair: cheap\|repair: frontier\|contract) · <reason>` line from the checker's Workflowy note; stores checker state inside `SeriesStore` and appends `in_series_piece_check` rows to program `returns.jsonl`. |
| `scripts/relay_file_records.py` | `write_artifact` (`L33`), `file_locator` (`L60`), `read_locator` (`L73`) | Stages canonical sorted JSON files atomically under `SCRATCH/relay/<CORE>/` with exact byte-count + SHA-256 locators; `read_locator` verifies digests on read without modifying files. |
| `plugins/relay-leg-guard.ts` | `relayRoots` (`L184`), `commandRefusal` (`L305`), `relayScope` (`L363`), `setupRelayLegGuard` (`L396`) | Reads `~/.local/state/opencode-companion/relay/*.json` read-only for `worktree` & `scratch` roots and refuses C2 destructive commands inside `IMPL.primary`/`IMPL.step_up` leg sessions and their helpers. |

---

## 4. Current drift seams and preserved deliberate policies

### Structural drift seams in `@c7d57c6eb`
1. **State outside `engine.sqlite3`:** `SeriesStore` keeps all live series, piece, leg, piece-check, and audit state in private JSON+lock files, invisible to `Room` and decoupled from `Store.write` event ordering.
2. **Prose/YAML parsing as operational authority:** Leg hand-ups (`addendum:` YAML), standing lines (`S1..Sn`), delegated piece checks (`PIECE CHECK · ...`), audit verdicts (`⚖️ GO|AMEND`), WorkOrder counts, and test-runner totals are all re-scraped from Workflowy notes or raw logs rather than recorded through structured CLI verbs.
3. **Internal enum drift already present:** `parse_addendum` requires `confidence: medium` while `verdict_title` requires `conf: med`; `parse_piece_block` leaves `route` as `None` for low-risk pieces (`risk` is `low|high` only); `verdict_title` does not match `NO_GO`.
4. **Raw `/proc/<pid>/stat` witness:** `process_start` lacks boot-id verification (unlike shared process-witness checks).

### Deliberate policies enforced today
1. **Immutable format-3 disk evidence by SHA-256:** Large leg evaluations, pre-screen blind/open bundles, and report details live as immutable canonical JSON files under `SCRATCH/relay/<CORE>/` referenced by `relay_file_records.file_locator` (never stuffed wholesale into Workflowy notes or SQLite).
2. **Positive first-input adoption witness (`classify_found_start`):** A session discovered on a leg's socket is adopted only on an exact accepted-input receipt (`Room.socket` + `first_input_witness`), never by phase alone.
3. **C2 destructive-command guard (`relay-leg-guard.ts`):** Refuses named destructive commands only in metadata-identified relay legs and their helpers, leaving auditors and read-only commands untouched.
4. **Format 1 / 2 read compatibility:** New series default to `record_format = 3` (`--records legacy` sets `1`); recovery and reporting continue reading existing format-2 notes.
