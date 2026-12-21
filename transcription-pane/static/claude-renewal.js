/* The Claude sign-in warning and renewal surface: a stateless display over the one GET /api/claude/accounts
   answer (account-switch.js reads it) plus the one monthly renewal press. Nothing is remembered between reads:
   a box is recomputed from the current login rows, the recorded thresholds and the clock, so a reload never
   changes what is shown. A signed-out, expired or unknown login shows at once; a recorded login_expires_at
   inside Dan's configured lead shows an advance renewal box, and with no recorded expiry a recorded
   signed_in_at older than Dan's configured reminder shows a sign-in age reminder (never an expiry claim). A
   failed status read shows its own visible App read error, distinct from Claude login health 'unknown'. */
'use strict';

(function () {
  const RENEWAL_URL = '/api/claude/account-renewal';
  const RUNBOOK_URL = 'https://workflowy.com/#/a1b2c3d4e5f6'; // [ap:MKM0TW], including when status cannot answer.
  const DAY_MS = 24 * 60 * 60 * 1000;
  const labelOK = label => typeof label === 'string' && /^[a-z0-9-]+$/.test(label);
  // A recorded instant in epoch milliseconds: epoch seconds, epoch milliseconds and ISO-8601 text are each the
  // same owner-recorded fact; anything else is not a time and stays unknown.
  const msOf = value => typeof value === 'number' && Number.isFinite(value) ? (value < 1e12 ? value * 1000 : value)
    : typeof value === 'string' && value.trim() ? Date.parse(value) : NaN;
  const countOf = value => typeof value === 'number' && Number.isFinite(value) && value > 0 ? value : null;

  function element(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text) node.textContent = text;
    return node;
  }

  function button(text, listener) {
    const node = element('button', '', text);
    node.type = 'button';
    node.addEventListener('click', listener);
    return node;
  }

  function link(text, href) {
    const node = element('a', '', text);
    node.target = '_blank';
    node.rel = 'noopener noreferrer';
    if (href) node.href = href;
    return node;
  }

  // What the login's own row recorded about its last check, in its own words, or 'not recorded'.
  function checkedText(login) {
    const parts = [];
    parts.push(login && login.checked_at != null ? 'Recorded check ' + String(login.checked_at) : 'Check time not recorded');
    if (login && typeof login.detail === 'string' && login.detail.trim()) parts.push(login.detail.trim().slice(0, 300));
    return parts.join(' · ');
  }

  // @beacon[
  //   id=opc-pane@mountLoginRenewal,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Paint the Claude sign-in warnings and the private monthly renewal surface as a stateless function of the one GET /api/claude/accounts answer: signed_out/expired/unknown show at once; Ready shows an amber advance renewal box when the recorded login_expires_at is inside the recorded claude_login_warn_lead_s, or a sign-in age reminder (never an expiry claim) when no expiry is recorded and the recorded signed_in_at is older than claude_signin_reminder_days; a failed status read shows its own visible read error distinct from 'unknown'; the watch's not_recorded state pops nothing. The private action remains bound to the named account and posts one monthly renewal.,
  // ]
  function mountLoginRenewal(root, { readJson, newId, caption = label => label, refresh }) {
    const header = document.querySelector('[data-claude-login-header]');
    if (!header) return null;
    const controls = root.querySelector('[data-account-renewal-controls]');
    const details = root.querySelector('[data-account-details]');
    let shown = null, state = null, clockTimer = null, paintKey = '', active = null, stepsURL = RUNBOOK_URL;
    const warnings = element('div', 'claude-login-warnings');
    warnings.setAttribute('aria-live', 'polite');
    const panel = element('section', 'claude-renewal-panel');
    panel.setAttribute('aria-label', 'Private Claude sign-in');
    const title = element('strong');
    const closeButton = button('Close', () => { void close(false, true); });
    const message = element('div');
    message.setAttribute('role', 'status');
    const authorize = link('');
    authorize.className = 'claude-renewal-authorize';
    const form = element('form', 'claude-renewal-form');
    const field = element('input');
    field.type = 'password';
    field.autocomplete = 'off';
    field.setAttribute('autocapitalize', 'none');
    field.setAttribute('autocorrect', 'off');
    field.spellcheck = false;
    field.setAttribute('aria-label', 'Paste the authorization code');
    field.placeholder = 'Paste the authorization code';
    const submit = element('button', '', 'Submit code');
    submit.type = 'submit';
    form.append(field, submit);
    const top = element('div', 'claude-renewal-top');
    top.append(title, closeButton);
    panel.append(top, message, authorize, form);
    header.append(warnings, panel);
    const renew = button('', () => fromControls('monthly'));
    controls?.append(renew);

    function show(label) {
      shown = labelOK(label) ? label : null;
      if (controls) {
        controls.hidden = !shown;
        renew.textContent = shown ? 'Renew sign-in · ' + caption(shown) : '';
      }
    }

    function fromControls(mode) {
      if (details?.matches?.(':popover-open')) details.hidePopover?.(); // The desktop quota popover would cover the private surface.
      return start(shown, mode);
    }

    // The boxes the current answer supports at `now`; a stateless recomputation, never a stored verdict.
    function boxes(now) {
      const out = [];
      if (!state) return out;
      if (state.error) {
        out.push({ key: 'read-error', mode: 'read-error', action: false,
          headline: 'Claude accounts · read failed',
          dates: state.error + ' · this is the App failing to read its own account status, not a sign-in verdict.' });
        return out;
      }
      const status = state.status;
      if (!status) return out;
      const overall = status.login_overall;
      if (overall === 'unknown') {
        out.push({ key: 'registry', mode: 'monthly', action: false,
          headline: 'Claude sign-in health unknown',
          dates: 'The login watch could not read the enrolled logins; nothing is claimed about any sign-in.' });
        return out;
      }
      if (overall === 'not_recorded') return out; // before the watch's first run nothing is known, so nothing pops
      // Any other answer (including an aggregate the server did not name) is read per login below: a recorded
      // signed-out, expired or unknown login is never hidden by a missing aggregate.
      const lead = countOf(status.claude_login_warn_lead_s);
      const days = countOf(status.claude_signin_reminder_days);
      for (const row of Array.isArray(status.accounts) ? status.accounts : []) {
        const label = row && row.label, login = row && row.login;
        if (!labelOK(label) || !login) continue;
        const health = login.status;
        if (health === 'signed_out' || health === 'expired') {
          out.push({ key: label, label, mode: 'monthly', action: true,
            headline: 'Claude ' + label + (health === 'signed_out' ? ' · signed out' : ' · sign-in expired'),
            dates: checkedText(login) + ' · renew ' + caption(label) + ' to sign in again.' });
          continue;
        }
        if (health === 'unknown') {
          out.push({ key: label, label, mode: 'monthly', action: true,
            headline: 'Claude ' + label + ' · sign-in health unknown',
            dates: checkedText(login) + ' · the login watch did not get a usable answer for this login.' });
          continue;
        }
        if (health !== 'ready') continue;
        const expiresRaw = login.login_expires_at, expires = msOf(expiresRaw);
        if (expiresRaw != null && lead !== null && Number.isFinite(expires) && now >= expires - lead * 1000) {
          out.push({ key: label, label, mode: 'monthly', action: true,
            headline: 'Claude ' + label + ' · renew sign-in ahead of expiry',
            dates: 'Recorded login expires at ' + String(expiresRaw) + ' · renewal lead ' + lead + ' s · ' +
              checkedText(login) });
          continue;
        }
        if (expiresRaw == null && login.signed_in_at != null && days !== null) {
          const signed = msOf(login.signed_in_at);
          if (Number.isFinite(signed) && now >= signed + days * DAY_MS) {
            const ageDays = Math.floor((now - signed) / DAY_MS);
            out.push({ key: label, label, mode: 'monthly', action: true,
              headline: 'Claude ' + label + ' · sign-in age reminder',
              dates: 'Recorded signed_in_at ' + String(login.signed_in_at) + ' · ' + ageDays +
                ' days ago · this is sign-in age, not an expiry date.' });
          }
        }
      }
      return out;
    }

    // The next instant one of these boxes could appear from the same answer alone, or Infinity.
    function nextBoundary(now) {
      if (!state || state.error || !state.status || state.status.login_overall === 'not_recorded') return Infinity;
      const lead = countOf(state.status.claude_login_warn_lead_s);
      const days = countOf(state.status.claude_signin_reminder_days);
      let next = Infinity;
      for (const row of state.status.accounts || []) {
        const login = row && row.login;
        if (!login || login.status !== 'ready') continue;
        const expiresRaw = login.login_expires_at;
        let at = Infinity;
        if (expiresRaw != null && lead !== null) at = msOf(expiresRaw) - lead * 1000;
        else if (expiresRaw == null && login.signed_in_at != null && days !== null) at = msOf(login.signed_in_at) + days * DAY_MS;
        if (Number.isFinite(at) && at > now) next = Math.min(next, at);
      }
      return next;
    }

    function paintWarnings() {
      clearTimeout(clockTimer);
      const now = Date.now();
      const items = boxes(now);
      const next = nextBoundary(now);
      if (Number.isFinite(next)) clockTimer = setTimeout(paintWarnings, Math.min(0x7fffffff, Math.max(0, Math.ceil(next - now))));
      const key = JSON.stringify(items.map(item => [item.key, item.headline, item.dates]));
      if (key !== paintKey) {
        paintKey = key;
        warnings.replaceChildren(...items.map(item => {
          const row = element('div', 'claude-login-warning');
          if (item.label) row.setAttribute('data-login-label', item.label);
          row.setAttribute('data-login-mode', item.mode);
          row.setAttribute('data-flashing', 'false');
          if (item.mode === 'read-error') row.setAttribute('data-read-error', 'true');
          const words = element('div');
          words.append(element('strong', '', item.headline), element('div', 'claude-login-dates', item.dates));
          const actions = element('div', 'claude-login-actions');
          if (item.action && item.label) actions.append(button('Renew ' + item.label, () => start(item.label, 'monthly')));
          actions.append(link('Steps', stepsURL));
          row.append(words, actions);
          return row;
        }));
      }
      paintPanel();
    }

    // The one ordered status read feeds this surface: status is the live answer (or a placeholder while a read
    // failed), readError is the App's own read failure and never a login verdict.
    function observe(status, readError) {
      state = { status: status || null, error: readError ? String(readError) : null };
      paintWarnings();
    }

    function paintPanel() {
      header.hidden = !warnings.children.length && !active;
      panel.hidden = !active;
    }

    async function post(attempt, action, extras = {}, keepalive = false) {
      const result = await readJson(RENEWAL_URL, { method: 'POST', keepalive,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ schemaVersion: 1, backend: 'claude', account: attempt.label,
          mode: 'monthly', flowId: attempt.id, action, ...extras }) });
      const body = result.body;
      return result.ok && body?.flowId === attempt.id && body.label === attempt.label && body.mode === 'monthly' ? body : null;
    }

    function hideInput() {
      field.value = '';
      form.hidden = true;
      authorize.hidden = true;
      authorize.removeAttribute('href');
    }

    function release(attempt, keepalive = false) {
      return post(attempt, 'close', {}, keepalive).catch(error => {
        console.error('Claude renewal close was not confirmed', error);
        return null;
      });
    }

    async function close(keepalive = false, report = false) {
      const attempt = active;
      active = null;
      hideInput();
      paintPanel();
      if (attempt?.phase === 'starting' || attempt?.phase === 'awaiting_code') {
        const reply = await release(attempt, keepalive);
        if (!reply && report) {
          message.textContent = 'The open sign-in handoff was not confirmed closed; it closes when the App restarts.';
          paintPanel();
        }
      }
    }

    async function start(label, mode = 'monthly') {
      if (!label) return;
      if (active?.label === label && ['starting', 'awaiting_code', 'completing'].includes(active.phase)) return;
      await close();
      const attempt = active = { id: newId(), label, phase: 'starting' };
      const named = caption(label); // Keep the display bound to this attempt, not to a later viewing choice.
      title.textContent = 'Renew Claude sign-in · ' + named;
      message.textContent = 'Opening the private authorization link…';
      paintPanel();
      panel.scrollIntoView?.({ block: 'nearest' });
      const reply = await post(attempt, 'start').catch(() => null);
      if (active !== attempt) { if (reply?.phase === 'awaiting_code') void release(attempt); return; }
      if (reply?.phase !== 'awaiting_code' || typeof reply.authorization_url !== 'string' ||
          !reply.authorization_url.startsWith('https://')) {
        attempt.phase = 'failed';
        message.textContent = 'Could not open the sign-in link. Check the named account and try again.' +
          (reply?.error ? ' ' + reply.error : '');
        void release(attempt);
        return;
      }
      attempt.phase = 'awaiting_code';
      authorize.textContent = 'Open authorization for ' + named + ' ↗';
      authorize.href = reply.authorization_url;
      authorize.hidden = form.hidden = false;
      message.textContent = 'Use the intended browser account, then paste the code here.';
    }

    async function paste(code) {
      const attempt = active;
      if (attempt?.phase !== 'awaiting_code' || typeof code !== 'string' || !code.trim()) return;
      attempt.phase = 'completing';
      hideInput();
      message.textContent = 'Verifying the stored Max login…';
      const pending = post(attempt, 'paste', { code }).catch(error => ({ phase: 'failed', error: String(error.message || error) }));
      code = '';
      const reply = await pending;
      const verified = reply?.phase === 'verified';
      if (verified) void refresh?.(); // The header checks the new recorded login health on its next read.
      else void release(attempt);  // A lost paste might have left the server waiting.
      if (active !== attempt) return;
      attempt.phase = verified ? 'verified' : 'failed';
      message.textContent = verified ? 'Stored Max login verified. The header checks whether its date moved.' :
        'Renewal not verified.' + (reply?.error ? ' ' + reply.error : ' Check the intended browser account and try again. The code was not resent.');
    }

    field.addEventListener('paste', event => {
      const code = event.clipboardData?.getData('text/plain');
      if (!code?.trim()) return;
      event.preventDefault();
      void paste(code);
    });
    form.addEventListener('submit', event => {
      event.preventDefault();
      void paste(field.value);
    });
    window.addEventListener('pagehide', () => { void close(true); });
    hideInput();
    paintPanel();
    return { observe, show };
  }

  window.OCClaudeRenewal = { mount: mountLoginRenewal };
})();
