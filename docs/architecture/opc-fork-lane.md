# Forks, `fork_return` lane, whole-conversation self-forks, `K2e` sealed one-shot writer, and `seats.forks`

**Beacon tags:** `opc-fork-lane`, `opc-engine`, `opc-claude-seats`.
**Related diagrams:** [return loop](opc-return-loop.md) (`opc-mail`), [Claude seats](opc-claude-seats.md) (`opc-claude-seats`), [program core](opc-program-core.md) (`opc-program-core`), [data map](opc-data-map.md) (`opc-data-map`).
**Status:** Launch Phase B After view for `[ap:X7XMQ5]` revision 3 over `061241482`, preserving Authority's canonical waiter and typed receipts, native forks, warm lifetimes, and the existing C1 / H4 / H6 / K2 features. Publication and Manager activation remain separate from this source view.

Dan's settled cuts (`[ap:U2PV19]`) remove the retired Switchboard package (`scripts/engine/switchboard/**`), remove automatic PAGE/COMMITMENT execution (`G-U10-12`), and retire the Manager's native-subagent route (`claude_headless/quick_agent.py` and `frontdoor.py` deleted in `H4`; `launch.py` never writes `agents.json` for fresh Manager launches), while **keeping** whole-conversation Manager self-forks (`oc.sh seat quick --fork-self`), top-level quick seats (`oc.sh seat quick --agent ...`), Conductor self-forks and base forks (`oc.sh seat fork`), the automatic `fork_return` lane on a worker's return, and rowed sealed one-shot Claude writers (`K2e` + `H6`).

## 1. Whole-conversation self-forks, base forks, `K2 L1`/`K2e` start client, `H4`/`H6` native carriers, and `seats.forks`

```mermaid
flowchart TB
    subgraph CALLERS["Kept Fork & Quick-Seat Entry Points · scripts/oc_seat.py (C1 · K2 L1 · K2e)"]
        MFORK["Manager Self-Fork (kept [ap:U2PV19])<br/>oc.sh seat quick --fork-self [--before msgID on OpenCode]<br/>M1: seat report first, then card --done --covers M-id without --close<br/>close_on_done=0 · core sessions.waiter_address_for selects the held seat<br/>F1 X1 keeps cap, quota and native fork admission"]
        CFORK["Conductor Self-Fork & fork_return Lane<br/>oc.sh seat fork --self [--return AP] [--note ...] [--before msgID]<br/>M1: card --done --covers M-id without --close · close_on_done=0"]
        BFORK["Base Fork, Top-Level Quick Seats & K2e One-Shot Passthrough<br/>oc.sh seat fork --base S · oc.sh seat quick --agent A [--helper]<br/>Quick M1 stop guidance matches close_on_done: 1 closes, 0 stays warm<br/>Existing chooser, pool_read, sealed_writer and prompt_source owners retained"]
    end

    subgraph PACKET["Fork Packet & Declarative Prompt Carriers (H4)"]
        PKT["oc_fork_packet.gather / Packet.save / menu (standalone; NOT called by _start_self_fork)<br/>always group helper · on-demand routing/launch reads saved on disk<br/>QUICK_RULES_REL = agents/prompts/quick_worker_doctrine.md"]
        CARR["claude_headless/{manager,seat_prompt,launch}.py (H4)<br/>declarative prompt_composer profiles · ZERO agents.json on fresh Manager launch<br/>(claude_headless/quick_agent.py & frontdoor.py deleted)"]
    end

    subgraph ENGINES["Three-Engine Native Fork & Launch Mechanics (H4 C2b · H6)"]
        CL_AG["Claude Code (host.py · launch.py · H6) & Antigravity (antigravity.py)<br/>whole-conversation native fork on host · kernel SO_PEERPIDFD peer attestation (H4 C2b)<br/>H6 sealed one-shot Claude writer (one_shot_future / writer_result)<br/>Claude admission via F1 X1 (cap 50, D5 quota, fork limit 12)<br/>Neon admission via F3 X1 (neon_gate.require_open) + background_seat_policy"]
        OC_FK["OpenCode (oc_client.oc_fork -> POST /api/session/ID/fork)<br/>forks at explicit --before <calling messageID> from oc_self_fork plugin tool (no implicit cut guessing)<br/>native fork projects parent_id=NULL, fork_session_id=parent & copies instructionEntries"]
    end

    subgraph STORE["engine.sqlite3 · state v11 + seats.forks v1 + Room"]
        ST[("sessions (52 cols) + messages<br/>sessions.parent is managed lineage; no fresh-create native parentID<br/>Tx1 birth + Tx2 M1 and canonical covered:M1 ring")]
        STOP["sessions.stop: explicit --covers M-id<br/>sole coverage/outcome writer; atomic current stop_note scalar"]
        CLOSE["sessions.request_close + I-8<br/>Manager explicitly closes finished forks; covering a warm input does not close"]
        RING["MailWorker claims covered:M1 ring<br/>attaches receipt_ap, human_page_ap and non-empty current stop_note<br/>no note on gone, closed, returned or time"]
        SF[("seats.forks (scripts/engine/seats/forks.py)<br/>seats_fork_reports · seats_fork_programs<br/>sole writer: ForkReports.record (does NOT call sessions.stop)<br/>ring_mode ('now'|'at_end') stored/rendered only · ZERO live wake reader")]
        ROOM["Room (I-4 · 135 public methods)<br/>Room.open_sessions · Room.open_forks_for_curation<br/>Room.fork_report · Room.fork_reports · Room.session"]
    end

    MFORK --> CARR
    MFORK --> CL_AG
    MFORK --> OC_FK
    CFORK --> CL_AG
    CFORK --> OC_FK
    BFORK --> CARR
    BFORK --> CL_AG
    BFORK --> OC_FK
    CL_AG --> ST
    OC_FK --> ST
    MFORK -. "1. records report, never infers coverage" .-> SF
    MFORK & CFORK & BFORK -. "2. explicit covering stop" .-> STOP
    STOP --> ST & RING
    SF -. "read report on claim" .-> RING
    CLOSE --> ST & RING
    ST --> ROOM
    SF --> ROOM
```

## 2. Settled `[ap:U2PV19]` dispositions and landed `H4`/`H6`/`K2` invariants (`2a578068a`)

- **Kept:** Manager self-forks (`oc.sh seat quick --fork-self`), top-level quick seats (`oc.sh seat quick --agent ...`), Conductor self-forks and base forks (`oc.sh seat fork`), the `fork_return` lane on a worker's return, `--override-context` (`scripts/oc_seat.py`), Dan's `max_live_manager_forks = 12` cap (`F1` `X1` from `scripts/.oc_config.json`), `K2e`/`H6` rowed sealed one-shot Claude writers (`sealed_writer=True`, `one_shot_user`), and `seats.forks` (`seats_fork_reports` / `seats_fork_programs`).
- **Deleted / retired (`[ap:U2PV19]`, `H4`):** `scripts/engine/switchboard/**`, Switchboard commitments and automatic PAGE/COMMITMENT starts (`G-U10-12`), `scripts/claude_headless/quick_agent.py`, `scripts/claude_headless/frontdoor.py`, fresh-Manager `agents.json` generation (`launch.py:1243`), and native subagents inside programs.
- **Four-fact separation:** `_start_self_fork` does not call `oc_fork_packet`. Its shared M1 requires a Manager report before the explicit covering stop, and requires the Conductor covering stop. Both forks stay at `close_on_done=0`. Report availability remains solely `ForkReports.record`; outcome and explicit coverage remain solely `sessions.stop`; closure remains `request_close` plus I-8. Default wake addressing delegates to Authority's `sessions.waiter_address_for`, never a local primary-seat heuristic. `ring_mode` remains nullable and inert. Native `oc_fork` keeps explicit `before`, full settled history, copied instruction entries and `parent_id=NULL`.
- **Current last-stop semantics:** covered rings attach the target session's current `stop_note`, not a historical note for that input. A later warm stop may replace or clear it before an older ring is claimed. No history table or timing gate is introduced.
