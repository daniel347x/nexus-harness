# The three engines' native conversation stores: where our code reads, trims or leaves them

**Beacon tag:** `opc-engine-stores`. Neighbours: `opc-trim` and `opc-history` ([opc-trim.md](opc-trim.md): the trim, host-prune and restore paths, R1–R7, `archive.sqlite3` and its locks), `opc-stores` ([opc-stores.md](opc-stores.md): every growing store's writer, retention owner, unit and backup group, our own stores included), `opc-host-store` ([opc-host-store.md](opc-host-store.md): `host.sqlite3`, the host's forgets and compaction), `opc-usage-store` ([opc-usage-store.md](opc-usage-store.md): `usage.sqlite` and the 30-day / 45-day fold of `usage_db_horizon.fold`), `opc-opencode-sessions` ([opc-opencode-sessions.md](opc-opencode-sessions.md)) and `opc-pty` ([opc-pty.md](opc-pty.md): OpenCode's own 7-day release of shell outputs).
**Code pin:** `28dab6a910b22852c71fc774cf05a14f3e9d78cb`. The code as it is; no planned fix is drawn.

**Primary code owners:** `scripts/oc_history.py` (`Sources`), `scripts/history_trim.py` (the three adapters and `_neon_original_members`), `scripts/history_host_prune.py`, `scripts/claude_headless/host.py` (`Host.launch`, `Host.forget` / `run_forgets` / `remove_forget_files`, `Host.forget_neon` / `run_neon_forget` / `remove_neon_files`), `scripts/oc_client.py` and `scripts/oc_sessions.py` (OpenCode's delete), and the direct readers named below.

## 1. One picture per engine (at `28dab6a91`)

```mermaid
flowchart TD
    subgraph CC["Claude Code"]
        CC_STORE[("the login's folder: ~/.claude for the original login, or the account's config_dir<br/>projects/‹cwd key›/‹uuid›.jsonl and the sibling folder projects/‹cwd key›/‹uuid›/<br/>written by the claude process the host launches (CLAUDE_CONFIG_DIR = config_dir)")]
        CC_EXPECT["Host.launch records native_transcript_path_expected:<br/>~/.claude/projects/‹cwd, non-alphanumerics as -›/‹uuid›.jsonl<br/>a path computed from the cwd and the UUID, whatever the login's config_dir"]
        CC_READ["Our readers: oc_history.Sources (globs ~/.claude/projects/*/*.jsonl and */subagents/agent-*.jsonl, reads .meta.json)<br/>the App's reader (claude_reader.py, server.py: a hard-coded /home/daniel347x/.claude/projects or CLAUDE_HISTORY_ROOT)<br/>oc_claude_view · oc_claude_usage and oc_usage_db --projects-root · oc_archive's size · history_restore_proof"]
        CC_FORGET["Our deleter: Host.forget -> run_forgets<br/>host rows (8 FORGET_TABLES + observations), then off-loop remove_forget_files:<br/>the host run folder · the transcript at native_transcript_path_expected · its sibling folder"]
        CC_CALLERS["Called by ClaudeTrim.forget (the daily history_trim.run, after a verified original)<br/>and by history_host_prune.prune_host (every 15 minutes, require_export=False)"]
        CC_STORE --> CC_READ
        CC_EXPECT --> CC_FORGET --> CC_STORE
        CC_CALLERS --> CC_FORGET
    end

    subgraph OC["OpenCode"]
        OC_STORE[("~/.local/share/opencode: opencode.db and its WAL, storage/, tool-output/, snapshot/<br/>owned by the OpenCode service; every session is written here, ours and Dan's own")]
        OC_API["Our readers over the service's HTTP API:<br/>oc_history.Sources and oc_client (GET /api/session, /api/session/:id, /message, /status)"]
        OC_DIRECT["Our direct read-only opens of opencode.db:<br/>manager-v2/updater.py (each 3 s tick) · manager-v2/tool_fetch.py · oc_search · oc_view_now · oc_strands · opencode_parts"]
        OC_DELETE["Our deleter: one call, DELETE /api/session/:id (OpenCode's own Session.remove, unconditional)<br/>reached from OpenCodeTrim.forget through oc_sessions._delete (after _moved_since_verified, which swallows read errors)<br/>and as oc_client.oc_delete from oc_usage_grok and oc_cache_check"]
        OC_OWN["OpenCode's own release: shell outputs and finished pipes past 7 days (opc-pty.md)"]
        OC_STORE --> OC_API
        OC_STORE --> OC_DIRECT
        OC_DELETE --> OC_STORE
        OC_OWN --> OC_STORE
    end

    subgraph NEON["Antigravity / Neon"]
        NEON_STORE[("~/.gemini/antigravity-cli: conversations/‹id›.db with -wal and -shm · brain/‹id›/**<br/>annotations/‹id›.pbtxt · the index conversation_summaries.db<br/>cache/conversation_metadata.json · the login file antigravity-oauth-token<br/>written by the agy frontend the host spawns, by a hand-run agy, and by our tests and probes")]
        NEON_READ["Our readers: the host's antigravity.changes / select (the engine's index, at most 50 pages a run,<br/>cached in archive.sqlite3 neon_inventory) · history_trim._neon_original_members<br/>(a read-only open of conversation_summaries.db, the metadata cache, brain/ and annotations/ files)<br/>adapters/agy_transcript.py · manager-v2/updater.py (the brain root)"]
        NEON_FORGET["Our deleter: Host.forget_neon -> run_neon_forget -> remove_neon_files<br/>the host run folder claude-headless/antigravity/‹host_uuid›/ and the host rows (6 NEON_FORGET_TABLES);<br/>~/.gemini is never touched"]
        NEON_INERT["NeonTrim._trim_native_one (UNNAMED_QUIET_DAYS = 30, a file-time quiet rule over a 500-name page)<br/>and NeonTrim.unnamed: inert, gated on forget_native, which the host does not advertise"]
        NEON_STORE --> NEON_READ
        NEON_FORGET -. "deletes nothing here" .-> NEON_STORE
        NEON_INERT -. "never runs" .-> NEON_STORE
    end
```

## 2. What is deleted from each engine's store, by whom, on what proof

| | Claude Code | OpenCode | Antigravity / Neon |
|---|---|---|---|
| **Members** | the transcript `projects/‹cwd key›/‹uuid›.jsonl`, its sibling folder `projects/‹cwd key›/‹uuid›/` (`subagents/`, `tool-results/`), and the host's own run folder | the session row and everything OpenCode keeps for it in `opencode.db` and `storage/` | `conversations/‹id›.db` (with `-wal`, `-shm`), `brain/‹id›/`, `annotations/‹id›.pbtxt`, and the rows they keep in the shared index |
| **What of ours deletes** | `Host.remove_forget_files` (the executor) | OpenCode itself, on our `DELETE /api/session/:id` | nothing: `Host.remove_neon_files` deletes the host run folder only |
| **On whose decision** | History's: `history_trim.plan` (R1–R7) or `history_host_prune.prune_host`'s four buckets, then `Host.forget`'s own tombstone | History's: `OpenCodeTrim.forget` after `oc_history.verified` | History's decision exists (`NeonTrim.forget`), its effect on the native store does not |
| **What the file layout is to us** | a path we compute (`native_transcript_path_expected`) and a glob (`Sources.transcripts`) | never a file: the service's API, and `opencode.db` opened read-only by six readers | a read-only copy into a format-2 original (`_neon_original_members`) |

## 3. Honest ledger (at `28dab6a91`)

- **Antigravity's native store only grows.** Nothing of ours deletes from `~/.gemini/antigravity-cli`: the host's forget removes its own run folder and rows and says so in `remove_neon_files`; the native lane (`forget_native`, `restore_native`, `agy_native_vocab`) is unimplemented, so `NeonTrim.unnamed` and `_trim_native_one` never run. Our tests and probes write into the same store (RECON A [ap:O53X44]).
- **Claude's transcript path is computed, not reported.** `Host.launch` derives `native_transcript_path_expected` from the cwd (non-alphanumerics replaced) and the UUID under the *home* account's `~/.claude/projects`, whatever login the session runs on; History finds transcripts by globbing the folder. Two App readers hold a hard-coded home path.
- **Our Claude deleter is one host act with two callers** whose proofs differ: the daily trim requires a verified original; the 15-minute host pruner runs with `require_export=False` on minute-based grace floors (30 m Neon, 30 m sealed Claude, 60 m free Claude workers) and a filesystem probe of the host run folder (`_claude_raw_missing`). Both are drawn, refusals included, in [opc-trim.md](opc-trim.md).
- **OpenCode deletes unconditionally.** `_moved_since_verified` narrows the race before the `DELETE` and swallows read exceptions; a 404 is never read as gone by the trim, and `oc_history.verified` maps a 404 to `source-gone`.
- **Our own stores** are not drawn here: each one's writer, retention owner and unit is the table in [opc-stores.md](opc-stores.md) (the usage ledger's 30-day and 45-day fold, `Keeper._housekeeping`, the host's `maintain_working_store` and guarded `--compact-store`, the App copy's 30-day `prune_old_sessions`, History kept by design).

