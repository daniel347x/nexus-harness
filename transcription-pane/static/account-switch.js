/* Claude account switching in the Manager App — one fixed-label control over one durable operation.
 *
 * Dan has two Claude Max accounts (personal and work) in two native login folders. The selector and the
 * login folders belong to the headless tooling (`scripts/oc.sh claude_accounts`); this file is only the
 * button and the status Dan sees. A tap posts {schemaVersion, backend, account, operationId} — a label,
 * never a path, credential or command — to the pane's same-origin /api/claude/account-switch. The pane
 * starts (or re-uses) the existing queued guarded restart and reports the one operation's phase:
 *   waiting  → work is settling; the restart retries until nothing holds it
 *   switching→ the label changed; the host is restarting and resuming the Manager
 *   active   → the requested account is in use
 *   refused  → nothing was signalled; the previous account is still active
 *   failed / unknown → the detail says what the pane saw
 *
 * Any element carrying data-oc-accounts is a control (the desktop header and the phone's Context view):
 *   <div data-oc-accounts>
 *     <span data-account-current></span>
 *     <button type="button" data-account="personal">Personal</button>
 *     <button type="button" data-account="work">Work</button>
 *     <span data-account-status role="status"></span>
 *   </div>
 * The same operationId is kept in this tab's sessionStorage until the operation is terminal, so a lost
 * reply or a reload reads that same operation instead of starting a second switch.
 */
'use strict';

(function () {
  const LABELS = ['personal', 'work'];
  const TERMINAL = ['active', 'refused', 'failed', 'unknown'];
  const STATUS_URL = '/api/claude/accounts';
  const SWITCH_URL = '/api/claude/account-switch';
  const STORE_KEY = 'pane_claude_account_switch_v1';
  const POLL_MS = 2000;
  const IDLE_MS = 60000;
  const NAMES = { personal: 'Personal', work: 'Work' };
  const mounted = new WeakSet();

  const say = (label) => NAMES[label] || (label ? label.charAt(0).toUpperCase() + label.slice(1) : '');
  const done = (phase) => TERMINAL.indexOf(phase) !== -1;

  function newId() {
    try {
      if (window.crypto && typeof window.crypto.randomUUID === 'function') return window.crypto.randomUUID();
    } catch (error) { /* older browser: the timestamp form below is still unique per tab */ }
    return 'acct-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 12);
  }

  async function readJson(url, options) {
    const response = await fetch(url, Object.assign({ cache: 'no-store' }, options || {}));
    let body = null;
    try { body = await response.json(); } catch (error) { body = null; }
    return { ok: response.ok, status: response.status, body: body };
  }

  // @beacon[
  //   id=opc-pane@mountAccountSwitch,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Fixed-label account control with durable operation-ID recovery across lost replies/reloads; waits for restart receipts and distinguishes historical completed operations from the current selected label, never posting paths/credentials/commands.,
  // ]
  function mount(root) {
    if (!root || mounted.has(root)) return null;
    mounted.add(root);
    const current = root.querySelector('[data-account-current]');
    const statusEl = root.querySelector('[data-account-status]');
    const identityEl = root.querySelector('[data-account-identity]');
    const buttons = Array.prototype.slice.call(root.querySelectorAll('button[data-account]'));
    const view = { status: null, operation: null, pendingId: null, error: null, timer: null, idle: null, looping: false };

    function remember(id) {
      try { sessionStorage.setItem(STORE_KEY, JSON.stringify({ id: id })); } catch (error) { /* private mode */ }
    }

    function forget() {
      view.pendingId = null;
      try { sessionStorage.removeItem(STORE_KEY); } catch (error) { /* private mode */ }
    }

    function paint() {
      const status = view.status || {};
      const accounts = Array.isArray(status.accounts) ? status.accounts : [];
      const byLabel = {};
      accounts.forEach((row) => { if (row && row.label) byLabel[row.label] = row; });
      const selected = (status.selected && status.selected.label) || null;
      const identity = (status.selected && status.selected.identity) || {};
      const op = view.operation;
      const busy = Boolean(op && !done(op.phase));
      const available = status.available === true;

      if (current) {
        current.textContent = selected ? say(selected) : '—';
        current.title = selected
          ? [say(selected), identity.email, identity.plan].filter(Boolean).join(' · ')
          : (view.error || 'Claude account unknown');
      }
      if (identityEl) identityEl.textContent = selected ? [identity.email, identity.plan].filter(Boolean).join(' · ') : '';
      buttons.forEach((button) => {
        const label = button.getAttribute('data-account');
        const row = byLabel[label];
        const active = selected === label && !busy;
        button.disabled = busy || !available || active || (available && (!row || row.enrolled === false));
        button.setAttribute('aria-pressed', active ? 'true' : 'false');
        if (button.classList) button.classList.toggle('is-active', active);
        button.title = !available ? (view.error || status.error || 'account status unavailable')
          : !row ? say(label) + ' is not enrolled yet'
            : row.enrolled === false ? say(label) + ' is not signed in'
              : active ? say(label) + ' is active' : 'Switch Claude to ' + say(label);
      });

      let phase = '';
      let text = '';
      if (view.status === null) {
        phase = 'loading';
        text = 'reading the Claude account…';
      } else if (busy) {
        phase = op.phase;
        text = op.phase === 'switching'
          ? 'switching to ' + say(op.account) + '…'
          : 'waiting for work to settle before switching to ' + say(op.account) + '…';
      } else if (op) {
        phase = op.phase;
        text = op.phase === 'active'
          ? (available && selected ? say(selected) + ' active' : (status.error || view.error || 'account status unavailable'))
          : (op.detail || say(op.account) + ' ' + op.phase);
      } else if (!available) {
        phase = 'unavailable';
        text = view.error || status.error || 'account switching is not available in this checkout';
      } else if (LABELS.every((label) => !byLabel[label] || byLabel[label].enrolled === false)) {
        phase = 'unconfigured';
        text = 'no Claude account is enrolled yet — run oc.sh claude_accounts enroll work';
      }
      if (statusEl) statusEl.textContent = text;
      root.setAttribute('data-phase', phase || (available ? 'ready' : 'unavailable'));
      root.setAttribute('data-busy', busy ? 'true' : 'false');
    }

    function announce() {
      const op = view.operation;
      if (!op || typeof CustomEvent !== 'function') return;
      document.dispatchEvent(new CustomEvent('oc-account-switch', { detail: { phase: op.phase, account: op.account } }));
    }

    function schedule(ms) {
      clearTimeout(view.timer);
      view.timer = setTimeout(poll, ms);
    }

    function beginLoop() {
      if (view.looping) return;
      view.looping = true;
      schedule(POLL_MS);
    }

    function endLoop() {
      view.looping = false;
      clearTimeout(view.timer);
      view.timer = null;
    }

    async function poll() {
      if (!view.pendingId) return;
      let result;
      try {
        result = await readJson(SWITCH_URL + '?operationId=' + encodeURIComponent(view.pendingId));
      } catch (error) {
        view.error = 'switch status unreachable: ' + error.message;
        paint();
        return schedule(POLL_MS);
      }
      if (result.status === 404) {
        forget();
        return refreshStatus(false);
      }
      if (!result.ok || !result.body || !result.body.operation) {
        view.error = (result.body && result.body.error) || 'switch status failed (' + result.status + ')';
        paint();
        return schedule(POLL_MS);
      }
      view.operation = result.body.operation;
      view.error = null;
      paint();
      if (!done(view.operation.phase)) return schedule(POLL_MS);
      endLoop();
      forget();
      announce();
      return refreshStatus(false);
    }

    async function refreshStatus(force) {
      try {
        const result = await readJson(STATUS_URL + (force ? '?refresh=1' : ''));
        if (result.ok && result.body) {
          view.status = result.body;
          view.error = null;
          if (!view.pendingId) {
            view.operation = result.body.operation || view.operation;
            if (view.operation && !done(view.operation.phase)) view.pendingId = view.operation.id;
          }
        } else {
          view.status = { available: false, accounts: [], selected: null };
          view.error = (result.body && result.body.error) || 'account status failed (' + result.status + ')';
        }
      } catch (error) {
        view.status = { available: false, accounts: [], selected: null };
        view.error = 'account status unreachable: ' + error.message;
      }
      paint();
      if (view.pendingId) beginLoop();
    }

    async function start(label) {
      if (LABELS.indexOf(label) === -1) return;
      if (view.operation && !done(view.operation.phase)) return;   // one switch at a time in this control
      if (view.status && view.status.selected && view.status.selected.label === label) return;
      const id = newId();
      view.pendingId = id;
      view.error = null;
      remember(id);
      paint();
      let result;
      try {
        result = await readJson(SWITCH_URL, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ schemaVersion: 1, backend: 'claude', account: label, operationId: id }),
        });
      } catch (error) {
        // The request may have reached the pane: poll this id rather than post a second switch.
        view.error = 'the switch request did not answer: ' + error.message;
        paint();
        return poll();
      }
      if (result.ok || result.status === 202) {
        view.operation = (result.body && result.body.operation) || null;
        paint();
        if (view.operation && !done(view.operation.phase)) return beginLoop();
        forget();
        announce();
        return refreshStatus(false);
      }
      if (result.status === 409) {
        forget();
        view.error = (result.body && result.body.error) || 'another switch is already in progress';
        await refreshStatus(false);
        if (view.pendingId) beginLoop();
        return;
      }
      forget();
      view.operation = null;
      view.error = (result.body && result.body.error) || 'switch refused (' + result.status + ')';
      paint();
    }

    function idleRefresh() {
      clearTimeout(view.idle);
      view.idle = setTimeout(() => { refreshStatus(false).then(idleRefresh); }, IDLE_MS);
    }

    let saved = null;
    try { saved = JSON.parse(sessionStorage.getItem(STORE_KEY) || 'null'); } catch (error) { saved = null; }
    if (saved && typeof saved.id === 'string') view.pendingId = saved.id;
    buttons.forEach((button) => {
      button.addEventListener('click', () => start(button.getAttribute('data-account')));
    });
    paint();
    refreshStatus(false).then(() => {
      if (view.pendingId) poll();
      idleRefresh();
    });
    return { root: root, refresh: () => refreshStatus(true), select: start, state: view };
  }

  window.OCAccounts = { mount: mount, LABELS: LABELS };

  function autoMount() {
    Array.prototype.forEach.call(document.querySelectorAll('[data-oc-accounts]'), mount);
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', autoMount);
  else autoMount();
})();
