/* 💾 The WSL backup's warning (desktop and /m): reads GET /api/backup/status once a minute and shows only when the
   backup, or History's 15-minute capture, has been in trouble for five unbroken minutes. Quiet otherwise. On desktop
   it sits as a compact amber item in the title bar right of #pane-toggles, expanding its full details in an overlay
   so it never pushes the panes down; on /m its original card joins the phone warning strip's overlay. It never acts: it names the
   problem and the one command, oc.sh backup status. */
'use strict';

(function (root) {
  const STATUS_URL = '/api/backup/status';
  const POLL_MS = 60 * 1000;
  // Dan (Manager-Session-322): "Don't pop it up the moment there's a problem. Wait five minutes, and if the problem
  // is still there after five minutes, then pop them up."
  const GRACE_MS = 5 * 60 * 1000;
  // A reading older than this neither shows a box nor carries the five minutes on: unknown is not a problem.
  const STALE_MS = 3 * POLL_MS;
  const COMMAND = 'oc.sh backup status';

  const clock = ms => Number.isFinite(ms) ? new Date(ms).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : '';

  // The status's own sentences, in Dan's terms where a pattern is known; anything else as the status says it.
  function problemsOf(body) {
    const out = [];
    const backup = body && body.backup;
    if (backup && backup.ok === true && backup.state === 'red') {
      for (const text of Array.isArray(backup.problems) ? backup.problems : []) {
        if (typeof text !== 'string' || !text) continue;
        if (/^no good run for /.test(text)) {
          const since = Date.parse(backup.lastSuccessAt || '');
          out.push('No good backup run ' + (Number.isFinite(since) ? 'since ' + clock(since) : 'recorded') +
            ' (' + text.replace(/^no good run for /, '') + ')');
        } else if (/^alarm latched/.test(text)) {
          out.push('An alarm is latched: a source shrank or vanished, and thinning is stopped. Check the sources, ' +
            'then oc.sh backup ack');
        } else if (/^verify \S+ failed/.test(text) || /^a verify of /.test(text)) {
          out.push('The weekly verify failed: a copy may not read back. ' + text);
        } else if (/^Library: /.test(text)) {
          out.push('The Library copy: ' + text.replace(/^Library: /, ''));
        } else out.push(text);
      }
      if (!out.length) out.push('The backup reports a problem');
    }
    const history = body && body.history;
    if (history && history.ok === true && (history.captureState === 'failed' || history.captureState === 'stale')) {
      out.push("History's 15-minute capture is " + history.captureState +
        (Number.isFinite(history.captureAgeMinutes) ? ' (last ' + Math.round(history.captureAgeMinutes) + ' min ago)' : '') +
        ': oc.sh history status');
    }
    return out;
  }

  // @beacon[
  //   id=opc-pane@createBackupWatch,
  //   slice_labels=opc-pane,opc-backup,
  //   kind=ast,
  //   comment=The backup warning's five-minute rule (title-bar item on desktop, card in the phone warning overlay on /m), pure (no DOM, no fetch, no timer): each good reading either starts or continues the problem (its first red reading is since) or clears it; a failed or unreadable reading neither starts, continues past STALE_MS nor clears one; the warning is visible only when the newest good reading is red, at most STALE_MS old, and the problem has held GRACE_MS without a good clear reading or a gap.,
  // ]
  function createWatch({ graceMs = GRACE_MS, staleMs = STALE_MS } = {}) {
    let since = null, lastAt = null, problems = [];
    return {
      observe(body, at) {
        if (!body || body.ok !== true || !body.backup || body.backup.ok !== true) return; // a failed read: nothing
        if (lastAt !== null && at - lastAt > staleMs) since = null; // a gap in the readings: the five minutes restart
        problems = problemsOf(body);
        since = problems.length ? (since === null ? at : since) : null;
        lastAt = at;
      },
      visible(now) {
        const show = since !== null && lastAt !== null && now - lastAt <= staleMs && now - since >= graceMs;
        return show ? problems.slice() : [];
      },
      nextChange(now) { // when the box could next appear without a new reading (its five minutes ending)
        return since !== null && now - since < graceMs ? since + graceMs - now : Infinity;
      },
      get since() { return since; },
    };
  }

  function buildRow(doc, problems) {
    const row = doc.createElement('div');
    row.className = 'claude-login-warning';
    row.setAttribute('data-login-mode', 'backup');
    row.setAttribute('data-flashing', 'false');
    const words = doc.createElement('div');
    const title = doc.createElement('strong');
    title.textContent = '💾 WSL backup needs attention';
    words.append(title);
    for (const text of problems.slice(0, 4)) {
      const line = doc.createElement('div');
      line.className = 'claude-login-dates';
      line.textContent = text;
      words.append(line);
    }
    if (problems.length > 4) {
      const more = doc.createElement('div');
      more.className = 'claude-login-dates';
      more.textContent = 'and ' + (problems.length - 4) + ' more';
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
  //   comment=Mounts the backup warning over GET /api/backup/status and createWatch: on desktop (when #pane-toggles is present), inserts a compact amber one-line button right of #pane-toggles that expands the full amber .claude-login-warning details and oc.sh backup status in a fixed overlay without pushing panes down (click again, click away, iframe focus or Escape closes it); on /m (no #pane-toggles), mounts the original card after [data-claude-login-header] for the phone warning stack to present in its shared overlay.,
  // ]
  function mount(doc, { fetchJson, now = () => Date.now(), every = (fn, ms) => setInterval(fn, ms),
    later = (fn, ms) => setTimeout(fn, ms), cancel = id => clearTimeout(id) } = {}) {
    const toggles = doc.querySelector('#pane-toggles');
    const anchor = toggles || doc.querySelector('[data-claude-login-header]');
    if (!anchor || doc.querySelector('[data-backup-warning]')) return null;
    const compact = Boolean(toggles);
    const box = doc.createElement('div');
    box.className = compact ? 'backup-warning backup-warning-bar' : 'claude-login-header backup-warning';
    box.setAttribute('data-backup-warning', '');
    box.setAttribute('aria-live', 'polite');
    box.hidden = true;
    anchor.after(box);

    let trigger = null, panel = null, open = false;
    const win = doc.defaultView || (typeof window !== 'undefined' ? window : null);

    function positionPanel() {
      if (!compact || !open || !trigger || !panel || typeof trigger.getBoundingClientRect !== 'function') return;
      const rect = trigger.getBoundingClientRect();
      const vw = doc.documentElement?.clientWidth || win?.innerWidth || 0;
      const vh = doc.documentElement?.clientHeight || win?.innerHeight || 0;
      const margin = 12;
      const top = Math.max(4, Math.round(rect.bottom + 4));
      panel.style.top = top + 'px';
      if (vh > top + 40) panel.style.maxHeight = Math.round(vh - top - margin) + 'px';
      if (vw > 0) {
        const width = Math.min(560, Math.max(200, vw - margin * 2));
        const left = Math.max(margin, Math.min(Math.round(rect.left), Math.round(vw - width - margin)));
        panel.style.left = left + 'px';
        panel.style.width = width + 'px';
      }
    }

    function setOpen(next, { focusTrigger = false } = {}) {
      if (!compact || !trigger || !panel) return;
      const value = Boolean(next) && !box.hidden;
      if (open === value && panel.hidden === !value) return;
      open = value;
      trigger.setAttribute('aria-expanded', String(open));
      trigger.textContent = open ? '💾 Backup needs attention ▴' : '💾 Backup needs attention ▾';
      trigger.title = open ? 'Hide WSL backup details' : 'Show WSL backup problems and oc.sh backup status';
      panel.hidden = !open;
      if (open) positionPanel();
      if (!open && focusTrigger) trigger.focus?.({ preventScroll: true });
    }

    if (compact) {
      const panelId = 'backup-warning-panel';
      trigger = doc.createElement('button');
      trigger.type = 'button';
      trigger.className = 'mini backup-warning-toggle';
      trigger.setAttribute('data-backup-warning-toggle', '');
      trigger.setAttribute('aria-expanded', 'false');
      trigger.setAttribute('aria-haspopup', 'true');
      trigger.setAttribute('aria-controls', panelId);
      trigger.textContent = '💾 Backup needs attention ▾';
      trigger.title = 'Show WSL backup problems and oc.sh backup status';
      panel = doc.createElement('div');
      panel.id = panelId;
      panel.className = 'backup-warning-panel';
      panel.setAttribute('data-backup-warning-panel', '');
      panel.setAttribute('role', 'region');
      panel.setAttribute('aria-label', 'WSL backup details');
      panel.hidden = true;
      box.append(trigger, panel);

      trigger.addEventListener?.('click', event => {
        event?.stopPropagation?.();
        setOpen(!open);
      });
      const closeIfOutside = event => {
        if (!open) return;
        const target = event?.target;
        if (target && typeof box.contains === 'function' && box.contains(target)) return;
        if (target && (target === box || target === trigger || target === panel)) return;
        setOpen(false);
      };
      doc.addEventListener?.('pointerdown', closeIfOutside, true);
      doc.addEventListener?.('click', closeIfOutside, true);
      doc.addEventListener?.('keydown', event => {
        if (open && event?.key === 'Escape') {
          event.preventDefault?.();
          event.stopPropagation?.();
          setOpen(false, { focusTrigger: true });
        }
      }, true);
      win?.addEventListener?.('resize', positionPanel);
      win?.addEventListener?.('scroll', positionPanel, { passive: true });
      win?.addEventListener?.('blur', () => {
        if (open && doc.activeElement?.tagName === 'IFRAME') setOpen(false);
      });
    }

    const watch = createWatch();
    const read = fetchJson || (async () => {
      const response = await fetch(STATUS_URL, { cache: 'no-store', credentials: 'same-origin' });
      return response.ok ? response.json() : null;
    });
    let paintKey = '', timer = null;

    function paint() {
      cancel(timer);
      const at = now();
      const problems = watch.visible(at);
      const wait = watch.nextChange(at);
      if (Number.isFinite(wait)) timer = later(paint, Math.max(0, Math.ceil(wait)));
      const key = JSON.stringify(problems);
      if (key === paintKey) return;
      paintKey = key;
      if (!problems.length) {
        if (compact) {
          setOpen(false);
          panel.replaceChildren();
        } else {
          box.replaceChildren();
        }
        box.hidden = true;
        return;
      }
      const row = buildRow(doc, problems);
      if (compact) {
        panel.replaceChildren(row);
        box.hidden = false;
        if (open) positionPanel();
      } else {
        box.replaceChildren(row);
        box.hidden = false;
      }
    }

    async function poll() {
      let body = null;
      try { body = await read(); } catch (_) { body = null; } // a failed read shows nothing by itself
      watch.observe(body, now());
      paint();
    }

    void poll();
    every(poll, POLL_MS);
    return compact ? { box, trigger, panel, setOpen, watch, poll, paint } : { box, watch, poll, paint };
  }

  const api = { createWatch, problemsOf, mount, GRACE_MS, STALE_MS, POLL_MS };
  root.OCBackupWarning = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', () => mount(document));
    else mount(document);
  }
})(typeof window !== 'undefined' ? window : globalThis);
