/* The two headers consume the account controller's ordered status reads. No network timer here. */
'use strict';

(function () {
  const RENEWAL_URL = '/api/claude/account-renewal';
  const RUNBOOK_URL = 'https://workflowy.com/#/a1b2c3d4e5f6'; // [ap:MKM0TW], including when status cannot answer.
  const ALERT_KEY = 'pane_claude_login_alerts_v1';
  const ANNUAL_ALERT_KEY = 'pane_claude_annual_alerts_v1';
  const DAY_MS = 24 * 60 * 60 * 1000;
  const MONTHLY_LEAD_MS = 3 * DAY_MS;
  const ANNUAL_FLASH_MS = 2 * DAY_MS;
  // Dan (Manager-Session-322): "Don't pop it up the moment there's a problem. Wait five minutes." A box
  // appears once its condition has held this long; a fresh reading of an unusable credential shows at once.
  const GRACE_MS = 5 * 60 * 1000;
  const URGENT = ['expiring', 'end_window', 'expired', 'signed_out'];
  const labelOK = label => typeof label === 'string' && /^[a-z0-9-]+$/.test(label);
  const stamp = value => typeof value === 'string' ? Date.parse(value) : NaN;
  const utc = ms => Number.isFinite(ms) ? new Date(ms).toISOString().slice(0, 19).replace('T', ' ') + ' UTC' : 'unknown';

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

  function restoreAlerts() {
    const result = new Map();
    try {
      for (const row of JSON.parse(sessionStorage.getItem(ALERT_KEY) || '[]')) {
        if (labelOK(row?.label) && Number.isFinite(row.observed)) {
          result.set(row.label, { label: row.label, observed: row.observed, early: row.early ?? NaN,
            final: row.final ?? NaN });
        }
      }
    } catch (_) { /* The warning still works in memory without browser storage. */ }
    return result;
  }

  function annualEvidence(row) {
    const { revision, minted, deadline, warnAt, observed } = row;
    const revoked = row.revoked === true;
    if (typeof revision !== 'string' || !/^[0-9a-f]{32}$/.test(revision) ||
        ![minted, deadline, observed].every(Number.isFinite) || minted >= deadline ||
        (!revoked && (!Number.isFinite(warnAt) || warnAt >= deadline))) return null;
    // The stored v1 `flashing` flag latches visibility, not the current visual phase.
    return { revision, minted, deadline, warnAt, observed, flashing: row.flashing === true, revoked,
      warning: typeof row.warning === 'string' && row.warning.trim() ? row.warning : '' };
  }

  function restoreAnnualAlerts() {
    const result = new Map();
    try {
      for (const row of JSON.parse(sessionStorage.getItem(ANNUAL_ALERT_KEY) || '[]')) {
        const evidence = row && annualEvidence(row);
        if (evidence && labelOK(row.label)) result.set(row.label, evidence);
      }
    } catch (_) { /* The warning still works in memory without browser storage. */ }
    return result;
  }

  // @beacon[
  //   id=opc-pane@mountLoginRenewal,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Paint amber monthly warnings three days before the unchanged cutoff and violet annual warnings with a daily glow and a final 48-hour flash. A fresh revoked annual reading shows a steady violet box at once, naming the monthly fallback and the setup-token command; only a newer revision clears it. Each box otherwise waits until its condition has held five minutes (a fresh reading of a signed-out or ended credential, or a past deadline, shows at once) and goes as soon as it clears. One clock and ordered reads preserve separate date and revision clearance. The private action remains bound to the named account.,
  // ]
  function mountLoginRenewal(root, { readJson, refresh, newId, freshnessMs, caption = label => label }) {
    const header = document.querySelector('[data-claude-login-header]');
    if (!header) return null;
    const controls = root.querySelector('[data-account-renewal-controls]');
    const details = root.querySelector('[data-account-details]');
    const alerts = restoreAlerts();
    const annualAlerts = restoreAnnualAlerts();
    let annualRead = new Set();
    let labels = [], readings = new Map(), fresh = false, observed = -Infinity, offset = 0;
    let clockTimer, paintKey, active = null, shown = null, stepsURL = RUNBOOK_URL;
    let held = new Map(); // box key -> { since, shown } while that box's condition holds, on this page only
    const warnings = element('div', 'claude-login-warnings');
    warnings.setAttribute('aria-live', 'polite');
    const panel = element('section', 'claude-renewal-panel');
    panel.setAttribute('aria-label', 'Private Claude sign-in');
    const title = element('strong');
    const closeButton = button('Close', () => close());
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
    const annualStart = button('', () => fromControls('annual'));
    const annualStatus = element('div', 'claude-annual-status');
    controls?.append(renew, annualStart, annualStatus);

    function show(label, annual) {
      shown = labelOK(label) ? label : null;
      if (controls) {
        controls.hidden = !shown;
        renew.textContent = shown ? 'Renew sign-in · ' + caption(shown) : '';
        annualStart.textContent = shown ? 'Set up annual token · ' + caption(shown) : '';
        const retired = annual?.phase === 'revoked' || (annualAlerts.get(shown)?.revoked === true &&
          annualAlerts.get(shown).revision === annual?.revision);
        annualStatus.textContent = retired
          ? 'Annual token revoked · New work uses this account\'s verified monthly sign-in · Re-mint with ' +
            'oc.sh claude_accounts setup-token ' + shown + ' · Minted ' + utc(stamp(annual.minted_at)) +
            ' · Estimated end ' + utc(stamp(annual.deadline))
          : annual?.phase === 'stored' || annual?.phase === 'expired'
          ? 'Annual token ' + (annual.phase === 'expired' ? 'past its estimated deadline' : 'stored locally') +
            ' · Minted ' + utc(stamp(annual.minted_at)) + ' · Estimated end ' + utc(stamp(annual.deadline)) +
            ' · Account and model access not verified.'
          : annual?.phase === 'not_enrolled' ? 'No annual token stored.' : 'Annual enrollment status unknown.';
      }
    }

    function fromControls(mode) {
      if (details) details.open = false; // The desktop quota sheet would cover the private surface.
      return start(shown, mode);
    }

    function acceptAnnual(label, annual, at) {
      const row = annualEvidence({ revision: annual?.revision, minted: stamp(annual?.minted_at),
        deadline: stamp(annual?.deadline), warnAt: stamp(annual?.warn_at), observed: at,
        revoked: annual?.phase === 'revoked', warning: annual?.warning });
      if (!row || !['stored', 'expired', 'revoked'].includes(annual?.phase)) return false;
      const prior = annualAlerts.get(label);
      if (prior) {
        if (at < prior.observed) return false;
        if (row.revision === prior.revision) {
          if (row.minted !== prior.minted || row.deadline !== prior.deadline) return false;
          row.flashing = prior.flashing;
          // A revocation belongs to that credential, not one reading: the same revision cannot clear it.
          row.revoked = row.revoked || prior.revoked === true;
          row.warning = row.warning || prior.warning;
        } else if (at <= prior.observed || row.minted <= prior.minted || row.deadline <= prior.deadline) {
          return false;
        }
      }
      annualAlerts.set(label, row);
      return true;
    }

    function observe(status, reported, startedAt) {
      labels = reported.filter(labelOK);
      const now = status?.now, at = status?.login_observed_at;
      const age = (now - at) * 1000 + Date.now() - startedAt;
      fresh = status?.available === true && Number.isFinite(now) && Number.isFinite(at) &&
        at >= observed && at <= now && age <= freshnessMs;
      if (fresh) {
        offset = now * 1000 - Date.now();
        observed = at;
        annualRead = new Set();
        const next = new Map();
        for (const row of Array.isArray(status.accounts) ? status.accounts : []) {
          const label = row?.label, login = row?.login;
          if (!labelOK(label)) continue;
          if (acceptAnnual(label, row.annual_enrollment, at)) annualRead.add(label);
          if (!login) continue;
          if (login.runbook_url === RUNBOOK_URL) stepsURL = login.runbook_url;
          const early = stamp(login.window_start_at), final = stamp(login.expires_at);
          const state = login.state;
          const old = alerts.get(label);
          if (old && at > old.observed && login.verified === true && state === 'ready' &&
              early > now * 1000 + MONTHLY_LEAD_MS && final >= early &&
              (!Number.isFinite(old.early) || early > old.early) && (!Number.isFinite(old.final) || final > old.final)) {
            alerts.delete(label);
          }
          next.set(label, { label, observed: at, early, final, state, verified: login.verified === true });
        }
        readings = next;
      }
      paintWarnings();
    }

    function paintWarnings() {
      clearTimeout(clockTimer);
      const now = Date.now() + offset;
      let next = Infinity;
      for (const row of readings.values()) {
        const old = alerts.get(row.label);
        const warnAt = row.early - MONTHLY_LEAD_MS;
        if (URGENT.includes(row.state) || warnAt <= now) {
          if (!old || row.observed >= old.observed) {
            alerts.set(row.label, { label: row.label, observed: row.observed,
              early: Number.isFinite(row.early) ? row.early : old?.early,
              final: Number.isFinite(row.final) ? row.final : old?.final });
          }
        } else if (warnAt > now) next = Math.min(next, warnAt);
      }
      const annualDisplay = [], annualGlow = new Map();
      for (const [label, row] of annualAlerts) {
        const revoked = row.revoked === true;
        let flashing = false;
        if (revoked) {
          // A revoked token is a settled fact, not a date: steady and immediate until a newer revision.
          row.flashing = false;
          annualGlow.set(label, '0.66');
        } else {
          if (row.warnAt <= now) row.flashing = true;
          if (!row.flashing) {
            next = Math.min(next, row.warnAt);
            continue;
          }
          const flashAt = row.deadline - ANNUAL_FLASH_MS;
          flashing = now >= flashAt;
          if (flashing) {
            if (row.deadline > now) next = Math.min(next, row.deadline);
          } else {
            const day = Math.max(0, Math.floor((now - row.warnAt) / DAY_MS));
            annualGlow.set(label, Math.min(0.78, 0.12 + day * 0.06).toFixed(2));
            next = Math.min(next, flashAt, row.warnAt + (day + 1) * DAY_MS);
          }
        }
        const unknown = !fresh || !annualRead.has(label);
        const headline = 'Claude ' + label + (revoked ? ' · annual token revoked' :
          unknown ? ' · annual token status unknown' :
          now >= row.deadline ? ' · annual token past its estimated deadline' : ' · renew annual token');
        const dates = revoked
          ? (unknown ? 'Last known · ' : '') + (row.warning ||
            'New work uses this account\'s verified monthly sign-in. Re-mint with ' +
              'oc.sh claude_accounts setup-token ' + label + '. Estimated deadline ' + utc(row.deadline))
          : (unknown ? 'Last known · ' : '') + 'Estimated deadline ' + utc(row.deadline);
        annualDisplay.push({ label, mode: 'annual', flashing, headline, dates,
          certain: !unknown && (revoked || now >= row.deadline) });
      }
      try {
        for (const [key, rows] of [[ALERT_KEY, [...alerts.values()]], [ANNUAL_ALERT_KEY,
          [...annualAlerts].map(([label, row]) => ({ label, ...row }))]]) {
          if (rows.length) {
            const saved = JSON.stringify(rows);
            if (sessionStorage.getItem(key) !== saved) sessionStorage.setItem(key, saved);
          } else sessionStorage.removeItem(key);
        }
      } catch (_) { /* Only public warning facts, and never required for the action. */ }

      const display = [];
      for (const label of new Set([...alerts.keys(), ...labels])) {
        const alert = alerts.get(label), row = fresh ? readings.get(label) : null;
        const unknown = !row || row.state === 'unknown' || row.state === 'ready' && !row.verified;
        if (!alert && !unknown) continue;
        const headline = 'Claude ' + label + (unknown ? ' · sign-in health unknown' :
          row.state === 'signed_out' ? ' · signed out' : row.state === 'expired' ? ' · sign-in expired' : ' · renew sign-in');
        const early = alert?.early ?? row?.early, final = alert?.final ?? row?.final;
        const dates = Number.isFinite(early) || Number.isFinite(final) ?
          (unknown && alert ? 'Last known · ' : '') + 'Early cutoff ' + utc(early) + ' · Final ' + utc(final) : 'Deadline unknown';
        display.push({ label, flashing: !!alert, headline, dates,
          certain: !unknown && (row.state === 'signed_out' || row.state === 'expired') });
      }
      display.push(...annualDisplay);
      if (!fresh && !display.length && !labels.length) {
        display.push({ headline: 'Claude sign-in health unknown', dates: 'Deadline unknown', flashing: false });
      }
      // Grace: a box shows once its condition (any warning for that label and credential) has held
      // GRACE_MS without a break, and stays while it holds; one unread or late status read never shows one.
      // A fresh reading that the credential is already signed out, ended or past its deadline shows at once.
      const holding = new Map(), visible = [];
      for (const { certain, ...item } of display) {
        const key = (item.label || '') + '|' + (item.mode || 'monthly');
        const prior = held.get(key), since = prior ? prior.since : now;
        const show = prior?.shown || certain === true || now - since >= GRACE_MS;
        holding.set(key, { since, shown: show });
        if (show) visible.push(item);
        else next = Math.min(next, since + GRACE_MS);
      }
      held = holding; // a condition that cleared starts its five minutes again next time
      if (Number.isFinite(next)) clockTimer = setTimeout(paintWarnings, Math.min(0x7fffffff, Math.max(0, Math.ceil(next - now))));
      const key = JSON.stringify(visible);
      if (key !== paintKey) {
        paintKey = key;
        warnings.replaceChildren(...visible.map(({ label, mode = 'monthly', flashing, headline, dates }) => {
          const row = element('div', 'claude-login-warning');
          if (label) row.setAttribute('data-login-label', label);
          row.setAttribute('data-login-mode', mode);
          row.setAttribute('data-flashing', String(flashing));
          const words = element('div');
          words.append(element('strong', '', headline), element('div', 'claude-login-dates', dates));
          const actions = element('div', 'claude-login-actions');
          if (label) {
            const action = button(mode === 'annual' ? 'Renew annual token' : 'Renew ' + label, () => start(label, mode));
            if (mode === 'annual') action.setAttribute('aria-label', 'Renew annual token for ' + label);
            actions.append(action);
          }
          actions.append(link('Steps', stepsURL));
          row.append(words, actions);
          return row;
        }));
      }
      // Daily glow changes only style, leaving the action and live-region text in place.
      visible.forEach(({ label, mode, flashing }, i) => {
        if (mode === 'annual' && !flashing) {
          warnings.children[i].style.setProperty('--claude-annual-glow', annualGlow.get(label));
        }
      });
      paintPanel();
    }

    function paintPanel() {
      header.hidden = !warnings.children.length && !active;
      panel.hidden = !active;
    }

    async function post(attempt, action, extras = {}, keepalive = false) {
      const result = await readJson(RENEWAL_URL, { method: 'POST', keepalive,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ schemaVersion: 1, backend: 'claude', account: attempt.label,
          mode: attempt.mode, flowId: attempt.id, action, ...extras }) });
      const body = result.body;
      return result.ok && body?.flowId === attempt.id && body.label === attempt.label && body.mode === attempt.mode ? body : null;
    }

    function hideInput() {
      field.value = '';
      form.hidden = true;
      authorize.hidden = true;
      authorize.removeAttribute('href');
    }

    function release(attempt, keepalive = false) {
      return post(attempt, 'close', {}, keepalive).catch(() => {}); // No code in close, including on page exit.
    }

    function close(keepalive = false) {
      const attempt = active;
      active = null;
      hideInput();
      paintPanel();
      if (attempt?.phase === 'starting' || attempt?.phase === 'awaiting_code') void release(attempt, keepalive);
    }

    async function start(label, mode = 'monthly') {
      if (!label) return;
      if (active?.label === label && active.mode === mode && ['starting', 'awaiting_code', 'completing'].includes(active.phase)) return;
      close();
      const attempt = active = { id: newId(), label, mode, phase: 'starting' };
      const named = caption(label); // Keep the display bound to this attempt, not to a later viewing choice.
      title.textContent = (mode === 'monthly' ? 'Renew Claude sign-in · ' : 'Set up annual Claude token · ') + named;
      message.textContent = 'Opening the private authorization link…';
      paintPanel();
      panel.scrollIntoView?.({ block: 'nearest' });
      const reply = await post(attempt, 'start').catch(() => null);
      if (active !== attempt) { if (reply?.phase === 'awaiting_code') void release(attempt); return; }
      if (reply?.phase !== 'awaiting_code' || typeof reply.authorization_url !== 'string' ||
          !reply.authorization_url.startsWith('https://')) {
        attempt.phase = 'failed';
        message.textContent = 'Could not open the sign-in link. Check the named account and try again.';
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
      const annual = attempt.mode === 'annual';
      message.textContent = annual ? 'Waiting for annual capture…' : 'Verifying the stored Max login…';
      const pending = post(attempt, 'paste', { code }).catch(() => null);
      code = '';
      const reply = await pending;
      const verified = !annual && reply?.phase === 'verified' && reply.login?.verified === true;
      const stored = annual && reply?.phase === 'stored';
      if (verified || stored) void refresh();  // Annual metadata and monthly health remain separate.
      else void release(attempt);  // A lost paste might have left the server waiting, even after Close.
      if (active !== attempt) return;
      attempt.phase = verified ? 'verified' : stored ? 'stored' : 'failed';
      message.textContent = verified ? 'Stored Max login verified. The header checks whether its date moved.' : stored ?
        'Annual token stored locally · Estimated end ' + utc(stamp(reply.deadline)) +
          '. This did not verify the account or model access, or renew the monthly sign-in.' :
        (annual ? 'Annual capture not confirmed.' : 'Renewal not verified.') +
          ' Check the intended browser account and try again. The code was not resent.';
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
    window.addEventListener('pagehide', () => close(true));
    hideInput();
    paintPanel();
    return { observe, show };
  }

  window.OCClaudeRenewal = { mount: mountLoginRenewal };
})();
