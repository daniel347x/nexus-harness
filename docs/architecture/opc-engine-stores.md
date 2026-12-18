# The three engines' native conversation stores: readers (`B1 L1`), archival, and purge rules

**Beacon tag:** `opc-engine-stores`.
**Related diagrams:** [trim and History](opc-trim.md) (`opc-trim`, `opc-history`), [stores and retention](opc-stores.md) (`opc-stores`), [host persistence](opc-host-store.md) (`opc-host-store`), [usage store](opc-usage-store.md) (`opc-usage-store`), [OpenCode sessions](opc-opencode-sessions.md) (`opc-opencode-sessions`), [OpenCode PTY outputs](opc-pty.md) (`opc-pty`).
**Status:** Replaced whole against merged `a5ee68ab0` source (`scripts/{claude,agy,opencode}_records.py`, `transcription-pane/claude_glance.py`, `scripts/oc_history.py`, `scripts/history_trim.py`, `config/backup.json`; `B1 L1` byte-bounded `claude_records.read_tail_records`, `O7`/`O8`, Dan `[ap:TNKX15]`, and Dan `[ap:HAOAN5]` applied). Documents exact current ground truth before `[ap:AOSNVP]` Stage 2 changes.

All three engines keep their own native conversation storage on disk. Destination 2 keeps strict separation between **state** (`engine.sqlite3`, read via `Room`), **pure conversation readers** (`scripts/{claude,opencode,agy}_records.py`, including byte-bounded `claude_records.read_tail_records` wired to `transcription-pane/claude_glance.py` in `B1 L1`), **reduced History** (`archive.sqlite3`, sole writer Unit 7 `scripts/oc_history.py`), and **first-class F2 purge/archive cleanup** (`scripts/history_trim.py`, Unit 7).

## 1. Native stores, pure readers (`B1 L1`), History capture, and F2 purge paths (`a5ee68ab0`)

```mermaid
flowchart LR
    subgraph NATIVE["Native Engine Conversation Stores on Disk"]
        CL_FS["Claude Code<br/>~/.claude/projects/<slug>/<uuid>.jsonl<br/>+ subagents/<agent>.jsonl<br/>rowed path recorded by hook CAS in<br/>sessions.transcript_path (E1; PreToolUse only today)"]
        OC_FS["OpenCode<br/>~/.local/share/opencode/opencode.db<br/>accessed through OpenCode HTTP API<br/>(GET /api/session, messages, oc_delete, oc_import_session)"]
        AG_FS["Antigravity (Neon)<br/>~/.gemini/antigravity-cli/<br/>conversations/<cid>.db{,-wal,-shm} · annotations/<cid>.pbtxt<br/>brain/<cid>/.system_generated/logs/transcript_full.jsonl<br/>+ host run_dir (system-prompt.txt, g<gen>/stdout.bin, retained/)<br/>sessions.transcript_path NULL on post-C7 Neon at a5ee68ab0"]
    end

    subgraph READERS["Pure Engine Readers (read-only, zero state · B1 L1)"]
        CL_R["scripts/claude_records.py<br/>parses JSONL turns + typed queued_delivery +<br/>byte-bounded read_tail_records (-> claude_glance.py, B1 L1)<br/>(zero regex speaker classifiers)"]
        OC_R["scripts/opencode_records.py<br/>+ opencode_parts.py<br/>reads API / session_part records"]
        AG_R["scripts/agy_records.py<br/>reads caller-supplied transcript_full.jsonl<br/>(+ retained/<tool_call_id> via agy_result_codec)<br/>(display & reduced History input only)"]
    end

    subgraph HIST["Reduced History · sole writer Unit 7 oc_history.py"]
        ARCH[("archive.sqlite3<br/>reduced History across all 3 engines<br/>+ Neon reduced-History capture fact<br/>+ usage_db_turns witness")]
    end

    subgraph F2["F2 Purge & Archive Rules · scripts/history_trim.py (Unit 7)"]
        CL_OC_P["Claude & OpenCode (rowed + foreign:opencode:*)<br/>1) verified .tar.gz + fsync + SHA-256 readback<br/>2) live in-use check across target & siblings<br/>3) exact member delete -> purged<br/>4) full restore supported -> restored"]
        AG_P["Antigravity / Neon (PURGE-ONLY · Dan [ap:TNKX15])<br/>1) 5-level lock order + F_OFD_SETLK(C.db) final purge capture<br/>2) Unit 7 reduced-History fact verified in archive.sqlite3<br/>3) delete run_dir, brain, annotations, .db last -> purged<br/>ZERO new .tar.gz · ZERO host-assisted native restore<br/>ZERO host.sqlite3 tombstones"]
        FOR_P["Unowned foreign Claude & Antigravity (Dan [ap:HAOAN5])<br/>unowned/unmarked + live in-use check<br/>-> deleting (members_json) -> plain unlink -> purged<br/>ZERO quarantine folder · ZERO undo moves"]
    end

    CL_FS --> CL_R --> ARCH
    OC_FS --> OC_R --> ARCH
    AG_FS --> AG_R --> ARCH
    CL_FS --> CL_OC_P
    OC_FS --> CL_OC_P
    AG_FS --> AG_P
    ARCH -. "capture fact verified<br/>before Neon native purge" .-> AG_P
    CL_FS -. "unowned foreign:claude:*" .-> FOR_P
    AG_FS -. "unowned foreign:antigravity:*" .-> FOR_P
```

## 2. Per-engine storage, reader, backup, and cleanup contract (`a5ee68ab0`)

| Dimension | Claude Code | OpenCode | Antigravity (Neon) |
|---|---|---|---|
| **Native store** | `~/.claude/projects/<slug>/<uuid>.jsonl` (+ subagents) + Claude host `run_dir` | `~/.local/share/opencode/opencode.db` (managed via OpenCode HTTP API) | `~/.gemini/antigravity-cli/{conversations/<cid>.db{,-wal,-shm},brain/<cid>/.system_generated/logs/transcript_full.jsonl,annotations/<cid>.pbtxt}` + host `run_dir` (`g<gen>/stdout.bin`, `system-prompt.txt`, `retained/`) |
| **Pure reader** | `scripts/claude_records.py` (incl. `read_tail_records` `B1 L1` for `claude_glance.py`) | `scripts/opencode_records.py` + `scripts/opencode_parts.py` | `scripts/agy_records.py` (reads `sessions.transcript_path` + `agy_result_codec.retained_body`) |
| **Path authority** | `sessions.transcript_path` (written once per generation by hook CAS; `PreToolUse` only registered at `a5ee68ab0`, missing `UserPromptSubmit`) + `sessions.run_dir` | `sessions.id` / OpenCode HTTP session id | `sessions.transcript_path` (currently NULL on post-C7 Neon at `a5ee68ab0` — zero `record_transcript_path` calls in `antigravity.py`) + `sessions.engine_session_id` + `sessions.run_dir` + `sessions.run_scope` |
| **Reduced History (`archive.sqlite3`)** | Captured by `oc_history.py` via `claude_records.py` | Captured by `oc_history.py` via OpenCode HTTP API | Captured by `oc_history.py` via `agy_records.py`; capture fact read back before purge |
| **F2 lossless original (`.tar.gz`)** | Yes (verified SHA-256 readback before delete) | Yes (verified SHA-256 readback before delete) | **None** (`[ap:TNKX15]`: purge-only; zero new `antigravity-agy-*.tar.gz`) |
| **Post-purge restore** | Full restore via `os.link` (`host-record.json` + JSONL) | Full restore parent-first via `oc_import_session` | **Refused** (`antigravity_not_archived`); pre-cutover `antigravity-agy-*.tar.gz` files-only restore stays read-only until aged out (`§7.4:186`) |
| **Unowned foreign files** | Plain unlink delete after unowned + live-in-use checks (`[ap:HAOAN5]`) | Live HTTP API archive + delete (`foreign:opencode:*`) | Plain unlink delete after unowned + live-in-use checks (`[ap:HAOAN5]`) |
| **Backup Group C scope (`[ap:TNKX15]`)** | Included (`.claude/projects`, Claude `claude-headless` files) | Handled via OpenCode's own backup group | Raw `conversations`/`brain`/`annotations` and `hooks.bin` excluded; `.config/antigravity` (Group A), rollback binary (Group J), and reduced History (Group D) kept |
| **State authority** | Never read to decide state | Active list shown only; exact inbox match used solely by pass settler | Never read to decide state; `host.sqlite3` holds zero tombstones |
