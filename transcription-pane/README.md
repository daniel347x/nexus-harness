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

## CodeNomad thinking level on Send

With watcher **0.1.7** and CodeNomad **0.20.1 English UI**, select the thinking level in CodeNomad, let it
settle, then use this pane's normal **Send**. A fresh (under 45 s), same-session, same-provider/model report
is validated against OpenCode's catalog for that session's location. The pane server awaits the native
model switch and verifies the acknowledged level **before** submitting the text. Provider/model do not
change. Explicit Default removes the variant (provider/model default); an unavailable selector is not Default.

The Send status says `thinking xhigh`, `thinking medium`, `thinking Default`, or why thinking stayed unchanged.
Manual targets, stale reports and unknown/missing selectors preserve the session's existing level.
Queued Send **never applies the selector**, matching CodeNomad's queue semantics; its confirmation/status
say so. This does not change the level of the ongoing generation or add deferred level-switch machinery.

If an applicable selection is unsupported, mismatched, changed during Send, expired, or cannot be switched,
Send fails visibly, keeps the transcript, and does **not** submit a prompt at a different level. Check the
target/selector and retry. An acknowledged switch can remain in effect if a later recheck/prompt fails;
there is no speculative rollback. Existing Refine models/settings, target warnings and Send shortcuts remain.

The relay is memory-only, ordered, and single-latest-tab: use one CodeNomad tab. Selection observation
normally takes 120 ms plus the pane's 700 ms poll. Changed revisions are refused rather than silently reused.
The server serializes pane Sends and rechecks target/model/busy state; OpenCode has no atomic switch-and-prompt
API, so simultaneous changes from another client cannot be transactionally excluded. Avoid changing
models/targets in another client during Send. Nothing edits CodeNomad's installed npm files or the payload proxy.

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
Normal Send goes through pane-only `/api/send`, which performs the guarded thinking bridge and then submits
OpenCode's text prompt. The watcher origin is restricted to the two loopback CodeNomad URLs; the Send bridge
accepts same-origin pane JSON only and does not expose a general browser-control interface or credentials.

**Activate this bridge after an update:** reload the unpacked extension in `chrome://extensions`, reload
CodeNomad, stop/start the pane server using the commands above, and reload the pane. No OpenCode/proxy restart
is needed. Do not restart the pane server while a Send/Refine request is in flight.

Documentation lives in Workflowy (🐫 CodeNomad DEPLOYMENT AND USAGE INSTRUCTIONS Dock).

## Checks

    node --test transcription-pane/tests/*.test.cjs   # from the repository root; no browser or server needed
    python3 -m unittest discover -s transcription-pane/tests -p 'test_*.py' -v

Python tests mock every OpenCode request; no live prompts, credentials or paid calls are involved.
The extension's `tests/watcher.html` checks the installed-version selector structure in isolated headless Chrome.
