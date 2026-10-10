# CodeNomad Session Watcher

Loaded unpacked in Chrome, this extension does three small jobs on CodeNomad's loopback page:

- `watcher.js` reads the visible session labels and reports the open session to the transcription pane.
  It never clicks, types or changes the conversation.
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

## Browser regression check

Open `tests/message-format.html` in Chrome, or use Chrome's headless `--dump-dom` on its file URL with an
isolated temporary `--user-data-dir`. The fixture uses CodeNomad 0.20.1's relevant baseline CSS and the
extension stylesheet. `document.body.dataset.testPassed` must be `"true"`; `testResults` records all ten checks:
full-line user and assistant paragraph/list gaps, unchanged nested-list/other-UI spacing, no trailing gaps,
and unchanged literal blank lines in code.

Run `node --test tests/tool-previews.test.cjs` for record lookup/cache/lifecycle checks.
Open `tests/tool-previews.html` for a narrow/wide header layout fixture; its `data-test-passed`
must be `true`. After activation, check real Workflowy and shell rows, an in-flight call,
session switching, native row actions/expansion and the existing paragraph spacing.
The adapter targets the installed CodeNomad 0.20.1 DOM and pinned OpenCode V2 response shape.
