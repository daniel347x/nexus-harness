/* 💾 The WSL backup's warning (desktop and /m): reads GET /api/backup/status once a minute while the page is
   visible and shows only a problem the server's own reading still reports. The rule is stateless: a problem
   entry with an owner-recorded start (startedAt) shows once that start is five minutes old, and a problem entry
   with no recorded start shows at once; no browser memory carries a problem from one read to the next. A failed
   read shows its own status-read error at once, never as a backup verdict. It mounts through the shared item
   (titlebar-item.js): on desktop a compact amber one-line button in the title bar right of #pane-toggles,
   expanding its full details in an overlay so it never pushes the panes down; on /m its original card joins the
   phone warning list's overlay. It never acts: it names the problem and the one command, oc.sh backup status. */
'use strict';

(function (root) {
  const shared = root.OCTitleBarItem || (typeof require === 'function' ? require('./titlebar-item.js') : null);
  const STATUS_URL = '/api/backup/status';
  const POLL_MS = 60 * 1000;
  // Dan (Manager-Session-322): "Don't pop it up the moment there's a problem. Wait five minutes, and if the
  // problem is still there after five minutes, then pop them up."
  // Dan's 322 rule for the Claude account boxes, carried over to the backup box; not his own word for this box.
  const GRACE_MS = 5 * 60 * 1000;
  const COMMAND = 'oc.sh backup status';

  // The owner's recorded start, in epoch milliseconds; a seconds value is normalized, and an absent or
  // unreadable one is null (a present problem with no recorded onset), never a guessed time.
  function startedAtOf(entry) {
    const value = entry && typeof entry === 'object' ? entry.startedAt : null;
    if (typeof value === 'number' && Number.isFinite(value) && value > 0) return value < 1e11 ? value * 1000 : value;
    if (typeof value === 'string' && value.trim()) {
      const ms = Date.parse(value);
      return Number.isFinite(ms) ? ms : null;
    }
    return null;
  }

  // One problem entry's words: the structured entry's text, or a raw sentence the server passed through.
  function textOf(entry) {
    if (typeof entry === 'string') return entry.trim();
    if (entry && typeof entry === 'object' && typeof entry.text === 'string') return entry.text.trim();
    return '';
  }

  // The reading's structured problem entries: only a red verdict carries problems; a degraded or healthy one
  // carries none. History's failed/stale capture is named from its own reading unless the server already folded
  // that same sentence into the list (then it is not shown twice). 'never' is not a problem and stays quiet.
  function problemsOf(body) {
    const out = [];
    const backup = body && body.backup;
    if (backup && backup.ok === true && backup.state === 'red') {
      for (const entry of Array.isArray(backup.problems) ? backup.problems : []) {
        const text = textOf(entry);
        if (text) out.push({ text: text, startedAt: startedAtOf(entry) });
      }
      if (!out.length) out.push({ text: 'The backup reports a problem', startedAt: null });
    }
    const history = body && body.history;
    const capture = history && (history.capture_state ?? history.captureState);
    const named = out.some(entry => entry.text.indexOf("History's 15-minute capture") !== -1);
    if (history && history.ok === true && !named && (capture === 'failed' || capture === 'stale')) {
      out.push({ text: "History's 15-minute capture is " + capture + ': oc.sh history status',
        startedAt: startedAtOf(history) });
    }
    return out;
  }

  // A failed read's own words: an HTTP/network/JSON fault, or a body that answers not-ok in any of its parts.
  // This is the App's status read failing, and it is never reported as a backup.state verdict.
  function readError(body, error) {
    if (error) return String(error.message || error);
    if (!body || typeof body !== 'object') return 'the pane answered no reading';
    if (body.ok !== true) {
      return typeof body.error === 'string' && body.error ? body.error : 'the status read did not answer ok';
    }
    if (body.backup && body.backup.ok === false) return body.backup.error || 'the backup status read failed';
    if (body.history && body.history.ok === false) return body.history.error || "History's status read failed";
    return null;
  }

  // What the box shows at `now` from those entries: a problem whose recorded start is at least GRACE_MS old,
  // and any problem with no recorded start. A future recorded start waits for its own five minutes.
  function visible(entries, now) {
    return entries.filter(entry => entry.startedAt === null || now - entry.startedAt >= GRACE_MS);
  }

  function shownProblems(body, now) {
    return visible(problemsOf(body), now);
  }

  // When the box could next appear from this same reading alone (an entry's five minutes ending), or Infinity.
  function nextChange(body, now) {
    let next = Infinity;
    for (const entry of problemsOf(body)) {
      if (entry.startedAt === null) continue;
      const due = entry.startedAt + GRACE_MS;
      if (due > now) next = Math.min(next, due);
    }
    return next;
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
    for (const text of lines.slice(0, 4)) {
      const line = doc.createElement('div');
      line.className = 'claude-login-dates';
      line.textContent = text;
      words.append(line);
    }
    if (lines.length > 4) {
      const more = doc.createElement('div');
      more.className = 'claude-login-dates';
      more.textContent = 'and ' + (lines.length - 4) + ' more';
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
  //   id=opc-pane@mountBackupWarning,
  //   slice_labels=opc-pane,opc-backup,
  //   kind=ast,
  //   comment=Mounts the backup warning over GET /api/backup/status through the shared titlebar-item.js mount: on desktop a compact amber one-line button right of #pane-toggles that expands the full amber .claude-login-warning details and oc.sh backup status in a fixed overlay without pushing panes down (click again, click away, iframe focus or Escape closes it); on /m the original card after [data-claude-login-header], for the phone warning list to present in its shared overlay. The box is a stateless display of the server's own problem entries: an owner-recorded start shows after GRACE_MS, an entry with no recorded start shows at once, History's failed/stale capture warns and 'never' stays quiet, and a failed read shows its own visible status-read error. The periodic read runs only while the page is visible; a visibilitychange reads again.,
  // ]
  function mount(doc, { fetchJson, now = () => Date.now(), every = (fn, ms) => setInterval(fn, ms),
    later = (fn, ms) => setTimeout(fn, ms),
    cancel = id => clearTimeout(id) } = {}) {
    const item = shared.mount(doc, {
      key: 'backup-warning',
      closedText: '💾 Backup needs attention ▾',
      openText: '💾 Backup needs attention ▴',
      closedTitle: 'Show WSL backup problems and oc.sh backup status',
      openTitle: 'Hide WSL backup details',
      label: 'WSL backup details',
    });
    if (!item) return null;

    const read = fetchJson || (async () => {
      const response = await fetch(STATUS_URL, { cache: 'no-store', credentials: 'same-origin' });
      if (!response.ok) throw new Error('HTTP ' + response.status);
      return response.json();
    });
    let reading = null, paintKey = '', timer = null;

    function paint() {
      cancel(timer);
      if (!reading) return;
      const at = now();
      const failed = readError(reading.body, reading.error);
      if (failed) {
        const key = JSON.stringify(['error', failed]);
        if (key !== paintKey) {
          paintKey = key;
          item.show(buildRow(doc, {
            title: '💾 Backup status could not be read',
            lines: [failed],
            mode: 'backup-read-error',
            failed: true,
          }));
        }
        return;
      }
      const shown = visible(problemsOf(reading.body), at);
      const wait = nextChange(reading.body, at);
      if (Number.isFinite(wait)) timer = later(paint, Math.max(0, Math.ceil(wait - at)));
      const key = JSON.stringify(shown.map(entry => entry.text));
      if (key === paintKey) return;
      paintKey = key;
      if (!shown.length) {
        item.hide();
        return;
      }
      item.show(buildRow(doc, {
        title: '💾 WSL backup needs attention',
        lines: shown.map(entry => entry.text),
        mode: 'backup',
        failed: false,
      }));
    }

    async function poll() {
      let body = null, error = null;
      try { body = await read(); } catch (cause) { error = cause; }
      reading = { body, error };
      paint();
    }

    void poll();
    every(() => { if (doc.hidden !== true) void poll(); }, POLL_MS);
    if (typeof doc.addEventListener === 'function') {
      doc.addEventListener('visibilitychange', () => { if (doc.hidden !== true) void poll(); });
    }
    return item.compact
      ? { box: item.box, trigger: item.trigger, panel: item.panel, setOpen: item.setOpen, poll, paint }
      : { box: item.box, poll, paint };
  }

  const api = { problemsOf, shownProblems, visible, nextChange, readError, mount, GRACE_MS, POLL_MS };
  root.OCBackupWarning = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', () => mount(document));
    else mount(document);
  }
})(typeof window !== 'undefined' ? window : globalThis);
