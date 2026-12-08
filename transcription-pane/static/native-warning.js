/* 🧬 Runtime compatibility (desktop and /m): reads GET /api/native/status once a minute and shows the compact amber
   title-bar item 🧬 Runtime compatibility needs review ▾ only when `oc.sh native status` has something open. It
   informs and never acts: one line per item, at most four and then "and N more", and the one command
   oc.sh native status. It mounts through the shared item (titlebar-item.js). A failed read shows nothing new and
   clears nothing; after three polls in a row with no reading it hides again, because unknown is not a problem. */
'use strict';

(function (root) {
  const shared = root.OCTitleBarItem || (typeof require === 'function' ? require('./titlebar-item.js') : null);
  const STATUS_URL = '/api/native/status';
  const POLL_MS = 60 * 1000;
  const MISSES = 3;      // three polls in a row with no good reading: hidden again
  const SHOWN = 4;       // item lines in the row before "and N more"
  const COMMAND = 'oc.sh native status';

  // The reading's items, or null when this was not a good reading: ok true, one reading, and a list of items.
  function itemsOf(body) {
    const reading = body && body.ok === true ? body.reading : null;
    return reading && Array.isArray(reading.items) ? reading.items : null;
  }

  function buildRow(doc, items) {
    const row = doc.createElement('div');
    row.className = 'claude-login-warning';
    row.setAttribute('data-login-mode', 'native-surface');
    row.setAttribute('data-flashing', 'false');
    const words = doc.createElement('div');
    const title = doc.createElement('strong');
    title.textContent = '🧬 Runtime compatibility needs review';
    words.append(title);
    for (const item of items.slice(0, SHOWN)) {
      const line = doc.createElement('div');
      line.className = 'claude-login-dates';
      const text = item && (item.say || item.key);
      line.textContent = typeof text === 'string' ? text : '';
      words.append(line);
    }
    if (items.length > SHOWN) {
      const more = doc.createElement('div');
      more.className = 'claude-login-dates';
      more.textContent = 'and ' + (items.length - SHOWN) + ' more';
      words.append(more);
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
  //   comment=The runtime-compatibility item over GET /api/native/status; informs, never acts: shows the amber title-bar item at the first good reading with items (at most four lines and "and N more", then oc.sh native status), keeps it through a failed poll, hides it on a good empty reading or after three missed polls (unknown is not a problem), and renders no button, link or input of its own.,
  // ]
  function mountNativeWarning(doc, { fetchJson, every = (fn, ms) => setInterval(fn, ms), now } = {}) {
    // `now` is accepted for the same call shape as backup-warning.js; this item needs no clock of its own, because it
    // shows at the first good reading with items and has no grace period to measure.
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
      return response.ok ? response.json() : null;
    });
    let misses = 0, paintKey = '';

    function paint(items) {
      const key = JSON.stringify(items);
      if (key === paintKey) return;
      paintKey = key;
      if (!items.length) {
        item.hide();
        return;
      }
      item.show(buildRow(doc, items));
    }

    async function poll() {
      let body = null;
      try { body = await read(); } catch (_) { body = null; } // a failed read is a missed poll, never a clear
      const items = itemsOf(body);
      if (items === null) {
        misses += 1;
        if (misses >= MISSES) {
          misses = MISSES;
          paintKey = '[]';
          item.hide();
        }
        return;
      }
      misses = 0;
      paint(items);
    }

    void poll();
    every(poll, POLL_MS);
    return { ...item, poll, paint };
  }

  const api = { mountNativeWarning, itemsOf, POLL_MS, MISSES };
  root.OCNativeWarning = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', () => mountNativeWarning(document));
    else mountNativeWarning(document);
  }
})(typeof window !== 'undefined' ? window : globalThis);
