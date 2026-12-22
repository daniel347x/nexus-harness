# Read Aloud: Current Ground-Truth Architecture (Before)

**Beacon tags:** `opc-read-aloud` (retaining `opc-pane` on all shared Manager App symbols).
**Related diagrams:** [Manager App V2](opc-v2.md), [View](opc-view.md), [app surface](opc-app-surface.md), [agents and prompts](opc-agents-prompts.md), [runtime source](opc-runtime-code.md).
**Source pin:** `origin/main` commit `17af6daefa117e01b421b8270aa2b6d215c15dc8`, tree `71520a3b6b6f1f4bcd680736842447dd59c559e9` (includes Phone layout `3ec413ea3`).
**Status:** Source-checked **Before** baseline for `[ap:F2QDDQ]` (pre-specification ground truth; describes the code as it runs today, including its current broken and unbuilt seams).

## End-to-end Read Aloud topology (as built today)

```mermaid
flowchart TB
    subgraph CALLERS["Browser entry points (today)"]
        M_CHAT["Phone /m V2 Conversation & Rounds<br/>m.js:phoneV2ReadAloud<br/>sends backend + id:sid, conversation:sid<br/>NO playlist/next; Rounds passes excerpt only"]
        D_CHAT["Desktop sessions.html V2 Conv & Rounds<br/>sessions.js:desktopV2ReadAloud<br/>targetRef only if sameHostManager, else null<br/>conversation:uuid; time as ISO string<br/>NO playlist/next; Rounds passes excerpt only"]
        VIEW["View pane (glimpse.html / glimpse.js)<br/>NO 🔊 entry point or bridge today<br/>Expand on /m hides #m-composer & #m-extras only"]
    end

    subgraph PLAYER["Shared browser player · static/read-aloud.js & read-aloud-doc.js"]
        OPEN["readAloudOpen (open)<br/>One .ra-overlay on doc.body + one unlocked Audio<br/>fires beginLead() BEFORE /item or /context<br/>250ms tick repaints voice select"]
        ADMIT["readAloudAdmit + opcReadAloudDoc<br/>section() & prepare() (loaded in m.html & sessions.html;<br/>NOT loaded in index.html or glimpse.html)<br/>DP cuts (DOC_ONE=24K, SECTION_MAX=48K) + Haiku titles"]
        REWRITE["readAloudRewrite + readAloudPasses + readAloudRequest<br/>splitPasses (700->2K->4K->6K), bounded frame >16K<br/>opcRefineCore.callWithRetry -> /api/note-writer or router<br/>readAloudMaterialize (A1 since deltas)"]
        CTRL["readAloudPlayer (createPlayer)<br/>Single Audio element, 8-part blob URL retention<br/>playFrom skips metadata & load() when offset=0<br/>ended/onpause/resume/waitingPlay state traps<br/>skip(-10/+10), switchVoice, recoverPlayback"]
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

## Verified ground-truth facts and current faults (at `17af6daef`)

- **Context route mismatch & Neon exclusion (proven live on `127.0.0.1:9911`):**
  - `m.js:phoneV2ReadAloud` sends `contextQuery: { backend, id: sid }` for all engines; `server.py:Handler._read_aloud_route` requires `targetRef` for `backend=claude`, returning HTTP 400 (`"context needs backend=claude&targetRef or backend=opencode&id, and before"`) on every phone Claude turn.
  - Passing `targetRef=cc-…` succeeds (HTTP 200) because `Handler._source(sid)` immediately resolves `cc-…`, `agy-…`, `ses_…`, and History via Room/archive, and `Handler._item_read_page` already decodes `antigravity` via `agy_records.read_conversation`.
  - Neon (`antigravity`) is rejected both at `/api/read-aloud/context` (`server.py:1596-1606`) and at `/api/read-aloud/item` (`read_aloud.py:45` `BACKENDS = ("claude", "opencode", "view")`).
  - `sessions.js:desktopV2ReadAloud` sends `contextQuery` only when `sameHostManager` is true (omitting context for Conductors, workers, subagents, unselected/archived Claude sessions), passes an ISO string `time` instead of epoch seconds (silently dropped by `rawTime`), and keys `conversation` as bare UUID while `m.js` keys `cc-<uuid>` (splitting phone/desktop caches).
- **V2 Rounds & playlist losses (since V2 Stage B `5bb70bc47`):**
  - Neither `phoneV2ReadAloud` nor `desktopV2ReadAloud` supplies `playlist` or `next` to `opcReadAloud.open`, hiding `✓ Read & next`, `Next unread`, `Auto-play next`, and one-ahead unread preparation.
  - `manager-v2/reader.py` (`_rounds_conversation`, `_rounds_all`) emits `excerpt`/`excerpt_tail` without full `text`; `v2-rounds-pane.js` passes those items to `onReadAloud`, so tapping 🔊 in Rounds rewrites only the truncated excerpt.
  - `tests/read-aloud-next.html` still targets retired V1 markup and fails to settle on `main`.
- **Player continuity & WebKit state-machine defects (`transcription-pane/static/read-aloud.js`):**
  - Disk evidence (`~/.local/state/opencode-companion/read-aloud/`): before `2026-11-30 16:00`, 0/3 multi-chunk readings stopped at ≤2 MP3s; after `2026-11-30 16:00`, 10/23 stopped at `0.mp3` or `0.mp3`+`1.mp3` (part 1 prefetched, part 2 never fetched). Permissive headless Chromium (`probe_cdp_audio.cjs`) does play 3 WAV parts cleanly; physical iPhone WebKit stall is not reproduced in headless Chromium.
  - Code-verified player defects: `playFrom` (since `829a40a67`) skips `metadata` and never calls `audio.load()` on `blob:` URL swaps when `offset === 0` while immediately writing `audio.currentTime`; `resume()` does not rewind or reload an ended element when `P.ended` is false; `P.waitingPlay` can stay latched true if `startAudio` is superseded before `beforePlay`; `load(i)` returning `null` triggers a `TypeError` misclassified as `interrupted='load'`; `recoverPlayback` (`pageshow`) kills an actively playing lead-in cue (reproduced live in `probe_cdp_audio.cjs`); `start()` fires `beginLead()` before `/item` or `/context` succeeds (creating orphan cues on 400); `tick` calls `voiceControl.paint()` → `select.replaceChildren(...)` every 250 ms.
  - `skip(-10)` already clamps to `0` (`Math.max(0, at)`) and `clock()` clamps `< 0` to `0`; Dan's negative-time / error symptom on `-10s` was not reproduced in Chromium/Node and remains open for iOS/edge-case verification (`past()` also skips clamping on `+10s` when final chunk `entry.seconds` is `null`).
- **View pane status (today):**
  - `read-aloud-doc.js` (`section`, `prepare`) and `read_aloud.py` (`view` backend keys) are implemented, and `read-aloud.js` `admit()` consumes `opcReadAloudDoc`, but `glimpse.html`/`glimpse.js` has no 🔊 control or host-page bridge, and `index.html` does not load `read-aloud-doc.js`.
