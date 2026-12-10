# Boom standing-account and run authority

**Beacon tag:** `opc-boom` (standing-account cache, cadence, detached run owner, writer, and `--wait` paths), with the Manager App bridge and UI under `opc-pane` (`BoomBridge`, `boomModel`, `boomMount`) and socket waiting under `opc-host-callers` (`oc_socket_wait.boom_wait`).
**Related views:** [opc-addressing.md](opc-addressing.md) (CLI `oc.sh view` / NOW / Room-backed three-backend session inventory), [opc-stores.md](opc-stores.md) (all growing stores and retention owners), [opc-host-callers.md](opc-host-callers.md) (host and local polling callers), and [opc-view.md](opc-view.md) (NEXUS View render controller, separate from Boom).

**Scope:** current standing-account and build-run state authority: where Boom accounts, active/terminal run receipts, program aliases, waiter witnesses, publication-recovery checks, failed-attempt retry cooldowns, and Manager App reuse/operation maps live today, and how CLI, waiter, detached-owner, and App paths read and mutate them. This page does not cover the full NOW list or session inventory ([opc-addressing.md](opc-addressing.md)), deterministic packet assembly and TOC folding (`oc_view_story.py`), gatherer/answerer prompt composition (`oc_view_research.py`, `oc_view_answer.py`, `oc_view_sources.py`), program search (`oc_view_find.py`), or `note_writer._write_opencode`'s cold-404 model readiness replay.

**Drawn from:** committed `origin/main` at `e18afc14` (matching `origin/erd/batch3-curation` at `82099d1e` on every Boom standing-account and run-authority path). This is the system as it actually runs today, warts included; no unbuilt proposal appears here.

## Standing-account and run authority

```mermaid
flowchart TB
    subgraph CLIENTS["CLI, Waiters, and Manager App Boom Readers"]
        UI["transcription-pane/static/boom.js (Desktop & /m)\ncreateModel (boomModel) · summaryBlock · paintDetailHead\nPOST /api/boom (list, program, questions, answer, cast, rebuild, ask, operation)\nsummaryBlock shows summary.text + summary.update.state/error only\n(no gatherer/writer/publication stage split, error code, or retry eligibility)"]
        BRIDGE["transcription-pane/boom_bridge.py (BoomBridge via server.py Handler._boom_route)\nVolatile RAM under self.lock: self.jobs, self.kept (600 s REUSE_SECONDS program cache),\nself.operations (operationId -> _Job; lost on App restart -> HTTP 404)\nSpawns bash scripts/oc.sh view --json children (run_child, PaneActivity '/api/boom')\nfor reads, rebuild/ask, and operation polling (--wait-on ‹runId› --wait 0)"]
        CLI["scripts/oc_view.py:main -> oc_view_now.py:run_now -> oc_view_summary.py:summarize_rows\noc_view_run.py:observe -> request (foreground); wait_runs polls run.json every 2 s (--wait/--wait-on)\n--refresh bypasses the failed-attempt hour; observe calls Cache.touch on display"]
        WAIT["scripts/oc_socket_wait.py:boom_wait + _boom_waiter\nReads Workflowy boom_view_run marker AP (attach_marker); polls oc_view_run.find_run every 5 s\nMutates run.json['waiters'] ({pid, start}) under cache.lock(); owner_gone -> exit 4"]
        UI -->|"POST /api/boom"| BRIDGE
    end

    subgraph STATE["Private Per-Program JSON State & Flocks (scripts/oc_view_cache.py:Cache)"]
        POLICY["scripts/oc_view_cache.py:choose_action · plan_build · full_owed · question_action\nFailed-attempt hour: attempt.at + 3600 s & run.nextAutomaticAt > now block auto-retry (--refresh bypasses)\nSuccessful-generation hour (account.at + 3600 s); 3 deltas or 24 h -> full; >300K -> gatherer\nCache.touch -> cache_sweep (6 h .sweep.lock, 7 d IDLE_SECONDS; keeps fallback + questions/*.json)"]
        ENTRY_JSON[("view-summaries/v2/‹uuid›/accounts/‹key›/entry.json\nInline account.text, configuration, cut, coverage, build, lastFullAt, deltaCount, cardPurpose, lastUseAt\nattempt {runId, state, at, nextAutomaticAt, error, quotaRefused}\n(_failed_entry writes attempt while leaving prior account untouched)")]
        RUN_JSON[("view-summaries/v2/‹uuid›/runs/‹run_id›/run.json\nStates: launching -> gathering -> rendering -> summarizing -> publishing -> ready | failed\nownerPid, ownerStart (/proc/pid/stat, no boot_id), waiters [{pid, start}], scratch,\nlocalPublished, noGeneration, fullOwed, error, nextAutomaticAt, quotaRefused, markers")]
        PROG_JSON[("view-summaries/v2/‹uuid›/program.json + .locks/{program,run-*,key-*}.lock + .cache.lock\nhandle, aliases, registry, lastUse/lastUseAt (canonical_program alias scan)\nNo background dead-owner reaper; runs prune only when whole program is 7 d idle")]
        POLICY -. "reads attempt/account/cut; cache_sweep trims idle entries" .-> ENTRY_JSON
        POLICY -. "cache_sweep inspects active ownerPid/waiters & run-*.lock" .-> RUN_JSON
    end

    subgraph OWNER["Detached Run Owner (scripts/oc_view_run.py:request · owner · _execute)"]
        CLAIM["oc_view_run.py:request + owner (holds .locks/run-‹id›.lock & key-‹key›.lock)\nJoins _active(cache, key, config, no_chinese); if not owner_alive(run), respawns spawn_owner\ngeneration.json existence check (request:340-341): failed & not localPublished & retained.is_file()\n-> state='publishing', respawn owner (skips writer & failed-attempt hour)\nDead owner stalls with zero progress until a subsequent look calls request()"]
        GATH["oc_view_story.py:gather_program -> optional oc_view_research.py:gather_research (>300K)\nUpdates run.json state='gathering' -> 'rendering' (_save_run)\nWrites research-input.json & research-manifest.txt (no typed gatherer_state/manifest_sha256)"]
        WRIT["oc_view_summary.py:summarize_one (standing, under writer_slot .writer-0..5.lock)\nor oc_view_answer.py:answer (tool questions); note_writer.py:write\nsummarize_one:664-666 keeps str(error) only (drops WriterError.code/status)\nWrites scratch/generation.json; owner death in state='summarizing' without it raises RuntimeError (no replay)"]
        PUB["oc_view_run.py:_execute publication tail (under cache.lock())\nWrites gathering.md/json, _entry_after -> save_entry, _publish_question -> questions/‹record›.json,\nsave_program, then localPublished=True -> state='ready' + rmtree(scratch)\nLate-run wart (_execute:2389-2390): old_at > account.at raises RuntimeError -> _failed_entry overwrites attempt"]
        CLAIM --> GATH --> WRIT --> PUB
    end

    subgraph BLOBS["Local Content Blobs & Run Scratch on Disk"]
        B_DISK[("view-summaries/v2/‹uuid›/ (beside entry.json / run.json / program.json)\ngathering.md + gathering.json (textSha256) · threads.json (7 d idle)\nquestions/‹record›.json (permanent question history, never swept)\nAccount body & cut live inline in entry.json (no separate blobs/‹run_id›.md or cut_path)")]
        B_SCR[("oc-scratch/opencode-companion/boom-research/‹run_id›/\nrun.json (shadow witness for cache_sweep) · research-input.json · research-manifest.txt · prompt.txt\ngeneration.json (local publication-recovery authority checked by path existence, no SHA-256)")]
    end

    BRIDGE -->|"bash scripts/oc.sh view --json"| CLI
    CLI -->|"Cache.load_entry / display / touch"| ENTRY_JSON
    CLI -->|"choose_action / plan_build / question_action"| POLICY
    CLI -->|"canonical_program / save_program"| PROG_JSON
    CLI -->|"find_run / wait_runs (2 s poll)"| RUN_JSON
    WAIT -->|"find_run (5 s poll) + _boom_waiter"| RUN_JSON
    CLI -->|"claim / join / respawn (cache.lock)"| CLAIM
    CLAIM -->|"read/write run.json & nextAutomaticAt"| RUN_JSON
    CLAIM -->|"read entry.json; _failed_entry (+3600 s)"| ENTRY_JSON
    CLAIM -. "retained.is_file() recovery check (request:340-341)" .-> B_SCR
    GATH -->|"state='gathering'/'rendering'"| RUN_JSON
    GATH -->|"research-input.json, manifest"| B_SCR
    WRIT -->|"state='summarizing'; error -> _failed_entry"| RUN_JSON
    WRIT -->|"prompt.txt & generation.json"| B_SCR
    PUB -->|"1. store_gathering & questions/*.json"| B_DISK
    PUB -->|"2. save_entry (inline text + cut)"| ENTRY_JSON
    PUB -->|"3. save_program (aliases, registry)"| PROG_JSON
    PUB -->|"4. localPublished=True -> ready"| RUN_JSON
    PUB -. "rmtree(scratch) on ready" .-> B_SCR
```

## Current authority and observed warts

- **No single typed store:** operational state lives in per-program JSON files under `~/.local/state/opencode-companion/view-summaries/v2/‹uuid›/` (`accounts/‹key›/entry.json`, `runs/‹run_id›/run.json`, `program.json`) coordinated by local `fcntl.flock` files (`.locks/`, `.cache.lock`, `.sweep.lock`, `.writer-0..5.lock`), with account bodies (`account.text`) and source cuts (`cut`) stored inline inside `entry.json`.
- **Volatile App state and subprocess polling:** `BoomBridge` (`transcription-pane/boom_bridge.py`) keeps `self.kept` (600 s program reuse) and `self.operations` (`operationId -> _Job`) in server RAM only and spawns `bash scripts/oc.sh view --json` children for reads and `--wait-on` polling; restarting the App drops `self.operations` and returns HTTP 404 to in-flight operation polls.
- **File-existence publication recovery:** `oc_view_run.request:340-341` detects an already-generated but unpublished answer by checking `Path(scratch / "generation.json").is_file()` (no SHA-256 verification and no separate `writer_state` vs `publication_state` fields); `_execute:2191` refuses to replay a sealed standing call lost mid-`summarizing` without `generation.json`, raising `RuntimeError` into the failed-attempt hour.
- **Failed-attempt hour and late-run overwrite:** `_failed_entry` and `owner`'s exception handler stamp `attempt.state = "failed"` and `nextAutomaticAt = now + 3600`, blocking automatic retries in `choose_action` and `request` for one hour unless bypassed by explicit `--refresh`. Because `_execute:2389-2390` rejects a late publication (`old_at > account.at`) by raising `RuntimeError`, `owner`'s `except` block calls `_failed_entry` and can overwrite a newer published entry's `attempt` and install a false 1-hour cooldown.
- **No background dead-owner progress:** `owner_alive` (`oc_view_run.py:73-75`) checks `/proc/‹pid›/stat` start time without `boot_id`; if a detached owner dies, its non-terminal `run.json` remains stalled until a subsequent foreground `request()` respawns it (or `oc_socket_wait.boom_wait` notices `owner_gone` and exits `4`).
- **Coarse failure projection:** `oc_view_summary.summarize_one:664-666` retains only `str(error)` from `note_writer.WriterError`, dropping `WriterError.code` and `WriterError.status`, and `static/boom.js:summaryBlock` renders only `summary.update.state` and `summary.update.error` without stage separation or explicit retry eligibility.
