# Program and session View: Room facts, native decoders and read-only App Boom

**Beacon tags:** `opc-view`, `opc-pane`; related Boom slice: `opc-boom`.
**Related diagrams:** [Boom execution](opc-boom.md), [addressing](opc-addressing.md), [data map](opc-data-map.md), [runtime source](opc-runtime-code.md).
**Source pin:** joined commit `0520073103ad3464fdd3d97b7fc4e65d357eadbc`, tree `8a9c3c5b659388e12025edd551822c4b92baf9c0`.
**Status:** Source-checked private-branch After. Observation, optional generation, test results, acceptance and live activation are distinct. V4 publication and resident uptake remain Manager-controlled.

## Observation and optional generation are separate paths

```mermaid
flowchart TB
    USER["CLI view / NOW / running / recent<br/>named program and saved answers"] --> VIEW["oc_view / oc_view_now / oc_view_reports<br/>recorded grouping and shared phase vocabulary"]
    VIEW --> ROOM["Room: one managed-state reader<br/>programs, sessions, holders, reports, cards and Boom<br/>paged items/cursors; actual errors and missing facts"]
    VIEW --> DEC["Pure native conversation decoders<br/>opencode_records / claude_records / agy_records<br/>whole-round current material; qualified display excerpts"]
    VIEW --> WF["workflowy_endpoint<br/>one declared endpoint and pointer reader<br/>unmanaged authored records and named modal views"]
    VIEW --> HIST["Read-only History<br/>trimmed program/fork records, explicitly labelled"]
    VIEW --> NOSUM["Compact or --no-summary<br/>no account generation"]
    VIEW --> REQUEST["Enabled verbose standing request<br/>or one managed question"]
    REQUEST --> BOOM["Existing Boom owner and oc-boom.service<br/>full standing packet/shared writer<br/>or one question answerer; prog.boom v4"]
    VIEW --> WAIT["--wait / --wait-on<br/>Room.await_boom_runs over boom.wake<br/>ready / failed / cancelled, no seconds deadline"]
    WAIT --> ROOM
    BOOM --> ROOM
    VIEW --> FIND["Fresh finder request<br/>Room/History index and one selected stage<br/>separate from account queue"]
    FIND --> ROOM
    FIND --> HIST
    APP["Desktop and /m View sheet<br/>shared boom.js model and rendering"] --> BRIDGE["POST /api/boom / BoomBridge<br/>list / program / questions / answer only"]
    BRIDGE --> LIST["list: one awaited oc.sh view --json child<br/>usable partial data retained; invalid output is an error"]
    LIST --> VIEW
    BRIDGE --> ROOM
    BRIDGE --> QAS["Cache.questions and one verified content owner<br/>standing body or exact permanent record.answer"]
    ROOM --> QAS
    QAS --> TOUCH["Non-standing explicit open: Boom.touch<br/>retained use stamp, not generation"]
    BRIDGE --> APP
    APP --> ROOT["Handle link opens a fresh View root<br/>no composer, Send target or conversation change"]
```

## Presentation and source qualifications

- Managed identity, lifecycle, ownership and completion facts come from Room, not titles, elapsed time, proxy activity or native conversation prose. `oc_view_now.phase_token`/`phase_live` preserve actual phrases: `running` / `prompt open` mean busy, recorded waits remain waits, and absent facts stay not known. A live child does not infer its parent's exact wait state; idle is not accepted completion.
- Native bodies stay in their existing decoders. Current generation material uses whole rounds; fast display can use labelled head/tail excerpts and omitted counts. The existing bounded Claude glance reader remains a read-only decoder seam, not a second managed-state owner.
- `oc_view_story` reads program pointers, complete Room tenure pages, authored state/policy references and cut-ledger earlier records. It does not discover an invocation reading set from a root registry or message prose. Available recorded pointers are distinct from a complete current Brief assignment.
- Compact NOW, running/recent, explicit `--no-summary` and stored-answer reads do not start generation. Enabled verbose requests can enqueue due full builds, so the entire `view` command is not described as universally non-mutating. The finder also starts its one existing investigative seat. Ordinary observation never steers or resumes the viewed program.
- On NOW, the presence of `--wait SECONDS` enables the Room event wait even for zero; the number is not a deadline. The command rereads after selected runs reach terminal state. Waited text failure/cancellation returns exit 4; exit 2 can represent partial observation or invalid input. JSON preserves its source-qualified envelope. No marker is a completion or waiting authority.
- The App is read-only for generation. Its list alone uses a CLI child; selected program, question list and exact-answer reads are in process. There is no App ask/rebuild/cast/operation route, question asset or command poller. Read refresh is independent of automatic-build cooldown.
- The selected-program bridge supplies title and `detail.summary`, not the CLI's full Card/Conductor/Busy/Records projection. Richer browser renderers do not prove that the bridge provides those blocks. Source and publication ages remain separate; failed reads retain last-good slots and their old times, and late responses cannot overwrite a newer selection.
- Question selection uses the permanent record's `record.answer`, never the current standing body or the latest answer to the same words. Room detaches metadata under its snapshot, then the single Boom verifier reads/checks content off-lock. Exact older records remain readable after heavy run/account reclamation; missing managed metadata remains not known.

The diagrams describe the pinned bytes, not a full-suite pass or physical iPhone certificate. App uptake requires its restart first, then desktop and `/m` reload, with actual running-source ancestry verified. No source commit alone supplies that evidence.
