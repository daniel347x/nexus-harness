# Forks, `fork_return` lane, whole-conversation self-forks, `K2e` sealed one-shot writer, and `seats.forks`

**Beacon tags:** `opc-fork-lane`, `opc-engine`, `opc-claude-seats`.
**Related diagrams:** [return loop](opc-return-loop.md) (`opc-mail`), [Claude seats](opc-claude-seats.md) (`opc-claude-seats`), [program core](opc-program-core.md) (`opc-program-core`), [data map](opc-data-map.md) (`opc-data-map`).
**Status:** Replaced whole against merged `2a578068a` source (`scripts/oc_seat.py`, `scripts/oc_fork_packet.py`, `scripts/engine/seats/forks.py`, `scripts/engine/login/fillers.py`, `scripts/engine/room.py`, `scripts/claude_headless/{host,launch,manager,seat_prompt,antigravity}.py`; `C1`, `H4`, `H6`, `K2 L1`, `K2e`, and Dan's settled cuts `[ap:U2PV19]` applied). Before grounding updated at `64af68c13` to remove the unexecuted `MFORK --> PKT` edge and state live self-fork M1 carriage, four-fact report/stop/wake/close separation, inert `seats_fork_reports.ring_mode`, and native `oc_fork` semantics accurately (no proposed launch-doctrine change drawn as live).

Dan's settled cuts (`[ap:U2PV19]`) remove the retired Switchboard package (`scripts/engine/switchboard/**`), remove automatic PAGE/COMMITMENT execution (`G-U10-12`), and retire the Manager's native-subagent route (`claude_headless/quick_agent.py` and `frontdoor.py` deleted in `H4`; `launch.py` never writes `agents.json` for fresh Manager launches), while **keeping** whole-conversation Manager self-forks (`oc.sh seat quick --fork-self`), top-level quick seats (`oc.sh seat quick --agent ...`), Conductor self-forks and base forks (`oc.sh seat fork`), the automatic `fork_return` lane on a worker's return, and rowed sealed one-shot Claude writers (`K2e` + `H6`).

## 1. Whole-conversation self-forks, base forks, `K2 L1`/`K2e` start client, `H4`/`H6` native carriers, and `seats.forks`

```mermaid
flowchart TB
    subgraph CALLERS["Kept Fork & Quick-Seat Entry Points · scripts/oc_seat.py (C1 · K2 L1 · K2e)"]
        MFORK["Manager Self-Fork (kept [ap:U2PV19])<br/>oc.sh seat quick --fork-self [--before <msgID> on OpenCode]<br/>[--override-context] [--title ...] · close_on_done=0<br/>M1 sends 'Manager self-fork: title' only (does NOT call oc_fork_packet; no stop line)<br/>(enforces Dan's max_live_manager_forks = 12 in F1 X1; legacy ring_to='role:primary' on primary caller)"]
        CFORK["Conductor Self-Fork & fork_return Lane (kept [ap:U2PV19])<br/>oc.sh seat fork --self [--return [ap:OUTPUT]] [--note ...]<br/>[--before <msgID> on OpenCode] [--override-context]"]
        BFORK["Base Fork, Top-Level Quick Seats & K2e One-Shot Passthrough<br/>oc.sh seat fork --base <S> --socket [ap:SOCKET]<br/>oc.sh seat quick --agent <A> --socket [ap:SOCKET] [--helper]<br/>_walk_choose_seat_and_start (K2 L1 pool_read) · sealed_writer/one_shot_user (K2e)<br/>_resolve_prompt_source -> sessions.prompt_source (H4)"]
    end

    subgraph PACKET["Fork Packet & Declarative Prompt Carriers (H4)"]
        PKT["oc_fork_packet.gather / Packet.save / menu (standalone; NOT called by _start_self_fork)<br/>always group helper · on-demand routing/launch reads saved on disk<br/>QUICK_RULES_REL = agents/prompts/quick_worker_doctrine.md"]
        CARR["claude_headless/{manager,seat_prompt,launch}.py (H4)<br/>declarative prompt_composer profiles · ZERO agents.json on fresh Manager launch<br/>(claude_headless/quick_agent.py & frontdoor.py deleted)"]
    end

    subgraph ENGINES["Three-Engine Native Fork & Launch Mechanics (H4 C2b · H6)"]
        CL_AG["Claude Code (host.py · launch.py · H6) & Antigravity (antigravity.py)<br/>whole-conversation native fork on host · kernel SO_PEERPIDFD peer attestation (H4 C2b)<br/>H6 sealed one-shot Claude writer (one_shot_future / writer_result)<br/>Claude admission via F1 X1 (cap 50, D5 quota, fork limit 12)<br/>Neon admission via F3 X1 (neon_gate.require_open) + background_seat_policy"]
        OC_FK["OpenCode (oc_client.oc_fork -> POST /api/session/ID/fork)<br/>forks at explicit --before <calling messageID> from oc_self_fork plugin tool (no implicit cut guessing)<br/>native fork projects parent_id=NULL, fork_session_id=parent & copies instructionEntries"]
    end

    subgraph STORE["engine.sqlite3 · state (v6) + seats.forks (v1) + Room (I-4)"]
        ST[("state.sessions (50 cols) + state.messages<br/>sessions.parent · role · program · prompt_source · pool · pool_read<br/>U2-P5 Tx1 (row + X1/X12 gates) + Tx2 (M1 + covered:M1 ring)")]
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
    MFORK -. "records fork report (report only; no stop)" .-> SF
    ST --> ROOM
    SF --> ROOM
```

## 2. Settled `[ap:U2PV19]` dispositions and landed `H4`/`H6`/`K2` invariants (`2a578068a`)

- **Kept:** Manager self-forks (`oc.sh seat quick --fork-self`), top-level quick seats (`oc.sh seat quick --agent ...`), Conductor self-forks and base forks (`oc.sh seat fork`), the `fork_return` lane on a worker's return, `--override-context` (`scripts/oc_seat.py`), Dan's `max_live_manager_forks = 12` cap (`F1` `X1` from `scripts/.oc_config.json`), `K2e`/`H6` rowed sealed one-shot Claude writers (`sealed_writer=True`, `one_shot_user`), and `seats.forks` (`seats_fork_reports` / `seats_fork_programs`).
- **Deleted / retired (`[ap:U2PV19]`, `H4`):** `scripts/engine/switchboard/**`, Switchboard commitments and automatic PAGE/COMMITMENT starts (`G-U10-12`), `scripts/claude_headless/quick_agent.py`, `scripts/claude_headless/frontdoor.py`, fresh-Manager `agents.json` generation (`launch.py:1243`), and native subagents inside programs.
- **Live Before self-fork carriage and four-fact separation (`64af68c13`):** `_start_self_fork` (`scripts/oc_seat.py:3810–3814, 3907`, with OpenCode `_run_opencode_self_fork:3630`) does not call `oc_fork_packet`; it sends `Manager self-fork: <title>` without covering-stop instructions, keeps `close_on_done=0`, and sets a legacy `ring_to = "role:primary"` special case only when `fork_role == "manager_fork"` and `caller_row["seat"] == "role:primary"` (`:3831–3835`). Report availability (`oc_seat.cmd_report:5637–5712` → `ForkReports.record:160–230` on `seats_fork_reports`/`seats_fork_programs`), turn outcome and handled-input coverage (`engine.state.sessions.stop` via `oc.sh card --<kind> --covers M-<n>`), wake release (`covered:<M>` Room rings; `engine/msg/worker.py:_read_fork_report_for_ring:365–405` reads only `receipt_ap` and `human_page_ap`, leaving `seats_fork_reports.ring_mode` with zero live wake reader), and explicit process closure (`close_on_done=0` / `request_close`) remain four separate facts. Genuine whole-conversation forks stay intact across Claude/Neon and OpenCode (`oc_client.oc_fork:472–473` → `POST /api/session/:id/fork`, projecting `parent_id=NULL`, `fork_session_id=parent`, and copied `instructionEntries` in OpenCode `v2.5.1` `packages/core/src/session/projector.ts:187–188, 216–217`).
