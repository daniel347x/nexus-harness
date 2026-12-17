/* 🧬 Runtime compatibility (desktop and /m): reads GET /api/native/status once a minute while the page is
   visible and shows the compact amber title-bar item 🧬 Runtime compatibility needs review ▾ when
   `oc.sh native status` has something open. It informs and never acts: one line per item, at most four and
   then "and N more", and the one command oc.sh native status. It mounts through the shared item
   (titlebar-item.js). A failed or unreadable read shows its own status-read error at once and visibly; a good
   empty reading hides the item again. */
'use strict';

(function (root) {
  const shared = root.OCTitleBarItem || (typeof require === 'function' ? require('./titlebar-item.js') : null);
  const STATUS_URL = '/api/native/status';
  const POLL_MS = 60 * 1000;
  const SHOWN = 4;       // item lines in the row before "and N more"
  const COMMAND = 'oc.sh native status';

  // The reading's items, or null when this was not a good reading: ok true, one reading, and a list of items.
  function itemsOf(body) {
    const reading = body && body.ok === true ? body.reading : null;
    return reading && Array.isArray(reading.items) ? reading.items : null;
  }

  // The read's own words; a read that carried no words still fails by name, never as silence.
  function errorOf(body, error) {
    if (error) return String(error.message || error);
    if (!body) return 'the pane answered no JSON';
    if (typeof body.error === 'string' && body.error) return body.error;
    return 'the reading carried no items list';
  }

  function buildRow(doc, { title, lines, mode, failed }) {
    const row = doc.createElement('div');
    row.className = 'claude-login-warning';
    row.setAttribute('data-login-mode', mode);
    row.setAttribute('data-flashing', 'false');
    if (failed) row.setAttribute('data-read-error', 'true');
    const words = doc.createElement('div');
    const heading = doc.createElement('strong');
    heading.textContent = title;
    words.append(heading);
    for (const text of lines.slice(0, SHOWN + 1)) {
      const line = doc.createElement('div');
      line.className = 'claude-login-dates';
      line.textContent = text;
      words.append(line);
    }
    const actions = doc.createElement('div');
    actions.className = 'claude-login-actions';
    const command = doc.createElement('code');
    command.textContent = COMMAND;
    actions.append(command);
    row.append(words, actions);
    return row;
  }

  // @beacon[
  //   id=opc-pane@mountNativeWarning,
  //   slice_labels=opc-pane,opc-runtime-compat,
  //   kind=ast,
  //   comment=The runtime-compatibility item over GET /api/native/status; informs, never acts: shows the amber title-bar item at a good reading with items (at most four lines and "and N more", then oc.sh native status), hides it on a good empty reading, and shows every failed or unreadable read at once as its own visible status read error (never as a compatibility verdict); the periodic display refresh runs only while the page is visible and a visibilitychange reads again; renders no button, link or input of its own.,
  // ]
  function mountNativeWarning(doc, { fetchJson, every = (fn, ms) => setInterval(fn, ms), now } = {}) {
    // `now` is accepted for the same call shape as backup-warning.js; this item needs no clock of its own, because
    // it shows at the first good reading with items and has no grace period to measure.
    void now;
    const item = shared.mount(doc, {
      key: 'native-warning',
      closedText: '🧬 Runtime compatibility needs review ▾',
      openText: '🧬 Runtime compatibility needs review ▴',
      closedTitle: 'Show what needs review and oc.sh native status',
      openTitle: 'Hide runtime compatibility details',
      label: 'Runtime compatibility details',
    });
    if (!item) return null;

    const read = fetchJson || (async () => {
      const response = await fetch(STATUS_URL, { cache: 'no-store', credentials: 'same-origin' });
      if (!response.ok) throw new Error('HTTP ' + response.status);
      return response.json();
    });
    let paintKey = '';

    function showRow({ title, lines, mode, failed }) {
      const key = JSON.stringify([title, lines, mode, failed]);
      if (key === paintKey) return;
      paintKey = key;
      item.show(buildRow(doc, { title, lines, mode, failed }));
    }

    function paintItems(items) {
      if (!items.length) {
        paintKey = '[]';
        item.hide();
        return;
      }
      const lines = items.slice(0, SHOWN).map(itemRow => {
        const text = itemRow && (itemRow.say || itemRow.key);
        return typeof text === 'string' ? text : 'an item with no words';
      });
      if (items.length > SHOWN) lines.push('and ' + (items.length - SHOWN) + ' more');
      showRow({ title: '🧬 Runtime compatibility needs review', lines, mode: 'native-surface', failed: false });
    }

    function paintError(body, error) {
      showRow({
        title: '🧬 Runtime compatibility could not be read',
        lines: [errorOf(body, error)],
        mode: 'native-read-error',
        failed: true,
      });
    }

    async function poll() {
      let body = null, error = null;
      try { body = await read(); } catch (cause) { error = cause; }
      if (error || !body || body.ok !== true) {
        paintError(body, error);
        return;
      }
      const items = itemsOf(body);
      if (items === null) { paintError(body, null); return; }
      paintItems(items);
    }

    void poll();
    every(() => { if (doc.hidden !== true) void poll(); }, POLL_MS);
    if (typeof doc.addEventListener === 'function') {
      doc.addEventListener('visibilitychange', () => { if (doc.hidden !== true) void poll(); });
    }
    return { ...item, poll };
  }

  const api = { mountNativeWarning, itemsOf, errorOf, POLL_MS };
  root.OCNativeWarning = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', () => mountNativeWarning(document));
    else mountNativeWarning(document);
  }
})(typeof window !== 'undefined' ? window : globalThis);
