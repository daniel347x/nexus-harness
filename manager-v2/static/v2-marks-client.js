/* Manager App v2 shared in-memory browser client over /api/v2/{marks,rounds,managers,notes,decisions}.
 * Loaded directly by desktop sessions.html, /v2/ index.html, and phone /m.
 * Replaces cross-iframe postMessage sync between conversation and rounds with direct in-memory subscribers.
 */
(() => {
  'use strict';

  const UUID_RE = /[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/i;
  const NOTE_PARTS_HDR_RE = /^<!--\s*app-note-parts:v1\b[^>]*-->\r?\n?/;
  const UNAVAIL_MSG = 'Manager App V2 unavailable (restarting?) — retrying…';

  function extractId(raw) {
    const text = String(raw || '').trim();
    if (!text) return null;
    for (const re of [
      /\b(cc-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\b/i,
      /\b(agy-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\b/i,
      /\b(ses_[A-Za-z0-9]{8,64})\b/,
      /\b(agy-native:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\b/i,
    ]) {
      const m = re.exec(text);
      // Syntax-only casing normalization: OpenCode ses_ ids are case-sensitive; hex ids lowercase.
      if (m) return /^ses_/.test(m[1]) ? m[1] : m[1].toLowerCase();
    }
    const bare = UUID_RE.exec(text);
    return bare ? bare[0].toLowerCase() : null;
  }

  function stripNoteHeader(raw) {
    return typeof raw === 'string' ? raw.replace(NOTE_PARTS_HDR_RE, '') : '';
  }

  function noteFirstLine(raw) {
    const clean = stripNoteHeader(raw).trim();
    if (!clean) return '';
    const line = clean.split(/\r?\n/).find(l => l.trim()) || clean;
    return line.replace(/^#+\s*/, '').replace(/\*\*/g, '').trim();
  }

  // Opening summary up to the first horizontal rule / section break (matches seen-latest.js noteSummary).
  function noteSummary(raw) {
    const clean = stripNoteHeader(raw).trim();
    if (!clean) return '';
    const idx = clean.search(/\n\s*(?:---+|\*\*\*+|___+|#{1,6}\s+)/);
    return idx > 0 ? clean.slice(0, idx).trim() : clean;
  }

  function deskMessageEntries(source) {
    if (typeof source !== 'string' || !source) return [];
    if (typeof globalThis.opcMessageMarkdown?.deskMessageEntries === 'function') {
      return globalThis.opcMessageMarkdown.deskMessageEntries(source);
    }
    // Pure stamp parser fallback when message-markdown.js is not loaded.
    const entries = [];
    const seen = new Set();
    const add = (id, body, fallback = {}) => {
      if (seen.has(id)) return;
      seen.add(id);
      const field = name => new RegExp('^' + name + ': ([^\\r\\n]*)', 'm').exec(body)?.[1]?.trim() || '';
      const entry = {
        id,
        title: field('Title'),
        program: field('Program'),
        outcome: field('Outcome') || fallback.outcome || '',
        state: field('State') || fallback.state || '',
        legacy: !field('Title'),
      };
      const attention = /^(\d+)/.exec(field('Attention'));
      if (attention) entry.attention = Number(attention[1]);
      entries.push(entry);
    };
    const stamps = /\[desk:(DR-\d{8}-\d+)\]([\s\S]*?)(?:\[\/desk:\1\]|(?=\[desk:DR-\d{8}-\d+\])|$)/g;
    for (const match of source.matchAll(stamps)) {
      const outcome = /Passed up to the Manager/.test(match[2]) ? 'to-manager'
        : /Decided by the Desk/.test(match[2]) ? 'decided'
        : /Going ahead/.test(match[2]) ? 'going-ahead' : '';
      add(match[1], match[2], { outcome });
    }
    if (!entries.length && /^\s*Desk-\d+ writes:/.test(source) && /🃏 From Desk-\d+, batch B\d+/.test(source)) {
      let outcome = '';
      for (const line of source.split('\n')) {
        if (/^For Dan to decide/.test(line)) outcome = 'to-dan';
        if (/^Done by the Desk; Dan should see/.test(line)) outcome = '';
        const row = /^· (DR-\d{8}-\d+) · (\[ap:[A-Za-z0-9]+\]|none)\s/.exec(line);
        if (row) add(row[1], '', { outcome, state: outcome === 'to-dan' ? 'active' : '' });
      }
    }
    return entries;
  }

  function parseManagerNumber(text) {
    const raw = String(text || '');
    const m = /(?:Manager-Session-|^)(\d+)(?:-([a-z]))?/i.exec(raw);
    if (!m) return null;
    const num = Number(m[1]);
    if (!Number.isFinite(num)) return null;
    const sub = m[2] ? m[2].toLowerCase().charCodeAt(0) - 96 : 0;
    return { num, sub };
  }

  function fmtTok(n) {
    const v = Number(n);
    if (!Number.isFinite(v) || v < 0) return '';
    if (v >= 1000000) return (Math.round(v / 100000) / 10) + 'M';
    if (v >= 1000) return Math.round(v / 1000) + 'K';
    return String(Math.round(v));
  }

  function fmtBytes(n) {
    const v = Number(n || 0);
    if (v < 1024) return v + ' B';
    if (v < 1024 * 1024) return (v / 1024).toFixed(1) + ' KB';
    return (v / (1024 * 1024)).toFixed(2) + ' MB';
  }

  function fmtRelTime(ms) {
    if (!ms) return '';
    const diff = Math.max(0, Math.floor((Date.now() - ms) / 1000));
    if (diff < 60) return diff + 's';
    if (diff < 3600) return Math.floor(diff / 60) + 'm';
    if (diff < 86400) return Math.floor(diff / 3600) + 'h';
    return Math.floor(diff / 86400) + 'd';
  }

  function fmtClock(ms) {
    if (!ms) return '';
    try {
      return new Date(ms).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
    } catch (_) {
      return '';
    }
  }

  function fmtMeasuredAt(val) {
    if (typeof val !== 'number' || !Number.isFinite(val) || val <= 0) return '';
    const ms = val < 1e11 ? val * 1000 : val;
    try {
      const d = new Date(ms);
      return `${d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })} (${d.toISOString()})`;
    } catch (_) {
      return '';
    }
  }

  function runtimeBadge(doc, runtime) {
    const span = doc.createElement('span');
    const rt = runtime || 'claude';
    span.className = 'v2-badge v2-badge-' + rt;
    span.textContent = rt === 'antigravity' ? 'Neon' : rt === 'opencode' ? 'OC' : 'Claude';
    return span;
  }

  function formatModelLabel(model, engineOrRuntime) {
    const text = String(model || '').trim();
    if (!text) return '';
    const eng = String(engineOrRuntime || '').toLowerCase();
    if ((eng === 'antigravity' || eng === 'neon') && !/confirmed at setup/i.test(text)) {
      return `${text} (confirmed at setup)`;
    }
    return text;
  }

  function renderTagPills(doc, container, tagIds, tagDefsById) {
    if (!container) return;
    container.replaceChildren();
    for (const tid of (tagIds || [])) {
      const def = tagDefsById.get(tid);
      if (!def) continue;
      const pill = doc.createElement('span');
      pill.className = `v2-tag-pill v2-tag-${def.color || 'gray'}`;
      pill.textContent = def.name;
      pill.title = `Tag: ${def.name}`;
      container.append(pill);
    }
  }

  function isUnavailableStatus(status) {
    return status === 502 || status === 503 || status === 504;
  }

  // @beacon[
  //   id=opc-v2@createMarksClient,
  //   slice_labels=opc-v2,opc-v2-conversation,opc-v2-rounds,opc-marks,
  //   kind=ast,
  //   comment=Single in-memory browser client over /api/v2/{marks,rounds,managers,notes,decisions} reading fresh per request with zero client-side caches, subscriber fan-out, loud error propagation, Neon confirmed-at-setup model labelling, shared floating tag-picker popover with Escape focus return to its opener, shared standalone inline note editor, and HTTP 503 availability tracking.,
  // ]
  function createMarksClient({ baseUrl = '', fetchImpl = null, doc = typeof document !== 'undefined' ? document : null, onExternalNotify = null } = {}) {
    const doFetch = fetchImpl || ((...args) => globalThis.fetch(...args));
    const url = path => (baseUrl ? baseUrl.replace(/\/$/, '') : '') + path;

    let tagDefs = [];
    let tagDefsById = new Map();
    let roundReadsSince = null;
    let recentManagers = [];
    let unavailable = false;
    let unavailableMessage = '';
    const sessionMarksBySid = new Map();
    const turnMarksBySid = new Map();
    const listeners = new Set();

    let popoverEl = null;
    let popoverTarget = null;
    let popoverDocListenersWired = false;

    function emit(event) {
      for (const fn of [...listeners]) {
        try { fn(event); } catch (_) {}
      }
    }

    function setAvailability(down, msg = UNAVAIL_MSG) {
      const next = !!down;
      const nextMsg = next ? (msg || UNAVAIL_MSG) : '';
      if (unavailable !== next || unavailableMessage !== nextMsg) {
        unavailable = next;
        unavailableMessage = nextMsg;
        emit({ type: 'availability', unavailable, message: unavailableMessage });
      }
    }

    function setTagDefs(defs) {
      if (!Array.isArray(defs)) return;
      tagDefs = defs;
      tagDefsById = new Map(defs.map(d => [d.tag_id, d]));
    }

    function applySessionMarks(data) {
      if (!data || !data.ok || !data.session_id) return;
      if (Array.isArray(data.tag_defs)) setTagDefs(data.tag_defs);
      if (typeof data.round_reads_since === 'number') roundReadsSince = data.round_reads_since;
      else if (data.round_reads_since === null) roundReadsSince = null;
      sessionMarksBySid.set(data.session_id, data.session || { starred: false, pinned: false, name: null, manager_session: null, tags: [] });
      turnMarksBySid.set(data.session_id, data.turns || {});
      emit({ type: 'session_marks', sessionId: data.session_id, data });
    }

    async function fetchJson(path, options = {}) {
      let resp;
      try {
        resp = await doFetch(url(path), { cache: 'no-store', ...options });
      } catch (err) {
        setAvailability(true, UNAVAIL_MSG);
        const e = new Error(UNAVAIL_MSG);
        e.unavailable = true;
        e.received = false;
        e.status = 0;
        e.cause = err;
        throw e;
      }
      if (isUnavailableStatus(resp.status)) {
        setAvailability(true, UNAVAIL_MSG);
        const e = new Error(UNAVAIL_MSG);
        e.status = resp.status;
        e.unavailable = true;
        e.received = false;
        throw e;
      }
      setAvailability(false);
      const data = await resp.json().catch(() => ({ ok: false, error: `HTTP ${resp.status}` }));
      if (!resp.ok || data.ok === false) {
        const e = new Error(data.error || `HTTP ${resp.status}`);
        e.status = resp.status;
        e.received = true;
        e.data = data;
        throw e;
      }
      return data;
    }

    async function fetchSessionMarks(sid) {
      if (!sid) return null;
      const data = await fetchJson(`/api/v2/marks?session=${encodeURIComponent(sid)}`);
      applySessionMarks(data);
      return data;
    }

    async function fetchGlobalMarks() {
      const data = await fetchJson('/api/v2/marks');
      if (Array.isArray(data.tag_defs)) setTagDefs(data.tag_defs);
      if (typeof data.round_reads_since === 'number') roundReadsSince = data.round_reads_since;
      if (data.sessions && typeof data.sessions === 'object') {
        for (const [sid, sm] of Object.entries(data.sessions)) {
          sessionMarksBySid.set(sid, sm);
        }
      }
      emit({ type: 'global_marks', data });
      return data;
    }

    async function fetchManagers() {
      const data = await fetchJson('/api/v2/managers');
      if (Array.isArray(data.managers)) {
        recentManagers = data.managers;
        emit({ type: 'managers', managers: recentManagers, data });
      }
      return data;
    }

    async function fetchRounds(scope, sessionId) {
      const qs = new URLSearchParams({ scope: scope === 'all' ? 'all' : 'conversation' });
      if (scope !== 'all' && sessionId) qs.set('session', sessionId);
      const data = await fetchJson(`/api/v2/rounds?${qs}`);
      if (Array.isArray(data.tag_defs)) setTagDefs(data.tag_defs);
      if (typeof data.round_reads_since === 'number') roundReadsSince = data.round_reads_since;
      return data;
    }

    async function fetchNote(subjectKind, subjectId) {
      const encodedId = String(subjectId || '').split('/').map(encodeURIComponent).join('/');
      return fetchJson(`/api/v2/notes/${encodeURIComponent(subjectKind)}/${encodedId}?include_captured=1&include_parts=1`);
    }

    async function fetchDecision(rulingId) {
      const clean = String(rulingId || '').trim().toUpperCase();
      return fetchJson(`/api/v2/decisions/${encodeURIComponent(clean)}`);
    }

    async function postMark(payload) {
      if (unavailable) {
        const e = new Error('Manager App V2 unavailable — retry once reconnected');
        e.unavailable = true;
        e.received = false;
        e.status = 0;
        throw e;
      }
      const data = await fetchJson('/api/v2/marks', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      if (data.session_marks) {
        applySessionMarks(data.session_marks);
      }
      if (data.marks) {
        if (Array.isArray(data.marks.tag_defs)) setTagDefs(data.marks.tag_defs);
        if (typeof data.marks.round_reads_since === 'number') roundReadsSince = data.marks.round_reads_since;
        if (data.marks.sessions && typeof data.marks.sessions === 'object') {
          for (const [sid, sm] of Object.entries(data.marks.sessions)) {
            sessionMarksBySid.set(sid, sm);
          }
        }
      }
      let sid = data.session || (data.session_marks && data.session_marks.session_id) || null;
      if (!sid && typeof payload?.subject === 'string' && payload.subject.startsWith('turn:')) {
        sid = payload.subject.slice('turn:'.length).split('@')[0] || null;
      } else if (!sid && typeof payload?.subject === 'string' && payload.subject.startsWith('session:')) {
        sid = payload.subject.slice('session:'.length) || null;
      }
      emit({ type: 'marks', payload, result: data, sessionId: sid });
      if (typeof onExternalNotify === 'function') {
        try { onExternalNotify({ type: 'marks', payload, result: data, sessionId: sid }); } catch (_) {}
      }
      if (payload && payload.kind === 'name') {
        void fetchManagers().catch(err => {
          emit({
            type: 'managers_error',
            error: err,
            message: 'Managers refresh failed: ' + (err?.message || String(err)),
          });
        });
      }
      return data;
    }

    function ensureTagPopover() {
      if (!doc || !doc.body) return null;
      if (popoverEl && popoverEl.isConnected) return popoverEl;
      const pop = doc.createElement('div');
      pop.className = 'v2-mount v2-tag-popover';
      pop.setAttribute('role', 'dialog');
      pop.setAttribute('aria-label', 'Tags');
      pop.hidden = true;

      const head = doc.createElement('div');
      head.className = 'v2-tag-pop-head';
      const title = doc.createElement('span');
      title.className = 'v2-tag-pop-title';
      title.textContent = 'Tags';
      const closeBtn = doc.createElement('button');
      closeBtn.type = 'button';
      closeBtn.className = 'v2-mini';
      closeBtn.title = 'Close';
      closeBtn.textContent = '✕';
      closeBtn.onclick = () => closeTagPopover();
      head.append(title, closeBtn);

      const list = doc.createElement('div');
      list.className = 'v2-tag-pop-list';

      const form = doc.createElement('form');
      form.className = 'v2-tag-create-form';
      const inp = doc.createElement('input');
      inp.type = 'text';
      inp.maxLength = 40;
      inp.placeholder = 'New tag…';
      inp.autocomplete = 'off';
      const sel = doc.createElement('select');
      sel.setAttribute('aria-label', 'Tag color');
      for (const c of ['blue', 'red', 'orange', 'amber', 'green', 'teal', 'cyan', 'purple', 'pink', 'gray']) {
        const opt = doc.createElement('option');
        opt.value = c;
        opt.textContent = c;
        sel.append(opt);
      }
      const addBtn = doc.createElement('button');
      addBtn.type = 'submit';
      addBtn.className = 'v2-mini';
      addBtn.textContent = 'Add';
      form.append(inp, sel, addBtn);
      form.onsubmit = async e => {
        e.preventDefault();
        const name = (inp.value || '').trim();
        if (!name || !popoverTarget) return;
        const target = popoverTarget;
        try {
          const created = await postMark({ action: 'create_tag', name, color: sel.value || 'gray' });
          inp.value = '';
          const newId = created.tag_def && created.tag_def.tag_id;
          if (target.subject && newId) {
            await postMark({ subject: target.subject, kind: 'tag', action: 'set', value: newId, ...(target.capture ? { capture: target.capture } : {}) });
          }
          renderTagPopoverList();
          target.onChanged?.();
        } catch (err) {
          target.onError?.(err);
        }
      };

      pop.append(head, list, form);
      doc.body.append(pop);
      popoverEl = pop;
      if (!popoverDocListenersWired) {
        popoverDocListenersWired = true;
        doc.addEventListener('click', e => {
          if (popoverEl && !popoverEl.hidden && !popoverEl.contains(e.target)) {
            closeTagPopover();
          }
        });
        doc.addEventListener('keydown', e => {
          if (e.key === 'Escape' && popoverEl && !popoverEl.hidden) {
            const anchorEl = popoverTarget?.anchorEl;
            closeTagPopover();
            anchorEl?.focus({ preventScroll: true });
          }
        });
      }
      return popoverEl;
    }

    function renderTagPopoverList() {
      if (!popoverEl || !popoverTarget) return;
      const list = popoverEl.querySelector('.v2-tag-pop-list');
      if (!list) return;
      const assigned = new Set((popoverTarget.getTags && popoverTarget.getTags()) || []);
      list.replaceChildren();
      if (!tagDefs.length) {
        const empty = doc.createElement('div');
        empty.className = 'v2-dim';
        empty.textContent = 'No shared tags yet — add one below.';
        list.append(empty);
        return;
      }
      for (const def of tagDefs) {
        const btn = doc.createElement('button');
        btn.type = 'button';
        const isOn = assigned.has(def.tag_id);
        btn.className = 'v2-tag-pop-row' + (isOn ? ' assigned' : '');
        const chk = doc.createElement('span');
        chk.className = 'v2-tag-pop-check';
        chk.textContent = isOn ? '✓' : '';
        const pill = doc.createElement('span');
        pill.className = `v2-tag-pill v2-tag-${def.color || 'gray'}`;
        pill.textContent = def.name;
        btn.append(chk, pill);
        btn.onclick = async e => {
          e.stopPropagation();
          const target = popoverTarget;
          if (!target || !target.subject) return;
          try {
            await postMark({
              subject: target.subject,
              kind: 'tag',
              action: isOn ? 'clear' : 'set',
              value: def.tag_id,
              ...(!isOn && target.capture ? { capture: target.capture } : {}),
            });
            renderTagPopoverList();
            target.onChanged?.();
          } catch (err) {
            target.onError?.(err);
          }
        };
        list.append(btn);
      }
    }

    function openTagPopover(anchorEl, subject, label, opts = {}) {
      const pop = ensureTagPopover();
      if (!pop || !anchorEl) return;
      if (!pop.hidden && popoverTarget && popoverTarget.subject === subject) {
        closeTagPopover();
        return;
      }
      popoverTarget = { subject, anchorEl, ...opts };
      const titleEl = pop.querySelector('.v2-tag-pop-title');
      if (titleEl) titleEl.textContent = label || 'Tags';
      renderTagPopoverList();
      pop.hidden = false;
      const rect = anchorEl.getBoundingClientRect();
      const popW = pop.offsetWidth || 248;
      const popH = pop.offsetHeight || 220;
      const win = doc.defaultView || globalThis;
      const left = Math.min((win.innerWidth || 800) - popW - 8, Math.max(8, rect.left));
      let top = rect.bottom + 4;
      if (top + popH > (win.innerHeight || 600) - 8) {
        top = Math.max(8, rect.top - popH - 4);
      }
      pop.style.left = left + 'px';
      pop.style.top = top + 'px';
    }

    function closeTagPopover() {
      if (popoverEl) popoverEl.hidden = true;
      popoverTarget = null;
    }

    function notify(event) {
      emit(event || { type: 'marks' });
    }

    return {
      fetchJson,
      fetchSessionMarks,
      fetchGlobalMarks,
      fetchManagers,
      fetchRounds,
      fetchNote,
      fetchDecision,
      postMark,
      applySessionMarks,
      setTagDefs,
      setAvailability,
      getTagDefs: () => tagDefs,
      getTagDefsMap: () => tagDefsById,
      getTagDef: id => tagDefsById.get(id) || null,
      getRoundReadsSince: () => roundReadsSince,
      setRoundReadsSince: val => { roundReadsSince = val; },
      getSessionMarks: sid => (sid && sessionMarksBySid.get(sid)) || { starred: false, pinned: false, name: null, manager_session: null, tags: [] },
      getTurnMarks: sid => (sid && turnMarksBySid.get(sid)) || {},
      getManagers: () => recentManagers,
      isUnavailable: () => unavailable,
      getUnavailableMessage: () => unavailableMessage,
      openTagPopover,
      closeTagPopover,
      refreshTagPopover: () => { if (popoverEl && !popoverEl.hidden) renderTagPopoverList(); },
      notify,
      subscribe(fn) {
        if (typeof fn !== 'function') return () => {};
        listeners.add(fn);
        return () => listeners.delete(fn);
      },
    };
  }

  function openInlineNoteEditor({
    doc,
    containerEl,
    marksClient,
    subject,
    existingNote = '',
    onError = null,
    onNotice = null,
    onClose = null,
  } = {}) {
    if (!doc || !containerEl || !marksClient || !subject) return null;
    const existing = containerEl.querySelector?.('.v2-round-note-editor');
    if (existing) {
      existing.remove();
      onClose?.();
      return null;
    }
    const base = String(existingNote ?? '');
    const mkOpId = () => (globalThis.crypto?.randomUUID?.() || (`v2note-${Date.now()}-${Math.random().toString(36).slice(2)}`));
    let opId = mkOpId();
    let attempted = false;

    const ed = doc.createElement('div');
    ed.className = 'v2-round-note-editor';
    const ta = doc.createElement('textarea');
    ta.value = base;
    ta.placeholder = 'Add a Markdown note on this turn…';
    const acts = doc.createElement('div');
    acts.className = 'v2-round-note-editor-actions';

    const closeEditor = () => {
      ed.remove();
      onClose?.();
    };

    const submitNote = async (value, btn, label) => {
      btn.disabled = true;
      try {
        // Always route through action:'set' with base and zero expected_version so MarkStore.put_note
        // runs C8 3-way merge, 'displaced' keep-both, and retry=true idempotency (including empty clears!).
        const res = await marksClient.postMark({
          subject,
          kind: 'note',
          action: 'set',
          value: String(value ?? ''),
          base,
          operation_id: opId,
          ...(attempted ? { retry: true } : {}),
        });
        if (res?.outcome === 'merged') {
          onNotice?.('Note merged with a concurrent edit (prior version kept in Room).');
        } else if (res?.outcome === 'displaced' || res?.kept_version_id) {
          onNotice?.('Note saved; concurrent edit kept as a version in Room.');
        }
        closeEditor();
      } catch (err) {
        btn.disabled = false;
        if (err && err.received === false) {
          attempted = true;
        } else {
          opId = mkOpId();
          attempted = false;
        }
        onError?.(err, label);
      }
    };

    const saveBtn = doc.createElement('button');
    saveBtn.type = 'button';
    saveBtn.className = 'v2-mini v2-mark-all-btn';
    saveBtn.textContent = 'Save note';
    saveBtn.onclick = e => {
      e.stopPropagation();
      void submitNote(ta.value, saveBtn, 'save');
    };

    const cancelBtn = doc.createElement('button');
    cancelBtn.type = 'button';
    cancelBtn.className = 'v2-mini';
    cancelBtn.textContent = 'Cancel';
    cancelBtn.onclick = e => {
      e.stopPropagation();
      closeEditor();
    };

    acts.append(saveBtn);
    if (base.trim()) {
      const delBtn = doc.createElement('button');
      delBtn.type = 'button';
      delBtn.className = 'v2-mini';
      delBtn.textContent = 'Delete note';
      delBtn.onclick = e => {
        e.stopPropagation();
        void submitNote('', delBtn, 'delete');
      };
      acts.append(delBtn);
    }
    acts.append(cancelBtn);
    ed.append(ta, acts);
    ed.onclick = e => e.stopPropagation();
    containerEl.append(ed);
    ta.focus?.();
    return ed;
  }

  globalThis.opcV2Marks = Object.freeze({
    createMarksClient,
    openInlineNoteEditor,
    extractId,
    stripNoteHeader,
    noteFirstLine,
    noteSummary,
    deskMessageEntries,
    parseManagerNumber,
    fmtTok,
    fmtBytes,
    fmtRelTime,
    fmtClock,
    fmtMeasuredAt,
    runtimeBadge,
    formatModelLabel,
    renderTagPills,
    UNAVAIL_MSG,
  });
})();
