# CodeNomad Session Watcher

Loaded unpacked in Chrome, this extension does two small jobs on CodeNomad's loopback page:

- `watcher.js` reads the visible session labels and reports the open session to the transcription pane.
  It never clicks, types or changes the conversation.
- `message-format.css` gives user and assistant Markdown paragraphs and top-level lists/quotes a full text-line
  gap. Double newlines become paragraph boundaries in CodeNomad; this makes that separation clearly visible.
  It does not rewrite message text or alter nested lists and code blocks.

## Activate an update

Reload the unpacked extension in `chrome://extensions`, then reload the CodeNomad tab.
No OpenCode or transcription-pane server restart is needed. A display update also applies to existing messages.

## Browser regression check

Open `tests/message-format.html` in Chrome, or use Chrome's headless `--dump-dom` on its file URL with an
isolated temporary `--user-data-dir`. The fixture uses CodeNomad 0.20.1's relevant baseline CSS and the
extension stylesheet. `document.body.dataset.testPassed` must be `"true"`; `testResults` records all ten checks:
full-line user and assistant paragraph/list gaps, unchanged nested-list/other-UI spacing, no trailing gaps,
and unchanged literal blank lines in code.
