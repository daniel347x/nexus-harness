/* Saved OpenAI account views and deliberate native selection, desktop + phone.
 * Native public readback alone owns the active badge. Quota is optional, never a switch gate.
 * This controller deliberately does NOT inherit Claude's restart/wait/cancel protocol.
 * Every answer is read at the request that asks for it: the status display refreshes every 60 s while the
 * page is visible, and a Switch is one synchronous POST whose outcome is shown by name; a lost reply reads
 * "not known" and is never replayed or polled.
 */
'use strict';
(function () {
  const instances = new WeakMap();
  const STATUS = '/api/chatgpt/accounts', SWITCH = '/api/chatgpt/account-switch', USAGE = '/api/usage';
  const epoch = value => typeof value === 'number' ? value : typeof value === 'string' ? Date.parse(value) / 1000 : NaN;
  const duration = seconds => {
    const m = Math.max(0, Math.ceil(seconds / 60)), d = Math.floor(m / 1440), h = Math.floor(m % 1440 / 60);
    return d ? d + 'd ' + h + 'h' : h ? h + 'h ' + m % 60 + 'm' : m + 'm';
  };
  function evidenceClock(item, elapsed) {
    if (!Number.isFinite(item?.age_seconds) || item.age_seconds < 0 || typeof item.at !== 'string') return null;
    const at = Date.parse(item.at);
    return Number.isFinite(at) ? {at, age: item.age_seconds + elapsed} : null;
  }
  async function json(url, options) {
    const response = await fetch(url, Object.assign({cache: 'no-store'}, options || {}));
    let data = null;
    try { data = await response.json(); } catch (error) { data = null; }
    if (!response.ok) {
      const failure = new Error((data && data.error) || 'HTTP ' + response.status);
      failure.status = response.status;
      throw failure;
    }
    if (data?.schemaVersion !== 1) throw new Error('Unexpected GPT account reply: this view requires schemaVersion 1; no response conversion is implemented.');
    return data;
  }

  // @beacon[
  //   id=opc-pane@mountChatGptAccounts,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Desktop and phone account selection keeps native active badges and unchanged synchronous Switch while quota reads the one usage reply by the enrolled label already joined to the viewed credential. Dated saved figures and named failures never gate Switch. The separate evidence display retains its existing contract.,
  // ]
  function mount(root) {
    if (!root) return null;
    if (instances.has(root)) return instances.get(root);
    const doc = root.ownerDocument || document, part = name => root.querySelector('[data-gpt-' + name + ']');
    const state = {status: null, statusReceivedAt: null, shown: null, lastActive: null, quota: null, quotaError: null, quotaBusy: false,
      operation: null, submitting: false, statusBusy: false, statusRevision: 0,
      quotaRevision: 0, error: null, timer: null};
    const node = (tag, value, cls) => { const n = doc.createElement(tag); if (value != null) n.textContent = value; if (cls) n.className = cls; return n; };
    const rows = () => state.status?.accounts || [];
    const name = id => rows().find(r => r.id === id)?.label || id || '—';
    const active = () => state.status?.active?.known ? state.status.active.credential_id : null;
    const detail = () => { const d = part('details'); if (d) d.open = true; };
    function paint() {
      const selected = active(), accounts = rows(), busy = state.submitting;
      const caption = row => window.OCAccounts?.caption?.(row.label, row.email) ?? row.label;
      const row = accounts.find(account => account.id === state.shown);
      const viewed = row ? caption(row) : name(state.shown);
      if (part('current')) part('current').textContent = selected ? name(selected) : 'Active unknown';
      if (part('current')) part('current').title = selected || state.status?.active?.detail || 'Reading native OpenAI accounts';
      const buttons = accounts.map(row => {
        const b = node('button', caption(row) + (row.id === selected ? ' · active' : ''), 'mini');
        b.type = 'button'; b.setAttribute('data-gpt-account', row.id);
        b.setAttribute('aria-pressed', String(row.id === state.shown));
        b.setAttribute('data-active', String(row.id === selected));
        b.title = 'View login evidence and quota without switching · ' + row.id + (row.method ? ' · ' + row.method : '');
        b.addEventListener('click', () => viewAccount(row.id));
        return b;
      });
      part('accounts')?.replaceChildren(...buttons);
      root.setAttribute('data-viewing-inactive', String(!!selected && !!state.shown && selected !== state.shown));
      if (part('viewing')) part('viewing').textContent = state.shown ? 'Viewing ' + viewed +
        (selected === state.shown ? ' · active account' : selected ? '\nNOT the active account · ' + name(selected) + ' stays active' : ' · active account unknown') :
        state.status ? 'No saved OpenAI login' : 'Reading saved OpenAI logins…';
      const button = part('switch');
      if (button) {
        button.textContent = busy ? 'Switching this saved login…' : selected === state.shown && selected ? viewed + ' is active' : 'Switch to ' + viewed;
        button.disabled = busy || !state.status?.available || !accounts.some(r => r.id === state.shown) || selected === state.shown;
        button.title = 'Select this saved OpenAI login for new requests. No restart; in-flight requests keep their captured login.';
      }
      if (busy) detail();
      const op = state.operation;
      let message = state.error || state.status?.error || '';
      if (state.submitting) message = 'Switching this saved OpenAI login; the reply decides the outcome.';
      else if (op) message = (op.label || name(op.credentialId)) + ' · ' + op.phase + ': ' + (op.detail || 'no detail recorded') +
        (op.phase === 'confirmed' && active() !== op.credentialId ? ' This is a historical receipt; that login is NOT currently confirmed active.' : '') +
        (op.nativeProblem ? ' ' + op.nativeProblem + '; current selection was verified separately.' : '') + (message ? ' ' + message : '');
      if (part('status')) part('status').textContent = message;
      root.setAttribute('data-phase', state.submitting ? 'pending' : op?.phase || (state.status?.available ? 'ready' : 'unavailable'));
      root.setAttribute('data-busy', String(busy));
      if (part('enrollment')) part('enrollment').hidden = accounts.length > 1;
      paintQuota();
      window.OCAccounts?.fitAccountSheets?.();
    }
    function paintEvidence() {
      // login_evidence supplies status, evidence_kind, last_completed and last_failed.
      // This sample-shaped consumer does not render the current producer. Dated
      // completed and failed account displays remain required; no shape bridge is here.
      const evidence = state.status?.login_evidence;
      const elapsed = Math.max(0, (Date.now() - state.statusReceivedAt) / 1000);
      const available = evidence?.state === 'available';
      const viewed = rows().find(row => row.id === state.shown);
      const binding = viewed?.method === 'oauth' && viewed.quota?.state === 'mapped' ? viewed.quota.label : null;
      const entry = available && binding && evidence.mapping === 'configured' && Array.isArray(evidence.accounts)
        ? evidence.accounts.find(account => account?.label === binding) : null;
      const success = entry?.last_success;
      const proof = (entry?.state === 'recent_success' || entry?.state === 'stale') &&
        success?.source === 'opencode_completion_with_billing_sample' && success.category === 'success'
        ? evidenceClock(success, elapsed) : null;
      const ageText = age => age < 60 ? 'less than 1 minute ago' : duration(Math.floor(age / 60) * 60) + ' ago';
      const dateText = clock => new Date(clock.at).toLocaleString();
      const set = (key, value) => {
        const el = part(key);
        if (el && el.textContent !== value) el.textContent = value;
      };
      set('evidence', proof
        ? 'Last observed GPT work: ' + dateText(proof) + ' (' + ageText(proof.age) + '). ' +
          'A dated sample supplied to this view, not current Room account evidence; not proof of current sign-in.'
        : !state.status ? 'Reading GPT work evidence…' : !available ? 'GPT work evidence unavailable in this view: it expects a different evidence shape. ' +
          'The dated account display remains required for completed and failed Room proxy exchanges.' +
          (state.status?.login_evidence_error ? ' ' + state.status.login_evidence_error : '')
          : !viewed ? 'No saved login to verify.' : entry?.state === 'unverified'
            ? 'Unverified sample binding: no dated completion sample for this saved login.'
            : 'Unverified sample binding: no matching sample for this saved login.');
      const cutoff = available && evidenceClock(evidence.through, elapsed);
      set('ledger', cutoff ? 'Sample cutoff: ' + dateText(cutoff) + ' (' + ageText(cutoff.age) +
        '). This is not a cutoff for the current Room evidence read.' :
        'No cutoff rendered; the current evidence read has no ledger cutoff.');

      // This separate sample list admits native authorization/grant categories only.
      // The current producer supplies per-account last_failed instead, so this loop
      // does not implement its independent dated failure presentation.
      let latest = null;
      if (available && Array.isArray(evidence.unattributed_failures)) {
        for (const item of evidence.unattributed_failures) {
          if (item?.source !== 'opencode_native' || !['authentication_rejected', 'grant_rejected',
            'authorization_without_http'].includes(item.category)) continue;
          const clock = evidenceClock(item, elapsed);
          if (clock && (!latest || clock.at > latest.at)) latest = clock;
        }
      }
      set('auth-warning', latest ? 'OpenAI authorization problem recorded ' + dateText(latest) +
        ' (' + ageText(latest.age) + '). The affected login is unknown.' : '');
    }
    function paintQuota() {
      paintEvidence();
      const data = state.quota, label = rows().find(r => r.id === state.shown)?.quota?.label;
      const id = label ? 'chatgpt:' + label : null, now = Date.now() / 1000;
      const reading = data?.accounts?.find(r => r.id === id);
      const out = id && data ? window.OCAccounts.quotaRows(data, id, now) :
        [node('div', label ? 'Reading Codex quota…' : 'Quota binding not known · Native switching remains available.', 'account-quota-note')];
      if (part('plan')) part('plan').textContent = reading?.account?.plan || '';
      if (state.quotaError) out.push(node('div', 'Last quota read failed: ' + state.quotaError, 'account-quota-note'));
      const quotas = part('quotas');
      if (quotas) { quotas.setAttribute('data-stale', String(!!reading?.saved || !!state.quotaError)); quotas.replaceChildren(...out); }
      if (part('quota-status')) part('quota-status').textContent = name(state.shown) + ' · ' +
        (reading?.status || 'not read') + (state.quotaBusy ? ' · updating…' : '');
      if (part('refresh')) part('refresh').disabled = !state.shown || state.quotaBusy;
      const banked = part('banked');
      if (banked) {
        const credits = reading?.banked_resets, bankedNodes = [];
        bankedNodes.push(node('strong', 'Banked resets · ' + name(state.shown)));
        if (!Array.isArray(credits)) bankedNodes.push(node('div', 'Banked resets unknown · not a verified zero', 'account-quota-note'));
        else {
          const live = credits.filter(c => !Number.isFinite(epoch(c.expires_at)) || epoch(c.expires_at) > now)
            .sort((a, b) => (epoch(a.expires_at) || Infinity) - (epoch(b.expires_at) || Infinity));
          bankedNodes.push(node('div', (live.length ? live.reduce((n, c) => n + (c.count || 1), 0) + ' available' : 'none banked'),
            'account-quota-note'));
          for (const c of live) {
            const at = epoch(c.expires_at), urgent = at - now < 86400;
            const n = node('div', Number.isFinite(at) ? 'Expires ' + new Date(at * 1000).toLocaleString() + ' · in ' + duration(at - now) +
              (urgent ? ' · use within 24h or lose it' : '') : 'Expiry unknown', 'account-quota-note');
            if (urgent) n.setAttribute('data-urgent', 'true');
            bankedNodes.push(n);
          }
        }
        banked.replaceChildren(...bankedNodes);
      }
    }
    async function readQuota(id = state.shown, force = false) {
      if (!id) return;
      const label = rows().find(r => r.id === id)?.quota?.label;
      if (!label) { state.quota = null; state.quotaError = null; paintQuota(); return; }
      const revision = ++state.quotaRevision, statusRevision = state.statusRevision;
      state.quotaBusy = true; paintQuota();
      try {
        const data = await json(USAGE + '?account=' + encodeURIComponent('chatgpt:' + label));
        if (revision !== state.quotaRevision || statusRevision !== state.statusRevision || state.shown !== id) return;
        if (data.backend !== 'usage' || !data.accounts?.some(r => r.id === 'chatgpt:' + label)) throw new Error('Foreign GPT quota reply rejected');
        state.quota = {...data, receivedAt: Date.now()}; state.quotaError = null;
      } catch (error) {
        if (revision === state.quotaRevision && state.shown === id) state.quotaError = error.message;
      } finally {
        if (revision === state.quotaRevision) { state.quotaBusy = false; paintQuota(); }
      }
    }
    function viewAccount(id) {
      if (!rows().some(r => r.id === id)) return;
      state.shown = id; state.quota = null; state.quotaError = null;
      detail(); paint(); void readQuota(id);
    }
    function applyStatus(data) {
      if (data.backend !== 'chatgpt-accounts') throw new Error('Unexpected GPT account status');
      state.status = data; state.statusReceivedAt = Date.now(); state.error = null;
      const selected = active(), changed = selected && selected !== state.lastActive;
      // Follow native truth, regardless of who switched. An unknown read is not a switch;
      // an ordinary refresh preserves a deliberate comparison.
      if (selected) state.lastActive = selected;
      if (changed || !rows().some(r => r.id === state.shown)) {
        const shown = selected || rows()[0]?.id || null;
        if (shown !== state.shown) {
          state.shown = shown; state.quota = null; state.quotaError = null;
          ++state.quotaRevision; state.quotaBusy = false;
        }
      }
      paint();
    }
    async function refresh(forceQuota = false) {
      if (state.statusBusy) return;
      state.statusBusy = true;
      const revision = ++state.statusRevision;
      try {
        const data = await json(STATUS);
        if (revision !== state.statusRevision) return;
        applyStatus(data);
        if (state.shown) void readQuota(state.shown, forceQuota);
      } catch (error) {
        if (revision !== state.statusRevision) return;
        state.error = error.message;
        // An old active badge must not survive a failed current public read.
        if (state.status) state.status = {...state.status, available: false, active: {known: false, detail: error.message}, login_evidence: null};
        paint();
      } finally {
        state.statusBusy = false;
      }
    }
    function schedule() {
      clearTimeout(state.timer);
      state.timer = setTimeout(() => {
        if (doc.hidden === true) { schedule(); return; }
        void refresh();
        schedule();
      }, 60000);
    }
    async function switchAccount() {
      if (part('switch')?.disabled || state.submitting || !state.shown) return;
      const id = window.crypto?.randomUUID?.() || 'gpt-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2);
      const credentialId = state.shown, expectedActiveCredentialId = active();
      state.submitting = true; state.error = null;
      const revision = ++state.statusRevision;
      paint();
      try {
        const data = await json(SWITCH, {method: 'POST', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({schemaVersion: 1, backend: 'chatgpt', credentialId, operationId: id,
            expectedActiveCredentialId})});
        if (revision !== state.statusRevision) return;
        applyStatus(data);
        state.operation = data.operation || {id, credentialId, phase: 'not known',
          detail: 'the switch reply carried no operation record'};
        doc.dispatchEvent(new CustomEvent('oc-chatgpt-account-switch', {detail: {provider: 'openai', operation: data.operation, active: data.active}}));
      } catch (error) {
        const refused = Number.isInteger(error.status) && error.status >= 400 && error.status < 500;
        state.error = refused ? error.message + ' · nothing was selected.' : error.message +
          ' · the switch outcome is not known; nothing was replayed. Read the active login before a new explicit Switch.';
      } finally {
        state.submitting = false;
        paint(); void refresh();
      }
    }
    const guide = part('guide');
    guide?.addEventListener('click', event => {
      const open = globalThis.opcOpenInView;
      if (event.defaultPrevented || event.button !== 0 || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey ||
          typeof open !== 'function') return;
      const handle = new URLSearchParams(guide.search).get('handle');
      if (!handle) return;
      event.preventDefault();
      open(handle, {node: guide});
    });
    part('switch')?.addEventListener('click', () => void switchAccount());
    part('refresh')?.addEventListener('click', () => void refresh(true));
    part('details')?.addEventListener('toggle', () => { if (part('details').open) void refresh(); });
    if (typeof doc.addEventListener === 'function') {
      doc.addEventListener('visibilitychange', () => { if (doc.hidden !== true) { void refresh(); schedule(); } });
    }
    const api = {refresh, viewAccount, readQuota, switchAccount, paintQuota, snapshot: () => state};
    instances.set(root, api); paint(); void refresh(); schedule();
    return api;
  }
  window.OCChatGPTAccounts = {mount, get: root => instances.get(root) || null};
  function boot() { document.querySelectorAll('[data-chatgpt-accounts]').forEach(mount); }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot); else boot();
})();
