# The three engines' native conversation stores: readers (`B1 L1`), archival, and purge rules

**Beacon tag:** `opc-engine-stores`.
**Related diagrams:** [trim and History](opc-trim.md) (`opc-trim`, `opc-history`), [Neon host](opc-neon-host.md) (`opc-neon-host`), [Neon usage](opc-neon-usage.md) (`opc-neon-usage`), [stores and retention](opc-stores.md) (`opc-stores`), [host persistence](opc-host-store.md) (`opc-host-store`), [usage store](opc-usage-store.md) (`opc-usage-store`), [OpenCode sessions](opc-opencode-sessions.md) (`opc-opencode-sessions`), [OpenCode PTY outputs](opc-pty.md) (`opc-pty`).
**Status:** Replaced whole against `origin/main` `0b985ccb7` (tree `38b50182971ef8c24e1a79b3915c8e1ac4348424`) source (`scripts/{claude,agy,opencode}_records.py`, `scripts/usage_db_neon.py`, `scripts/claude_headless/{host,antigravity}.py`, `transcription-pane/claude_glance.py`, `scripts/oc_history.py`, `scripts/history_trim.py`, `config/backup.json`; `B1 L1` byte-bounded `claude_records.read_tail_records`, `O7`/`O8`, Dan `[ap:TNKX15]`, Dan `[ap:HAOAN5]`, `[ap:AOSNVP]` Items 1A–1D, and `[ap:82ZNOZ]` rev 2 / `[ap:VTKLWH]` `c0eb27854` applied). Documents exact current Before ground truth ahead of `[ap:1QSDVF]` (including live duplicated strict step-order checks and defects; proposed repair not drawn).

All three engines keep their own native conversation storage on disk. Destination 2 keeps strict separation between **state** (`engine.sqlite3`, read via `Room`), **pure conversation readers** (`scripts/{claude,opencode,agy}_records.py`, including byte-bounded `claude_records.read_tail_records` wired to `transcription-pane/claude_glance.py` in `B1 L1`), **reduced History** (`archive.sqlite3`, sole writer Unit 7 `scripts/oc_history.py`), and **first-class F2 purge/archive cleanup** (`scripts/history_trim.py`, Unit 7). At `0b985ccb7`, both Claude Code (`NativeSession._handle_hook_callback` on `UserPromptSubmit`/`PreToolUse`) and Antigravity/Neon (`Runtime._handle_hook` on `PreInvocation`/`PreToolUse`) record `sessions.transcript_path` via `sessions.record_transcript_path` CAS, while Neon transcript reading splits across `scripts/agy_records.py` and `scripts/usage_db_neon.py` with four duplicated strict `step_order_invalid` checks.

## 1. Native stores, pure readers (`B1 L1`), History capture, and F2 purge paths (`0b985ccb7`)

```mermaid
flowchart LR
    subgraph NATIVE["Native Engine Conversation Stores on Disk"]
        CL_FS["Claude Code<br/>~/.claude/projects/&lt;slug&gt;/&lt;uuid&gt;.jsonl<br/>+ subagents/&lt;agent&gt;.jsonl<br/>rowed path recorded by hook CAS in sessions.transcript_path<br/>(E1: host.py INITIALIZE_HOOKS registers PreToolUse + UserPromptSubmit)"]
        OC_FS["OpenCode<br/>~/.local/share/opencode/opencode.db<br/>accessed through OpenCode HTTP API<br/>(GET /api/session, messages, oc_delete, oc_import_session)"]
        AG_FS["Antigravity (Neon)<br/>~/.gemini/antigravity-cli/<br/>conversations/&lt;cid&gt;.db{,-wal,-shm} · annotations/&lt;cid&gt;.pbtxt<br/>brain/&lt;cid&gt;/.system_generated/logs/transcript_full.jsonl<br/>+ host run_dir (system-prompt.txt, g&lt;gen&gt;/stdout.bin, workspace/.agents/hooks.json, retained/)<br/>sessions.transcript_path recorded by Runtime._handle_hook CAS<br/>(PreInvocation/PreToolUse on conversationId == engine_session_id; Item 1A)"]
    end

    subgraph READERS["Current Readers &amp; Duplicated Neon Step-Order Checks (Before · 0b985ccb7)"]
        CL_R["scripts/claude_records.py<br/>parses JSONL turns + typed queued_delivery +<br/>byte-bounded read_tail_records (-&gt; claude_glance.py, B1 L1)<br/>(zero regex speaker classifiers)"]
        OC_R["scripts/opencode_records.py<br/>+ opencode_parts.py<br/>reads API / session_part records"]
        AG_R["scripts/agy_records.py<br/>read_transcript() raw file-order JSONL<br/>read_conversation(): Check #1 strict step &lt;= prev_step -&gt; step_order_invalid<br/>(position = all_rows[-1]['step_index']; + retained/&lt;tool_call_id&gt; via agy_result_codec)<br/>serves 9 live callers + oc_history.reduce_antigravity()"]
        AG_U["scripts/usage_db_neon.py (ingest_neon -&gt; _read_incremental_neon)<br/>does NOT call read_conversation(): uses agy_records.read_transcript()<br/>+ private _verify_step_before_offset() + private _read_chunk_from()<br/>Checks #2/#3/#4: 3 duplicated strict step &lt;= last_step -&gt; step_order_invalid<br/>(replaced-file branch unvalidated &amp; slices raw all_rows)"]
    end

    subgraph HIST["Reduced History · sole writer Unit 7 oc_history.py"]
        ARCH[("archive.sqlite3<br/>reduced History across all 3 engines<br/>+ Neon reduced-History capture fact (history_captures)<br/>+ usage_db_turns witness<br/>reduce_antigravity(): raw_bytes = rows[-1]['end'], row-order witness<br/>capture_neon(): AgyRecordError -&gt; capture_decode_failed")]
    end

    subgraph USE["Usage Ledger · usage.sqlite"]
        UDB[("usage.sqlite<br/>ingest_sessions (dev, ino, byte_offset, last_step_index)<br/>per-answer Neon counts via _extract_neon_call()")]
    end

    subgraph F2["F2 Purge &amp; Archive Rules · scripts/history_trim.py (Unit 7)"]
        CL_OC_P["Claude &amp; OpenCode (rowed + foreign:opencode:*)<br/>1) global history_lock (no per-key history_session_locks on purge)<br/>2) verified .tar.gz + fsync + SHA-256 readback<br/>3) live in-use check across target &amp; siblings (carried scan pre-C7 boot_id NULL only)<br/>4) exact member delete -&gt; purged · full restore -&gt; restored"]
        AG_P["Antigravity / Neon (PURGE-ONLY · Dan [ap:TNKX15])<br/>1) global history_lock -&gt; _neon_ofd_locks (F_OFD_SETLK on closure *.db)<br/>   calls capture_neon(under_purge_lock=True, _session_locked=True);<br/>   no per-key history_session_locks on purge (ordinary capture/restore only)<br/>2) Room.purge sole purge gate · separate short single-DB txs<br/>   _verify_all_9_facts_in_tx + history_captures/stored_turns readback<br/>   all 7 NeonCaptureError catches preserve code:detail into PurgeHold<br/>3) delete run_dir, brain, annotations, .db last -&gt; purged<br/>ZERO new .tar.gz · ZERO host-assisted native restore · ZERO host.sqlite3 tombstones"]
        FOR_P["Unowned foreign Claude &amp; Antigravity (Dan [ap:HAOAN5])<br/>unowned/unmarked + live in-use check (+ _neon_ofd_locks on foreign Neon)<br/>-&gt; deleting (members_json) -&gt; plain unlink -&gt; purged<br/>ZERO quarantine folder · ZERO undo moves"]
    end

    CL_FS --> CL_R --> ARCH
    OC_FS --> OC_R --> ARCH
    AG_FS --> AG_R --> ARCH
    AG_FS --> AG_U --> UDB
    AG_R -. "read_transcript() only<br/>(initial &amp; replaced-file)" .-> AG_U
    CL_FS --> CL_OC_P
    OC_FS --> CL_OC_P
    AG_FS --> AG_P
    ARCH -. "capture fact verified<br/>before Neon native purge" .-> AG_P
    CL_FS -. "unowned foreign:claude:*" .-> FOR_P
    AG_FS -. "unowned foreign:antigravity:*" .-> FOR_P
```

## 2. Per-engine storage, reader, lock coverage, backup, and cleanup contract (`0b985ccb7`)

| Dimension | Claude Code | OpenCode | Antigravity (Neon) |
|---|---|---|---|
| **Native store** | `~/.claude/projects/<slug>/<uuid>.jsonl` (+ subagents) + Claude host `run_dir` | `~/.local/share/opencode/opencode.db` (managed via OpenCode HTTP API) | `~/.gemini/antigravity-cli/{conversations/<cid>.db{,-wal,-shm},brain/<cid>/.system_generated/logs/transcript_full.jsonl,annotations/<cid>.pbtxt}` + host `run_dir` (`g<gen>/stdout.bin`, `system-prompt.txt`, `workspace/.agents/hooks.json`, `retained/`) |
| **Pure / current readers** | `scripts/claude_records.py` (incl. `read_tail_records` `B1 L1` for `claude_glance.py`) | `scripts/opencode_records.py` + `scripts/opencode_parts.py` | Split across two modules at `0b985ccb7`: `scripts/agy_records.py` (`read_transcript` raw file-order + `read_conversation` with Check #1 strict `step <= prev_step` and `agy_result_codec.retained_body` for live callers and `oc_history`) and `scripts/usage_db_neon.py` (`_read_incremental_neon` calling `agy_records.read_transcript` + private `_verify_step_before_offset` + private `_read_chunk_from` with Checks #2–#4 strict `step <= last_step`) |
| **Path authority** | `sessions.transcript_path` (written once per generation by `host.py` `NativeSession._handle_hook_callback` CAS; `INITIALIZE_HOOKS` registers both `PreToolUse` and `UserPromptSubmit`) + `sessions.run_dir`; carried `projects/` fallback in `history_trim._resolve_claude_rowed_paths` restricted strictly to pre-C7 `boot_id IS NULL` (`[ap:AOSNVP]` Item 1B) | `sessions.id` / OpenCode HTTP session id | `sessions.transcript_path` (recorded once per generation by `antigravity.py` `Runtime._handle_hook` CAS on `PreInvocation`/`PreToolUse` when `conversationId == engine_session_id` and `transcriptPath` validates inside `artifactDirectoryPath`; private `hooks.json` always materialized and passed via `--add-dir` when `eff_cwd != private_ws`; pre-fix warm-adopted or pre-hook NULL rows surfaced in `oc_history._archive_body` `neon_without_transcript_path` per `[ap:AOSNVP]` Item 1A) + `sessions.engine_session_id` + `sessions.run_dir` + `sessions.run_scope` |
| **Reduced History (`archive.sqlite3`)** | Captured by `oc_history.py` via `claude_records.py` | Captured by `oc_history.py` via OpenCode HTTP API | Captured by `oc_history.py` (`reduce_antigravity` -> `agy_records.read_conversation`, `raw_bytes = rows[-1]['end']`, row-order `antigravity-transcript` witness; `capture_neon` enforces `Room.purge` gate and maps `AgyRecordError` to `capture_decode_failed`); capture fact in `history_captures` read back before purge |
| **Actual OS lock coverage & transactions** | Global `history_lock` (`history-run.lock`: `LOCK_EX \| LOCK_NB` interactively, `LOCK_EX` for `job:oc-history-sweep`); per-key `history_session_locks` on `write_session(_session_locked=False)` and restore only (not on purge); separate short single-DB txs | Same unified `history_lock`; per-key `history_session_locks` on `write_session(_session_locked=False)` and restore only (not on purge); separate short single-DB txs | Same unified `history_lock`; per-key `history_session_locks` on ordinary capture/archive (`write_session(_session_locked=False)`) and restore only (never on purge); final Neon purge (`_execute_rowed_purge`, `_execute_foreign_purge`) and `deleting` recovery (`_recover_deleting_rowed`) acquire `history_lock -> _neon_ofd_locks` (`F_OFD_SETLK` `F_WRLCK` on sorted `conversations/<cid>.db`), never on ordinary live capture or `compact_month`; separate short single-DB `BEGIN IMMEDIATE` txs (`archive.sqlite3` vs `engine.sqlite3`) |
| **F2 lossless original (`.tar.gz`)** | Yes (verified SHA-256 readback before delete) | Yes (verified SHA-256 readback before delete) | **None** (`[ap:TNKX15]`: purge-only; zero new `antigravity-agy-*.tar.gz`) |
| **Post-purge restore** | Full restore via `os.link` (`host-record.json` + JSONL) | Full restore parent-first via `oc_import_session` | **Refused** (`antigravity_not_archived`); pre-cutover `antigravity-agy-*.tar.gz` files-only restore stays read-only until aged out (`§7.4:186`) |
| **Unowned foreign files** | Plain unlink delete after unowned + live-in-use checks (`[ap:HAOAN5]`) | Live HTTP API archive + delete (`foreign:opencode:*`) | Plain unlink delete after unowned + live-in-use checks under `history_lock -> _neon_ofd_locks` (`[ap:HAOAN5]`) |
| **Backup Group C scope (`[ap:TNKX15]`)** | Included (`.claude/projects`, Claude `claude-headless` files) | Handled via OpenCode's own backup group | Raw `conversations`/`brain`/`annotations` and `hooks.bin` excluded; `.config/antigravity` (Group A), rollback binary (Group J), and reduced History (Group D) kept |
| **State authority** | Never read to decide state | Active list shown only; exact inbox match used solely by pass settler | Never read to decide state; `host.sqlite3` holds zero tombstones; `Room.purge` is the sole canonical purge-state gate (`[ap:82ZNOZ]` rev 2) |

## 3. Observed Before defects at `0b985ccb7` (not yet repaired)

- **Four duplicated strict `step_order_invalid` checks across two modules:** `scripts/agy_records.py::read_conversation` (`:601–618`), `scripts/usage_db_neon.py::_read_chunk_from` (`:181–195`), and `scripts/usage_db_neon.py::_read_incremental_neon` (initial full read `:225–238` and incremental chunk boundary `:254–259`).
- **Completion-ordered parallel `("GENERIC", "MODEL")` tool results fail closed today:** when Antigravity flushes parallel tool results under one `PLANNER_RESPONSE` out of `step_index` order, `agy_records.read_conversation()` raises `step_order_invalid` (making `oc_history.capture_neon()` fail with `capture_decode_failed:step_order_invalid`, preserved into `PurgeHold` across all 7 catch sites in `history_trim.py`), `usage_db_neon.py`'s strict checks reject the transcript, `_verify_step_before_offset()` (`:112–136`) assumes the last physical line before `byte_offset` always carries `last_step_index`, and `_read_incremental_neon()`'s replaced-file branch (`:263–277`) skips step-order validation and slices raw `all_rows` after the first `step_index == old_step`.
