/* Shared Claude account reader: account names ONLY change the quota view;
 * the green ring follows the new-work default, never a historical restart receipt.
 * Quota caches are account-labelled; the server gives the active label and its named view one reading.
 * Use posts once then reads status; full restart and Cancel retain durable operation IDs.
 * Lost replies are read-only recovery, never automatic reposts.
 * Both headers receive the same ordered login status, separate from quota and selection.
 */
'use strict';

(function () {
  const TERMINAL = ['active', 'restored', 'recovery_required', 'refused', 'failed', 'cancelled'];
  const STATUS_URL = '/api/claude/accounts';
  const SWITCH_URL = '/api/claude/account-switch';
  const STORE_KEY = 'pane_claude_account_switch_v1';
  const POLL_MS = 2000;
  const IDLE_MS = 60000;
  const ANNUAL_SOURCE = 'native rate-limit frame · Claude Code annual OAuth';
  const ANNUAL_MAX_AGE = 120; // The shared meter's frame lifetime, not the monthly display's stale threshold.
  const NAMES = { personal: 'Personal', work: 'Work' };
  const mounted = new WeakSet();
  const instances = new WeakMap();

  const say = (label) => NAMES[label] || (label ? label.charAt(0).toUpperCase() + label.slice(1) : '');
  const done = (phase) => TERMINAL.indexOf(phase) !== -1;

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

  function annualQuotaMatches(reading, label, status) {
    const binding = reading.credential_binding;
    if (reading.account?.label !== label || binding?.label !== label || binding?.mode !== 'annual_oauth' ||
        !/^[0-9a-f]{32}$/.test(binding.revision || '')) return false;
    const meta = status?.available && status.accounts?.find(row => row.label === label)?.annual_enrollment;
    if (meta?.phase === 'not_enrolled') return false;
    // A later ordered status read can invalidate a response that was already on the wire.
    return !meta?.revision || meta.revision === binding.revision;
  }

  function annualQuotaCurrent(reading, now, age) {
    const at = reading?.observed_at;
    return !reading?.stale && !reading?.native_quota?.stale && Number.isFinite(at) && at > 0 &&
      now >= at && now - at < ANNUAL_MAX_AGE && Number.isFinite(age) && age < ANNUAL_MAX_AGE;
  }

  // @beacon[
  //   id=opc-pane@mountAccountSwitch,
  //   slice_labels=opc-pane,opc-claude-restart,opc-neon-usage,
  //   kind=ast,
  //   comment=One ordered status reader feeds account controls and each viewed Claude login's banked resets plus the read-only Neon block from existing usage responses. Keep the existing pending-read cadence without another poll owner or account action.,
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
    const cancelButton = root.querySelector('[data-account-cancel]');
    const quotaEl = root.querySelector('[data-account-quotas]');
    const quotaStatus = root.querySelector('[data-account-quota-status]');
    const refreshButton = root.querySelector('[data-account-refresh]');
    const details = root.querySelector('[data-account-details]');
    const buttons = Array.prototype.slice.call(root.querySelectorAll('button[data-account]'));
    const buttonHost = buttons.length && buttons[0].parentNode ? buttons[0].parentNode : null;
    const accountButtons = buttons.slice();
    const view = { status: null, labels: [], operation: null, pendingId: null, error: null, timer: null, idle: null,
      looping: false, shown: null, lastSelected: null, submitting: false, using: false, defaultError: null, cancelling: false, opRevision: 0, statusRead: 0, polling: false,
      quotas: new Map(), quotaBusy: new Set(), quotaErrors: new Map(), quotaTimers: new Map(),
      quotaRenewing: new Set(), quotaRenewPending: new Set() };
    const renewal = window.OCClaudeRenewal?.mount(root, { readJson, newId, freshnessMs: IDLE_MS,
      caption: label => accountCaption(label, view.status?.accounts?.find(row => row?.label === label)?.identity?.email),
      refresh: () => refreshStatus(true) });

    function remember(id) {
      try { sessionStorage.setItem(STORE_KEY, JSON.stringify({ id: id })); } catch (error) { /* private mode */ }
    }

    function forget() {
      view.pendingId = null;
      try { sessionStorage.removeItem(STORE_KEY); } catch (error) { /* private mode */ }
    }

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

    function paint() {
      const status = view.status || {};
      const accounts = Array.isArray(status.accounts) ? status.accounts : [];
      const byLabel = {};
      accounts.forEach((row) => { if (row && row.label) byLabel[row.label] = row; });
      ensureAccountButtons(view.labels);
      const selected = (status.selected && status.selected.label) || null;
      const identity = (status.selected && status.selected.identity) || {};
      const viewed = accountCaption(say(view.shown), byLabel[view.shown]?.identity?.email);
      const op = view.operation;
      const busy = view.submitting || Boolean(view.pendingId) || Boolean(op && !done(op.phase));
      const available = status.available === true;
      if (busy && details) details.open = true; // A reload must not hide the waiting switch's Cancel.

      if (current) {
        current.textContent = selected ? say(selected) : '—';
        current.title = selected
          ? [say(selected), 'default for new work', identity.email, identity.plan].filter(Boolean).join(' · ')
          : (view.error || 'Claude account unknown');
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
        switchButton.textContent = 'Move everything now (restart) · ' + viewed;
        switchButton.disabled = busy || !available || !view.shown || !row || row.enrolled === false;
        switchButton.title = 'Restart the Claude host when running Claude work is quiet, then resume the Manager on ' + say(view.shown);
      }
      if (cancelButton) {
        cancelButton.hidden = !(op && !done(op.phase) && op.canCancel === true);
        cancelButton.disabled = view.cancelling;
        cancelButton.textContent = view.cancelling ? 'Cancelling…' : 'Cancel switch';
      }

      let phase = '';
      let text = '';
      if (view.status === null) {
        phase = 'loading';
        text = 'reading the Claude account…';
      } else if (busy) {
        phase = op?.phase || 'waiting';
        const messages = {
          switching: 'Switching to ' + say(op?.account) + ': stopping admission won; host exit and replacement readiness are not yet proved. Too late to cancel.',
          starting: 'Replacement starting; not ready yet. ' + (op?.detail || ''),
          recovering: 'Recovering the same operation. ' + (op?.detail || ''),
          unknown: 'Operation evidence pending/unknown; checking this same ID only. ' + (op?.detail || '')
        };
        text = messages[op?.phase] || (op && done(op.phase) ? op.detail : null) ||
          'Waiting for running Claude work to finish before switching to ' + say(op?.account || view.shown) +
          '. Running sessions keep their original login; Manager readiness will be reported separately.';
      } else if (op) {
        phase = op.phase;
        text = 'Historical restart: ' + (op.alreadyActive ? say(op.account) + ' already selected then; service not checked' :
          (op.detail || say(op.account) + ' ' + op.phase)) + ' · not current default or migration evidence';
        if (op.phase === 'recovery_required' && op.recoverCommand) text += ' · ' + op.recoverCommand;
      } else if (!available) {
        phase = 'unavailable';
        text = view.error || status.error || 'account switching is not available in this checkout';
      } else if (!view.labels.some((label) => label !== selected && byLabel[label] && byLabel[label].enrolled !== false)) {
        phase = 'unconfigured';
        text = 'no other Claude account is enrolled yet — run oc.sh claude_accounts enroll ‹label› --email ‹email›';
      }
      if (view.error) text += (text ? ' · ' : '') + view.error;
      if (statusEl) statusEl.textContent = text;
      root.setAttribute('data-phase', phase || (available ? 'ready' : 'unavailable'));
      root.setAttribute('data-busy', busy ? 'true' : 'false');
      renewal?.show(view.shown, byLabel[view.shown]?.annual_enrollment);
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
        waiting.textContent = 'Neon room left arrives with the same cached Claude quota reading; waiting for it.';
        nodes = [waiting];
      } else {
        nodes = neonRows(newest.neon, now);
      }
      const key = nodes.map(node => node.outerHTML).join('');
      if (host.renderKey !== key) { host.replaceChildren(...nodes); host.renderKey = key; }
      block.setAttribute('data-stale', String(Boolean(newest?.neon?.error)));
    }

    function quotaAge(data) {
      // The server adds the provider's own cross-process age, so this is the endpoint reading's age.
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
    //   comment=Show the viewed Claude login's banked count and next expiry from either monthly meter path. Preserve the banked observation and hourly freshness or backoff; painting never reads the provider.,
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
      const stale = Boolean(reading.reset_credits_stale) || waiting || age === null || age >= 3600;
      const expiry = live.length && live.every(c => Number.isFinite(c.expires_at)) ?
        Math.min(...live.map(c => c.expires_at)) : null;
      const next = !total ? '' : ' · next expiry ' + (expiry === null ? 'unknown' : new Date(expiry * 1000).toLocaleString([],
        { weekday: 'short', year: 'numeric', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit', timeZoneName: 'short' }));
      add('Banked resets: ' + total + (stale ? ' at last reading · stale' : '') + ' · ' + asOf(observed) + next + retryNote,
        'account-quota-note' + (stale ? ' account-quota-stale-inline' : ''));
    }
    // @beacon[
    //   id=opc-pane@paintAnnualQuota,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Show current native quota windows and separately dated monthly history. Render the viewed login's banked count and next expiry on its own observation clock; native overage is not dollar spend.,
    // ]
    function paintAnnualQuota(reading, now, age, exact, rows, add) {
      const monthly = exact ? reading.monthly : null;
      const fresh = exact && reading.ok && annualQuotaCurrent(reading, now, age);
      const windows = exact && Array.isArray(reading.windows) ? reading.windows : [];
      add('Annual fallback · Claude Code rate-limit frame · ' + (exact ? asOf(reading.observed_at) : 'revision changed'));
      if (!fresh) add('No current annual quota reading.');
      if (exact && (reading.needs_login || ['signed_out', 'expired'].includes(reading.login?.state)))
        add(say(reading.account.label) + ' needs monthly sign-in for full meter detail.');
      for (const [kind, name] of [['seven_day', 'Weekly'], ['five_hour', 'Five-hour']]) {
        const w = windows.find(row => row.kind === kind);
        if (!w && kind === 'five_hour') continue; // No old short window comes back on fallback.
        const reset = w?.resets_at;
        const usable = fresh && Number.isFinite(reset) && reset > now;
        quotaRow(name, usable ? w : {resets_at: Number.isFinite(reset) && reset <= now ? reset : null}, now, rows);
      }
      const o = exact ? reading.native_overage : null;
      const state = Number.isFinite(o?.observed_at) && o.observed_at > 0 && now >= o.observed_at &&
        now - o.observed_at < ANNUAL_MAX_AGE && Number.isFinite(o.age_seconds) && o.age_seconds < ANNUAL_MAX_AGE &&
        !o.stale && !o.reset_passed && !(Number.isFinite(o.overageResetsAt) && o.overageResetsAt <= now) &&
        ['allowed', 'rejected'].includes(o.state) ? o.state : 'unknown';
      add('Native overage: ' + state + (state === 'unknown' ? '' : ' · ' + asOf(o.observed_at) + ' · provider state, not spend'));

      const historical = monthly?.status === 'stale' && monthly.stale === true;
      add(historical ? 'Monthly details stale · ' + asOf(monthly.observed_at) : 'Monthly details unknown.',
        historical ? 'account-quota-note account-quota-stale' : 'account-quota-note');
      const fable = historical && monthly.windows?.find(row => row.kind === 'weekly_scoped');
      quotaRow('Fable weekly', fable || {}, now, rows, Boolean(fable));
      paintBankedResets(monthly, now, add);
      const extra = historical && monthly.extra_usage;
      const amount = value => Number.isFinite(value) && extra?.currency && Number.isInteger(extra.decimal_places) ?
        extra.currency + ' ' + (value / (10 ** extra.decimal_places)).toFixed(extra.decimal_places) +
          ' at last reading · stale · ' + asOf(monthly.observed_at) : 'unknown';
      add('Monthly spend: ' + amount(extra?.used_credits));
      add('Monthly cap: ' + amount(extra?.monthly_limit));
    }
    function paintQuota() {
      if (!quotaEl) return;
      const label = view.shown, data = view.quotas.get(label), reading = data?.claude;
      const age = quotaAge(data);
      const retryAt = quotaRetryAt(label);
      const now = Number.isFinite(data?.now) ? data.now + Math.max(0, (Date.now() - data.receivedAt) / 1000) : Date.now() / 1000;
      const rows = [], add = (text, cls = 'account-quota-note') => { const n = document.createElement('div'); n.className = cls; n.textContent = text; rows.push(n); };
      const failed = data?.error || view.quotaErrors.get(label);
      const annual = reading?.source === ANNUAL_SOURCE;
      const exact = annual && annualQuotaMatches(reading, label, view.status);
      const stale = (annual ? exact && age !== null && !annualQuotaCurrent(reading, now, age) : age !== null && age > 300) ||
        Boolean(reading?.stale) || Boolean(reading && failed);
      const known = view.status?.accounts?.find(row => row.label === label);
      if (!label) add('Choose an account to view its quota.');
      else if (view.status?.available && (!known || known.enrolled === false) && !reading) add(say(label) + ' needs login.');
      else if (!reading) add(view.quotaErrors.get(label) ? 'Quota unavailable: ' + view.quotaErrors.get(label) : 'Reading ' + say(label) + ' quota…');
      else if (annual) paintAnnualQuota(reading, now, age, exact, rows, add);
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
      if (reading && !annual) paintBankedResets(reading, now, add);
      const key = rows.map(n => n.outerHTML).join('');
      if (quotaEl.renderKey !== key) { quotaEl.replaceChildren(...rows); quotaEl.renderKey = key; }
      quotaEl.setAttribute('data-stale', stale ? 'true' : 'false');
      if (quotaStatus) quotaStatus.textContent = label ? say(label) + ' quota · ' +
        (age === null || (annual && !exact) ? 'not read yet' : 'read ' + agoText(age)) +
        (reading?.plan ? ' · ' + String(reading.plan).replace(/^max_(\d+)x$/i, 'Max $1×') : '') +
        (stale ? ' · stale' : '') + (view.quotaBusy.has(label) || data?.refreshing ? ' · updating…' : '') +
        (retryAt ? ' · rate limited · next read in ' + untilText(retryAt - Date.now()) : '') +
        (failed ? ' · last refresh failed: ' + failed : '') : '';
      if (refreshButton) refreshButton.textContent = retryAt ? 'Waiting · ' + untilText(retryAt - Date.now()) : 'Refresh quota';
    }

    async function readQuota(label, force = false, renew = false) {
      if (!quotaEl || !view.labels.includes(label)) return;
      if (renew) force = true;
      if (view.quotaBusy.has(label)) {
        // A deliberate Refresh must survive a passive read already in flight: queue one renewing
        // read, never a second while this label is already renewing. Polls and follow-ups never set it.
        if (renew && !view.quotaRenewing.has(label)) view.quotaRenewPending.add(label);
        return;
      }
      view.quotaBusy.add(label);
      if (renew) view.quotaRenewing.add(label);
      paintQuota();
      try {
        const result = await readJson('/api/usage?account=' + encodeURIComponent(label) + (force ? '&refresh=1' : '') + (renew ? '&renew=1' : ''));
        const data = result.body;
        if (!result.ok || data?.schemaVersion !== 1 || data.backend !== 'usage') throw new Error(data?.error || 'HTTP ' + result.status);
        if (data.claude && data.claude.account?.label !== label) throw new Error('account label mismatch; quota not shown');
        if (data.claude?.source === ANNUAL_SOURCE && !annualQuotaMatches(data.claude, label, view.status))
          throw new Error('annual revision mismatch; quota not shown');
        view.quotas.set(label, { ...data, receivedAt: Date.now() }); view.quotaErrors.delete(label);
        clearTimeout(view.quotaTimers.get(label));
        const retry = quotaRetryAt(label);
        if (data.refreshing || data.neon?.refreshing) view.quotaTimers.set(label, setTimeout(() => readQuota(label), POLL_MS));
        // A provider backoff is a schedule, not a failure: read again when its gate ends, never before.
        else if (retry) view.quotaTimers.set(label, setTimeout(() => readQuota(label), Math.max(1000, retry - Date.now())));
      } catch (error) { view.quotaErrors.set(label, error.message); }
      finally {
        view.quotaBusy.delete(label);
        view.quotaRenewing.delete(label);
        const queuedRenew = view.quotaRenewPending.delete(label);
        paintQuota();
        paintNeon();
        if (queuedRenew) void readQuota(label, true, true);
      }
    }

    function show(label) {
      if (!view.labels.includes(label)) return;
      view.shown = label;
      if (details) details.open = true;
      paint();
      void readQuota(label, false); // viewing is read-only: the cached reading is enough, never a provider read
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
      if (view.polling) return schedule(POLL_MS);
      const revision = view.opRevision;
      view.polling = true;
      let result;
      try {
        result = await readJson(SWITCH_URL + '?operationId=' + encodeURIComponent(view.pendingId));
      } catch (error) {
        if (revision !== view.opRevision) return;
        view.error = 'switch status unreachable: ' + error.message;
        paint();
        return schedule(POLL_MS);
      } finally {
        view.polling = false;
      }
      if (revision !== view.opRevision) return; // A late pre-Cancel read cannot resurrect a waiting operation.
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
      return refreshStatus(true);
    }

    async function refreshStatus(force) {
      const read = ++view.statusRead;
      const startedAt = Date.now();
      try {
        const result = await readJson(STATUS_URL + (force ? '?refresh=1' : ''));
        if (read !== view.statusRead) return;
        if (result.ok && result.body) {
          view.status = result.body;
          view.labels = labelsOf(result.body);
          view.error = null;
          const selected = result.body.selected?.label;
          // Unknown status is not a default change. A comparison survives ordinary polls,
          // but the next known changed default (CLI, Manager or app) moves the view with it.
          if (selected && selected !== view.lastSelected || !view.labels.includes(view.shown)) view.shown = selected || view.labels[0] || null;
          if (selected) view.lastSelected = selected;
          if (!view.pendingId) {
            view.operation = result.body.operation || view.operation;
            if (view.operation && !done(view.operation.phase)) view.pendingId = view.operation.id;
          }
        } else {
          view.status = { available: false, accounts: [], selected: null };
          const reported = labelsOf(result.body);
          if (reported.length) view.labels = reported;
          view.error = (result.body && result.body.error) || 'account status failed (' + result.status + ')';
        }
      } catch (error) {
        if (read !== view.statusRead) return;
        view.status = { available: false, accounts: [], selected: null };
        view.error = 'account status unreachable: ' + error.message;
      }
      renewal?.observe(view.status, view.labels, startedAt);
      paint();
      if (view.pendingId) beginLoop();
      if (quotaEl) for (const row of view.status?.accounts || []) {
        if (view.labels.includes(row.label) && (row.enrolled !== false || row.annual_enrollment?.revision)) void readQuota(row.label);
      }
    }

    async function start(label) {
      if (!view.labels.includes(label)) return;
      if (view.pendingId || view.submitting || view.operation && !done(view.operation.phase)) return;
      const id = newId();
      view.opRevision++;
      view.pendingId = id;
      view.submitting = true;
      view.operation = { id, account: label, phase: 'waiting', canCancel: false };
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
        view.submitting = false;
        paint();
        return poll();
      }
      view.submitting = false;
      if (result.ok || result.status === 202) {
        view.operation = (result.body && result.body.operation) || null;
        if (!view.operation || !done(view.operation.phase)) { paint(); return beginLoop(); }
        forget();
        paint();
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

    async function cancel() {
      const op = view.operation;
      if (!op || op.canCancel !== true || done(op.phase) || view.cancelling) return;
      view.opRevision++;
      view.cancelling = true; paint();
      try {
        const result = await readJson(SWITCH_URL + '/cancel', { method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ schemaVersion: 1, backend: 'claude', operationId: op.id }) });
        if (result.body?.operation) view.operation = result.body.operation;
        if (!result.ok) view.error = result.body?.error || 'Cancel refused: the switch may have started; checking its status.';
        else view.error = null;
      } catch (error) { view.error = 'Cancel reply lost; checking the same switch: ' + error.message; }
      finally { view.cancelling = false; }
      if (view.operation && done(view.operation.phase)) {
        endLoop(); forget(); paint(); announce(); return refreshStatus(true);
      }
      paint(); return poll();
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
      view.idle = setTimeout(() => { refreshStatus(false).then(idleRefresh); }, IDLE_MS);
    }

    let saved = null;
    try { saved = JSON.parse(sessionStorage.getItem(STORE_KEY) || 'null'); } catch (error) { saved = null; }
    if (saved && typeof saved.id === 'string') view.pendingId = saved.id;
    buttons.forEach((button) => {
      button.addEventListener('click', () => show(button.getAttribute('data-account')));
    });
    if (switchButton) switchButton.addEventListener('click', () => start(view.shown));
    useButton.addEventListener('click', () => use(view.shown));
    if (cancelButton) cancelButton.addEventListener('click', cancel);
    if (refreshButton) refreshButton.addEventListener('click', () => readQuota(view.shown, true, true));
    paint();
    // Account discovery supplies the labels; refreshStatus then warms every enrolled read-only cache.
    refreshStatus(false).then(() => {
      if (view.pendingId) poll();
      idleRefresh();
    });
    const api = { root, refresh: (force = true) => { void readQuota(view.shown, force); return refreshStatus(force); }, paintQuota, select: show, use, switch: start, cancel, state: view };
    instances.set(root, api);
    return api;
  }

  // @beacon[
  //   id=opc-pane@neonRows,
  //   slice_labels=opc-pane,opc-neon-usage,
  //   kind=ast,
  //   comment=Build every read-only Neon detail row for the desktop Usage pop-up and the unchanged expanded phone Context: native last reading, hand reading, pooled estimate, historical or unknown per account, with percent left, source age, reset, the next hourly read, operator-declared attribution (label, time, never native identity verification), and the last observed percentage for historical or passed-reset windows. No button, fetch or account action.,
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
      note('Neon: unknown — this pane server has no Neon reading. Reload after the App update.');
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
      note(neon.refreshing ? 'Reading Neon room left…' :
        'Neon room unknown: no Neon account reading yet' + (neon.error ? '.' : ' (none enrolled or readable).'));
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
    if (next !== null) note('Next native Neon read ' + stamp(next) + (next > now ? ' · in ' + span(next - now) : ' · due now') +
      ' · at most one each hour, shared by every view.');
    note('Native sign-in is yours to run outside the App: agy acp --login');
    note('After signing in, record that account for future readings: oc.sh subscriptions use neon:LABEL --mode record ' +
      '(enroll it first with oc.sh subscriptions enroll neon:LABEL). The App never signs in or switches for you.');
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

  window.OCAccounts = { mount, get: root => instances.get(root), labelsOf, caption: accountCaption, fitAccountSheets,
    ANNUAL_SOURCE, annualQuotaMatches, annualQuotaCurrent, neonRows };
  document.addEventListener('toggle', event => {
    if (event.target.matches?.('.account-details')) fitAccountSheets();
  }, true);
  window.addEventListener?.('resize', fitAccountSheets);

  function autoMount() {
    Array.prototype.forEach.call(document.querySelectorAll('[data-oc-accounts]'), mount);
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', autoMount);
  else autoMount();
})();
