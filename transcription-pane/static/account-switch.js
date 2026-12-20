/* Shared Claude account reader: account names ONLY change the quota view;
 * the green ring follows the new-work default, never a historical restart receipt.
 * The browser keeps account-labelled quota snapshots. Its expected usage envelope is distinct from the
 * production route's raw CLI object; these renderers do not establish a working server cache or quota bridge.
 * A press is one synchronous POST whose own reply is shown; a lost reply reads "not known" and is never
 * replayed or polled. The display refreshes every 60 s while the page is visible (and on visibilitychange),
 * and every read failure is shown by name. Both headers receive the same ordered login status, separate from
 * quota and selection.
 */
'use strict';

(function () {
  const STATUS_URL = '/api/claude/accounts';
  const SWITCH_URL = '/api/claude/account-switch';
  const IDLE_MS = 60000;
  const NAMES = { personal: 'Personal', work: 'Work' };
  const mounted = new WeakSet();
  const instances = new WeakMap();

  const say = (label) => NAMES[label] || (label ? label.charAt(0).toUpperCase() + label.slice(1) : '');

  function accountCaption(label, email) {
    const address = typeof email === 'string' ? email.trim() : '';
    return address && address !== label ? label + ' · ' + address : label;
  }

  function fitAccountSheets() {
    for (const sheet of document.querySelectorAll('header .account-details[open] > .account-sheet')) {
      const rect = sheet.getBoundingClientRect();
      if (!rect.width) continue;
      const prior = parseFloat(sheet.style.translate) || 0;
      const shift = Math.max(8 - rect.left + prior, Math.min(0, document.documentElement.clientWidth - 8 - rect.right + prior));
      sheet.style.translate = shift ? shift + 'px' : '';
    }
  }

  // The enrolled labels are whatever the server reports (its CLI status rows), never a fixed
  // pair: the account list wins, with its declared labels as the shape fallback.
  function labelsOf(status) {
    const rows = Array.isArray(status && status.accounts) ? status.accounts : [];
    const reported = rows.map((row) => row && row.label).filter((label) => typeof label === 'string' && label);
    const declared = Array.isArray(status && status.labels) ? status.labels : [];
    const source = reported.length ? reported : declared.filter((label) => typeof label === 'string' && label);
    return source.filter((label, index) => source.indexOf(label) === index);
  }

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
  //   slice_labels=opc-pane,opc-claude-restart,opc-neon-usage,
  //   kind=ast,
  //   comment=One ordered status reader feeds account controls; supplied usage-envelope fields feed the viewed login's banked and Neon renderers without proving the current raw-CLI route supplies them. The display refreshes every 60 s while visible and on visibilitychange; a press shows its synchronous reply, a lost reply reads not known without replay, and a failed status read is visible.,
  // ]
  function mount(root) {
    if (!root || mounted.has(root)) return null;
    mounted.add(root);
    const current = root.querySelector('[data-account-current]');
    const statusEl = root.querySelector('[data-account-status]');
    const identityEl = root.querySelector('[data-account-identity]');
    const viewingEl = root.querySelector('[data-account-viewing]');
    const switchButton = root.querySelector('[data-account-switch]');
    const useButton = document.createElement('button');
    useButton.setAttribute('type', 'button');
    useButton.setAttribute('data-account-default', '');
    if (switchButton?.parentNode) switchButton.parentNode.insertBefore(useButton, switchButton);
    const runningEl = document.createElement('div');
    runningEl.setAttribute('data-account-running', '');
    if (statusEl?.parentNode) statusEl.parentNode.insertBefore(runningEl, statusEl);
    const quotaEl = root.querySelector('[data-account-quotas]');
    const quotaStatus = root.querySelector('[data-account-quota-status]');
    const refreshButton = root.querySelector('[data-account-refresh]');
    const details = root.querySelector('[data-account-details]');
    const buttons = Array.prototype.slice.call(root.querySelectorAll('button[data-account]'));
    const buttonHost = buttons.length && buttons[0].parentNode ? buttons[0].parentNode : null;
    const accountButtons = buttons.slice();
    const view = { status: null, labels: [], error: null, statusError: null, press: null,
      idle: null, shown: null, lastSelected: null, submitting: false, using: false, defaultError: null,
      statusRead: 0,
      quotas: new Map(), quotaBusy: new Set(), quotaErrors: new Map() };
    const renewal = window.OCClaudeRenewal?.mount(root, { readJson, newId,
      caption: label => accountCaption(label, view.status?.accounts?.find(row => row?.label === label)?.identity?.email),
      refresh: () => refreshStatus(true) });

    function ensureAccountButtons(labels) {
      const template = accountButtons[0] || null;
      const host = buttonHost || (typeof root.appendChild === 'function' ? root : null);
      labels.forEach((label) => {
        if (accountButtons.some((button) => button.getAttribute('data-account') === label)) return;
        if (!host || typeof document.createElement !== 'function') return;
        const button = document.createElement('button');
        button.setAttribute('type', 'button');
        button.setAttribute('data-account', label);
        if (template && template.className) button.className = template.className;
        button.textContent = say(label);
        if (typeof button.addEventListener === 'function') button.addEventListener('click', () => show(label));
        // Desktop: keep the account row together, before Quota & switching. Mobile: append in its row.
        if (details && details.parentNode === host && typeof host.insertBefore === 'function') host.insertBefore(button, details);
        else if (typeof host.appendChild === 'function') host.appendChild(button);
        else return;
        accountButtons.push(button);
      });
    }

    function pressText() {
      const op = view.press;
      if (!op) return '';
      const who = say(op.account || op.accountTarget || '');
      return 'Last switch press · ' + (who || 'account not recorded') + ' · ' + (op.phase || 'not known') +
        (op.detail ? ': ' + op.detail : '') +
        (op.phase === 'confirmed' && op.account && op.account !== (view.status?.selected?.label || null) ?
          ' · this receipt is historical; the current default is read below' : '') +
        ' · not current default or migration evidence';
    }

    function paint() {
      const status = view.status || {};
      const accounts = Array.isArray(status.accounts) ? status.accounts : [];
      const byLabel = {};
      accounts.forEach((row) => { if (row && row.label) byLabel[row.label] = row; });
      ensureAccountButtons(view.labels);
      const selected = (status.selected && status.selected.label) || null;
      const identity = (status.selected && status.selected.identity) || {};
      const viewed = accountCaption(say(view.shown), byLabel[view.shown]?.identity?.email);
      const busy = view.submitting;
      const available = status.available === true;
      if (busy && details) details.open = true; // A reload must not hide the waiting switch's outcome.

      if (current) {
        current.textContent = selected ? say(selected) : '—';
        current.title = selected
          ? [say(selected), 'default for new work', identity.email, identity.plan].filter(Boolean).join(' · ')
          : (view.statusError || view.error || 'Claude account unknown');
      }
      if (identityEl) identityEl.textContent = selected ? [identity.email, identity.plan].filter(Boolean).join(' · ') : '';
      accountButtons.forEach((button) => {
        const label = button.getAttribute('data-account');
        button.hidden = !view.labels.includes(label);
        const row = byLabel[label];
        const active = selected === label;
        button.disabled = false; // Viewing is always read-only, even while a switch waits or status is unknown.
        button.textContent = accountCaption(say(label), row?.identity?.email) + (active ? ' · default for new work' : '');
        button.setAttribute('aria-pressed', view.shown === label ? 'true' : 'false');
        button.setAttribute('data-active', active ? 'true' : 'false');
        if (button.classList) button.classList.toggle('is-active', active);
        button.title = 'View ' + say(label) + ' quota only' + (active ? ' · default for new work' : '') +
          (!row || row.enrolled === false ? ' · not signed in/enrolled' : '');
      });
      root.setAttribute('data-viewing-inactive', String(!!selected && !!view.shown && selected !== view.shown));
      if (viewingEl) viewingEl.textContent = view.shown ? 'Viewing ' + viewed + ' quota' +
        (selected === view.shown ? ' · default for new work' : selected ? '\nNOT the default for new work · ' + say(selected) + ' is default for new work' : ' · default unknown') : 'Reading accounts…';
      useButton.textContent = view.using ? 'Selecting…' : 'Use ' + viewed + ' for new work';
      useButton.disabled = view.using || !available || !view.shown || selected === view.shown || byLabel[view.shown]?.enrolled === false;
      useButton.title = 'Only new native generations use this default. Running processes keep their actual login; no restart or wait.';
      runningEl.textContent = (status.running_accounts || []).filter(row => row.count > 0)
        .map(row => 'Still running on ' + say(row.label) + ': ' + row.count).join(' · ') ||
        (status.running_accounts_available ? 'No running Claude processes' : 'Running accounts unavailable');
      if (view.defaultError) runningEl.textContent += ' · ' + view.defaultError;
      if (switchButton) {
        const row = byLabel[view.shown];
        switchButton.textContent = busy ? 'Switching…' : 'Move everything now (restart) · ' + viewed;
        switchButton.disabled = busy || !available || !view.shown || !row || row.enrolled === false;
        switchButton.title = 'Restart the Claude host when running Claude work is quiet, then resume the Manager on ' + say(view.shown);
      }

      let phase = '';
      let text = '';
      if (view.status === null) {
        phase = 'loading';
        text = 'reading the Claude account…';
      } else if (view.statusError) {
        phase = 'unavailable';
        text = 'Claude account status could not be read: ' + view.statusError;
      } else if (busy) {
        phase = 'switching';
        text = 'Switching to ' + say(view.shown) + ': the reply decides the outcome, and the App does not poll. ' +
          'Running sessions keep their original login; Manager readiness is reported separately.';
      } else if (view.press) {
        phase = view.press.phase || 'not known';
        text = pressText();
      } else if (!available) {
        phase = 'unavailable';
        text = status.error || 'account switching is not available in this checkout';
      } else if (!view.labels.some((label) => label !== selected && byLabel[label] && byLabel[label].enrolled !== false)) {
        phase = 'unconfigured';
        text = 'no other Claude account is enrolled yet — run oc.sh claude_accounts enroll ‹label› --email ‹email›';
      }
      if (view.error) text += (text ? ' · ' : '') + view.error;
      if (statusEl) statusEl.textContent = text;
      root.setAttribute('data-phase', phase || (available ? 'ready' : 'unavailable'));
      root.setAttribute('data-busy', busy ? 'true' : 'false');
      renewal?.show(view.shown);
      paintQuota();
      paintNeon();
      fitAccountSheets();
    }

    function paintNeon() {
      // Desktop only: the Neon pop-up is a sibling of the Claude/GPT widgets and is painted from
      // the newest already-fetched named Claude quota response; no request of its own.
      const block = typeof document.querySelector === 'function' ? document.querySelector('[data-neon-accounts]') : null;
      if (!block) return;
      const host = block.querySelector('[data-neon-rows]');
      if (!host) return;
      let newest = null;
      for (const data of view.quotas.values()) {
        if (!newest || (data.receivedAt || 0) > (newest.receivedAt || 0)) newest = data;
      }
      const now = Number.isFinite(newest?.now) ? newest.now + Math.max(0, (Date.now() - newest.receivedAt) / 1000) : Date.now() / 1000;
      let nodes;
      if (!newest) {
        const waiting = document.createElement('div');
        waiting.className = 'account-quota-note';
        waiting.textContent = 'Neon quota is not available yet; this view needs a compatible quota response.';
        nodes = [waiting];
      } else {
        nodes = neonRows(newest.neon, now);
      }
      const key = nodes.map(node => node.outerHTML).join('');
      if (host.renderKey !== key) { host.replaceChildren(...nodes); host.renderKey = key; }
      block.setAttribute('data-stale', String(Boolean(newest?.neon?.error)));
    }

    function quotaAge(data) {
      // Use the response's explicit age when supplied; a missing field does not establish provider freshness.
      return Number.isFinite(data?.ageSeconds) ? data.ageSeconds + Math.max(0, (Date.now() - data.receivedAt) / 1000) : null;
    }
    function quotaRetryAt(label) {
      const data = view.quotas.get(label), reading = data?.claude;
      const at = Number.isFinite(reading?.retry_at) ? reading.retry_at : Number.isFinite(data?.retryAt) ? data.retryAt : null;
      return at !== null && at * 1000 > Date.now() ? at * 1000 : null;
    }
    function agoText(seconds) {
      return seconds < 45 ? 'just now' : seconds < 90 ? '1 min ago' : seconds < 3600 ? Math.floor(seconds / 60) + ' min ago' :
        Math.floor(seconds / 3600) + ' h ago';
    }
    function untilText(ms) {
      const seconds = Math.max(0, Math.ceil(ms / 1000));
      return seconds < 60 ? seconds + 's' : seconds < 3600 ? Math.ceil(seconds / 60) + ' min' : Math.ceil(seconds / 3600) + ' h';
    }
    function clockStamp(seconds) {
      try { return new Date(seconds * 1000).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' }); }
      catch (error) { return ''; }
    }
    function asOf(seconds) {
      return Number.isFinite(seconds) && seconds > 0 ? 'as of ' + new Date(seconds * 1000).toLocaleString([],
        { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit', second: '2-digit', timeZoneName: 'short' }) :
        'observation time unknown';
    }
    // @beacon[
    //   id=opc-pane@paintBankedResets,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Render the viewed login's supplied banked-count and expiry fields with their recorded times and stale marks; this formatter supplies no banked-reset reader and painting never reads a provider.,
    // ]
    function paintBankedResets(reading, now, add) {
      const credits = reading?.reset_credits, observed = reading?.reset_credits_observed_at;
      const age = Number.isFinite(observed) && observed > 0 && observed <= now ? Math.max(now - observed,
        Number.isFinite(reading.reset_credits_age_seconds) ? reading.reset_credits_age_seconds : 0) : null;
      const retry = reading?.reset_credits_retry_at;
      const waiting = Number.isFinite(retry) && retry > now;
      const retryNote = waiting ? ' · banked read rate limited · next read in ' + untilText((retry - now) * 1000) : '';
      if (!Array.isArray(credits) || !credits.every(c => c && Number.isInteger(c.count) && c.count > 0)) {
        add('Banked resets: unknown' + retryNote);
        return;
      }
      const live = credits.filter(c => !Number.isFinite(c.expires_at) || c.expires_at > now);
      const total = live.reduce((n, c) => n + c.count, 0);
      const stale = Boolean(reading.reset_credits_stale) || waiting || age === null;
      const expiry = live.length && live.every(c => Number.isFinite(c.expires_at)) ?
        Math.min(...live.map(c => c.expires_at)) : null;
      const next = !total ? '' : ' · next expiry ' + (expiry === null ? 'unknown' : new Date(expiry * 1000).toLocaleString([],
        { weekday: 'short', year: 'numeric', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit', timeZoneName: 'short' }));
      add('Banked resets: ' + total + (stale ? ' at last reading · stale' : '') + ' · ' + asOf(observed) + next + retryNote,
        'account-quota-note' + (stale ? ' account-quota-stale-inline' : ''));
    }
    function paintQuota() {
      if (!quotaEl) return;
      const label = view.shown, data = view.quotas.get(label), reading = data?.claude;
      const age = quotaAge(data);
      const retryAt = quotaRetryAt(label);
      const now = Number.isFinite(data?.now) ? data.now + Math.max(0, (Date.now() - data.receivedAt) / 1000) : Date.now() / 1000;
      const rows = [], add = (text, cls = 'account-quota-note') => { const n = document.createElement('div'); n.className = cls; n.textContent = text; rows.push(n); };
      const failed = data?.error || view.quotaErrors.get(label);
      const stale = Boolean(reading?.stale) || Boolean(reading && failed);
      const known = view.status?.accounts?.find(row => row.label === label);
      if (!label) add('Choose an account to view its quota.');
      else if (view.status?.available && (!known || known.enrolled === false) && !reading) add(say(label) + ' needs login.');
      else if (!reading) add(view.quotaErrors.get(label) ? 'Quota unavailable: ' + view.quotaErrors.get(label) : 'Reading ' + say(label) + ' quota…');
      else if (!reading.ok && !reading.stale) add('Quota unavailable: ' + (reading.note || reading.error || data.error || 'no reading') +
        (retryAt ? ' · next read in ' + untilText(retryAt - Date.now()) : ''));
      else {
        const windows = Array.isArray(reading.windows) ? reading.windows : [];
        // Keep missing weekly windows visible as unknown, never as zero or another account's data.
        // Match by structured window kind/scope (emitted by oc_usage / oc_subscriptions), never label prose.
        const slots = [
          ['Weekly', w => w.kind === 'weekly_all' || w.kind === 'seven_day' || (w.kind === 'weekly' && w.scope !== 'model')],
          ['Fable weekly', w => w.kind === 'weekly_scoped' || (w.kind === 'weekly' && w.scope === 'model')],
        ];
        const used = new Set();
        slots.forEach(([name, pred]) => {
          const index = windows.findIndex((w, n) => !used.has(n) && pred(w));
          if (index >= 0) used.add(index);
          quotaRow(name, index >= 0 ? windows[index] : {}, now, rows);
        });
        windows.forEach((w, i) => { if (!used.has(i)) quotaRow(String(w.label || 'Window'), w, now, rows); });
        if (reading.extra_usage_enabled) add('Extra usage is on');
        if (stale) {
          const observed = Number.isFinite(reading.observed_at) ? clockStamp(reading.observed_at)
            : Number.isFinite(data.observedAt) ? clockStamp(data.observedAt) : '';
          const detail = reading.stale ? 'current reading unavailable: ' + (reading.note || reading.error || 'unknown')
            : failed ? 'current reading unavailable: ' + failed : 'do not trust this as current';
          const notice = document.createElement('div');
          notice.className = 'account-quota-note account-quota-stale';
          notice.textContent = 'Stale: the last reading' +
            (age === null ? '' : ' (' + agoText(age) + (observed ? ', as of ' + observed : '') + ')') + ' · ' + detail;
          rows.unshift(notice);
        }
        if (retryAt) add('Rate limited: next read in ' + untilText(retryAt - Date.now()) +
          (reading.note ? ' · ' + reading.note : ''));
      }
      if (reading) paintBankedResets(reading, now, add);
      const key = rows.map(n => n.outerHTML).join('');
      if (quotaEl.renderKey !== key) { quotaEl.replaceChildren(...rows); quotaEl.renderKey = key; }
      quotaEl.setAttribute('data-stale', stale ? 'true' : 'false');
      if (quotaStatus) quotaStatus.textContent = label ? say(label) + ' quota · ' +
        (age === null ? 'not read yet' : 'read ' + agoText(age)) +
        (reading?.plan ? ' · ' + String(reading.plan).replace(/^max_(\d+)x$/i, 'Max $1×') : '') +
        (stale ? ' · stale' : '') + (view.quotaBusy.has(label) ? ' · updating…' : '') +
        (retryAt ? ' · rate limited · next read in ' + untilText(retryAt - Date.now()) : '') +
        (failed ? ' · last refresh failed: ' + failed : '') : '';
      if (refreshButton) refreshButton.textContent = retryAt ? 'Waiting · ' + untilText(retryAt - Date.now()) : 'Refresh quota';
    }

    async function readQuota(label, force = false) {
      if (!quotaEl || !view.labels.includes(label) || view.quotaBusy.has(label)) return;
      view.quotaBusy.add(label);
      paintQuota();
      try {
        const result = await readJson('/api/usage?account=' + encodeURIComponent(label) + (force ? '&refresh=1' : ''));
        const data = result.body;
        if (!result.ok || data?.schemaVersion !== 1 || data.backend !== 'usage') throw new Error(data?.error || 'HTTP ' + result.status);
        if (data.claude && data.claude.account?.label !== label) throw new Error('account label mismatch; quota not shown');
        view.quotas.set(label, { ...data, receivedAt: Date.now() }); view.quotaErrors.delete(label);
      } catch (error) { view.quotaErrors.set(label, error.message); }
      finally {
        view.quotaBusy.delete(label);
        paintQuota();
        paintNeon();
      }
    }

    function show(label) {
      if (!view.labels.includes(label)) return;
      view.shown = label;
      if (details) details.open = true;
      paint();
      void readQuota(label, false); // Selection is unchanged; the current route may perform a direct provider read.
    }

    function announce(op = view.press) {
      if (!op || typeof CustomEvent !== 'function') return;
      document.dispatchEvent(new CustomEvent('oc-account-switch', { detail: { phase: op.phase, account: op.account } }));
    }

    async function refreshStatus(force) {
      const read = ++view.statusRead;
      try {
        const result = await readJson(STATUS_URL + (force ? '?refresh=1' : ''));
        if (read !== view.statusRead) return;
        if (result.ok && result.body) {
          view.status = result.body;
          view.labels = labelsOf(result.body);
          view.statusError = null;
          const selected = result.body.selected?.label;
          // Unknown status is not a default change. A comparison survives ordinary polls,
          // but the next known changed default (CLI, Manager or app) moves the view with it.
          if (selected && selected !== view.lastSelected || !view.labels.includes(view.shown)) view.shown = selected || view.labels[0] || null;
          if (selected) view.lastSelected = selected;
        } else {
          view.status = { available: false, accounts: [], selected: null };
          const reported = labelsOf(result.body);
          if (reported.length) view.labels = reported;
          view.statusError = (result.body && result.body.error) || 'account status failed (' + result.status + ')';
        }
      } catch (error) {
        if (read !== view.statusRead) return;
        view.status = { available: false, accounts: [], selected: null };
        view.statusError = 'account status unreachable: ' + error.message;
      }
      renewal?.observe(view.status, view.statusError);
      paint();
      if (quotaEl) for (const row of view.status?.accounts || []) {
        if (view.labels.includes(row.label) && row.enrolled !== false) void readQuota(row.label);
      }
    }

    async function start(label) {
      if (!view.labels.includes(label) || view.submitting) return;
      const id = newId();
      view.submitting = true;
      view.press = null;
      view.error = null;
      paint();
      let result;
      try {
        result = await readJson(SWITCH_URL, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ schemaVersion: 1, backend: 'claude', account: label, operationId: id }),
        });
      } catch (error) {
        view.submitting = false;
        view.error = 'the switch reply was lost: its outcome is not known and nothing was replayed. Read the accounts below before trying again.';
        view.press = { account: label, phase: 'not known', detail: error.message };
        paint();
        return refreshStatus(false);
      }
      view.submitting = false;
      if (result.ok || result.status === 202) {
        view.press = (result.body && result.body.operation) ||
          { id, account: label, phase: 'not known', detail: 'the reply carried no operation record' };
        announce();
        paint();
        return refreshStatus(false);
      }
      view.press = null;
      if (result.status === 409) {
        view.error = (result.body && result.body.error) || 'another switch is already in progress';
        return refreshStatus(false);
      }
      view.error = (result.body && result.body.error) || 'switch refused (' + result.status + ')';
      paint();
    }

    async function use(label) {
      if (view.using || !view.labels.includes(label)) return;
      view.using = true; view.defaultError = null; paint();
      try {
        const result = await readJson('/api/claude/account-default', { method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ schemaVersion: 1, backend: 'claude', account: label }) });
        if (!result.ok) view.defaultError = result.body?.error || 'Default-only selection needs updated host activation; no restart requested.';
      } catch (error) {
        view.defaultError = 'Default reply lost; reading current status only (not resending): ' + error.message;
      } finally { view.using = false; }
      await refreshStatus(true);
    }

    function idleRefresh() {
      clearTimeout(view.idle);
      view.idle = setTimeout(() => {
        if (document.hidden) { idleRefresh(); return; }
        refreshStatus(false).then(idleRefresh);
      }, IDLE_MS);
    }

    buttons.forEach((button) => {
      button.addEventListener('click', () => show(button.getAttribute('data-account')));
    });
    if (switchButton) switchButton.addEventListener('click', () => start(view.shown));
    useButton.addEventListener('click', () => use(view.shown));
    if (refreshButton) refreshButton.addEventListener('click', () => readQuota(view.shown, true));
    paint();
    // Account discovery supplies the labels; refreshStatus then requests their read-only quota views.
    refreshStatus(false).then(idleRefresh);
    document.addEventListener('visibilitychange', () => {
      if (document.hidden) return;
      void refreshStatus(false);
      idleRefresh();
    });
    const api = { root, refresh: (force = true) => { void readQuota(view.shown, force); return refreshStatus(force); }, paintQuota, select: show, use, switch: start, state: view };
    instances.set(root, api);
    return api;
  }

  // @beacon[
  //   id=opc-pane@neonRows,
  //   slice_labels=opc-pane,opc-neon-usage,
  //   kind=ast,
  //   comment=Render supplied legacy Neon detail fields for desktop and phone without fetching or acting: native/manual/pool/history values and response-declared next-read time remain labelled by their input, not proof the current producer supplies them. Operator text keeps native sign-in, complete explicit-identity registry enrollment, and the unresolved manual-attribution feature distinct.,
  // ]
  function neonRows(neon, now) {
    const rows = [];
    const note = (text, extra) => {
      const node = document.createElement('div');
      node.className = 'account-quota-note' + (extra ? ' ' + extra : '');
      node.textContent = text; rows.push(node); return node;
    };
    const row = (name, percent, detail, title) => {
      const node = document.createElement('div'); node.className = 'account-quota';
      const label = document.createElement('span'); label.className = 'account-quota-label'; label.textContent = name;
      const figure = document.createElement('strong'); figure.className = 'account-quota-percent'; figure.textContent = percent;
      const sub = document.createElement('span'); sub.className = 'account-quota-reset'; sub.textContent = detail || '';
      node.append(label, figure, sub);
      if (title) node.title = title;
      rows.push(node); return node;
    };
    if (!neon || typeof neon !== 'object') {
      note('Neon quota is unknown: this response has no Neon account reading.');
      return rows;
    }
    const stamp = seconds => {
      try { return new Date(seconds * 1000).toLocaleString([], { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' }); }
      catch (error) { return ''; }
    };
    const ago = seconds => !Number.isFinite(seconds) ? 'age unknown' : seconds < 45 ? 'just now' :
      seconds < 3600 ? Math.round(seconds / 60) + ' min old' : Math.round(seconds / 360) / 10 + ' h old';
    const span = seconds => {
      const minutes = Math.max(0, Math.round(seconds / 60));
      return minutes < 60 ? minutes + 'm' : minutes < 1440 ? Math.floor(minutes / 60) + 'h ' + minutes % 60 + 'm' :
        Math.floor(minutes / 1440) + 'd ' + Math.floor(minutes % 1440 / 60) + 'h';
    };
    const leftOf = window => {
      if (!window || typeof window !== 'object') return null;
      const used = Number.isFinite(window.percent_used) ? window.percent_used
        : window.unit === 'percent' && Number.isFinite(window.used) ? window.used : null;
      return used === null ? null : Math.max(0, Math.min(100, 100 - used));
    };
    const resetOf = window => {
      const at = Number.isFinite(window.resets_at) ? window.resets_at : null;
      if (at === null) return 'reset time unknown';
      return at <= now ? 'reset passed — new reading needed' : 'resets ' + stamp(at) + ' · in ' + span(at - now);
    };
    const amountOf = (window, pooled) => {
      if (window.unit === 'usd' && Number.isFinite(window.used) && Number.isFinite(window.limit)) {
        return '$' + window.used.toFixed(2) + ' of $' + window.limit + (pooled ? ' estimated equivalent API value' : ' API value');
      }
      return Number.isFinite(window.used) && Number.isFinite(window.limit) ? window.used + ' of ' + window.limit + ' ' + (window.unit || '') : '';
    };
    const accounts = Array.isArray(neon.accounts) ? neon.accounts : [];
    if (neon.error) note('Neon read failed: ' + neon.error, 'account-quota-stale-inline');
    if (!accounts.length) {
      note('Neon room unknown: no Neon account reading yet' + (neon.error ? '.' : ' (none enrolled or readable).'));
    }
    for (const reading of accounts) {
      const data = reading && typeof reading === 'object' ? reading : {};
      const source = data.provider_data && typeof data.provider_data === 'object' ? data.provider_data : {};
      const measurement = ['native', 'manual', 'pooled_estimate'].includes(source.measurement) ? source.measurement : 'unknown';
      const state = ['current', 'historical', 'pooled', 'missing'].includes(source.observation_state) ? source.observation_state : 'missing';
      const measuredPool = measurement === 'pooled_estimate' || state === 'pooled';
      const pooled = measuredPool || data.id === 'neon:host';  // the reserved entry for pooled host history
      const account = data.account && typeof data.account === 'object' ? data.account : {};
      const label = pooled ? 'Pooled estimate · all Neon calls' :
        String(account.label || account.identity || data.id || 'Neon account');
      // Attribution is evidence about the binding, never a native identity proof. The operator's
      // declaration is named plainly beside the account; the App never assigns it retroactively.
      const attribution = !pooled && source.attribution && typeof source.attribution === 'object' ? source.attribution : {};
      const attributionText = attribution.kind === 'operator_declared' ?
          'operator-declared as ' + (attribution.label || 'an enrolled label') +
            (attribution.identity ? ' (' + attribution.identity + ')' : '') +
            (Number.isFinite(attribution.declared_at) ? ' at ' + stamp(attribution.declared_at) : '') +
            ' · not native identity verification' :
        attribution.kind === 'native_verified' ? 'native identity verified' : '';
      const activeText = pooled ? '' : account.active === true ?
          (attribution.kind === 'operator_declared' ? 'operator-declared active login' : 'active login') :
        account.active === false ? 'not the operator-declared login' : 'active login not provable';
      const title = [label, account.identity && account.identity !== account.label ? account.identity : '',
        account.plan ? 'plan ' + account.plan : '', account.binding, data.source,
        pooled ? 'not cash and not a named account' : [attributionText, activeText].filter(Boolean).join(' · ')]
        .filter(Boolean).join(' · ');
      const observed = Number.isFinite(data.observed_at) ? data.observed_at : null;
      const age = Number.isFinite(data.age_seconds) ? data.age_seconds : observed !== null && now >= observed ? now - observed : null;
      const seen = observed !== null ? 'as of ' + stamp(observed) + ' (' + ago(age) + ')' : 'observation time unknown';
      const windows = (Array.isArray(data.windows) ? data.windows : []).filter(window => window && typeof window === 'object');
      const observedWindows = (Array.isArray(source.observed_windows) ? source.observed_windows : [])
        .filter(window => window && typeof window === 'object');
      const observedFor = window => observedWindows.find(row =>
        String(row.id || '') === String(window.id || '') || String(row.label || '') === String(window.label || ''));
      const expired = new Set(Array.isArray(source.expired_windows) ? source.expired_windows.map(String) : []);
      const manual = source.manual_reading && typeof source.manual_reading === 'object' ? source.manual_reading : null;
      const manualText = manual && Number.isFinite(manual.taken_at) ?
        'hand reading taken ' + stamp(manual.taken_at) + (manual.taken_by ? ' by ' + manual.taken_by : '') : '';
      const statusSub = [measuredPool ? 'pooled estimated equivalent room — not cash and not a named account' :
          measurement === 'native' ? 'native last reading' : measurement === 'manual' ? 'hand reading' : 'pooled history estimate unknown',
        seen, manualText, attributionText, activeText].filter(Boolean).join(' · ');
      if (state === 'missing' || measurement === 'unknown') {
        row(label, '—', 'room unknown' + (data.error ? ': ' + data.error : ' · ' + statusSub), title);
        continue;
      }
      if (state === 'historical' || data.ok !== true) {
        // A failed newer read or a historical observation keeps its last observed percentages,
        // dated, and says plainly that the current room is unknown. Never current, never a refill.
        const last = observedWindows.length ? observedWindows : windows;
        row(label, '—', [state === 'historical' ? 'historical · current room unknown' :
          'current reading unavailable · current room unknown', seen, manualText, attributionText, activeText]
          .filter(Boolean).join(' · '), title);
        last.forEach(window => {
          const left = leftOf(window);
          if (left === null) return;
          const id = String(window.id || '');
          const passed = expired.has(id) || expired.has(String(window.label || ''));
          row(String(window.label || window.kind || id || 'window'), Math.round(left) + '% left at last observation',
            [seen, 'current room unknown', passed ? 'reset passed — new reading needed' : resetOf(window)]
              .filter(Boolean).join(' · '),
            title + ' · last observation, not the current room');
        });
        continue;
      }
      row(label, windows.length ? '' : '—', statusSub, title);
      windows.forEach(window => {
        const key = String(window.id || window.label || '');
        const passed = expired.has(key) || expired.has(String(window.label || ''));
        const observed = passed ? observedFor(window) : null;
        const left = passed ? leftOf(observed) : leftOf(window);
        const name = String(window.label || window.kind || window.id || 'window');
        const parts = passed ?
          [observed ? 'last observed ' + seen : '', 'current room unknown', 'reset passed — new reading needed'] :
          [amountOf(window, pooled), resetOf(window)];
        row(name, left === null ? '—' : Math.round(left) + '% left' + (passed ? ' at last observation' : ''),
          parts.filter(Boolean).join(' · '),
          title + (window.scope === 'product' ? ' · product scope' : window.scope === 'model' ? ' · model scope' : ''));
      });
    }
    const next = Number.isFinite(neon.next_read_at) ? neon.next_read_at : null;
    if (next !== null) note('Response-declared next Neon read ' + stamp(next) +
      (next > now ? ' · in ' + span(next - now) : ' · due now'));
    note('Native sign-in is yours to run outside the App: agy acp --login');
    note('Registry enrollment uses oc.sh subscriptions enroll neon:LABEL --identity NATIVE_ID with the actual public identity. ' +
      'Enrollment does not sign in or prove the active login. Manual Neon attribution remains unresolved.');
    return rows;
  }

  function quotaRow(name, w, now, rows, historical = false) {
    const node = document.createElement('div'); node.className = 'account-quota m-meter';
    const at = typeof w.resets_at === 'number' ? w.resets_at : Date.parse(w.resets_at) / 1000;
    const expired = Number.isFinite(at) && at <= now;
    const percent = Number.isFinite(w.percent) && (historical || !expired) ? Math.max(0, Math.min(100, w.percent)) : null;
    const label = document.createElement('span'); label.className = 'account-quota-label m-meter-label'; label.textContent = name;
    const figure = document.createElement('strong'); figure.className = 'account-quota-percent m-meter-percent';
    figure.textContent = percent === null ? '— used' : Math.round(percent) + '% used';
    const reset = document.createElement('span');
    reset.className = 'account-quota-reset m-meter-sub' + (expired && !historical ? ' account-quota-reset-passed' : '');
    const minutes = Number.isFinite(at) ? Math.max(1, Math.ceil((at - now) / 60)) : null;
    const duration = minutes >= 1440 ? Math.floor(minutes / 1440) + 'd ' + Math.floor(minutes % 1440 / 60) + 'h' :
      minutes >= 60 ? Math.floor(minutes / 60) + 'h ' + minutes % 60 + 'm' : minutes + 'm';
    reset.textContent = !Number.isFinite(at) ? 'Reset time unknown' : historical ?
      'Recorded reset · ' + new Date(at * 1000).toLocaleString() : expired ? 'Reset passed · new reading needed' :
      'Resets in ' + duration + ' · ' + new Date(at * 1000).toLocaleString([], { weekday: 'short', hour: 'numeric', minute: '2-digit' });
    node.append(label, figure, reset);
    node.title = name + ': ' + figure.textContent + ' · ' + reset.textContent;
    if (w.allowance_percent_of_weekly != null) {
      const share = document.createElement('span'); share.className = 'account-quota-reset';
      share.textContent = 'Up to ' + w.allowance_percent_of_weekly + '% of weekly · ' + (Number.isFinite(w.used_percent_of_weekly) ? w.used_percent_of_weekly + '%' : 'unknown') + ' of weekly used';
      node.append(share);
    }
    rows.push(node);
  }

  window.OCAccounts = { mount, get: root => instances.get(root), labelsOf, caption: accountCaption, fitAccountSheets, neonRows };
  document.addEventListener('toggle', event => {
    if (event.target.matches?.('.account-details')) fitAccountSheets();
  }, true);
  window.addEventListener?.('resize', fitAccountSheets);

  function mountNeonGate() {
    const sheet = document.querySelector('#neon-usage');
    const button = sheet?.querySelector('[data-neon-gate-open]');
    const status = sheet?.querySelector('[data-neon-gate-status]');
    if (!button || !status) return; // The phone Neon block remains read-only.
    button.addEventListener('click', async () => {
      status.textContent = 'Opening Neon gate…';
      try {
        const result = await readJson('/api/neon/gate', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ action: 'open' }),
        });
        status.textContent = result.ok
          ? 'Opened · state: ' + result.body.state + ' · version: ' + result.body.version + ' · set_by: ' + result.body.set_by
          : (result.body?.status || 'request_failed') + ': ' + (result.body?.error || 'Neon gate request failed');
      } catch (error) {
        status.textContent = 'Reply not known: ' + error.message;
      }
    });
  }

  function autoMount() {
    Array.prototype.forEach.call(document.querySelectorAll('[data-oc-accounts]'), mount);
    mountNeonGate();
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', autoMount);
  else autoMount();
})();
