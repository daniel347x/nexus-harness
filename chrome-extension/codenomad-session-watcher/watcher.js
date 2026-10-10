// CodeNomad Session Watcher: tells the transcription pane which OpenCode session CodeNomad has open.
//
// READ-ONLY. It watches two labels CodeNomad itself puts on its page (0.20.1):
//   .message-stream-container[data-stream-active="true"][data-session-id]   the visible conversation
//   .session-item-active[data-session-id]                                   the selected row in the session list
// and reports the session id to the pane's server (http://127.0.0.1:9911/api/active-session) whenever it changes,
// plus a heartbeat every 15 s so the pane knows the watcher is alive. It never clicks, types or edits anything.
// The body is sent as text/plain, which keeps the request "simple" (no CORS preflight).
(function () {
  'use strict';
  const PANE = 'http://127.0.0.1:9911/api/active-session';
  let last = null, timer = null;

  function visible(el) { return !!el && el.getClientRects().length > 0; }

  function current() {
    // A hidden workspace tab can keep its own "active" stream mounted: only a VISIBLE one counts.
    const streams = document.querySelectorAll('.message-stream-container[data-stream-active="true"][data-session-id]');
    for (const el of streams) if (visible(el)) return { id: el.getAttribute('data-session-id'), title: titleFor(el.getAttribute('data-session-id')) };
    const rows = document.querySelectorAll('.session-item-active[data-session-id]');
    for (const el of rows) if (visible(el)) return { id: el.getAttribute('data-session-id'), title: titleFor(el.getAttribute('data-session-id')) };
    return null;
  }

  function titleFor(id) {
    const row = id && document.querySelector('[data-session-id="' + CSS.escape(id) + '"] .session-item-title');
    return row ? row.textContent.trim() : null;
  }

  function report(force) {
    const cur = current();
    if (!cur || !cur.id) return;
    if (!force && last && last.id === cur.id && last.title === cur.title) return;
    last = cur;
    fetch(PANE, { method: 'POST', headers: { 'Content-Type': 'text/plain' }, body: JSON.stringify({ sessionId: cur.id, title: cur.title }) })
      .catch(() => { /* pane server not running: try again on the next change or heartbeat */ });
  }

  new MutationObserver(() => { clearTimeout(timer); timer = setTimeout(() => report(false), 120); })
    .observe(document.documentElement, { subtree: true, childList: true, attributes: true,
      attributeFilter: ['data-stream-active', 'data-session-id', 'class'] });
  setInterval(() => report(true), 15000);
  report(true);
})();
