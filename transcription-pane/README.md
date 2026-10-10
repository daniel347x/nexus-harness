# transcription-pane: Transcription Control for OpenCode

Dan's dictation pane, beside CodeNomad in a Chrome **split view** (right-click the CodeNomad tab → New split
view → open `http://127.0.0.1:9911` on the other side). He works only in this pane:

1. **Dictate** into the box. Wispr Flow does the listening and types into whatever box has focus, so the pane
   needs no microphone.
2. **✨ Refine** (Alt+R) cleans the selection, or everything, with a frontier model, using the open
   conversation as context.
3. **📤 Send** (Ctrl+Enter · Ctrl+Alt+Shift+Enter · Shift+F11 · F4) posts it to the OpenCode session, and
   CodeNomad shows it. Nothing is typed into CodeNomad.

## Which session

The **CodeNomad Session Watcher** extension (`../chrome-extension/codenomad-session-watcher/`) reports which
session CodeNomad has open; the pane follows it (green). Pick a session by hand from the dropdown to pin it
(amber). If the watcher goes quiet for 45 s, the pane keeps the last known session and shows it red, and Send
asks first. A session whose agent isn't `manager` also asks first.

## Refine

Ported from the TypingMind widget (`deepgram-typingmind-extension.js`, the "Transcription Control" widget):
the four editable prompt parts with their anti-injection order (`static/refine-defaults.js`, copied verbatim by
`tools/extract_refine_defaults.py`), the dictionary protect-list, Anthropic / OpenRouter / DeepInfra, thinking
levels, retry, cancel and +30 s. Settings use the **same localStorage key names** as the widget, so they import
1:1 (⚙ → Import settings; the panel shows the one-line console snippet to run in TypingMind).

What changed: the **context** is read from OpenCode instead of hand-copied into ten slots: the newest messages
first, up to a budget (default 50 KB), Dan's messages and the assistant's prose only. **Tool calls are never
included**: Anthropic flags tool inputs sent back inside a user message.

The `cache` row shows the last assistant turn's tokens and cache reads, straight from OpenCode's records.

## Running it

    bash transcription-pane/start.sh            # start (WSL, 127.0.0.1:9911)
    bash transcription-pane/start.sh stop|status

`server.py` serves the page, proxies `/oc/*` to the OpenCode service with its Basic auth (the password never
reaches the page; base URL and password come from `scripts/oc_client.py`), and relays the watcher's reports
(`/api/active-session`).

Documentation lives in Workflowy (🐫 CodeNomad DEPLOYMENT AND USAGE INSTRUCTIONS Dock).

## Checks

    node --test transcription-pane/tests/*.test.cjs   # from the repository root; no browser or server needed
