# CodeNomad Session Watcher

Loaded unpacked in Chrome, this extension adds four small features to CodeNomad's loopback page:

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
   alongside bounded preview text; outputs are not retained by the preview cache.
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
   stored and preview reads remain inside CodeNomad. Size reporting is not implemented.
- `tool-inspect.js` / `tool-inspect.css` add a distinct **Inspect** button beside the native tool toggle
  (0.1.8). A deliberate click selects that one call in the persistent Transcription Pane inspector. Native
  expand, copy, status and other actions remain native; new calls, remounts and scrolling never select anything.
  The extension sends only full origin/instance/session/message/part identity, source labels and an immutable
  record-association witness to the existing pane server; never tool bodies or credentials. It reads the local
  workspace descriptor and authenticated same-origin session/message to prepare that witness. Source failures
  open a visible error in the pane; relay failures show **Inspect failed**, with deliberate-click retry.
  This is the current shared local OpenCode service / single-CodeNomad-tab workflow, not remote routing.

## Activate an update

Reload the unpacked extension in `chrome://extensions`, then reload the CodeNomad tab.
No OpenCode or transcription-pane server restart is needed. A display update also applies to existing messages.
For the **thinking bridge or persistent inspector** update, also restart the pane server and reload its page
(see its README); do not restart during Send/Refine. No OpenCode/proxy restart is needed.

## Persistent tool inspector (0.1.8)

Keep CodeNomad and `http://127.0.0.1:9911` side by side. Click **Inspect** on a native tool header. The pane
holds the latest deliberately clicked call, with stored input above output, separate scrolling, a draggable
and keyboard-resizable divider, plus a dictation/inspector separator and collapse/close controls. Inspector
selection is independent of Send/Refine target and session heartbeats. Close releases selected tool data;
only another deliberate click reopens it. A page reload may reread the current memory-only server selection;
there is no durable tool history, pinned list or remote-instance router. A server restart loses the mailbox;
an already-open pane labels its retained snapshot instead of silently choosing a different tool.

Previews stop when final inputs arrive; the pane's **separate reader** refreshes the selected running call
every two seconds until terminal state/message completion, then stops. Stored results bypass the native
10,000-character inline crop, but upstream guard stubs remain stubs. Plain text/pretty JSON only. Source reads
are bounded to 16 MiB; the selected part and rendered input/output are bounded to 8 MiB, with a visible refusal,
never a silently cropped "full" result. Missing, mismatched, oversized and unsupported sources fail visibly.
Witness validation compares session creation time/location, message creation time and tool identity/call ID
against the pane's fixed authenticated backend; there is no arbitrary destination or browser service password.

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
Run `node --test tests/tool-inspect.test.cjs` for deliberate selection, stale work, bounded source reads,
association validation, row replacement/reuse and native-control preservation. `tests/tool-inspect.html`
is an isolated real-DOM fixture with mocked requests; headless Chrome with `--allow-file-access-from-files`
and `--virtual-time-budget=10000 --dump-dom` must report `data-test-passed="true"`.
`tests/watcher.html` is an isolated real-DOM fixture with mocked fetch (no live browser injection or prompts);
headless Chrome `--virtual-time-budget=5000 --dump-dom` must report `data-test-passed="true"` (10 checks).
Open `tests/tool-previews.html` for a narrow/wide header layout fixture; its `data-test-passed`
must be `true`. After activation, check real Workflowy and shell rows, an in-flight call,
session switching, native row actions/expansion and the existing paragraph spacing.
For inspection, also hold a running call through new arrivals/completion, virtual scrolling and session
switching; confirm the pane remains on that call and its dictation focus/draft/Send target stay unchanged.
The adapter targets the installed CodeNomad 0.20.1 DOM and pinned OpenCode V2 response shape.

## Known upstream limitation: long ordinary Markdown

CodeNomad 0.20.1 applies a 10,000-character tool-output display cap to ordinary user/assistant
Markdown too. Extension 0.1.7 does **not** fix that cap. See
[LONG-MARKDOWN-INVESTIGATION.md](LONG-MARKDOWN-INVESTIGATION.md) for the tested native-renderer
reuse hazards, the concrete maintained source-patch alternative, and an isolated diagnostic fixture.
The diagnostic/test files are not loaded by the extension; this investigation needs no activation.
