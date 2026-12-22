# Read Aloud: Current Ground-Truth Architecture (Before)

**Beacon tags:** `opc-read-aloud` (retaining `opc-pane` on all shared Manager App symbols).
**Related diagrams:** [Manager App V2](opc-v2.md), [View](opc-view.md), [app surface](opc-app-surface.md), [agents and prompts](opc-agents-prompts.md), [runtime source](opc-runtime-code.md).
**Source pin:** read-aloud code verified at `origin/main` `4f44cf45f8e1ec395c4d651eb4a7484aef219e02` (tree `8235f0737b860509dd351ca618c66bd34a70d906`, including Phone layout `3ec413ea3`); rebased on `f55ac0bff` with no intervening read-aloud code changes.
**Status:** Source-checked **Before** baseline for `[ap:F2QDDQ]` (pre-specification ground truth; describes the code as it runs today, including its current broken and unbuilt seams).

## End-to-end Read Aloud topology (as built today)

```mermaid
flowchart TB
    subgraph CALLERS["Browser entry points (today)"]
        M_CHAT["Phone /m V2 Conversation & Rounds<br/>m.js:phoneV2ReadAloud<br/>sends backend + id:sid, conversation:sid<br/>NO playlist/next; Rounds passes excerpt only"]
        D_CHAT["Desktop sessions.html V2 Conv & Rounds<br/>sessions.js:desktopV2ReadAloud<br/>opencode->id:sid; sameHostManager->targetRef (incl. Neon->400)<br/>other non-OpenCode->null; conversation:bare uuid; time:ISO string<br/>NO playlist/next; Rounds passes excerpt only"]
        VIEW["View pane (glimpse.html / glimpse.js)<br/>NO 🔊 entry point or bridge today<br/>Expand on /m hides #m-composer & #m-extras only"]
    end

    subgraph PLAYER["Shared browser player · static/read-aloud.js & read-aloud-doc.js"]
        OPEN["readAloudOpen (open)<br/>One .ra-overlay on doc.body + one unlocked Audio<br/>fires beginLead() BEFORE /item or /context<br/>250ms tick repaints voice select"]
        ADMIT["readAloudAdmit + opcReadAloudDoc<br/>section() & prepare() (loaded in m.html & sessions.html;<br/>NOT loaded in index.html or glimpse.html)<br/>DP cuts (DOC_ONE=24K, SECTION_MAX=48K) + Haiku titles"]
        REWRITE["readAloudRewrite + readAloudPasses + readAloudRequest<br/>splitPasses (700->2K->4K->6K), bounded frame >16K<br/>opcRefineCore.callWithRetry -> /api/note-writer or router<br/>readAloudMaterialize (A1 since deltas)"]
        CTRL["readAloudPlayer (createPlayer)<br/>Single Audio element, 8-part blob URL retention<br/>playFrom intentionally skips metadata when offset=0 (caught currentTime)<br/>JS state traps (resume/ended, waitingPlay, null load)<br/>skip(-10/+10), switchVoice, recoverPlayback"]
        AUDIO_ROUTE["readAloudAudioRoute & readAloudSelectOutput<br/>opcDictation.preparePlayback() capture release<br/>navigator.audioSession + setSinkId + playerVoiceControl"]
        PL["readAloudPlaylist & readAloudLeadIn & readAloudPrepare<br/>rounds/items/sections adapter (unused by V2 callers today)<br/>cueAudio -> POST /api/read-aloud/cue"]
        SET_UI["readAloudSettingsPanel (settingsPanel)<br/>Mounted in m.html, index.html, and player ⚙<br/>BroadcastChannel sync across frames"]
    end

    subgraph SERVER["Manager App server · server.py & read_aloud.py"]
        ROUTE["Handler._read_aloud_route<br/>GET /context, /item, /settings<br/>POST /item, /audio, /cue, /settings[/test|/catalog]"]
        CTX["/api/read-aloud/context<br/>Schema gate: ONLY backend=claude&targetRef<br/>or backend=opencode&id (+ before)<br/>400 on phone Claude (id) & all Neon (antigravity)<br/>Then calls Handler._source(sid) -> note_context"]
        STORE["ReadAloudStore (read_aloud.py)<br/>BACKENDS = ('claude', 'opencode', 'view')<br/>Rejects backend='antigravity' (400)<br/>listening_chunks (<=600 chars, headings attached)<br/>Lazy item/audio index, 2048 MB LRU, voice variants"]
        SET_SRV["ReadAloudSettings & ReadAloudConfig<br/>~/.config/opencode-companion/elevenlabs.json (mode 600)<br/>~/.config/opencode-companion/read-aloud.json<br/>Catalog defaults/bitrates from config/models.json"]
        TTS["ElevenLabsVoice.synthesize & ElevenLabsAccount<br/>POST /v1/text-to-speech/<voice_id> (single attempt)<br/>500-char previous/next continuity text"]
    end

    subgraph STORES["External / shared owners"]
        ROOM["Room + native decoders (_source / _item_read_page)<br/>Already supports claude, opencode, antigravity, history"]
        NW["POST /api/note-writer (Claude Max) / OpenRouter / DeepInfra"]
        DISK["~/.local/state/opencode-companion/read-aloud/<br/>items/<id>.json + audio/<id>/<n>.mp3 & v/<digest>/<n>.mp3"]
        EL["ElevenLabs HTTPS API"]
    end

    M_CHAT --> OPEN
    D_CHAT --> OPEN
    VIEW -. "no bridge today" .- OPEN

    OPEN --> ADMIT
    OPEN --> REWRITE
    OPEN --> CTRL
    OPEN --> PL
    OPEN --> AUDIO_ROUTE
    OPEN --> SET_UI
    ADMIT --> NW
    REWRITE --> CTX
    REWRITE --> NW
    REWRITE --> ROUTE
    CTRL --> ROUTE
    CTRL --> AUDIO_ROUTE
    PL --> ROUTE
    SET_UI --> ROUTE

    ROUTE --> CTX
    ROUTE --> STORE
    ROUTE --> SET_SRV
    CTX --> ROOM
    STORE --> DISK
    STORE --> TTS
    SET_SRV --> EL
    TTS --> EL
```

## Verified ground-truth facts and current faults (at `4f44cf45f`)

- **Context route mismatch & Neon exclusion (proven live on `127.0.0.1:9911`):**
  - `m.js:phoneV2ReadAloud` sends `contextQuery: { backend, id: sid }` for all engines; `server.py:Handler._read_aloud_route` requires `targetRef` for `backend=claude`, returning HTTP 400 (`"context needs backend=claude&targetRef or backend=opencode&id, and before"`) on every phone Claude turn.
  - Passing `targetRef=cc-…` succeeds (HTTP 200) because `Handler._source(sid)` immediately resolves `cc-…`, `agy-…`, `ses_…`, and History via Room/archive, and `Handler._item_read_page` already decodes `antigravity` via `agy_records.read_conversation`.
  - Neon (`antigravity`) is rejected both at `/api/read-aloud/context` (`server.py:1596-1606`) and at `/api/read-aloud/item` (`read_aloud.py:45` `BACKENDS = ("claude", "opencode", "view")`).
  - `sessions.js:desktopV2ReadAloud` sends `{ backend: 'opencode', id: sid }` for OpenCode independently of `sameHostManager`, and sends `{ backend, targetRef: state.target }` when `sameHostManager` matches the selected live host Manager (requiring both `curSid === sid` and `state.session.targetRef === state.target`, which prevents sending a previously selected Manager's `targetRef` for another session — including a selected host Neon Manager, which `/context` rejects 400). Other non-OpenCode sessions (Conductors, workers, helpers, subagents, unselected/archived sessions) get `contextQuery = null`. It also passes an ISO string `time` instead of epoch seconds (silently dropped by `rawTime`), and keys `conversation` as bare UUID while `m.js` keys `cc-<uuid>` (splitting phone/desktop caches).
- **V2 Rounds & playlist losses (since V2 Stage B `5bb70bc47`):**
  - Neither `phoneV2ReadAloud` nor `desktopV2ReadAloud` supplies `playlist` or `next` to `opcReadAloud.open`, hiding `✓ Read & next`, `Next unread`, `Auto-play next`, and one-ahead unread preparation.
  - `manager-v2/reader.py` (`_rounds_conversation`, `_rounds_all`) emits `excerpt`/`excerpt_tail` without full `text`; `v2-rounds-pane.js` passes those items to `onReadAloud`, so tapping 🔊 in Rounds rewrites only the truncated excerpt.
  - `tests/read-aloud-next.html` still targets retired V1 markup and fails to settle on `main`.
- **Player continuity: source-verified JS state traps vs. unobserved iPhone stall (`transcription-pane/static/read-aloud.js`):**
  - **Source-verified JS state traps:** `resume()` does not rewind, advance, or reload an ended element when `P.ended` is `false` (and `audio.onpause` ignores `audio.ended`, leaving `P.playing` stale); `P.waitingPlay` can stay latched `true` if a superseding `playFrom` increments `P.ticket` before an earlier `startAudio` reaches `beforePlay()`; `load(i)` returning `null` dereferences `entry.seconds` → `TypeError`, misclassified as `P.interrupted = 'load'`; `recoverPlayback` (`pageshow`/`visibilitychange`) unconditionally calls `view.interruptCue(false)` even while a lead-in cue is actively playing (reproduced live in `probe_cdp_audio.cjs`); `start()` fires `beginLead()` before `/item` or `/context` succeeds (creating orphan cues on 400); `tick` calls `voiceControl.paint()` → `select.replaceChildren(...)` every 250 ms.
  - **Zero-offset path, cache contents, chronology, and honest `not known` for physical iPhone:**
    - Normal zero-offset playback (`playFrom` when `offset === 0 && fraction === null && play`) intentionally requests `audio.play()` without waiting for `loadedmetadata` because `[ap:4CSY6G]` proved waiting for metadata before requesting play caused a stall; its `audio.currentTime = ...` assignment is inside `try/catch`, not an uncaught exit.
    - Observed cache contents (`~/.local/state/opencode-companion/read-aloud/`): before `2026-11-30 16:00`, 0/3 multi-chunk readings held ≤2 MP3 files; after `2026-11-30 16:00`, 10/23 held only `0.mp3` or `0.mp3`+`1.mp3`. These are observed cache contents only — not a playback trace and not proof that a part never played or was never fetched.
    - Chronology: Dan's original complaint of stopping after 1–3 blocks was reported at ~16:16 EST on `2026-11-30` (`cc-5e410735` message 76, per `[ap:XPXCVO]`) and relayed to the speaker program at ~16:35 EST (`[ap:ELZBJL]`), predating the later 11-30 commits (`5eb2322b7` at 16:23, `475d0df57`, and the `829a40a67` repair attempt at 16:56). The dead Play button first appears in Dan's `2026-12-22` report (`M-36696`).
    - Headless Chromium (both permissive `probe_cdp_audio.cjs` and strict `--autoplay-policy=user-gesture-required` `probe_cdp_audio_strict.cjs`) plays 3 WAV parts, Play-after-Finished, block tap, `-10s`, and `+10s` cleanly. Whether iOS WebKit stalls on `blob:` URL swaps without `audio.load()`, `audioSession` transitions, or dropped media-element unlock is an unobserved WebKit hypothesis; the physical iPhone root cause remains **`not known`**.
  - `skip(-10)` already clamps to `0` (`Math.max(0, at)`) and `clock()` clamps `< 0` to `0`; Dan's negative-time / error symptom on `-10s` was not reproduced in Chromium/Node and remains open for iOS/edge-case verification (`past()` also skips clamping on `+10s` when final chunk `entry.seconds` is `null`).
- **View pane status (today):**
  - `read-aloud-doc.js` (`section`, `prepare`) and `read_aloud.py` (`view` backend keys) are implemented, and `read-aloud.js` `admit()` consumes `opcReadAloudDoc`, but `glimpse.html`/`glimpse.js` has no 🔊 control or host-page bridge, and `index.html` does not load `read-aloud-doc.js`.
