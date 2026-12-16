# Neon host: H2 `neon_gate`, `antigravity.py` ACP runtime (`H4` carriers & `SO_PEERPIDFD`), `engine_session_id`, and wire spool

**Beacon tags:** `opc-neon-host`, `opc-host-store`.
**Related diagrams:** [host store](opc-host-store.md) (`opc-host-store`), [host core](opc-host-core.md) (`opc-host-core`), [Neon usage](opc-neon-usage.md) (`opc-neon-usage`), [engine stores](opc-engine-stores.md) (`opc-engine-stores`), [trim and History](opc-trim.md) (`opc-trim`).
**Status:** Replaced whole against merged `2a578068a` source (`scripts/engine/neon_gate/{schema,store}.py`, `scripts/oc_neon_switch.py`, `scripts/claude_headless/antigravity.py`, `scripts/engine/alloc/fillers.py` `X1`, `scripts/agy_records.py`; `H2`, `H4 C2a` `prompt_source` carriers, `H4 C2b` kernel `SO_PEERPIDFD` launch peer attestation, Dan `[ap:TNKX15]`, `[ap:HAOAN5]`, and Cut 6 `[ap:CDRNX9]` applied). Active running-line seam held for final changed-dependency check: `H7` (`[ap:OG7C7M]`, Antigravity/Neon native delete-guard denial sender & `call_id` wiring).

Each Antigravity (Neon) session generation is owned by one OS process managed by `claude_headless/antigravity.py` inside a dedicated transient systemd scope directly under `engine-room.slice` (session-level scope only; per-command Neon tool wrapper and fabricated Neon interrupt are cut by Dan Cut 6 `[ap:CDRNX9]`). All managed session facts and the explicit start gate (`neon_gate`) live strictly in `engine.sqlite3` (`Room` is the sole read path); `host.sqlite3` holds zero `agy_*` or `meta` rows. Conversation wire events are spooled to `run_dir/transcript_full.jsonl` for pure `scripts/agy_records.py` display and reduced History capture, and Neon native files are purge-only (`[ap:TNKX15]`).

## 1. H2 `neon_gate`, transient scope execution (`H4 C2a`/`C2b`), `I-12` delivery, and wire spool

```mermaid
flowchart TB
    subgraph GATE["H2 Start Gate · engine/neon_gate/{schema,store}.py + scripts/oc_neon_switch.py"]
        OP["I-3 Operator Act (role:primary | role:allocator)<br/>oc.sh neon_switch (gate / drain / status / check)<br/>writes set_gate(state='open'|'closed', version CAS)"]
        NG[("engine.sqlite3 · neon_gate (v1)<br/>singleton row id=1: state · set_at · set_by · version<br/>(zero legacy account/reason/epoch cols · zero host.sqlite3 meta key)")]
        REQ["engine.neon_gate.require_open(store, tx)<br/>enforced by F3 X1 gate & antigravity.py launch/resume<br/>display readers: Room.neon_gate · Runtime.neon_gate · Runtime.health"]
    end

    subgraph RUNTIME["Neon ACP Host Core · scripts/claude_headless/antigravity.py (H2 · H4 C2a/C2b)"]
        LAUNCH["Runtime.launch / fork / resume<br/>H4 C2a: carries prompt_source + system_prompt · H4 C2b: kernel SO_PEERPIDFD launch peer attestation<br/>spawns dedicated transient system scope under engine-room.slice<br/>via sudo -n /usr/bin/busctl --system StartTransientUnit<br/>(CollectMode=inactive-or-failed · zero --timeout · zero polling; session-level scope only [ap:CDRNX9])<br/>waits strictly on JobRemoved or /proc/<pid>/cgroup"]
        SEND["Runtime.send · I-12 one-prompt-at-a-time delivery (steer | queue)<br/>commits coupled messages.replied_at / reply_error / neon-reply-error:<br/>in the exact sessions.record_output tx under R32-1 2-case generation fence"]
        STOP["Runtime.close / drain -> close_task.stop_generation<br/>reason='close' (I-8) or reason='replace' (admitted replacement)<br/>clears run_scope post-drain ONLY WHERE close_requested_at IS NULL<br/>(tripwire interrupt reports honest not_available [ap:CDRNX9])"]
    end

    subgraph STORES["One State Store + Wire Spool & Native Store"]
        EDB[("engine.sqlite3 · state.sessions (50 cols) & messages<br/>pid · pid_start · boot_id · generation · binding_sha256 · prompt_source<br/>engine_session_id · run_scope · run_dir · drained_generation<br/>read_offset · context_tokens (via engine.state.sessions.*)")]
        SPOOL["Host run_dir wire spool (transcript_full.jsonl) +<br/>~/.gemini/antigravity-cli/{conversations,brain,annotations}<br/>read by pure scripts/agy_records.py -> usage_db_neon & archive.sqlite3<br/>F2 purge-only (ZERO .tar.gz · ZERO host-assisted restore [ap:TNKX15])"]
    end

    OP -->|"Store.write('neon_gate')"| NG --> REQ
    REQ -->|"must be open"| LAUNCH
    LAUNCH -->|"engine.state.sessions.*"| EDB
    SEND -->|"sessions.record_output"| EDB
    STOP -->|"I-8 close / drain"| EDB
    LAUNCH -. "ACP wire I/O" .-> SPOOL
    SEND -. "wire spool append" .-> SPOOL
```

## 2. Kept seams, Cut 6, and retired legacy Neon host paths (`2a578068a`)

- **Landed H2 & H4 seams:** `scripts/engine/neon_gate/{schema,store}.py` (`set_gate`, `require_open`), `scripts/oc_neon_switch.py` (reads `Room.seat_holders(prefix='program:')`, `Room.neon_gate`, and host `Runtime.neon_gate`/`Runtime.health`/`drain`), `scripts/engine/alloc/fillers.py` (`X1` Antigravity gate delegates directly to `neon_gate.require_open`), and `scripts/claude_headless/antigravity.py` (`H4 C2a` `prompt_source` carrier propagation, `H4 C2b` kernel `SO_PEERPIDFD` launch peer attestation, all managed state on `engine.sqlite3`, zero `host.sqlite3` `agy_*` tables).
- **Neon background ban (`scripts/background_seat_policy.py`):** enforced on every Neon start before launch (`neon_forbidden_for_background`).
- **Dan Cut 6 (`[ap:CDRNX9]`):** no per-command Neon tool wrapper in `engine-room-tools.slice` and no fabricated Neon interrupt (tripwire reports honest `not_available`); session-level `run_scope` in `engine-room.slice` stays.
- **Active running-line seam:** `H7` (`[ap:OG7C7M]`, Antigravity/Neon native delete-guard denial sender & `call_id` wiring) held for final changed-dependency check.
- **Removed/retired:** `host.sqlite3` `meta['lifecycle.neon_gate']`, all 10 legacy `agy_*` tables in `host.sqlite3`, host-assisted Neon native restore/tombstones (`[ap:HAOAN5]`), and raw Antigravity backup/archive scope (`[ap:TNKX15]`).
