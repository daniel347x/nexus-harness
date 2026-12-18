# Neon host: H2 `neon_gate`, `antigravity.py` ACP runtime (`H4`/`H7`), hooks, `engine_session_id`, and wire spool

**Beacon tags:** `opc-neon-host`, `opc-host-store`.
**Related diagrams:** [host store](opc-host-store.md) (`opc-host-store`), [host core](opc-host-core.md) (`opc-host-core`), [Neon usage](opc-neon-usage.md) (`opc-neon-usage`), [engine stores](opc-engine-stores.md) (`opc-engine-stores`), [trim and History](opc-trim.md) (`opc-trim`).
**Status:** Replaced whole against merged `a5ee68ab0` source (`scripts/engine/neon_gate/{schema,store}.py`, `scripts/oc_neon_switch.py`, `scripts/claude_headless/{antigravity,agy_hooks,agy_delivery,close_task}.py`, `scripts/engine/alloc/fillers.py` `X1`, `scripts/engine/state/sessions.py`, `scripts/agy_records.py`; `H2`, `H4 C2a/C2b`, `H7` delete-guard denial sender & `call_id`, Dan `[ap:TNKX15]`, `[ap:HAOAN5]`, and Cut 6 `[ap:CDRNX9]` applied). Documents exact current ground truth before `[ap:AOSNVP]` Stage 2 changes.

Each Antigravity (Neon) session generation is owned by one OS process (`agy acp --process-per-session`) managed by `claude_headless/antigravity.py` inside a dedicated transient systemd scope directly under `engine-room.slice` (session-level scope only; per-command Neon tool wrapper and fabricated Neon interrupt are cut by Dan Cut 6 `[ap:CDRNX9]`). All managed session facts (`state` v9: `sessions` 50 cols, `messages` 36 cols) and the explicit start gate (`neon_gate`) live strictly in `engine.sqlite3` (`Room` is the sole read path); `host.sqlite3` holds zero `agy_*` or `meta` rows. ACP JSON-RPC wire frames are spooled to `run_dir/g<gen>/stdout.bin` (with `system-prompt.txt` at `run_dir/` root and oversized tool bodies under `run_dir/retained/`), while Antigravity's native conversation transcript lives at `~/.gemini/antigravity-cli/brain/<cid>/.system_generated/logs/transcript_full.jsonl` alongside `conversations/<cid>.db{,-wal,-shm}` and `annotations/<cid>.pbtxt` (purge-only per `[ap:TNKX15]`). At `a5ee68ab0`, `_materialize_workspace_hooks` writes `.agents/hooks.json` with `PreToolUse(run_command)` only and returns `None` whenever `eff_cwd != session_dir/workspace` (skipping external-`cwd` callers and 100% of `Runtime.fork` children), `antigravity.py` has zero `sessions.record_transcript_path` calls (leaving post-C7 `sessions.transcript_path` NULL), and `sessions.record_output` writes `reply_error` and `neon-reply-error:` notices without checking `sessions.close_requested_at`.

## 1. H2 `neon_gate`, transient scope execution (`H4`/`H7`), hooks, `I-12` delivery, and stores (`a5ee68ab0`)

```mermaid
flowchart TB
    subgraph GATE["H2 Start Gate · engine/neon_gate/{schema,store}.py + scripts/oc_neon_switch.py"]
        OP["I-3 Operator Act (role:primary | role:allocator)<br/>oc.sh neon_switch (gate / drain / status / check)<br/>writes set_gate(state='open'|'closed', version CAS)"]
        NG[("engine.sqlite3 · neon_gate (v1)<br/>singleton row id=1: state · set_at · set_by · version<br/>(zero legacy account/reason/epoch cols · zero host.sqlite3 meta key)")]
        REQ["engine.neon_gate.require_open(store, tx)<br/>enforced by F3 X1 gate & antigravity.py launch/resume<br/>display readers: Room.neon_gate · Runtime.neon_gate · Runtime.health"]
    end

    subgraph RUNTIME["Neon ACP Host Core · scripts/claude_headless/antigravity.py + agy_hooks.py (a5ee68ab0)"]
        LAUNCH["Runtime.launch / fork / _attach<br/>build_launch: agy acp --process-per-session --dangerously-skip-permissions --log-file (no --add-dir)<br/>_materialize_workspace_hooks: PreToolUse(run_command) ONLY when eff_cwd == session_dir/workspace<br/>(returns None on external cwd & 100% of Runtime.fork children)<br/>spawns transient scope under engine-room.slice via sudo -n /usr/bin/busctl --system StartTransientUnit"]
        HOOKS["agy_hooks.py -> Runtime._handle_hook (operation='_hook')<br/>verifies (execution_id, generation, binding) via hmac.compare_digest<br/>PreToolUse(run_command): delete_guard.check + I-3 notice (delete-guard:<eid>:<call_id>)<br/>PostToolUse/PreInvocation -> DeliveryQueue (filters conversationId == engine_session_id)<br/>ZERO sessions.record_transcript_path calls at a5ee68ab0"]
        SEND["Runtime.send · I-12 one-prompt-at-a-time delivery (neon_prompt_open)<br/>Native._project_frame -> sessions.record_output under R32-1 2-case generation fence<br/>commits read_offset, context_*, replied_at, reply_error & neon-reply-error: notice<br/>(does NOT check sessions.close_requested_at at a5ee68ab0)"]
        STOP["Runtime.close / drain -> close_task.stop_generation<br/>reason='close' (I-8) or reason='replace' (admitted replacement)<br/>clears run_scope post-drain ONLY WHERE close_requested_at IS NULL<br/>(tripwire interrupt reports honest not_available [ap:CDRNX9])"]
    end

    subgraph STORES["One State Store, Host run_dir, and Antigravity Native Store"]
        EDB[("engine.sqlite3 · state v9: sessions (50 cols) & messages (36 cols)<br/>pid · pid_start · boot_id · generation · binding_sha256 · prompt_source<br/>engine_session_id · transcript_path (NULL on post-C7 Neon today)<br/>run_scope · run_dir · cwd · effort · drained_generation · read_offset · context_*")]
        RDIR["Host run_dir (sessions.run_dir)<br/>system-prompt.txt · g<gen>/stdout.bin (ACP wire spool) · g<gen>/native-acp.log<br/>workspace/.agents/hooks.json (private ws only) · retained/<tool_call_id>"]
        NATIVE["Antigravity native store (~/.gemini/antigravity-cli/)<br/>brain/<cid>/.system_generated/logs/transcript_full.jsonl<br/>conversations/<cid>.db{,-wal,-shm} · annotations/<cid>.pbtxt<br/>read via sessions.transcript_path by pure agy_records.py -> archive.sqlite3<br/>F2 purge-only (ZERO .tar.gz · ZERO host-assisted restore [ap:TNKX15])"]
    end

    OP -->|"Store.write('neon_gate')"| NG --> REQ
    REQ -->|"must be open"| LAUNCH
    LAUNCH -->|"engine.state.sessions.*"| EDB
    HOOKS -. "PreToolUse denial notice" .-> EDB
    SEND -->|"sessions.record_output"| EDB
    STOP -->|"I-8 close / drain"| EDB
    LAUNCH -. "ACP wire I/O & hooks.json" .-> RDIR
    SEND -. "ACP wire spool append" .-> RDIR
    LAUNCH -. "session/new|fork|resume|load" .-> NATIVE
    NATIVE -. "agy_hooks.py stdin callback" .-> HOOKS
```

## 2. Verified ground truth & retired legacy Neon host paths (`a5ee68ab0`)

- **Landed H2, H4 & H7 seams:** `scripts/engine/neon_gate/{schema,store}.py` (`set_gate`, `require_open`), `scripts/oc_neon_switch.py`, `scripts/engine/alloc/fillers.py` (`X1`), `scripts/claude_headless/antigravity.py` (`prompt_source`, kernel `SO_PEERPIDFD` launch peer attestation, `Runtime._handle_hook` delete-guard denial sender with `call_id` wiring, all managed state in `engine.sqlite3`, zero `host.sqlite3` `agy_*` tables).
- **Current defects documented at `a5ee68ab0` (`[ap:AOSNVP]` target seams):** (1) `_materialize_workspace_hooks` omits `PreInvocation` and skips `eff_cwd != session_dir/workspace` (all external-`cwd` callers and 100% of `Runtime.fork` children); (2) `Runtime._handle_hook` never calls `sessions.record_transcript_path`; (3) `sessions.record_output` emits `reply_error` and `neon-reply-error:` even when `sessions.close_requested_at IS NOT NULL`.
- **Neon background ban (`scripts/background_seat_policy.py`):** enforced on every Neon start before launch (`neon_forbidden_for_background`).
- **Dan Cut 6 (`[ap:CDRNX9]`):** no per-command Neon tool wrapper in `engine-room-tools.slice` and no fabricated Neon interrupt; session-level `run_scope` in `engine-room.slice` stays.
- **Removed/retired:** `host.sqlite3` `meta['lifecycle.neon_gate']`, all 10 legacy `agy_*` tables in `host.sqlite3`, host-assisted Neon native restore/tombstones (`[ap:HAOAN5]`), and raw Antigravity backup/archive scope (`[ap:TNKX15]`).
