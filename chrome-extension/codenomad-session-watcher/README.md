# CodeNomad Session Watcher

Loaded unpacked in Chrome, this extension does three small jobs on CodeNomad's loopback page:

- `watcher.js` reads the visible session labels and reports the open session to the transcription pane.
  In 0.1.7 it also reports that session's scoped model identity and thinking-selector choice.
  It never clicks, types, switches models or sends prompts itself.
- `message-format.css` gives user and assistant Markdown paragraphs and top-level lists/quotes a full text-line
  gap. Double newlines become paragraph boundaries in CodeNomad; this makes that separation clearly visible.
  It does not rewrite message text or alter nested lists and code blocks.
- `tool-previews.js` / `tool-previews.css` put compact JSON input previews in every tool header,
  not just Workflowy calls. Native titles, status, actions and expand/collapse remain intact.
  Inputs come from CodeNomad's authenticated, same-origin message GET, not its cropped inline panel.
  Reads are shared by rows in each message (at most three concurrent). Pending inputs/new parts
  refresh at most every two seconds; available inputs are cached even while the message is live,
  avoiding repeated downloads of its completed outputs. Full original inputs are retained unmodified
  alongside bounded preview text for a later inspector; outputs are not retained.
  Previews use a font exactly 1pt smaller than the native header and wrap to at most three lines.
  String values keep the first/last 64 Unicode code points (128 original characters plus a middle `…`);
  short strings are unchanged. Workflowy tool families keep `verb` first and sort only immediate
  `params` keys short-value-first, measured from original JSON values before cropping, with stable ties.
  Other tools keep their key order; nested objects are never reordered.
  Streaming inputs are serialized JSON fragments (initially an empty string), not final arguments.
  They remain hidden and refresh until the SDK reports parsed running/completed input; genuine final
  string inputs are still shown as strings, without speculative JSON parsing. This fixes previews
  getting stuck at `""`. Completed/aborted messages do not poll indefinitely for unfinished input.
  Offline/login failures retry after 15 seconds and show `arguments unavailable`; no credentials are
  stored and nothing is sent outside CodeNomad. Inspector and size reporting are not implemented.

## Activate an update

Reload the unpacked extension in `chrome://extensions`, then reload the CodeNomad tab.
No OpenCode or transcription-pane server restart is needed. A display update also applies to existing messages.
For the **thinking bridge** update, also restart the pane server and reload its page (see its README).

## Thinking selector → pane Send (0.1.7)

The adapter is pinned to **CodeNomad 0.20.1, English UI**. It reads the sr-only combobox inputs' `aria-label`
under `.prompt-context-controls`, inside the visible active `.session-cache-pane` belonging to the stream's
same session **and instance**. `[data-model-selector]` provides the exact provider/model ID;
`[data-thinking-selector]` provides the selected variant. It never uses assistant labels, search inputs,
popup text, global selectors or arbitrary page text. Missing/ambiguous/hidden controls or other-language
labels report **unknown**, not Default. Explicit `Thinking: Default` is a known choice with `variant: null`.

Thinking/model/session label changes are observed (including `aria-label` mutations); unchanged reports
heartbeat every 15 seconds. Writes are serialized/coalesced, with observation time and sequence to reject
out-of-order arrival, including old-tab reports. The pane relay remains one latest visible tab, not a tab
picker: use one CodeNomad tab for reliable following. There is a short observation/relay delay (normally
120 ms plus the pane's 700 ms poll); let the selector settle before Send. A detected revision/model change
refuses Send rather than applying another selection, retaining the draft for retry.

The **pane server**, not this extension, validates the supported variant in the session-location's OpenCode
catalog and applies it immediately before a normal followed Send. It preserves provider/model, awaits the
switch and checks acknowledgement. Manual/stale/unknown-selector sends keep the existing level and say so;
queued Send deliberately does not apply the selector or change a generation already running.
No new extension permissions, credentials or npm bundle edits are involved.

## Browser regression check

Open `tests/message-format.html` in Chrome, or use Chrome's headless `--dump-dom` on its file URL with an
isolated temporary `--user-data-dir`. The fixture uses CodeNomad 0.20.1's relevant baseline CSS and the
extension stylesheet. `document.body.dataset.testPassed` must be `"true"`; `testResults` records all ten checks:
full-line user and assistant paragraph/list gaps, unchanged nested-list/other-UI spacing, no trailing gaps,
and unchanged literal blank lines in code.

Run `node --test tests/tool-previews.test.cjs` for record lookup/cache/lifecycle checks.
Run `node --test tests/watcher.test.cjs` for session/thinking observation and ordered-report checks.
`tests/watcher.html` is an isolated real-DOM fixture with mocked fetch (no live browser injection or prompts);
headless Chrome `--virtual-time-budget=5000 --dump-dom` must report `data-test-passed="true"` (10 checks).
Open `tests/tool-previews.html` for a narrow/wide header layout fixture; its `data-test-passed`
must be `true`. After activation, check real Workflowy and shell rows, an in-flight call,
session switching, native row actions/expansion and the existing paragraph spacing.
The adapter targets the installed CodeNomad 0.20.1 DOM and pinned OpenCode V2 response shape.

## Known upstream limitation: long ordinary Markdown

CodeNomad 0.20.1 applies a 10,000-character tool-output display cap to ordinary user/assistant
Markdown too. Extension 0.1.7 does **not** fix that cap. See
[LONG-MARKDOWN-INVESTIGATION.md](LONG-MARKDOWN-INVESTIGATION.md) for the tested native-renderer
reuse hazards, the concrete maintained source-patch alternative, and an isolated diagnostic fixture.
The diagnostic/test files are not loaded by the extension; this investigation needs no activation.
