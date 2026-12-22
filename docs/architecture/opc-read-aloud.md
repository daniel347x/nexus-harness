# Read Aloud: Architecture (Pieces (a) + (a2) + (b))

**Beacon tags:** `opc-read-aloud` (retaining `opc-pane`, `opc-v2`, `opc-view`, and existing prompt tags).
**Related diagrams:** [Manager App V2](opc-v2.md), [View](opc-view.md), [app surface](opc-app-surface.md), [agents and prompts](opc-agents-prompts.md), [runtime source](opc-runtime-code.md).
**Specification:** `[ap:D3DH0L]` rev 4 (Piece `(a)` Chat repair, Piece `(a2)` Rounds/Starred playlists + `▶ Play unread` / `▶ Play` + thinking-block `🔊` + archived Starred `meta.backend` projection, and Piece `(b)` single Anchor Point in View + single desktop player in `index.html` landed; optional `(c)` remains separate).

## End-to-end Read Aloud topology (after Pieces (a), (a2), and (b))

```mermaid
flowchart TB
    subgraph CALLERS["Browser entry points"]
        M_CHAT["Phone /m V2 Conversation, Rounds & View host<br/>m.js:phoneV2ReadAloud -> m.html single opcReadAloud<br/>v2RoundsPlaylist (Rounds/Starred) & thinking 🔊 (part:thinking:0)<br/>showPhoneView attaches openViewDocument to #m-glimpse-frame"]
        D_HOST["Desktop index.html (sole desktop opcReadAloud owner)<br/>loads read-aloud-doc.js + read-aloud.js<br/>injects opcReadAloud into #claude-sessions-frame & View attachReadAloud"]
        D_CHAT["Desktop sessions.html V2 Conv, Rounds & Claude View host<br/>sessions.js:desktopV2ReadAloud -> injected index.html player<br/>v2RoundsPlaylist (Rounds/Starred) & thinking 🔊 (part:thinking:0)<br/>standalone /sessions fallback only when window.parent===window"]
        VIEW["View iframe (glimpse.html / glimpse.js)<br/>#g-aloud + #g-menu-aloud (resolution.kind==='node' & !focus & !estateOf)<br/>NO player script, NO window.parent.opcReadAloud<br/>synchronous host-injected opcGlimpseView.attachReadAloud(docSpec)"]
    end

    subgraph PLAYER["One shared browser player · static/read-aloud.js & read-aloud-doc.js"]
        OPEN["readAloudOpen + readAloudOpenV2Turn + readAloudOpenViewDocument<br/>One .ra-overlay on target doc.body + one unlocked Audio per top window<br/>explicit sourceKind ('conversation'|'starred'); sync unlock then AbortSignal-fenced resolveText<br/>deferred beginLead; option-diffed playerVoiceControl; Escape stops propagation"]
        ADMIT["readAloudAdmit + opcReadAloudDoc (section / prepare)<br/>1-section View doc (<=24K) starts at once; >=2 sections opens Contents<br/>DP cuts + progressive Haiku titles; no /context route"]
        REWRITE["readAloudRewrite + readAloudPasses + readAloudRequest<br/>GET /api/read-aloud/context?session=<sid>&before=<msg><br/>opcRefineCore.callWithRetry -> /api/note-writer or router<br/>readAloudMaterialize (A1 since deltas)"]
        CTRL["readAloudPlayer (createPlayer)<br/>Single Audio, 8-part retention, ticket-scoped waitingPlay<br/>zero-offset skips metadata wait ([ap:4CSY6G]) & skips currentTime on new src<br/>source-bound dur() & resumeOffset(); sync audio.load() on ended/error reset<br/>honest event-only recovery (onended / visibility / pageshow / audioSession)"]
        AUDIO_ROUTE["readAloudAudioRoute & readAloudSelectOutput<br/>opcDictation.preparePlayback() capture release<br/>navigator.audioSession + setSinkId + option-diffed playerVoiceControl"]
        PL["readAloudPlaylist & readAloudLeadIn & readAloudPrepare<br/>rounds/items/sections adapter (v2RoundsPlaylist: buildRoundsPlaylist / buildItemsPlaylist)<br/>prepare() shares resolveText(signal); cueAudio -> POST /api/read-aloud/cue"]
        SET_UI["readAloudSettingsPanel (settingsPanel)<br/>Mounted in m.html, index.html, and player ⚙<br/>BroadcastChannel sync across frames"]
    end

    subgraph SERVER["Manager App server · server.py, read_aloud.py, manager-v2/reader.py & server.py"]
        ROUTE["Handler._read_aloud_route<br/>GET /context?session=<sid>&before=<msg>, /item, /settings<br/>POST /item, /audio, /cue, /settings[/test|/catalog]"]
        CTX["/api/read-aloud/context<br/>Unified session param -> Handler._source(sid) -> note_context.before<br/>Live & archived claude, opencode, antigravity"]
        V2_TURN["manager-v2/server.py + reader.py<br/>GET /api/v2/sessions/<sid>/turns/<msg_id> (turn_payload -> session_turns)<br/>GET /api/v2/notes/turn/<id>?include_captured=1 (note_payload)<br/>GET /api/v2/rounds?scope=all (_rounds_all projects runtime or meta.backend)"]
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
    D_HOST --> OPEN
    D_HOST --> D_CHAT
    D_CHAT --> OPEN
    VIEW --> M_CHAT
    VIEW --> D_CHAT
    VIEW --> D_HOST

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

## Key contracts (Pieces (a), (a2), and (b))

- **One player owner per top window (desktop `index.html` and phone `m.html`):**
  - `transcription-pane/static/index.html` loads `read-aloud-doc.js` before `read-aloud.js` and is the **sole desktop `opcReadAloud` owner**.
  - `app.js` injects `globalThis.opcReadAloud` into `#claude-sessions-frame` through `opcDesktopView.attachReadAloud(owner)` once the frame's deferred scripts finish (`opcAppMetadata.scriptsReady()`). Embedded `sessions.js` (`window.parent !== window`) routes all Chat, Rounds, and Claude-mode View openings strictly through that injected owner (passing `doc = sessions.html`'s document so `.ra-overlay` stays over the right viewer) and falls back to its own `opcReadAloud` only when `/sessions` is opened standalone (`window.parent === window`).
  - Chat, Rounds, Claude-mode View, and OpenCode-mode View share one `current` view and one `HTMLAudioElement` across the entire desktop tab, so switching `renderClaudeLayout` (Claude ↔ OpenCode) and opening View closes any active Chat reading and vice versa. On `/m`, `m.html` is already the sole page and player owner.
- **View → Host capability bridge (`glimpse.js`, single Anchor Point):**
  - `glimpse.js` exposes `attachReadAloud(openFn)` and `readAloudSpecFor(held)` on `opcGlimpseView` (never loads `read-aloud.js`, never reads `window.parent.opcReadAloud`, keeps its attached callback across `pagehide`/`pageshow` back-forward cache restores).
  - Each host (`m.js`, `sessions.js`, `app.js`) attaches `docSpec => owner.openViewDocument(docSpec, { doc, settings })` through the frame's `opcAppMetadata.scriptsReady().then(attach)` path (wired in the frame's `load` handler and once at wiring time).
  - `readAloudSpecFor(held)` admits only one rendered Anchor Point: attached opener, Boom and Desk hidden, non-empty `held.markdown`, `!state.imageOnly`, `held.resolution?.kind === 'node'`, non-empty `held.resolution.canonical_handle`, `!held.selection?.focus`, and `!held.selection?.estateOf`. Semantic identity is `'wf:node:' + canonical_handle`; `modifiedAt` is the matching row's finite numeric `row.modified` or `null`.
  - `#g-aloud` (`🔊` in `#g-hist-nav` between `#g-saved-open` and `#g-menu-open`) and `#g-menu-aloud` (`🔊 Read aloud` in `#g-menu` below `#g-menu-save`) invoke the attached opener synchronously inside the click handler (preserving iOS Safari gesture unlock for `SILENT_WAV`). Standalone `/glimpse.html` has no attached host and keeps both hidden.
  - `opcReadAloud.openViewDocument(docSpec, host)` opens the document with `contextQuery: null` (zero `/api/read-aloud/context` calls) and `view` / `doc-` / `sec-` keys. In `admit`, `if (target.document && plan.sections.length >= 2)` opens the Contents sheet for multi-section documents while 1-section Anchor Points (`<= DOC_ONE` = 24,000 chars or 1 indivisible unit) start playing immediately.
- **Unified `/api/read-aloud/context` & Neon (`antigravity`) support:**
  - `Handler._read_aloud_route` accepts one `session` parameter plus `before` (and optional `historyMode` / `budgetBytes`), delegating directly to `Handler._source(sid)` and `note_context.before` for live and archived Claude (`cc-…`, `cc-…/agent-…`), OpenCode (`ses_…`), and Neon (`agy-…`).
  - `read_aloud.py:BACKENDS` includes `"antigravity"` alongside `"claude"`, `"opencode"`, and `"view"`.
- **Single V2 turn translator, canonical key, and full-text loading (`read-aloud.js`):**
  - `opcReadAloud.conversationKey(backend, sid)` strips leading `cc-` (`claude`) or `agy-` (`antigravity`), replaces `/` with `:` for subagents, and preserves `ses_…` (`opencode`), matching disk cache items and `starReadingKey`.
  - `opcReadAloud.buildV2TurnSpec` / `openV2Turn` are shared by `m.js:phoneV2ReadAloud` and `sessions.js:desktopV2ReadAloud`, requiring explicit `sourceKind: 'conversation' | 'starred'` and loading full turn/note text via `AbortSignal`-fenced `resolveText(target, signal)` (never falling back to `excerpt`).
- **Player continuity, clamping, and Escape handling (`read-aloud.js`):**
  - Ticket-scoped `P.waitingPlay`, `load(i) === null` error handling, source-bound duration/position, synchronous `audio.load()` reset on ended/errored sources without restoring metadata waits on zero-offset play, the audio element as the only judge of whether a part ended (`audio.ended`) or never loaded (`audio.error`, `readyState === 0`, which Play, a tap on that part and returning to the page answer with a fresh load), `−10s`/`+10s` clamping, deferred `beginLead()` (zero `/cue` on failed `/context`), active-cue-preserving `pageshow`, option-diffed voice `<select>`, and `event.stopPropagation()` on Escape so closing the player in OpenCode mode leaves `#view-sheet` open.
  - **Device verification note:** Physical iPhone WebKit playback and View taps remain open until Dan tests after restart; Linux headless Chromium tests do not prove iOS Safari audio.
- **Immutable per-reading V2 playlists, header Play controls, thinking-block `🔊`, and archived Starred engine projection (Piece `(a2)`):**
  - `manager-v2/static/v2-rounds-pane.js` exports `buildRoundsPlaylist` (`kind: 'rounds'`) and `buildItemsPlaylist` (`kind: 'items'`) on `opcV2Rounds` (beacon `opc-read-aloud@v2RoundsPlaylist`), consumed identically by `m.js:phoneV2ReadAloud` and `sessions.js:desktopV2ReadAloud` over pure `owner.buildV2TurnSpec`.
  - Both playlists capture their scope/session/entry snapshot immutably at open (never reading mutable `v2RoundsCtrl` state), return a fresh per-reading playlist closure anchored to `next.subject` on every `go()` advance, warm one reading ahead through pure `buildTurnSpec(..., { playlist: null })` without calling `open()`, supply `leadIn(next)` (`below`-only unread count for Rounds per `[ap:A8GTE6]`, `{ time, conversation }` for Starred per `[ap:VTXBEJ]`), and reject loudly on any `postMark`, `fetchRounds`, or `fetchNote` failure without returning `'All read'` or advancing. **Next unread** stays tappable for Rounds even when the captured list holds none, because the tap asks the server. `read-aloud.js:view.dispose` calls `outer?.dispose?.()` so `marksClient` subscriptions clean up automatically.
  - `v2-rounds-pane.js` renders `▶ Play unread` (`scope === 'conversation' && unreadCount > 0`) and `▶ Play` (`scope === 'all'` with speakable `turn:` entries, skipping tool calls); `v2-conversation-core.js` attaches Manager rounds snapshots on assistant prose turns and renders thinking-block `🔊` inside `<details class="v2-thinking"><summary>` (`part: 'thinking:0'`, `sourceKind: 'conversation'`, `text: turn.thinking`, `playlist: null`, `preventDefault()` so `<details>` does not toggle).
  - `manager-v2/reader.py:_rounds_all` projects `runtime: entry.get("runtime") or meta.get("backend")` (and `read-aloud.js:buildV2TurnSpec` reads `meta.backend` on captured notes) with zero prefix inference so archived Starred items with purged session rows remain readable while missing engine metadata still fails loudly. Dead listening hooks and `opc-pane@starredListening` are removed from unloaded `item-stars.js` (`starReadingKey` retained for `agy-manager.test.cjs`).
- **Not yet landed (reserved for optional `(c)`):**
  - Broader View scopes (subtrees, Docks, slice groups, estates, focused rows) and section-length presets remain in optional `(c)`.
