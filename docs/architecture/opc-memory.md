# Manager memory: stores, authorship attribution, record kinds, seat launches, and Desk authority

**Beacon tags:** `opc-memory` (this page), with `opc-memory-time` ([diagram](opc-memory-time.md)), `opc-export` ([diagram](opc-export.md)), `opc-desk-rulings` ([diagram](opc-desk-rulings.md)), `opc-desk-delivery` ([diagram](opc-desk.md)), `opc-record-kinds` ([diagram](opc-program-core.md)), and `opc-usage-store` ([diagram](opc-usage-store.md)).
**Current state at commit `28dab6a91`:** live Desk commands run on `engine.sqlite3` (`engine.desk.Desk` + `engine.dk.Docket` + `engine.msg.Mail`), L4 claims live in `claims.sqlite3` (`ClaimsStore`), `index.sqlite3` is schema v3 (`PRAGMA user_version == 3`, `config/memory_vocab.toml`), and History stores V4 `session_turns` (`SCHEMA_VERSION=3, ARCHIVE_VERSION=4`).
**Scope:**
1. Every memory store, writer, lock, private cache, and retention boundary.
2. Speaker / Reply / Refine authorship classification, V4 History carriers, App-note model classification/verification, and live Manager/Desk conversation feeds.
3. Record-kind reads (`labels.kind_of_title` / `_stored_kind`) and their silent title/tag/path fallbacks.
4. Memory and Desk seat launches (`memory/seats.start_seat`, `claims._start_run`, `first-inputs/<sid>.json` recovery records, `oc_desk.cmd_run`/`cmd_ask_proxy`).

---

## 1. Stores, writers, locks, and live Desk/Index boundaries

```mermaid
flowchart TB
    subgraph NX["nexus-data/memory/ (Git · ~/nexus-data after relocate)"]
        RUL["rulings/YYYY/MM/DD/DR-*.md + open-cards.json<br/>pre-cutover history only; live Desk &amp; L5 ingest read engine.sqlite3"]
        CLM["claims/*.md + horizon.md<br/>strictly one-way S10 rendered views of claims.sqlite3 (no ingest reads them)"]
        MOD["README.md (legacy desk-modes.yaml superseded by engine desk_modes table)"]
    end
    WL[("writer.lock + waiting mark<br/>Repo.foreground() blocking turn")]
    subgraph ST["~/.local/state/opencode-companion/"]
        REQ["memory/requests/active/ -> done/<br/>serialized by requests.lock"]
        RUNS["memory/desk/runs/DK-*/<br/>drafts/ &amp; rounds/ scratch ONLY (run.json &amp; cards.json retired)<br/>trimmed >30 d terminal via retention.trim_desk_runs (reads desk_runs.state)"]
        ILK["memory/ingest.lock (non-blocking flock)"]
        LOG["memory/ingest.log (append-only JSONL, unbounded)"]
        CR["memory/claims/run.lock (non-blocking flock)"]
        CDB[("memory/claims.sqlite3 (0600, WAL, FULL)<br/>9 tables: sole L4 claims &amp; CW runs authority (backup Group P)")]
        NPCA["memory/app-note-parts/‹sha›.json + calls.jsonl<br/>memory/app-note-verification/‹hash›.json<br/>private model-classification &amp; verification caches"]
        FIN["first-inputs/‹sid›.json (7 d retention; .part+rename)<br/>warn-only write in oc_seat.record_first_input;<br/>read-back verified for proxy seats by memory/seats._verify_persisted_first_input"]
    end
    subgraph CA["~/.cache/opencode-companion/memory/"]
        IDX[("index.sqlite3 (WAL, schema v3)<br/>index_manifest · ingest_watermarks · source_watermarks<br/>docs (export_state / adjudication_state) · chunks · FTS5 · vec · edges<br/>L5 rows at desk:DR-* (l5_desk watermark)")]
        VEC["vectors/*.npy (normalized-q4-v1 matrices)<br/>rebuilt inline by first reader when vec_generation moves"]
        RCH[("desk-rulings.sqlite3 (legacy cache)<br/>NOT read by live Desk or L5 ingest")]
    end
    ENG[("engine.sqlite3<br/>desk_runs · desk_items · desk_rulings · desk_modes · desk_proxy_*<br/>dk_* (Docket) · msg_messages (Mail) · meta_records (record kinds)")]
    MW["MemoryWriter.submit -> gitwriter.drain<br/>(one-way S10 claims/horizon/README + HTML artifacts)"]
    DESK["oc.sh desk (cmd_run, cmd_rule, cmd_finish, cmd_fate, cmd_mode, cmd_ask_proxy)<br/>_open_live_desk -> Desk.require_live (exit 75 pre-flip)<br/>cmd_rule &amp; cmd_finish commit (desk, dk, msg) atomically; spawn detached L5 ingest"]
    CLW["claim writer: mem claim add · claims horizon · claims run (_start_run)"]
    ING["oc.sh mem ingest (15-min timer :13 :28 :43 :58)<br/>L1 History/live · L2 WF docks · L3 nexus-data · L4 ClaimsStore · L5 Desk.reader · L6 Docks · App notes"]
    SRCH["Readers: oc_desk (cmd_rule, cmd_ask_proxy) -> open_reader (mode=ro, strict v3)<br/>oc_mem.main (search, show, walk, status) -> STILL opens open_index (read-write!)"]

    DESK -->|"atomic (desk, dk, msg) tx"| ENG
    DESK -->|"drafts/rounds scratch"| RUNS
    DESK -. "open_reader (mode=ro, strict v3)" .-> IDX
    CLW -->|"SQLite-first"| CDB
    CLW -->|"one-way S10 render"| MW
    MW --> REQ & WL
    WL --> CLM & MOD
    ING -->|"non-blocking flock"| ILK
    ING --> IDX & LOG & NPCA
    ING -.->|"L3 pinned commit"| NX
    ING -.->|"L4 ClaimsStore.changed_since"| CDB
    ING -.->|"L5 Desk.reader (exit 75 pre-flip)"| ENG
    SRCH -->|"open_index (RW + incremental_vacuum on converted DB!)"| IDX
    SRCH -->|"stale vec_generation: inline rebuild"| VEC
```

---

## 2. L1 speaker / Reply / Refine attribution, record kinds, and memory seat launches

```mermaid
flowchart LR
    subgraph L1_SRC["L1 / L3 Conversation &amp; Note Sources"]
        HIST[("history/archive.sqlite3 (schema 3, archive_version 4)<br/>session_turns: persisted author_kind CHECK + offset segments<br/>oc_history.classify_turn_metadata writes at archive time<br/>(+ derived host-rows.sqlite3 inventory cache)")]
        LIVE_CC["Live Claude JSONL (~/.claude/projects/‹sanitized-cwd›)<br/>Host state check for Manager role (l1_history:593-611)<br/>Swallows source failures into info lines"]
        LIVE_AGY["Live Neon (manager_turns.AntigravityLive)<br/>Room.sessions -> adapters/agy_transcript.read_session<br/>+ direct RO host.sqlite3 read_synthetic_steps (agy_sends/agy_sources)"]
        APPN["App Notes (app_notes.read_sources)<br/>Room.notes(state='live', include_parts=True)<br/>Structured mark_note_parts bypasses classifier;<br/>legacy/edited notes -> note_parts.classify + note_verification.verify"]
    end

    subgraph CLASS["Authorship &amp; Record-Kind Classifiers (Current Heuristics)"]
        L1C["l1_history.classify_turn (fixed cascade when not persisted V4)<br/>1. origin drop (task-notification/synthetic/relay/interrupt)<br/>2. oc_steer LABEL_HEAD (dan -> relayed; other -> drop) &amp; LABEL_TAIL from<br/>3. 18 SCRIPTED_HEADS regexes + MANAGER_COORDINATION -> drop<br/>4. parse_replies: unfenced '---' + literal '↩ REPLY TO...' + 'User says:' + 'Turn id:'<br/>   -> Dan text + L3 reply_document ('reply-context', program-agent)<br/>5. FALLBACK DEFAULT: Verdict('dan', 'default', text)!<br/>paragraph_class: fences/JSON/terminal>=50%->pasted; tables/APs->unsure; else said"]
        NPC["App-Note Classifiers (Sealed Opus Calls)<br/>note_parts.labelled (checksum-covered headers) -> else note_parts.classify<br/>(cached in app-note-parts/‹sha›.json; span check fail -> all-summary L3)<br/>note_verification.verify (cached in app-note-verification/‹hash›.json)"]
        RK["labels.kind_of_title(title, tags, path)<br/>1. _stored_kind(ap): 1 process-scoped Store.reader (atexit);<br/>   SWALLOWS ALL EXCEPTIONS -> None (NEVER retried!)<br/>2. record_kinds.retrieval_kind_of (socket -> result search category only)<br/>3. ~30 ordered title-emoji/prefix, prog-* tag &amp; path regex rules<br/>(L2/L3 author also regexes 'Manager-Session-NNN writes' &amp; 🚜 Forklift)"]
    end

    subgraph SEATS["Memory &amp; Desk Seat Launch Seam (scripts/memory/seats.py)"]
        CLM_RUN["claims.cmd_claims_run -> _start_run<br/>Non-blocking claims/run.lock · oc_claude.status previous-seat busy check<br/>Creates CW run row in claims.sqlite3 BEFORE launch<br/>Runs _ingest('1,2') subprocess (timeout 3600 s) -> builds DigestBundles"]
        DSK_RUN["oc_desk.cmd_run / cmd_ask_proxy / _ExplainCard<br/>Desk offer CAS -> preallocates new_input_ids() -> desk_proxy_rounds claim<br/>proxy_first_input_state checks exact msg_id/receipt (never resends uncertain)<br/>_ExplainCard adopts existing report pages by title regex 'HTML report · DR-...'"]
        START["memory/seats.start_seat(kind, run_dir, first_message)<br/>1. background_seat_policy.check_launch (Neon excluded)<br/>2. Dan's no-GPT Desk/proxy refusal (openai/gpt- -> SeatError)<br/>3. Reads agents/memory/‹kind›.md from latest_published_root<br/>4. Proxy seats: oc_seat.record_first_input (warn-only!) -> _verify_persisted_first_input<br/>   MUST read back exact first-inputs/‹sid›.json byte-for-byte before host launch<br/>5. Vocab birth stamp + launch on Claude host or inline OpenCode"]
    end

    HIST -->|"V4 non-unknown_legacy: slices persisted segments (no reclassify)"| IDX2[("index.sqlite3<br/>L1 Dan words · L3 agent/reply/note-summary")]
    HIST -->|"unknown_legacy"| L1C --> IDX2
    LIVE_CC & LIVE_AGY --> L1C
    APPN -->|"mark_note_parts present"| IDX2
    APPN -->|"legacy/edited"| NPC --> IDX2
    RK --> IDX2
    CLM_RUN & DSK_RUN --> START --> FIN2[("first-inputs/‹sid›.json")]
```

---

## 3. Store table, read entry, and honest current-state ledger (`28dab6a91`)

| Store | Writers | Lock | Retention / caveats today |
|---|---|---|---|
| `engine.sqlite3` (`desk_*`, `dk_*`, `msg_*`, `meta_records`) | `engine.desk.Desk`, `engine.dk.Docket`, `engine.msg.Mail`, `Meta` | SQLite WAL + module `Store.write` transactions | Live authority for Desk runs, items, rulings, modes (`desk_modes`), proxy rounds, Docket decisions, and Mail; pre-flip commands exit 75 (`_open_live_desk`). |
| `claims.sqlite3` (`~/.local/state/.../memory/`, `0600`, WAL, FULL) | `ClaimsStore` (`mem claim add`, `claims horizon`, `claims run`, `import-legacy`) | `claims/run.lock` (non-blocking) + SQLite `timeout=15 s` | Durable L4 authority (Group `P`); `nexus-data/memory/claims/*.md` and `horizon.md` are strictly one-way S10 rendered views. |
| `index.sqlite3` (`~/.cache/.../memory/`, WAL, schema v3) | `cmd_ingest` (L1–L6 + App notes), `mem embed`, `vectors.maintain`, `compact.run`, AND every `open_index` reader | `ingest.lock` (non-blocking) + SQLite `timeout=10 s` | `retention.prune` deletes aged L2 (730 d), L3 (180 d), L5 (730 d). `oc_desk.cmd_rule` and `cmd_ask_proxy` use strict read-only `open_reader` (`mode=ro`, refuses v2); **`oc_mem.main` (`search`, `show`, `walk`, `status`) STILL calls read-write `open_index`**, which can wait 10 s on ingest or run `PRAGMA incremental_vacuum` on a converted DB. |
| `vectors/*.npy` | First reader whose `vec_generation` mismatches (`vectors.source`) or `vectors.maintain` | Temp file + `os.replace` (no lock) | Rebuilt inline by readers on any generation bump. |
| `app-note-parts/` & `app-note-verification/` | `note_parts.classify`, `note_verification.verify` | None (per-hash JSON + `calls.jsonl`) | Private caches for sealed Opus authorship classification and independent verification; failed verification/span checks fall back to flagged L3 `summary`. |
| `first-inputs/<sid>.json` | `oc_seat.record_first_input` (warn-only on failure) | Atomic `.part` + rename | 7-day retention; `memory/seats._verify_persisted_first_input` reads back byte-for-byte before launching proxy seats (`seats.py:34-56, 120-124, 147-151`). |
| `desk/runs/DK-*/` | `oc_desk` (`drafts/`, `rounds/round-N.answers.txt`) | None (`run.json` & `cards.json` retired) | Trimmed >30 d terminal by `retention.trim_desk_runs` using `desk_runs.state`. |
| `ingest.log` | `cmd_ingest`, `mem embed` | None | Append-only JSONL; grows without bound (`status_data` reads whole file). |
| `requests/active/` & `done/` | `MemoryWriter` / `gitwriter.drain` | `requests.lock` → `writer.lock` | `done` 24 h, `failed` 7 d, `uncertain` kept until resolved. |

- **Critical authorship & fallback seams (`28dab6a91`):**
  1. **Default-Dan fallback (`l1_history.py:130-165`):** any user turn not carrying persisted V4 `session_turns` authorship, a drop `origin`, an `oc_steer` `LABEL_HEAD`/`LABEL_TAIL`, or one of 18 `SCRIPTED_HEADS` regexes defaults to `Verdict("dan", "default", text)`. There is no first-class join from conversation turns to Mail rows; `oc_history.py:395-455` runs this same classifier at archive time to write V4 `session_turns` (`author_kind` + offset segments), after which `l1_history` trusts persisted V4 segments verbatim (`unknown_legacy` alone is reclassified).
  2. **Reply/Refine text parsing (`l1_history.py:61-111, 206-226`):** relies on unfenced `\n\n---\n\n`, literal `**↩ REPLY TO AN EARLIER MESSAGE/TOOL CALL.**`, `User says:`, and `Turn id:` prose; Reply context becomes an L3 `reply-context` companion (`author=program-agent`).
  3. **Silent record-kind swallow (`labels.py:128-201`):** `_stored_kind` opens one process-scoped `Store.reader()` (`_KIND_STORE_TRIED`, `atexit`), swallows **every** exception to `None`, and never retries; `kind_of_title` then silently falls through ~30 ordered title-emoji, tag, and path regex rules. L2 (`l2_sessions.py:241-245`) and L3 (`l3_nexus.py:374-399`) also infer `forklift` and `Manager-Session-NNN writes` from titles.
  4. **Desk conversation feed (`manager_turns.py:83-85, 114-154, 542-548`):** discovers live Claude JSONL by sanitizing `cwd` into a `~/.claude/projects/` directory name, asks host `state` for Manager role (`l1_history.py:609-611`), discovers live Neon Managers via `Room.sessions` + `adapters/agy_transcript.read_session` + direct RO `host.sqlite3` `read_synthetic_steps`, and swallows per-source failures so `desk_feed` never raises.
  5. **Timers (see detail below):** `oc-mem-ingest.timer` (every 15 min at `:13,:28,:43,:58`, `TimeoutStartSec=840`) and `oc-mem-claims.timer` (hourly at `:30` UTC under `claims/run.lock`, one finished run per claims day from 12:30 UTC).
- `oc-mem-ingest.timer`: every 15 minutes at :13, :28, :43, :58 (`TimeoutStartSec=840`, idle I/O). Levels 1 to 6,
  App notes, then immediate L1 and L2 vectors and hourly L3 to L6 vectors. After publication, the
  L5 leg returns exit 75 until the protocol flip; no fallback source is used.
- `oc-mem-claims.timer`: hourly at :30 UTC, `mem claims run --no-wait` under `claims/run.lock`: one finished run a
  claims day (from 12:30 UTC). A firing exits at once when one finished that day; a running run whose Claude session
  the host reports alive waits under an hour and past it is closed through `seat_turn.close` (Dan's one-hour cutoff);
  a closed or gone run is marked `failed` with one `role:primary` notice (`oc_engine.send`), then a new run starts.
  The default window anchors on the newest `finished` run only. Its seat writes claims through
  `MemoryWriter.submit` + `complete`.

## Where it is fragile today

- **The read entry is still a writer's entry (until M1/D-2).** `open_index` opens read-write and commits; on a
  converted file every open reclaims pages. Remaining `open_index` readers can wait up to 10 s
  behind an ingest and then fail; `open_reader` avoids that write-lock wait for D-2.
- **A search can still rebuild `vectors/` (until M1).** One global `vec_generation` is bumped by `store.upsert_doc`
  when it replaces an existing document, by `embed.save_vectors` when it saves at least one vector, and by `compact`
  in the new file. The next search then rebuilds each level it scores before it answers: read-only to SQLite, a write
  to the filesystem, and a read that grows with the level.
- **Run folders and `ingest.log` still grow (until the D-4 flip and M1's trim).** `oc_desk.main` no longer scans run
  folders before writes, so historical folders no longer slow Desk commands, but they are not yet packed or trimmed
  by age before cutover; the terminal-state trim above takes over afterwards. `ingest.log` still
  grows without bound.
- **The live Git working copy stays on E: behind 9P until the Manager runs `oc.sh export relocate --to ~/nexus-data --apply`.**
  S10.5 is landed on `main` (with `gitwriter.recover` / `git-intent.json` deleted); commits move onto Linux ext4 once
  that one quiet-moment move completes.

Code: `config/memory_vocab.toml` (the closed vocabulary), `scripts/memory/vocab.py` (`load_vocab`,
`split_doc_key`, `format_doc_key`, `validate_enum`), `scripts/memory/claims_store.py` (`ClaimsStore`,
`changed_since`, `import_from_git`),
`scripts/memory/gitwriter.py` (`MemoryWriter`, `drain`, `claim_delivery`, `record_dispatched`,
`reconcile_delivery`, `resolve_delivery`, `advance_active`, `migrate_unsynced_runs_once`),
`scripts/memory/l45_files.py` (`claim_document`, `ruling_document`, `ingest_claims`, `ingest_rulings`),
`scripts/memory/store.py` (`open_index`, `open_reader`, `Index.commit`, `upsert_doc`),
`scripts/memory/retention.py` (`prune`, `trim_desk_runs`, `cutoff_ms`), `scripts/memory/vectors.py` (`source`,
`level_matrix`, `build_matrix`, `maintain`), `scripts/oc_mem.py` (`main`, `cmd_ingest`, `status_data`, `append_log`),
`scripts/oc_desk.py` (`cmd_rule`, `ingest_level5`), `scripts/record_kinds.py` (`retrieval_kind_of`),
`scripts/memory/labels.py` (`kind_of_title`), `scripts/memory/claims.py`, `scripts/memory/units.py`, units
`scripts/systemd/oc-mem-{ingest,claims}.{timer,service}`.
