# Read Aloud: Architecture (Piece (a) · Chat Works Again)

**Beacon tags:** `opc-read-aloud` (retaining `opc-pane`, `opc-v2`, and existing prompt tags).
**Related diagrams:** [Manager App V2](opc-v2.md), [View](opc-view.md), [app surface](opc-app-surface.md), [agents and prompts](opc-agents-prompts.md), [runtime source](opc-runtime-code.md).
**Specification:** `[ap:D3DH0L]` rev 3 (cleared `[ap:PV1Y13]` / `[ap:CVOMIS]`), Piece `(a)` landed; `(a2)` (Rounds/Starred playlists, `▶ Play unread`, thinking-block `🔊`) and `(b)` (single Anchor Point in View + single desktop player in `index.html`) follow sequentially.

## End-to-end Read Aloud topology (after Piece (a))

```mermaid
flowchart TB
    subgraph CALLERS["Browser entry points (Piece (a))"]
        M_CHAT["Phone /m V2 Conversation & Rounds<br/>m.js:phoneV2ReadAloud (thin adapter -> opcReadAloud.openV2Turn)<br/>explicit sourceKind ('conversation'|'starred'); no playlist yet (a2)"]
        D_CHAT["Desktop sessions.html V2 Conv & Rounds<br/>sessions.js:desktopV2ReadAloud (thin adapter -> opcReadAloud.openV2Turn)<br/>explicit sourceKind ('conversation'|'starred'); no playlist yet (a2)"]
        VIEW["View pane (glimpse.html / glimpse.js)<br/>No 🔊 entry point or bridge yet (Piece (b))"]
    end

    subgraph PLAYER["Shared browser player · static/read-aloud.js & read-aloud-doc.js"]
        OPEN["readAloudOpen + readAloudOpenV2Turn (buildV2TurnSpec, openV2Turn, conversationKey, resolveText)<br/>One .ra-overlay on doc.body + one unlocked Audio<br/>sync unlock then AbortSignal-fenced resolveText; deferred beginLead; option-diffed playerVoiceControl"]
        ADMIT["readAloudAdmit + opcReadAloudDoc<br/>section() & prepare() (loaded in m.html & sessions.html)<br/>DP cuts (DOC_ONE=24K, SECTION_MAX=48K) + Haiku titles"]
        REWRITE["readAloudRewrite + readAloudPasses + readAloudRequest<br/>GET /api/read-aloud/context?session=<sid>&before=<msg><br/>opcRefineCore.callWithRetry -> /api/note-writer or router<br/>readAloudMaterialize (A1 since deltas)"]
        CTRL["readAloudPlayer (createPlayer)<br/>Single Audio, 8-part retention, ticket-scoped waitingPlay<br/>zero-offset skips metadata wait ([ap:4CSY6G]) & skips currentTime on new src<br/>source-bound dur() & resumeOffset(); sync audio.load() on ended/error reset<br/>honest event-only recovery (onended / visibility / pageshow / audioSession)"]
        AUDIO_ROUTE["readAloudAudioRoute & readAloudSelectOutput<br/>opcDictation.preparePlayback() capture release<br/>navigator.audioSession + setSinkId + option-diffed playerVoiceControl"]
        PL["readAloudPlaylist & readAloudLeadIn & readAloudPrepare<br/>rounds/items/sections adapter (V2 playlists land in (a2))<br/>prepare() shares resolveText(signal); cueAudio -> POST /api/read-aloud/cue"]
        SET_UI["readAloudSettingsPanel (settingsPanel)<br/>Mounted in m.html, index.html, and player ⚙<br/>BroadcastChannel sync across frames"]
    end

    subgraph SERVER["Manager App server · server.py, read_aloud.py, manager-v2/reader.py & server.py"]
        ROUTE["Handler._read_aloud_route<br/>GET /context?session=<sid>&before=<msg>, /item, /settings<br/>POST /item, /audio, /cue, /settings[/test|/catalog]"]
        CTX["/api/read-aloud/context<br/>Unified session param -> Handler._source(sid) -> note_context.before<br/>Live & archived claude, opencode, antigravity"]
        V2_TURN["manager-v2/server.py + reader.py<br/>GET /api/v2/sessions/<sid>/turns/<msg_id> (turn_payload -> session_turns)<br/>GET /api/v2/notes/turn/<id>?include_captured=1 (note_payload)"]
        STORE["ReadAloudStore (read_aloud.py)<br/>BACKENDS = ('claude', 'opencode', 'antigravity', 'view')<br/>canonical bare-uuid (claude/antigravity), : for subagents, ses_ (opencode), doc-/sec- (view)<br/>listening_chunks (<=600 chars, headings attached), lazy index, 2048 MB LRU, voice variants"]
        SET_SRV["ReadAloudSettings & ReadAloudConfig<br/>~/.config/opencode-companion/elevenlabs.json (mode 600)<br/>~/.config/opencode-companion/read-aloud.json"]
        TTS["ElevenLabsVoice.synthesize & ElevenLabsAccount<br/>POST /v1/text-to-speech/<voice_id> (500-char continuity text)"]
    end

    subgraph STORES["External / shared owners"]
        ROOM["Room + native decoders (_source / _item_read_page / session_turns / Room.note)"]
        NW["POST /api/note-writer (Claude Max) / OpenRouter / DeepInfra"]
        DISK["~/.local/state/opencode-companion/read-aloud/<br/>items/<id>.json + audio/<id>/<n>.mp3 & v/<digest>/<n>.mp3"]
        EL["ElevenLabs HTTPS API"]
    end

    M_CHAT --> OPEN
    D_CHAT --> OPEN
    VIEW -. "Piece (b)" .- OPEN

    OPEN --> ADMIT
    OPEN --> REWRITE
    OPEN --> CTRL
    OPEN --> PL
    OPEN --> AUDIO_ROUTE
    OPEN --> SET_UI
    OPEN --> V2_TURN
    ADMIT --> NW
    REWRITE --> CTX
    REWRITE --> NW
    REWRITE --> ROUTE
    CTRL --> ROUTE
    CTRL --> AUDIO_ROUTE
    PL --> ROUTE
    PL --> V2_TURN
    SET_UI --> ROUTE

    ROUTE --> CTX
    ROUTE --> STORE
    ROUTE --> SET_SRV
    CTX --> ROOM
    V2_TURN --> ROOM
    STORE --> DISK
    STORE --> TTS
    SET_SRV --> EL
    TTS --> EL
```

## Key contracts (after Piece (a))

- **Unified `/api/read-aloud/context` & Neon (`antigravity`) support:**
  - `Handler._read_aloud_route` accepts one `session` parameter plus `before` (and optional `historyMode` / `budgetBytes`), delegating directly to `Handler._source(sid)` and `note_context.before` for live and archived Claude (`cc-…`, `cc-…/agent-…`), OpenCode (`ses_…`), and Neon (`agy-…`). Response `"source"` reports the resolved engine (`backend`, or `context_key.split(":", 1)[0]` for `history`).
  - `read_aloud.py:BACKENDS` includes `"antigravity"` alongside `"claude"`, `"opencode"`, and `"view"`.
- **Single V2 turn translator, canonical key, and full-text loading (`read-aloud.js`):**
  - `opcReadAloud.conversationKey(backend, sid)` strips leading `cc-` (`claude`) or `agy-` (`antigravity`), replaces `/` with `:` for subagents, and preserves `ses_…` (`opencode`), matching 100% of disk cache items and `starReadingKey`.
  - `opcReadAloud.buildV2TurnSpec(turnOrItem, host, opts)` is the sole pure turn-to-spec translator (zero opening side effects); `opcReadAloud.openV2Turn(turnOrItem, host, opts)` is a thin wrapper calling `open(spec)`. Both phone (`m.js:phoneV2ReadAloud`) and desktop (`sessions.js:desktopV2ReadAloud`) delegate to `openV2Turn` with a slim host bag `{ doc, settings, marksClient, activeSessionId, engineFor, titleFor }`.
  - Every V2 caller passes explicit `sourceKind: 'conversation' | 'starred'` (`v2-conversation-core.js:patchTurnNode` → `'conversation'`; `v2-rounds-pane.js:render` → `state.scope === 'all' ? 'starred' : 'conversation'`). Missing or invalid `sourceKind` or unknown engine refuses loudly. Timestamps convert to integer epoch seconds everywhere (or `null` when absent).
  - Full turn text never falls back to `excerpt`: `open()` unlocks `Audio` synchronously first, then `start()` (and `prepare()`) await shared `resolveText(target, signal)` with an `AbortController` and post-await generation/closed/aborted fence, reading `GET /api/v2/sessions/<sid>/turns/<msg_id>` (`manager-v2/reader.py:turn_payload`) for `'conversation'` and `GET /api/v2/notes/turn/<id>?include_captured=1` (`note.captured_body.text`) for `'starred'`.
- **Player continuity, source-bound duration/position, clamping, and honest recovery (`read-aloud.js`):**
  - Ticket-scoped `P.waitingPlay` clears immediately on supersession (`++P.ticket`) and right before `audio.play()`.
  - `playFrom` guards `load(i) === null`, evaluates pre-swap `past()` strictly from index `i`'s own metadata (`known(i) || entry.seconds`), calls synchronous `audio.load()` on ended/error/forced resets without restoring a metadata wait on normal zero-offset play (`[ap:4CSY6G]`), skips `currentTime` assignment on new `src` at offset 0, and records post-metadata duration only when `currentSource() && audio.readyState >= 1`.
  - `audio.onpause` clears `P.playing` even when `audio.ended` is true; `resume()`, `jump()`, and event-only `recover()` (`visibilitychange`, `pageshow`, `audioSession` `interrupted → active`) recover from ended/error/interrupted states at `resumeOffset()` (`audio.currentTime`) without timers, watchdogs, or overriding Pause/Stop.
  - `position()`, `skip()`, and `view.paint()` clamp negative positions to `0`; `+10s` on an unmeasured final chunk clamps to end and `+10s` when already ended is a no-op.
  - `beginLead()` defers until `/item` hit or `/context` success (or no-context), preventing orphan `/cue` billing on 400; `recoverPlayback` interrupts a cue only when `audio.paused`; `playerVoiceControl.paint()` diffs option signatures so 250 ms ticks leave `<select>` DOM intact.
  - **Device verification note:** Physical iPhone WebKit playback continuity remains open until Dan tests Piece `(a)` on his iPhone after restart; Linux headless Chromium tests do not prove iOS Safari audio.
- **Not yet in Piece (a) (reserved for `(a2)` and `(b)`):**
  - V2 Rounds/Starred playlists (`✓ Read & next`, `Next unread`, `Auto-play`, `▶ Play unread`, thinking-block `🔊`) land in `(a2)`.
  - View Anchor Point `🔊` button and consolidating desktop player ownership into `index.html` land in `(b)`.
