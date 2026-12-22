# Boom: Room reads, full builds, owned service lanes and `prog.boom` v4

**Beacon tag:** `opc-boom`.
**Related diagrams:** [program/session View](opc-view.md), [Program Core](opc-program-core.md), [data map](opc-data-map.md), [runtime source](opc-runtime-code.md).
**Source pin:** joined commit `0520073103ad3464fdd3d97b7fc4e65d357eadbc`, tree `8a9c3c5b659388e12025edd551822c4b92baf9c0`.
**Status:** Source-checked private-branch architecture for U01 revision 4. Tests, independent acceptance and live uptake are separate evidence. V4 stays off main pending explicit Manager go and the coordinated engine/App/host restart.

## Request, execution, content and read ownership

```mermaid
flowchart TB
    CLI["CLI observation and managed requests<br/>oc_view / oc_view_now / oc_view_run"] --> ID["Recorded program resolution<br/>Boom aliases first, then Room core identity"]
    APP["Read-only App: BoomBridge and boom.js<br/>list / program / questions / answer"] --> ROOM["Room managed reads<br/>standing default or exact account key<br/>actual run, operation, owner and retry facts"]
    CLI --> ROOM
    ID --> ACCOUNT["Pure own key: canonical program + normalized question<br/>Room account freshness/cooldown<br/>actual active or publication-recovery run"]
    ACCOUNT --> HIT["Verified compatible hit or real pending run<br/>no native call on a hit"]
    ACCOUNT --> ENQ["Boom.enqueue_run<br/>registration, account/run and operation in one transaction"]
    ENQ --> WAKE["Existing boom.wake<br/>post-COMMIT hint, never state"]
    WAKE --> LOOP["Existing oc-boom.service / Boom.drive_step<br/>one standing lane + one question lane<br/>actual child handles and wait tasks"]
    LOOP --> ST["Awaited view_run --run child<br/>own I-9 claim witness"]
    LOOP --> Q["Awaited view_run --run child<br/>own I-9 claim witness"]
    ST --> PACK["Fresh deterministic standing packet<br/>300K soft target; oldest soft notes only<br/>protected core and whole rounds stay whole"]
    PACK --> WR["One shared note_writer.write call<br/>explicit default-false job-intent seam"]
    WR --> NATIVE["Existing dispatcher and native owners<br/>admission, birth, result and close"]
    Q --> FILES["Whole LF packet + exact packet-toc.md<br/>frame, references, source gaps, saved Q&A locators"]
    FILES --> ANSWER["One tool-enabled answerer<br/>run_stage_seat + _start_one<br/>carried choice, real catalog and actual prepared inputs"]
    ANSWER --> NATIVE
    WR --> DRAFT["Retained generation/account/coverage draft"]
    ANSWER --> DRAFT
    DRAFT --> PUB["publish_claimed_run<br/>fsync immutable body and exact per-run question<br/>owner-fenced Boom.publish_account"]
    PUB --> SQL[("engine.sqlite3<br/>prog.boom v4, floors 4/4<br/>8 retained prog_boom tables")]
    PUB --> CONTENT["Immutable body blobs and permanent questions<br/>saved node relations and checksums retained"]
    SQL --> ROOM
    ROOM --> VERIFY["One Boom.verify_and_load_answer<br/>content read off-snapshot<br/>exact run/record identity, including pruned heavy rows"]
    CONTENT --> VERIFY
    VERIFY --> APP
    VERIFY --> CLI
    LOOP --> RECON["Repeated I-9 reconciliation<br/>gone only: fenced owner failure<br/>retained generation: publication only"]
    RECON --> LOOP
    RECON --> PUB
    LOOP --> MAINT["Existing bounded detail/run/waiter retention<br/>idle sweep and confined reclaim<br/>one-minute opportunity while a child remains live"]
    FIND["Retained finder: fresh Room/History index<br/>separate run, actual managed caller"] --> ANSWER
```

## Source seams and invariants

- `oc_view_run.request` reads the exact account through `Room.boom(account_key=...)`; account facts are not reconstructed from historical runs. Actual operation mappings and paged active/recoverable runs keep their recorded identities. Bare-terminal questions fail with existing `no_identity` before enqueue; observation and standing reads remain.
- `oc_view_story.gather_program` and `_finalize` freshly collect evidence. Only soft working/explanatory history can be omitted, ordered by recorded creation, source order and id. Card, selected SkyView/Brief bodies, FINAL/current PREFIX, reports, decisions, current overlays and whole-round current material remain whole, even above the soft target. Complete invocation Briefs remain explicitly not known rather than inferred.
- `oc_view_summary.summarize_one` calls the one shared writer. The actual result determines backend/model/account evidence; unconfirmed model remains None. `attested_job_start=True` is explicit service intent, not proof or requester impersonation; existing native admission and the `job:oc-boom` acts decide authority.
- `oc_view_run._tool_generation` writes the complete packet and its exact TOC, then the existing answerer writes `answer.md` and optional verbatim `unchecked.md`. Size is a context/target preference, not a packet crop. `run_stage_seat` records one attempt and waits via `await_stage_seat` / `_seat_terminal_end` over `Room.session(S, live=False)` + `Room.open_state_watch()`, following Core outcome (`stop_kind` excluding intermediate `"waiting"`), purge, Part C `explicit_closed == 1` under `ended_by_act`, and non-act disappearance while holding across `stop_kind == "waiting"` (including Rule C idle eviction while waiting) and terminating non-waiting act stops as `stopped`, so answerers use direct correlated `oc.sh ask --file -` plus current-input `card --waiting` / `card --done`; `_start_one` forwards the selected pool/ladder/rung, real provider catalog, explicit exclusions, exact attachment and all actual `prepare_launch_inputs` values into `dispatch_two_tx` once. Normal OpenCode quick preparation supplies the existing quick directory and no explicit system prompt. Finder uses this adapter without borrowing the searched program as its parent.
- `Boom.drive_step` arms the existing doorbell before queue reads. The in-memory run/form attempt set prevents immediate respawn; child completion is awaited before a lane is released. A return code does not prove durable owner death. Reconciliation uses I-9 `gone` only; `alive` and `not known` hold. A distinct publication-only form can recover retained output without another native generation.
- The loop runs bounded maintenance while either lane is live. With no owned child, final reconciliation, maintenance and an armed eligible-work read end the oneshot when no unattempted work remains. `oc-boom.{service,timer}`, control-group ownership, tripwire condition and existing `TimeoutStartSec=21540` / `TimeoutStopSec=21540` remain; no detached scheduler or new deadline is introduced.
- `BoomBridge` has no producer, operation observer, cast chooser or editor. Only its list read starts the existing awaited observation CLI child. Program and exact-answer reads use Room; question history uses `Cache.questions`. An explicit non-standing answer open retains `Boom.touch`, with failed stamps and content errors visible.
- `BOOM_SCHEMA[3]` performs one FK-safe six-table stage/copy/restore transaction, physically removing dedicated cut columns and obsolete CHECK enumerations. Retained values, aliases, operations, waiter witnesses, indexes, answers and descriptive historical failure labels stay. The step does no filesystem deletion. Permanent Q&A is excluded from confined idle reclamation.

### Stage-seat terminal projection (`_seat_terminal_end`)

```mermaid
flowchart TD
    W["await_stage_seat: Room.session(S, live=False) over Room.open_state_watch()"] --> SK{"stop_kind non-empty and != 'waiting'?"}
    SK -->|"'done'"| DONE["done / done"]
    SK -->|"partial / failed / halted / handoff"| ATT["attention / stop_kind"]
    SK -->|"None or 'waiting'"| PG{"purge_state == 'purged'?"}
    PG -->|yes| DEL["gone / deleted"]
    PG -->|no| ACT{"ended_by_act?"}
    ACT -->|yes| CLS{"explicit_closed == 1?"}
    CLS -->|yes| CLOSED["stopped / closed"]
    CLS -->|no| WAIT{"stop_kind == 'waiting'?"}
    WAIT -->|yes| HOLD["Return None: keep waiting (Rule C wakes on due Mail)"]
    WAIT -->|no| ACTSTOP["stopped / stopped"]
    ACT -->|no| ENG{"Claude/Neon process=='gone'<br/>or OpenCode live_state=='stopped'?"}
    ENG -->|Claude/Neon| GONE["gone / process_gone"]
    ENG -->|OpenCode| STOP["stopped / stopped"]
    ENG -->|no| HOLD
    DONE & ATT & DEL & CLOSED & ACTSTOP & GONE & STOP --> CHK["run_stage_seat -> check(row) on final attempt deliverable"]
```

**Tolerated (`[ap:UD010Y]`):** If a Claude Boom answerer omits `oc.sh card --done --covers M-‹current›` despite `prepare_answer`'s explicit instruction, the sole Boom question lane holds until either `role:primary` acts on the existing 1-hour F5 O22 check-in deadline (`oc.sh seat close` → `stopped/closed`) or `job:oc-lifecycle` Rule C evicts the idle session at Dan's 3-hour Claude limit (`[ap:0G71TF]`, terminating cleanly as `stopped/stopped`).

The automatic selector, thread-key preparation, delta/probe/fingerprint planner, gatherer/manifest/trim stages, writer-slot wrapper, synchronous direct request and App initiation assets are deleted, not compatibility routes. JSON generation has no Workflowy marker; non-JSON generation can retain a marker-only receipt. Neither a marker nor a commit establishes completed proof, acceptance or running-source uptake.
