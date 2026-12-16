/* Cloudflare-authenticated device pairing UI (§3.14.2).
 * Supports Request (any door) -> Cloudflare-admitted typed-code Approve (door 1 ONLY, zero pending picker)
 * -> Finish (carries this device's own one-time code once) -> Revoke (Dan door 1 or 2).
 */
(() => {
  'use strict';

  const ERROR_LABELS = Object.freeze({
    dan_door_required: 'Dan door required (pair this device or sign in via Cloudflare Access).',
    cloudflare_access_required: 'Cloudflare Access door required to approve a pairing code.',
    pairing_code_unknown: 'Pairing code unknown.',
    pairing_not_pending: 'Pairing code is no longer pending approval.',
    pairing_request_mismatch: 'Pairing code does not match an active request.',
    pairing_not_approved: 'Pairing has not been approved via Cloudflare Access yet.',
    pairing_already_issued: 'Pairing credential was already issued once; request a new pairing if the reply was lost and revoke the unused credential.',
    pairing_revoked: 'Pairing credential has been revoked.',
  });

  function describePairingError(status, data, fallback) {
    const code = String(data?.error || data?.code || '').trim();
    const detail = code && ERROR_LABELS[code] ? `${ERROR_LABELS[code]} (${code})` : (code || fallback || `HTTP ${status}`);
    return status ? `${detail} [HTTP ${status}]` : detail;
  }

  async function postJson(fetchImpl, path, body) {
    let resp;
    try {
      resp = await fetchImpl(path, {
        method: 'POST',
        credentials: 'same-origin',
        cache: 'no-store',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
    } catch (err) {
      const e = new Error('Network error: ' + (err?.message || String(err)));
      e.status = 0;
      throw e;
    }
    const data = await resp.json().catch(() => ({ ok: false, error: `HTTP ${resp.status}` }));
    if (!resp.ok || data.ok === false) {
      const e = new Error(describePairingError(resp.status, data, `HTTP ${resp.status}`));
      e.status = resp.status;
      e.code = data?.error || data?.code || null;
      e.data = data;
      throw e;
    }
    return data;
  }

  function defaultDeviceLabel() {
    if (typeof navigator === 'undefined') return 'Browser device';
    const ua = String(navigator.userAgent || '');
    if (/iPhone/i.test(ua)) return 'iPhone browser';
    if (/iPad/i.test(ua)) return 'iPad browser';
    if (/Android/i.test(ua)) return 'Android browser';
    return 'Desktop browser';
  }

  function makeStatus(doc) {
    const el = doc.createElement('div');
    el.className = 'opc-pair-status';
    el.setAttribute('role', 'status');
    el.hidden = true;
    return {
      el,
      set(text, level = 'info') {
        if (!text) {
          el.hidden = true;
          el.textContent = '';
          el.removeAttribute('data-level');
          return;
        }
        el.hidden = false;
        el.dataset.level = level;
        el.textContent = text;
      },
    };
  }

  // @beacon[
  //   id=opc-pane@mountPairing,
  //   slice_labels=opc-pane,opc-app-surface,
  //   kind=ast,
  //   comment=Mounts the Destination 2 device-pairing UI: Request -> Cloudflare-admitted typed-code Approve (strictly zero pending-request picker list) -> Finish (one-time code issuing HttpOnly SameSite=Strict cookie) -> Revoke, surfacing every door and pairing error code visibly with zero retries or timers.,
  // ]
  function mountPairing(hostEl, options = {}) {
    if (!hostEl) throw new Error('mountPairing requires a host element');
    const doc = hostEl.ownerDocument || document;
    const fetchImpl = options.fetchImpl || ((...args) => globalThis.fetch(...args));
    const mode = options.mode === 'approve' ? 'approve' : options.mode === 'all' ? 'all' : 'device';

    const shell = doc.createElement('div');
    shell.className = 'opc-pair-shell';

    let activeRequest = null;

    function buildDeviceSections() {
      const reqCard = doc.createElement('section');
      reqCard.className = 'opc-pair-card';
      reqCard.dataset.section = 'request';

      const reqTitle = doc.createElement('h2');
      reqTitle.textContent = '1. Request pairing on this device';
      const reqNote = doc.createElement('p');
      reqNote.className = 'opc-pair-note';
      reqNote.textContent = 'Creates a one-time code for this device. Approve it from a Cloudflare Access session, then press Finish here once.';

      const reqForm = doc.createElement('form');
      reqForm.className = 'opc-pair-row';
      const labelIn = doc.createElement('input');
      labelIn.type = 'text';
      labelIn.className = 'opc-pair-input';
      labelIn.name = 'deviceLabel';
      labelIn.placeholder = 'Device label (e.g. Desktop Chrome, iPhone)';
      labelIn.value = options.deviceLabel || defaultDeviceLabel();
      labelIn.autocomplete = 'off';
      const reqBtn = doc.createElement('button');
      reqBtn.type = 'submit';
      reqBtn.className = 'opc-pair-btn opc-pair-btn-primary';
      reqBtn.textContent = 'Request code';
      reqForm.append(labelIn, reqBtn);

      const codeBox = doc.createElement('div');
      codeBox.className = 'opc-pair-code';
      codeBox.hidden = true;
      const reqIdNote = doc.createElement('p');
      reqIdNote.className = 'opc-pair-note';
      reqIdNote.hidden = true;
      const reqStatus = makeStatus(doc);

      reqCard.append(reqTitle, reqNote, reqForm, codeBox, reqIdNote, reqStatus.el);

      const finCard = doc.createElement('section');
      finCard.className = 'opc-pair-card';
      finCard.dataset.section = 'finish';

      const finTitle = doc.createElement('h2');
      finTitle.textContent = '2. Finish pairing (after Cloudflare approval)';
      const finNote = doc.createElement('p');
      finNote.className = 'opc-pair-note';
      finNote.textContent = 'Issues this device\'s HttpOnly cookie once. If the reply is lost, request a new code and revoke the unused credential.';

      const finForm = doc.createElement('form');
      finForm.className = 'opc-pair-row';
      const finCodeIn = doc.createElement('input');
      finCodeIn.type = 'text';
      finCodeIn.className = 'opc-pair-input';
      finCodeIn.name = 'code';
      finCodeIn.placeholder = 'One-time pairing code';
      finCodeIn.autocomplete = 'off';
      finCodeIn.spellcheck = false;
      const finBtn = doc.createElement('button');
      finBtn.type = 'submit';
      finBtn.className = 'opc-pair-btn opc-pair-btn-primary';
      finBtn.textContent = 'Finish pairing';
      finForm.append(finCodeIn, finBtn);

      const finStatus = makeStatus(doc);
      finCard.append(finTitle, finNote, finForm, finStatus.el);

      reqForm.addEventListener('submit', async ev => {
        ev.preventDefault();
        const deviceLabel = (labelIn.value || '').trim() || defaultDeviceLabel();
        reqStatus.set('Requesting pairing code…');
        try {
          const data = await postJson(fetchImpl, '/api/pairing/request', { deviceLabel });
          const code = String(data.code || '').trim();
          const id = String(data.id || '').trim();
          if (!code) throw new Error('Server response missing pairing code.');
          activeRequest = { id, code, deviceLabel };
          codeBox.textContent = code;
          codeBox.hidden = false;
          reqIdNote.textContent = id ? `Pairing ID: ${id} · Type this code on the Cloudflare-admitted Approve page.` : 'Type this code on the Cloudflare-admitted Approve page.';
          reqIdNote.hidden = false;
          finCodeIn.value = code;
          reqStatus.set('One-time code ready. Approve it in Cloudflare Access, then press Finish pairing.', 'ok');
        } catch (err) {
          reqStatus.set(err?.message || String(err), 'error');
        }
      });

      finForm.addEventListener('submit', async ev => {
        ev.preventDefault();
        const code = (finCodeIn.value || activeRequest?.code || '').trim();
        if (!code) {
          finStatus.set('Enter or request a pairing code first.', 'error');
          return;
        }
        finStatus.set('Finishing pairing…');
        try {
          const data = await postJson(fetchImpl, '/api/pairing/finish', { code });
          const credId = data.credential_id || data.credentialId || data.id || 'paired';
          finStatus.set(`Paired successfully (${credId}). HttpOnly device cookie set.`, 'ok');
          options.onPaired?.(data);
        } catch (err) {
          finStatus.set(err?.message || String(err), 'error');
        }
      });

      const revCard = doc.createElement('section');
      revCard.className = 'opc-pair-card';
      revCard.dataset.section = 'revoke';

      const revTitle = doc.createElement('h2');
      revTitle.textContent = '3. Revoke a pairing';
      const revNote = doc.createElement('p');
      revNote.className = 'opc-pair-note';
      revNote.textContent = 'Immediately revokes an approved or issued device credential (requires a Dan door).';

      const revForm = doc.createElement('form');
      revForm.className = 'opc-pair-row';
      const revIdIn = doc.createElement('input');
      revIdIn.type = 'text';
      revIdIn.className = 'opc-pair-input';
      revIdIn.name = 'id';
      revIdIn.placeholder = 'Pairing ID to revoke';
      revIdIn.autocomplete = 'off';
      revIdIn.spellcheck = false;
      const revBtn = doc.createElement('button');
      revBtn.type = 'submit';
      revBtn.className = 'opc-pair-btn';
      revBtn.textContent = 'Revoke';
      revForm.append(revIdIn, revBtn);

      const revStatus = makeStatus(doc);
      revCard.append(revTitle, revNote, revForm, revStatus.el);

      revForm.addEventListener('submit', async ev => {
        ev.preventDefault();
        const id = (revIdIn.value || '').trim();
        if (!id) {
          revStatus.set('Enter a pairing ID to revoke.', 'error');
          return;
        }
        revStatus.set('Revoking pairing…');
        try {
          const data = await postJson(fetchImpl, '/api/pairing/revoke', { id });
          const changed = data.changed === false ? 'Already revoked.' : `Pairing ${id} revoked.`;
          revStatus.set(changed, 'ok');
          options.onRevoked?.(data);
        } catch (err) {
          revStatus.set(err?.message || String(err), 'error');
        }
      });

      return [reqCard, finCard, revCard];
    }

    function buildApproveSection() {
      // Strictly typed-code approval only: NEVER fetches or lists pending ('requested') pairings (Desk D-447).
      const appCard = doc.createElement('section');
      appCard.className = 'opc-pair-card';
      appCard.dataset.section = 'approve';

      const appTitle = doc.createElement('h2');
      appTitle.textContent = 'Approve a device pairing code (Cloudflare Access only)';
      const appNote = doc.createElement('p');
      appNote.className = 'opc-pair-note';
      appNote.textContent = 'Type the one-time code displayed on the device you want to pair. No pending-request list is shown or fetched.';

      const appForm = doc.createElement('form');
      appForm.className = 'opc-pair-row';
      const codeIn = doc.createElement('input');
      codeIn.type = 'text';
      codeIn.className = 'opc-pair-input';
      codeIn.name = 'code';
      codeIn.placeholder = 'Type code from device';
      codeIn.autocomplete = 'off';
      codeIn.spellcheck = false;
      const appBtn = doc.createElement('button');
      appBtn.type = 'submit';
      appBtn.className = 'opc-pair-btn opc-pair-btn-primary';
      appBtn.textContent = 'Approve code';
      appForm.append(codeIn, appBtn);

      const appStatus = makeStatus(doc);
      appCard.append(appTitle, appNote, appForm, appStatus.el);

      appForm.addEventListener('submit', async ev => {
        ev.preventDefault();
        const code = (codeIn.value || '').trim();
        if (!code) {
          appStatus.set('Type the one-time code shown on the device.', 'error');
          return;
        }
        appStatus.set('Approving pairing code…');
        try {
          const data = await postJson(fetchImpl, '/api/pairing/approve', { code });
          const label = data.device_label || data.deviceLabel || data.id || 'device';
          appStatus.set(`Approved pairing for ${label}. Return to that device and press Finish pairing.`, 'ok');
          codeIn.value = '';
          options.onApproved?.(data);
        } catch (err) {
          appStatus.set(err?.message || String(err), 'error');
        }
      });

      return appCard;
    }

    if (mode === 'approve') {
      shell.append(buildApproveSection());
    } else if (mode === 'all') {
      shell.append(...buildDeviceSections(), buildApproveSection());
    } else {
      shell.append(...buildDeviceSections());
    }

    hostEl.replaceChildren(shell);
    return {
      root: shell,
      getActiveRequest: () => activeRequest,
    };
  }

  function openPairingModal(options = {}) {
    const doc = options.doc || document;
    let backdrop = doc.getElementById('opc-pairing-modal-backdrop');
    if (!backdrop) {
      backdrop = doc.createElement('div');
      backdrop.id = 'opc-pairing-modal-backdrop';
      backdrop.className = 'opc-pair-modal-backdrop';
      backdrop.hidden = true;

      const modal = doc.createElement('div');
      modal.className = 'opc-pair-modal';
      modal.setAttribute('role', 'dialog');
      modal.setAttribute('aria-label', 'Device pairing');

      const head = doc.createElement('div');
      head.className = 'opc-pair-modal-head';
      const title = doc.createElement('strong');
      title.textContent = 'Device Pairing';
      const closeBtn = doc.createElement('button');
      closeBtn.type = 'button';
      closeBtn.className = 'opc-pair-btn';
      closeBtn.textContent = 'Close';
      closeBtn.onclick = () => { backdrop.hidden = true; };
      head.append(title, closeBtn);

      const body = doc.createElement('div');
      body.id = 'opc-pairing-modal-body';
      modal.append(head, body);
      backdrop.append(modal);
      backdrop.addEventListener('click', ev => {
        if (ev.target === backdrop) backdrop.hidden = true;
      });
      doc.body.append(backdrop);
    }
    const body = backdrop.querySelector('#opc-pairing-modal-body');
    mountPairing(body, { mode: 'all', ...options });
    backdrop.hidden = false;
    return backdrop;
  }

  globalThis.opcPairing = Object.freeze({
    mountPairing,
    openPairingModal,
    describePairingError,
    ERROR_LABELS,
  });
})();
