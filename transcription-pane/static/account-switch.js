/* Shared Claude account reader: account names ONLY change the quota view;
 * the green ring follows the new-work default, never a historical restart receipt.
 * Quota views consume the subscription owner's normalized usage reply, retaining accepted replies on failure.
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
  //   comment=Ordered login status feeds the unchanged account controls while named Claude usage replies feed the viewed quota and a separate provider-filtered reply feeds Neon pop-up and header chip. Accepted replies survive named read failures; switching and renewal remain independent.,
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
      quotas: new Map(), quotaBusy: new Set(), quotaErrors: new Map(), neon: null, neonError: null, neonBusy: false };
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
      const block = typeof document.querySelector === 'function' ? document.querySelector('[data-neon-accounts]') : null;
      if (!block) return;
      const host = block.querySelector('[data-neon-rows]');
      if (!host) return;
      const nodes = neonRows(view.neon, Date.now() / 1000);
      if (view.neonError) nodes.push(noteRow('Last Neon read failed: ' + view.neonError));
      const key = nodes.map(node => node.outerHTML).join('');
      if (host.renderKey !== key) { host.replaceChildren(...nodes); host.renderKey = key; }
      block.setAttribute('data-stale', String(Boolean(view.neonError)));
    }

    async function readNeon() {
      if (view.neonBusy || !document.querySelector?.('[data-neon-accounts]')) return;
      view.neonBusy = true;
      try {
        const result = await readJson('/api/usage?provider=neon'), data = result.body;
        if (!result.ok || data?.schemaVersion !== 1 || data.backend !== 'usage' ||
            !Array.isArray(data.accounts) || data.accounts.some(r => r.provider !== 'neon' || !r.id?.startsWith('neon:')))
          throw new Error(data?.error || 'Unexpected Neon usage reply');
        view.neon = data; view.neonError = null;
      } catch (error) { view.neonError = error.message; }
      finally { view.neonBusy = false; paintNeon(); }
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
      const banked = reading?.banked_resets;
      const credits = Array.isArray(banked) ? banked : banked?.items;
      if (!Array.isArray(credits)) { add('Banked resets: not known'); return; }
      const live = credits.filter(c => !Number.isFinite(c.expires_at) || c.expires_at > now);
      add('Banked resets: ' + live.reduce((n, c) => n + (c.count || 1), 0) + ' · ' + asOf(reading.observed_at));
      for (const c of live) add('Banked reset · expiry ' + (Number.isFinite(c.expires_at) ? new Date(c.expires_at * 1000).toLocaleString() : 'not known'));
    }
    function paintQuota() {
      if (!quotaEl) return;
      const label = view.shown, data = view.quotas.get(label), id = 'claude:' + label;
      const reading = data?.accounts?.find(r => r.id === id), now = Date.now() / 1000;
      const rows = quotaRows(data, id, now), failed = view.quotaErrors.get(label);
      if (failed) rows.push(noteRow('Last refresh failed: ' + failed));
      if (reading) paintBankedResets(reading, now, text => rows.push(noteRow(text)));
      const key = rows.map(n => n.outerHTML).join('');
      if (quotaEl.renderKey !== key) { quotaEl.replaceChildren(...rows); quotaEl.renderKey = key; }
      quotaEl.setAttribute('data-stale', String(!!reading?.saved || !!failed));
      if (quotaStatus) quotaStatus.textContent = say(label) + ' quota' + (reading?.account?.plan ? ' · ' + reading.account.plan : '') +
        (view.quotaBusy.has(label) ? ' · updating…' : '') + (failed ? ' · last refresh failed: ' + failed : '');
      if (refreshButton) refreshButton.textContent = 'Refresh quota';
    }

    async function readQuota(label, force = false) {
      if (!quotaEl || !view.labels.includes(label) || view.quotaBusy.has(label)) return;
      view.quotaBusy.add(label);
      paintQuota();
      try {
        const result = await readJson('/api/usage?account=' + encodeURIComponent('claude:' + label));
        const data = result.body;
        if (!result.ok || data?.schemaVersion !== 1 || data.backend !== 'usage') throw new Error(data?.error || 'HTTP ' + result.status);
        if (!data.accounts?.some(r => r.id === 'claude:' + label)) throw new Error('account label mismatch; quota not shown');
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
      void readNeon();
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
  //   comment=Render every Neon account from the one usage reply for desktop and phone marking the engine-owned active login and displaying live windows or dated saved readings including before-reset percentages. This is presentation only with no native action or legacy cache fields.,
  // ]
  function neonRows(neon, now) {
    const rows = [];
    const accounts = neon?.accounts?.filter(r => r.provider === 'neon') || [];
    const active = neon?.providers?.find(p => p.provider === 'neon')?.active;
    if (!active) rows.push(noteRow('Neon active login not known'));
    for (const reading of accounts) {
      rows.push(noteRow(reading.account.label + (reading.id === active ? ' · active login' : '') +
        (reading.account.plan ? ' · plan ' + reading.account.plan : '')));
      rows.push(...quotaRows(neon, reading.id, now));
      if (reading.provider_data?.validation_required)
        rows.push(noteRow('validation_required' + (reading.provider_data.validation_url ? ': ' + reading.provider_data.validation_url : '')));
    }
    if (!accounts.length) rows.push(noteRow('Neon: not read'));
    rows.push(noteRow('Native sign-in: agy acp --login'));
    return rows;
  }

  function noteRow(text) {
    const node = document.createElement('div'); node.className = 'account-quota-note'; node.textContent = text; return node;
  }
  // Saved window identity comes from its typed columns; live windows retain their native normalized description.
  function quotaRows(data, id, now) {
    const reading = data?.accounts?.find(r => r.id === id), rows = [];
    const saved = reading?.status !== 'ok' && reading?.saved;
    const current = reading?.status === 'ok' ? reading : saved;
    const stamp = value => Number.isFinite(value) ? new Date(value * 1000).toLocaleString() : 'time not known';
    if (!current) rows.push(noteRow(reading ? reading.status + (reading.error ? ': ' + reading.error : '') + ' · not read' : 'Reading quota…'));
    else {
      if (saved) rows.push(noteRow('Saved reading · ' + reading.status + (reading.error ? ': ' + reading.error : '')));
      for (const w of current.windows || []) {
        const raw = w.raw?.window || w, observed = saved ? w.observed_at : reading.observed_at;
        const clock = Number.isFinite(observed) ? 'read ' + stamp(observed) : 'sampled ' + stamp(w.last_sampled_at);
        quotaRow(raw.label || w.window || w.id || 'Window', w, now, rows, !!saved);
        rows.push(noteRow((saved ? 'Saved · ' : '') + clock +
          (saved && Number.isFinite(w.resets_at) && w.resets_at <= now ? ' before the reset at ' + stamp(w.resets_at) + '; has not been read since.' : '')));
      }
      if (reading.provider === 'claude') {
        const windows=current.windows || [];
        for (const [label, predicate] of [
          ['Weekly', w=>{const raw=w.raw?.window || w;return (w.budget_period_kind === 'weekly' && w.rollup_kind === 'general') ||
            raw.kind === 'weekly_all' || raw.kind === 'seven_day' || (raw.kind === 'weekly' && raw.scope !== 'model');}],
          ['Fable weekly', w=>{const raw=w.raw?.window || w;return (w.budget_period_kind === 'weekly' && w.rollup_kind === 'model_scoped') ||
            raw.kind === 'weekly_scoped' || (raw.kind === 'weekly' && raw.scope === 'model');}],
        ]) if (!windows.some(predicate)) {
          quotaRow(label, {}, now, rows);
          rows.push(noteRow(label + ': not read'));
        }
      }
      if (!current.windows?.length && !current.balances?.length) rows.push(noteRow('Window not read'));
      for (const b of current.balances || []) {
        const raw = b.raw?.balance || b;
        rows.push(noteRow((raw.label || raw.id || b.window || 'Balance') + ': ' +
          (Number.isFinite(b.remaining) ? b.remaining + ' ' + (b.unit || raw.currency || '') + ' left' : 'figure not known') +
          (saved ? ' · saved · ' + (Number.isFinite(b.observed_at) ? 'read ' + stamp(b.observed_at) : 'sampled ' + stamp(b.last_sampled_at)) : '')));
      }
      if (reading.provider_data?.extra_usage?.is_enabled) rows.push(noteRow('Extra usage is on'));
      if (reading.provider_data?.limit_reached) rows.push(noteRow('Provider reported limit reached'));
      for (const [model, m] of Object.entries(reading.models || {}))
        rows.push(noteRow(model + ': ' + (m.available === true ? 'available' : m.available === false ? 'not available' : 'availability not known')));
    }
    if (reading?.account?.binding) rows.push(noteRow(reading.account.binding));
    if (data?.saved_error) rows.push(noteRow('saved readings unavailable: ' + data.saved_error));
    return rows;
  }

  function quotaRow(name, w, now, rows, historical = false) {
    const node = document.createElement('div'); node.className = 'account-quota m-meter';
    const at = typeof w.resets_at === 'number' ? w.resets_at : Date.parse(w.resets_at) / 1000;
    const expired = Number.isFinite(at) && at <= now;
    const percent = Number.isFinite(w.percent_used) ? w.percent_used : null;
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

  window.OCAccounts = { mount, get: root => instances.get(root), labelsOf, caption: accountCaption, fitAccountSheets, neonRows, quotaRows };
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
          ? (result.body.already_open === true ? 'Already open · ' : 'Opened · ') + 'state: ' + result.body.state + ' · version: ' + result.body.version + ' · set_by: ' + result.body.set_by
          : (result.body?.status || 'request_failed') + ': ' + (result.body?.error || 'Neon gate request failed')
            + (result.body?.details && Object.keys(result.body.details).length ? ' · ' + JSON.stringify(result.body.details) : '');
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
