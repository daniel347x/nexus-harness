/* Manager App v2 frontend — standalone or embedded (?embed=programs | ?embed=conversation). */
(() => {
  'use strict';

  const params = new URLSearchParams(location.search);
  const embedMode = params.get('embed') || ''; // '', 'programs', 'conversation'
  if (embedMode === 'programs') document.body.classList.add('embed-programs');
  if (embedMode === 'conversation') document.body.classList.add('embed-conversation');

  const $ = id => document.getElementById(id);
  const SAME_ORIGIN = location.origin;
  const UUID_RE = /[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/i;

  const state = {
    selectedId: null,
    selectedSession: null,
    rev: 0,
    lastSeq: -1,
    turnsBySeq: new Map(),
    turnDataBySeq: new Map(),
    nodesBySeq: new Map(),
    follow: true,
    thinkingAllOpen: false,
    visible: true,
    programsRev: -1,
    programsData: null,
    activeProgramHandle: null,
    programFilter: 'all', // 'all' | 'starred' | 'pinned' | 'bookmarked'
    tagDefs: [],
    tagDefsById: new Map(),
    roundReadsSince: null,
    sessionMarks: { starred: false, pinned: false, name: null, manager_session: null, tags: [] },
    marksLoadedFor: null,
    turnMarks: {}, // { [subject]: { read: true|false|null, starred: bool, tags: [tag_id] } }
    popoverTarget: null, // { subject, kindScope, anchorEl }
    marksTick: 0,
    progTimer: null,
    convTimer: null,
    convBusy: false,
    progBusy: false,
  };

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
      if (m) return m[1].startsWith('ses_') ? m[1] : m[1].toLowerCase();
    }
    const bare = UUID_RE.exec(text);
    return bare ? 'cc-' + bare[0].toLowerCase() : null;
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

  function runtimeBadge(runtime) {
    const span = document.createElement('span');
    const rt = runtime || 'claude';
    span.className = 'v2-badge v2-badge-' + rt;
    span.textContent = rt === 'antigravity' ? 'Neon' : rt === 'opencode' ? 'OC' : 'Claude';
    return span;
  }

  function postToParent(msg) {
    if (window.parent && window.parent !== window) {
      try { window.parent.postMessage({ schemaVersion: 1, ...msg }, SAME_ORIGIN); } catch (_) {}
    }
  }

  // ---------------------------------------------------------------- Marks helpers & API
  function setTagDefs(defs) {
    if (!Array.isArray(defs)) return;
    state.tagDefs = defs;
    state.tagDefsById = new Map(defs.map(d => [d.tag_id, d]));
  }

  // Matches V1 marks.js::readRule exactly: explicit mark wins; else unread iff turn_time_s >= round_reads_since.
  function isTurnRead(subject, tsMs) {
    const entry = subject ? state.turnMarks[subject] : null;
    if (entry && typeof entry.read === 'boolean') return entry.read;
    const since = state.roundReadsSince;
    const timeS = Number(tsMs) / 1000;
    return !(Number.isFinite(since) && Number.isFinite(timeS) && timeS >= since);
  }

  function isProseRound(turn) {
    return !!(turn && turn.role === 'assistant' && typeof turn.text === 'string' && turn.text.trim() && turn.subject);
  }

  function isMarkableTurn(turn) {
    return !!(turn && (turn.role === 'assistant' || turn.role === 'user') && typeof turn.text === 'string' && turn.text.trim() && turn.subject);
  }

  function renderTagPills(container, tagIds) {
    if (!container) return;
    container.replaceChildren();
    for (const tid of (tagIds || [])) {
      const def = state.tagDefsById.get(tid);
      if (!def) continue;
      const pill = document.createElement('span');
      pill.className = `v2-tag-pill v2-tag-${def.color || 'gray'}`;
      pill.textContent = def.name;
      pill.title = `Tag: ${def.name}`;
      container.append(pill);
    }
  }

  async function postMark(payload) {
    const resp = await fetch('/api/v2/marks', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      cache: 'no-store',
      body: JSON.stringify(payload),
    });
    const data = await resp.json().catch(() => ({ ok: false, error: `HTTP ${resp.status}` }));
    if (!resp.ok || !data.ok) {
      throw new Error(data.error || `HTTP ${resp.status}`);
    }
    if (data.session_marks) {
      applySessionMarksPayload(data.session_marks);
    }
    if (data.marks) {
      setTagDefs(data.marks.tag_defs || []);
      if (typeof data.marks.round_reads_since === 'number') state.roundReadsSince = data.marks.round_reads_since;
      if (state.selectedId && data.marks.sessions) {
        state.sessionMarks = data.marks.sessions[state.selectedId] || { starred: false, pinned: false, name: null, manager_session: null, tags: [] };
        paintSessionMarksHeader();
      }
      if (embedMode !== 'conversation') void pollPrograms(true);
    }
    return data;
  }

  function applySessionMarksPayload(data) {
    if (!data || !data.ok) return;
    if (data.session_id && data.session_id !== state.selectedId) return;
    setTagDefs(data.tag_defs || []);
    if (typeof data.round_reads_since === 'number') state.roundReadsSince = data.round_reads_since;
    else if (data.round_reads_since === null) state.roundReadsSince = null;
    state.sessionMarks = data.session || { starred: false, pinned: false, name: null, manager_session: null, tags: [] };
    state.marksLoadedFor = state.selectedId;
    if (state.selectedSession) {
      state.selectedSession.marks = { ...state.sessionMarks };
      state.selectedSession.display_name = (state.sessionMarks.name && state.sessionMarks.name.trim()) || state.selectedSession.title || state.selectedSession.id;
    }
    state.turnMarks = data.turns || {};
    paintSessionMarksHeader();
    paintAllTurnMarks();
    if (state.popoverTarget && !$('v2-tag-popover').hidden) renderTagPopoverList();
  }

  async function fetchSessionMarks(sid) {
    if (!sid || embedMode === 'programs') return;
    try {
      const resp = await fetch(`/api/v2/marks?session=${encodeURIComponent(sid)}`, { cache: 'no-store' });
      if (!resp.ok) return;
      const data = await resp.json();
      if (sid === state.selectedId) applySessionMarksPayload(data);
    } catch (_) {}
  }

  function currentTagsForSubject(subject) {
    if (!subject) return [];
    if (subject.startsWith('turn:')) {
      return (state.turnMarks[subject] && state.turnMarks[subject].tags) || [];
    }
    if (subject.startsWith('program:') && state.programsData) {
      const handle = subject.slice('program:'.length);
      const prog = (state.programsData.programs || []).find(p => p.handle === handle);
      return (prog && prog.marks && prog.marks.tags) || [];
    }
    if (subject.startsWith('session:')) {
      const sid = subject.slice('session:'.length);
      if (sid === state.selectedId && state.sessionMarks) return state.sessionMarks.tags || [];
      if (state.programsData) {
        for (const p of (state.programsData.programs || [])) {
          const hit = (p.sessions || []).find(s => s.id === sid);
          if (hit && hit.marks) return hit.marks.tags || [];
        }
        const rec = (state.programsData.recent || []).find(s => s.id === sid);
        if (rec && rec.marks) return rec.marks.tags || [];
      }
    }
    return [];
  }

  function renderTagPopoverList() {
    const list = $('v2-tag-pop-list');
    if (!list || !state.popoverTarget) return;
    const assigned = new Set(currentTagsForSubject(state.popoverTarget.subject));
    list.replaceChildren();
    if (!state.tagDefs.length) {
      const empty = document.createElement('div');
      empty.className = 'v2-dim';
      empty.textContent = 'No shared tags yet — add one below.';
      list.append(empty);
      return;
    }
    for (const def of state.tagDefs) {
      const btn = document.createElement('button');
      btn.type = 'button';
      const isOn = assigned.has(def.tag_id);
      btn.className = 'v2-tag-pop-row' + (isOn ? ' assigned' : '');
      const chk = document.createElement('span');
      chk.className = 'v2-tag-pop-check';
      chk.textContent = isOn ? '✓' : '';
      const pill = document.createElement('span');
      pill.className = `v2-tag-pill v2-tag-${def.color || 'gray'}`;
      pill.textContent = def.name;
      btn.append(chk, pill);
      btn.onclick = async e => {
        e.stopPropagation();
        const subj = state.popoverTarget && state.popoverTarget.subject;
        if (!subj) return;
        try {
          await postMark({ subject: subj, kind: 'tag', action: isOn ? 'clear' : 'set', value: def.tag_id });
          renderTagPopoverList();
        } catch (err) {
          setConvStatus('Tag write failed: ' + err.message);
        }
      };
      list.append(btn);
    }
  }

  function openTagPopover(anchorEl, subject, label) {
    const pop = $('v2-tag-popover');
    if (!pop) return;
    if (!pop.hidden && state.popoverTarget && state.popoverTarget.subject === subject) {
      closeTagPopover();
      return;
    }
    state.popoverTarget = { subject, anchorEl };
    $('v2-tag-pop-title').textContent = label || 'Tags';
    renderTagPopoverList();
    pop.hidden = false;
    const rect = anchorEl.getBoundingClientRect();
    const popW = pop.offsetWidth || 240;
    const popH = pop.offsetHeight || 220;
    let left = Math.min(window.innerWidth - popW - 8, Math.max(8, rect.left));
    let top = rect.bottom + 4;
    if (top + popH > window.innerHeight - 8) {
      top = Math.max(8, rect.top - popH - 4);
    }
    pop.style.left = left + 'px';
    pop.style.top = top + 'px';
  }

  function closeTagPopover() {
    const pop = $('v2-tag-popover');
    if (pop) pop.hidden = true;
    state.popoverTarget = null;
  }

  // ---------------------------------------------------------------- Programs & Program Sessions views
  function buildSessionRow(sess) {
    const row = document.createElement('div');
    row.className = 'v2-sess-row' + (sess.id === state.selectedId ? ' selected' : '');
    row.dataset.sid = sess.id;
    row.tabIndex = 0;
    row.setAttribute('role', 'button');
    const sm = sess.marks || {};
    const displayName = sess.display_name || sm.name || sess.title || sess.id;
    row.title = `${displayName}${sess.title && sess.title !== displayName ? '\nRaw: ' + sess.title : ''}\n${sess.id}`;

    const top = document.createElement('div');
    top.className = 'v2-sess-top';
    if (sess.state === 'open' || sess.turn_live) {
      const dot = document.createElement('span');
      dot.className = 'v2-dot-open';
      dot.title = sess.turn_live ? 'Active turn right now' : 'Open session';
      top.append(dot);
    }
    top.append(runtimeBadge(sess.runtime));
    const title = document.createElement('span');
    title.className = 'v2-sess-title';
    title.textContent = displayName;
    top.append(title);

    const actions = document.createElement('span');
    actions.className = 'v2-sess-actions';

    const renameBtn = document.createElement('button');
    renameBtn.type = 'button';
    renameBtn.className = 'v2-mark-btn' + (sm.name ? ' active' : '');
    renameBtn.textContent = '✎';
    renameBtn.title = sm.name ? `Rename session (currently "${sm.name}")` : 'Set session display name';
    renameBtn.onclick = e => {
      e.stopPropagation();
      const existing = row.querySelector('.v2-row-rename');
      if (existing) { existing.remove(); return; }
      const form = document.createElement('form');
      form.className = 'v2-rename-form v2-row-rename';
      const inp = document.createElement('input');
      inp.type = 'text';
      inp.maxLength = 80;
      inp.value = sm.name || '';
      inp.placeholder = 'Session display name (empty clears)';
      const saveBtn = document.createElement('button');
      saveBtn.type = 'submit';
      saveBtn.className = 'v2-mini';
      saveBtn.textContent = 'Save';
      const cancelBtn = document.createElement('button');
      cancelBtn.type = 'button';
      cancelBtn.className = 'v2-mini';
      cancelBtn.textContent = '✕';
      cancelBtn.onclick = ev => { ev.stopPropagation(); form.remove(); };
      form.onclick = ev => ev.stopPropagation();
      form.onkeydown = ev => {
        ev.stopPropagation();
        if (ev.key === 'Escape') form.remove();
      };
      form.onsubmit = async ev => {
        ev.preventDefault();
        ev.stopPropagation();
        const next = inp.value.trim();
        try {
          await postMark({
            subject: `session:${sess.id}`,
            kind: 'name',
            action: next ? 'set' : 'clear',
            value: next || null,
          });
          form.remove();
        } catch (err) {
          const st = $('v2-programs-status');
          if (st) st.textContent = 'Rename failed: ' + err.message;
        }
      };
      form.append(inp, saveBtn, cancelBtn);
      row.append(form);
      inp.focus();
      inp.select();
    };

    const starBtn = document.createElement('button');
    starBtn.type = 'button';
    starBtn.className = 'v2-mark-btn' + (sm.starred ? ' active v2-star-on' : '');
    starBtn.textContent = sm.starred ? '★' : '☆';
    starBtn.title = sm.starred ? 'Unstar session' : 'Star session';
    starBtn.onclick = async e => {
      e.stopPropagation();
      try {
        await postMark({ subject: `session:${sess.id}`, kind: 'star', action: 'toggle' });
      } catch (_) {}
    };

    const pinBtn = document.createElement('button');
    pinBtn.type = 'button';
    pinBtn.className = 'v2-mark-btn' + (sm.pinned ? ' active' : '');
    pinBtn.textContent = '📌';
    pinBtn.title = sm.pinned ? 'Unpin session' : 'Pin session';
    pinBtn.onclick = async e => {
      e.stopPropagation();
      try {
        await postMark({ subject: `session:${sess.id}`, kind: 'showcase', action: 'toggle' });
      } catch (_) {}
    };

    const tagBtn = document.createElement('button');
    tagBtn.type = 'button';
    tagBtn.className = 'v2-mark-btn' + ((sm.tags && sm.tags.length) ? ' active' : '');
    tagBtn.textContent = '🏷';
    tagBtn.title = 'Tag session';
    tagBtn.onclick = e => {
      e.stopPropagation();
      openTagPopover(tagBtn, `session:${sess.id}`, 'Session tags');
    };

    actions.append(renameBtn, starBtn, pinBtn, tagBtn);
    top.append(actions);

    const sub = document.createElement('div');
    sub.className = 'v2-sess-sub';
    const parts = [sess.role, sess.state, sess.turn_count ? `${sess.turn_count}t` : null, fmtRelTime(sess.updated_at)].filter(Boolean);
    const metaSpan = document.createElement('span');
    metaSpan.textContent = parts.join(' · ');
    sub.append(metaSpan);
    if (sm.tags && sm.tags.length) {
      const pills = document.createElement('span');
      pills.className = 'v2-tags-inline';
      renderTagPills(pills, sm.tags);
      sub.append(pills);
    }

    row.append(top, sub);
    row.onclick = () => chooseSession(sess.id, true);
    row.onkeydown = e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); chooseSession(sess.id, true); } };
    return row;
  }

  function updateFilterButtons(programs) {
    const bar = $('v2-prog-filters');
    if (!bar) return;
    const counts = {
      all: programs.length,
      starred: programs.filter(p => p.marks && p.marks.starred).length,
      pinned: programs.filter(p => p.marks && p.marks.pinned).length,
      bookmarked: programs.filter(p => p.marks && p.marks.bookmarked).length,
    };
    const labels = {
      all: `All (${counts.all})`,
      starred: `★ ${counts.starred}`,
      pinned: `📌 ${counts.pinned}`,
      bookmarked: `🔖 ${counts.bookmarked}`,
    };
    for (const btn of bar.querySelectorAll('.v2-filter-btn')) {
      const f = btn.dataset.filter || 'all';
      btn.textContent = labels[f] || f;
      btn.classList.toggle('active', state.programFilter === f);
    }
  }

  function openProgramDetail(handle) {
    state.activeProgramHandle = handle;
    const listView = $('v2-programs-list-view');
    const detailView = $('v2-program-detail-view');
    if (listView) listView.hidden = true;
    if (detailView) detailView.hidden = false;
    closeTagPopover();
    renderProgramDetail();
  }

  function closeProgramDetail() {
    state.activeProgramHandle = null;
    const listView = $('v2-programs-list-view');
    const detailView = $('v2-program-detail-view');
    if (detailView) detailView.hidden = true;
    if (listView) listView.hidden = false;
    closeTagPopover();
    if (state.programsData) renderPrograms(state.programsData);
  }

  // @beacon[
  //   id=opc-v2@renderProgramDetail,
  //   slice_labels=opc-v2,opc-v2-programs,
  //   kind=ast,
  //   comment=Renders the dedicated Program Sessions view when clicking a program (replacing in-place expansion): shows program header, canonical Room status and turn_live accent, full program mark toggles (star, Keep, pin, bookmark, shared tags), and the program's Room sessions list wired to V1+V2 single selection.,
  // ]
  function renderProgramDetail() {
    if (!state.activeProgramHandle || !state.programsData) return;
    const handle = state.activeProgramHandle;
    const prog = (state.programsData.programs || []).find(p => p.handle === handle);
    const handleChip = $('v2-detail-handle');
    const header = $('v2-detail-header');
    const sessHead = $('v2-detail-sessions-head');
    const sessList = $('v2-program-sessions-list');
    if (!header || !sessList) return;

    if (handleChip) handleChip.textContent = handle;
    if (!prog) {
      header.dataset.turnLive = 'false';
      header.replaceChildren();
      const gone = document.createElement('div');
      gone.className = 'v2-dim';
      gone.textContent = `Program ${handle} is no longer in the active list (sealed or archived).`;
      header.append(gone);
      sessList.replaceChildren();
      return;
    }

    const turnLive = prog.turn_live === true;
    const progStatus = String(prog.status || 'UNKNOWN');
    const pm = prog.marks || {};
    const sessions = prog.sessions || [];
    const activeCount = Array.isArray(prog.active_sessions) ? prog.active_sessions.length : Number(prog.open_count || 0);

    header.dataset.turnLive = String(turnLive);
    header.replaceChildren();

    const title = document.createElement('div');
    title.className = 'v2-detail-title';
    title.textContent = prog.name || handle;

    const meta = document.createElement('div');
    meta.className = 'v2-detail-meta';
    const stChip = document.createElement('span');
    stChip.className = 'v2-prog-status v2-prog-status-' + progStatus.toLowerCase();
    stChip.textContent = progStatus;
    const countsSpan = document.createElement('span');
    countsSpan.textContent = `${activeCount ? activeCount + ' active · ' : ''}${Math.max(sessions.length, Number(prog.session_count || 0))} sessions` + (turnLive ? ' · active turn right now' : '');
    meta.append(stChip, countsSpan);

    const marksBar = document.createElement('div');
    marksBar.className = 'v2-detail-marks';

    const subj = `program:${handle}`;
    const starBtn = document.createElement('button');
    starBtn.type = 'button';
    starBtn.className = 'v2-mark-btn' + (pm.starred ? ' active v2-star-on' : '');
    starBtn.textContent = pm.starred ? '★ Starred' : '☆ Star';
    starBtn.onclick = async () => { try { await postMark({ subject: subj, kind: 'star', action: 'toggle' }); } catch (_) {} };

    const keepBtn = document.createElement('button');
    keepBtn.type = 'button';
    keepBtn.className = 'v2-mark-btn' + (pm.keep ? ' active v2-keep-on' : '');
    keepBtn.textContent = pm.keep ? 'Kept ✓' : 'Keep';
    keepBtn.disabled = !pm.starred;
    keepBtn.title = pm.starred ? 'Toggle Keep mark on this starred program' : 'Star the program first (Keep never invents a star)';
    keepBtn.onclick = async () => { try { await postMark({ subject: subj, kind: 'keep', action: 'toggle' }); } catch (_) {} };

    const pinBtn = document.createElement('button');
    pinBtn.type = 'button';
    pinBtn.className = 'v2-mark-btn' + (pm.pinned ? ' active' : '');
    pinBtn.textContent = pm.pinned ? '📌 Pinned' : '📌 Pin';
    pinBtn.onclick = async () => { try { await postMark({ subject: subj, kind: 'showcase', action: 'toggle' }); } catch (_) {} };

    const bmBtn = document.createElement('button');
    bmBtn.type = 'button';
    bmBtn.className = 'v2-mark-btn' + (pm.bookmarked ? ' active' : '');
    bmBtn.textContent = pm.bookmarked ? '🔖 Bookmarked' : '🔖 Bookmark';
    bmBtn.onclick = async () => { try { await postMark({ subject: subj, kind: 'bookmark', action: 'toggle' }); } catch (_) {} };

    const tagBtn = document.createElement('button');
    tagBtn.type = 'button';
    tagBtn.className = 'v2-mark-btn' + ((pm.tags && pm.tags.length) ? ' active' : '');
    tagBtn.textContent = '🏷 Tags';
    tagBtn.onclick = e => { e.stopPropagation(); openTagPopover(tagBtn, subj, 'Program tags'); };

    marksBar.append(starBtn, keepBtn, pinBtn, bmBtn, tagBtn);
    if (pm.tags && pm.tags.length) {
      const pills = document.createElement('span');
      pills.className = 'v2-tags-inline';
      renderTagPills(pills, pm.tags);
      marksBar.append(pills);
    }

    header.append(title, meta, marksBar);

    if (sessHead) sessHead.textContent = `Sessions (${sessions.length})`;
    const frag = document.createDocumentFragment();
    for (const s of sessions) {
      frag.append(buildSessionRow(s));
    }
    if (!sessions.length) {
      const empty = document.createElement('div');
      empty.className = 'v2-dim';
      empty.style.padding = '8px 4px';
      if (prog.conductor_id) {
        empty.textContent = `No indexed sessions in list yet — click to open Conductor ${prog.conductor_id}`;
        empty.style.cursor = 'pointer';
        empty.onclick = () => chooseSession(prog.conductor_id, true);
      } else {
        empty.textContent = 'No sessions recorded for this program.';
      }
      frag.append(empty);
    }
    sessList.replaceChildren(frag);
  }

  // @beacon[
  //   id=opc-v2@renderPrograms,
  //   slice_labels=opc-v2,opc-v2-programs,
  //   kind=ast,
  //   comment=Renders compact clickable V2 Program rows (no in-place expansion; clicking opens Program Sessions view) with canonical Room status, yellow border strictly on turn_live, mark toggles (star, pin, bookmark, shared tags) and mark filters, plus Recent/Freestanding sessions.,
  // ]
  function renderPrograms(data) {
    state.programsData = data;
    if (Array.isArray(data.tag_defs)) setTagDefs(data.tag_defs);
    if (typeof data.round_reads_since === 'number') state.roundReadsSince = data.round_reads_since;

    if (state.activeProgramHandle) {
      renderProgramDetail();
    }

    const progList = $('v2-programs-list');
    const recentList = $('v2-recent-list');
    if (!progList || !recentList) return;

    const allPrograms = data.programs || [];
    const recent = data.recent || [];
    updateFilterButtons(allPrograms);

    const programs = allPrograms.filter(p => {
      const pm = p.marks || {};
      if (state.programFilter === 'starred') return !!pm.starred;
      if (state.programFilter === 'pinned') return !!pm.pinned;
      if (state.programFilter === 'bookmarked') return !!pm.bookmarked;
      return true;
    });

    $('v2-programs-status').textContent = `${programs.length}${programs.length !== allPrograms.length ? '/' + allPrograms.length : ''} programs · ${recent.length} recent`;

    const progFrag = document.createDocumentFragment();
    for (const p of programs) {
      const card = document.createElement('div');
      card.className = 'v2-prog-card';
      card.tabIndex = 0;
      card.setAttribute('role', 'button');
      const turnLive = p.turn_live === true;
      const progStatus = String(p.status || 'UNKNOWN');
      const pm = p.marks || {};
      const activeCount = Array.isArray(p.active_sessions) ? p.active_sessions.length : Number(p.open_count || 0);
      const totalSessions = Math.max((p.sessions || []).length, Number(p.session_count || 0));

      card.dataset.turnLive = String(turnLive);
      card.dataset.status = progStatus;
      card.dataset.handle = p.handle;
      card.title = (turnLive
        ? 'Yellow border: active turn right now (Room turn_live=true)'
        : 'No active turn right now (Room turn_live=false)')
        + ` · Room status: ${progStatus}`
        + (activeCount ? ` · ${activeCount} active` : '')
        + ` · ${totalSessions} sessions · ${p.handle}\nClick to view sessions`;

      const top = document.createElement('div');
      top.className = 'v2-prog-card-top';
      const name = document.createElement('span');
      name.className = 'v2-prog-name';
      name.textContent = p.name || p.handle;

      const meta = document.createElement('span');
      meta.className = 'v2-prog-meta';
      const stChip = document.createElement('span');
      stChip.className = 'v2-prog-status v2-prog-status-' + progStatus.toLowerCase();
      stChip.textContent = progStatus;
      const cnt = document.createElement('span');
      cnt.textContent = `${activeCount ? activeCount + ' active · ' : ''}${totalSessions}s`;
      const chev = document.createElement('span');
      chev.className = 'v2-prog-chevron';
      chev.textContent = '›';
      meta.append(stChip, cnt, chev);
      top.append(name, meta);

      const marksRow = document.createElement('div');
      marksRow.className = 'v2-prog-card-marks';
      const subj = `program:${p.handle}`;

      const starBtn = document.createElement('button');
      starBtn.type = 'button';
      starBtn.className = 'v2-mark-btn' + (pm.starred ? ' active v2-star-on' : '');
      starBtn.textContent = pm.starred ? '★' : '☆';
      starBtn.title = pm.starred ? 'Unstar program' : 'Star program';
      starBtn.onclick = async e => { e.stopPropagation(); try { await postMark({ subject: subj, kind: 'star', action: 'toggle' }); } catch (_) {} };

      const pinBtn = document.createElement('button');
      pinBtn.type = 'button';
      pinBtn.className = 'v2-mark-btn' + (pm.pinned ? ' active' : '');
      pinBtn.textContent = '📌';
      pinBtn.title = pm.pinned ? 'Unpin program' : 'Pin program';
      pinBtn.onclick = async e => { e.stopPropagation(); try { await postMark({ subject: subj, kind: 'showcase', action: 'toggle' }); } catch (_) {} };

      const bmBtn = document.createElement('button');
      bmBtn.type = 'button';
      bmBtn.className = 'v2-mark-btn' + (pm.bookmarked ? ' active' : '');
      bmBtn.textContent = '🔖';
      bmBtn.title = pm.bookmarked ? 'Remove bookmark' : 'Bookmark program';
      bmBtn.onclick = async e => { e.stopPropagation(); try { await postMark({ subject: subj, kind: 'bookmark', action: 'toggle' }); } catch (_) {} };

      const tagBtn = document.createElement('button');
      tagBtn.type = 'button';
      tagBtn.className = 'v2-mark-btn' + ((pm.tags && pm.tags.length) ? ' active' : '');
      tagBtn.textContent = '🏷';
      tagBtn.title = 'Tag program';
      tagBtn.onclick = e => { e.stopPropagation(); openTagPopover(tagBtn, subj, 'Program tags'); };

      marksRow.append(starBtn, pinBtn, bmBtn, tagBtn);
      if (pm.keep) {
        const keepBadge = document.createElement('span');
        keepBadge.className = 'v2-keep-pill';
        keepBadge.textContent = 'Keep';
        marksRow.append(keepBadge);
      }
      if (pm.tags && pm.tags.length) {
        const pills = document.createElement('span');
        pills.className = 'v2-tags-inline';
        renderTagPills(pills, pm.tags);
        marksRow.append(pills);
      }

      card.append(top, marksRow);
      card.onclick = () => openProgramDetail(p.handle);
      card.onkeydown = e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); openProgramDetail(p.handle); } };
      progFrag.append(card);
    }
    if (!programs.length) {
      const empty = document.createElement('div');
      empty.className = 'v2-dim';
      empty.style.padding = '8px 4px';
      empty.textContent = state.programFilter === 'all' ? 'No active programs.' : `No ${state.programFilter} programs.`;
      progFrag.append(empty);
    }
    progList.replaceChildren(progFrag);

    const recFrag = document.createDocumentFragment();
    for (const s of recent) recFrag.append(buildSessionRow(s));
    recentList.replaceChildren(recFrag);
  }

  function highlightSelectedInSidebar() {
    for (const btn of document.querySelectorAll('.v2-sess-row')) {
      btn.classList.toggle('selected', btn.dataset.sid === state.selectedId);
    }
  }

  async function pollPrograms(force = false) {
    if (embedMode === 'conversation') return;
    if (!force && (document.hidden || !state.visible || state.progBusy)) return;
    state.progBusy = true;
    try {
      const resp = await fetch('/api/v2/programs', { cache: 'no-store' });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = await resp.json();
      if (force || data.rev !== state.programsRev) {
        state.programsRev = data.rev;
        renderPrograms(data);
      }
    } catch (err) {
      const st = $('v2-programs-status');
      if (st) st.textContent = 'V2 unavailable: ' + err.message;
    } finally {
      state.progBusy = false;
    }
  }

  // ---------------------------------------------------------------- Conversation view
  function setConvStatus(text) {
    const el = $('v2-conv-status');
    if (!el) return;
    el.textContent = text || '';
    el.hidden = !text;
  }

  function setFollow(on) {
    state.follow = !!on;
    const btn = $('v2-follow-btn');
    if (btn) {
      btn.setAttribute('aria-pressed', String(state.follow));
      btn.classList.toggle('v2-follow-on', state.follow);
      btn.textContent = state.follow ? 'Following' : 'Paused';
    }
    if (state.follow) {
      const vp = $('v2-turns-viewport');
      if (vp) vp.scrollTop = vp.scrollHeight;
    }
  }

  function paintSessionMarksHeader() {
    const wrap = $('v2-conv-session-marks');
    const title = $('v2-conv-title');
    if (!wrap) return;
    const canMark = !!(state.selectedId && !state.selectedId.startsWith('agy-native:'));
    wrap.hidden = !canMark;
    const sm = state.sessionMarks || {};
    if (title && state.selectedId) {
      // Strictly prefer Room.marks(kind="name", subject="session:<sid>"); fall back only when no name mark exists.
      const roomName = (typeof sm.name === 'string' && sm.name.trim()) ? sm.name.trim() : '';
      const fallbackName = (state.selectedSession && state.selectedSession.title) || state.selectedId;
      const displayName = roomName || fallbackName;
      title.textContent = displayName;
      title.title = `${displayName}\n${state.selectedId}`;
    }
    const renameBtn = $('v2-conv-rename-btn');
    if (renameBtn) {
      renameBtn.classList.toggle('active', !!sm.name);
      renameBtn.title = sm.name ? `Rename session (currently "${sm.name}")` : 'Set session display name';
    }
    const starBtn = $('v2-conv-star-btn');
    if (starBtn) {
      starBtn.textContent = sm.starred ? '★' : '☆';
      starBtn.classList.toggle('active', !!sm.starred);
      starBtn.classList.toggle('v2-star-on', !!sm.starred);
      starBtn.title = sm.starred ? 'Unstar session' : 'Star session';
    }
    const pinBtn = $('v2-conv-pin-btn');
    if (pinBtn) {
      pinBtn.classList.toggle('active', !!sm.pinned);
      pinBtn.title = sm.pinned ? 'Unpin session' : 'Pin session';
    }
    const tagBtn = $('v2-conv-tag-btn');
    if (tagBtn) {
      tagBtn.classList.toggle('active', !!(sm.tags && sm.tags.length));
    }
    renderTagPills($('v2-conv-tags'), sm.tags || []);
  }

  function updateUnreadSummary() {
    const pill = $('v2-unread-pill');
    const markAll = $('v2-mark-all-read-btn');
    if (!pill || !markAll) return;
    let unreadCount = 0;
    for (const turn of state.turnDataBySeq.values()) {
      if (isProseRound(turn) && !isTurnRead(turn.subject, turn.ts)) {
        unreadCount += 1;
      }
    }
    pill.hidden = unreadCount === 0;
    markAll.hidden = unreadCount === 0;
    if (unreadCount > 0) {
      pill.textContent = `${unreadCount} unread`;
    }
  }

  function paintTurnMarkControls(el, turn) {
    if (!el || !turn) return;
    const subj = turn.subject;
    const tm = (subj && state.turnMarks[subj]) || { read: null, starred: false, tags: [] };

    if (isProseRound(turn)) {
      const read = isTurnRead(subj, turn.ts);
      el.dataset.unread = read ? 'false' : 'true';
      const rbtn = el.querySelector('.v2-read-btn');
      if (rbtn) {
        rbtn.dataset.read = String(read);
        rbtn.textContent = read ? '○' : '●';
        rbtn.title = read ? 'Read round — click to mark unread' : 'Unread round — click to mark read';
      }
    } else {
      delete el.dataset.unread;
    }

    el.dataset.starred = tm.starred ? 'true' : 'false';
    const sbtn = el.querySelector('.v2-star-btn');
    if (sbtn) {
      sbtn.textContent = tm.starred ? '★' : '☆';
      sbtn.classList.toggle('active', !!tm.starred);
      sbtn.classList.toggle('v2-star-on', !!tm.starred);
      sbtn.title = tm.starred ? 'Unstar turn (shared with V1 ★ Starred)' : 'Star turn (saves copy to shared V1 ★ Starred)';
    }

    const tbtn = el.querySelector('.v2-tag-btn');
    if (tbtn) {
      tbtn.classList.toggle('active', !!(tm.tags && tm.tags.length));
    }
    const pills = el.querySelector('.v2-turn-tags');
    if (pills) renderTagPills(pills, tm.tags || []);
  }

  function paintAllTurnMarks() {
    for (const [seq, el] of state.nodesBySeq.entries()) {
      const turn = state.turnDataBySeq.get(seq);
      if (turn) paintTurnMarkControls(el, turn);
    }
    updateUnreadSummary();
  }

  async function toggleToolDetail(card, sid, tool) {
    const existing = card.querySelector('.v2-tool-detail');
    if (existing) {
      existing.hidden = !existing.hidden;
      return;
    }
    const detail = document.createElement('div');
    detail.className = 'v2-tool-detail';
    detail.textContent = 'Fetching full tool call from native store…';
    card.append(detail);
    try {
      const resp = await fetch(`/api/v2/sessions/${encodeURIComponent(sid)}/tools/${encodeURIComponent(tool.id)}`, { cache: 'no-store' });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = await resp.json();
      const t = data.tool || {};
      detail.textContent = '';
      if (!t.available) {
        detail.textContent = t.reason || 'Native tool body unavailable.';
        return;
      }
      const inLabel = document.createElement('div');
      inLabel.className = 'v2-tool-detail-label';
      inLabel.textContent = `Input (${fmtBytes(t.input_bytes)}${t.input_truncated ? ' · truncated at 2 MB' : ''})`;
      const inPre = document.createElement('pre');
      inPre.textContent = t.input || '(empty)';
      const outLabel = document.createElement('div');
      outLabel.className = 'v2-tool-detail-label';
      outLabel.textContent = `Output (${fmtBytes(t.output_bytes)}${t.output_truncated ? ' · truncated at 2 MB' : ''})`;
      const outPre = document.createElement('pre');
      outPre.textContent = t.output || '(empty)';
      detail.append(inLabel, inPre, outLabel, outPre);
    } catch (err) {
      detail.textContent = 'Fetch failed: ' + err.message;
    }
  }

  // @beacon[
  //   id=opc-v2@renderTurnNode,
  //   slice_labels=opc-v2,opc-v2-conversation,
  //   kind=ast,
  //   comment=Builds one V2 conversation turn element with full Markdown prose, collapsible full thinking block, compact tool cards wired to on-demand native fetch, and V1-parity turn mark controls (read/unread on rounds, star, and shared tags) keyed by canonical turn subject.,
  // ]
  function renderTurnNode(sid, turn) {
    const el = document.createElement('article');
    el.className = `v2-turn v2-turn-${turn.role || 'assistant'}`;
    el.dataset.seq = String(turn.seq);
    if (turn.subject) el.dataset.subject = turn.subject;

    const head = document.createElement('div');
    head.className = 'v2-turn-head';
    const role = document.createElement('span');
    role.className = 'v2-role';
    role.textContent = turn.role === 'user' ? 'You' : turn.role === 'system' ? 'System' : 'Assistant';
    head.append(role);
    if (turn.model) {
      const mdl = document.createElement('span');
      mdl.className = 'v2-turn-model';
      mdl.textContent = turn.model;
      head.append(mdl);
    }
    const clock = document.createElement('span');
    clock.textContent = fmtClock(turn.ts);
    head.append(clock);
    if (turn.input_tokens || turn.output_tokens) {
      const tok = document.createElement('span');
      tok.textContent = `in:${turn.input_tokens || 0} out:${turn.output_tokens || 0}` + (turn.cache_read_tokens ? ` cache:${turn.cache_read_tokens}` : '');
      head.append(tok);
    }

    if (isMarkableTurn(turn)) {
      const marksWrap = document.createElement('span');
      marksWrap.className = 'v2-turn-marks';

      if (isProseRound(turn)) {
        const readBtn = document.createElement('button');
        readBtn.type = 'button';
        readBtn.className = 'v2-read-btn';
        readBtn.onclick = async () => {
          const currentlyRead = isTurnRead(turn.subject, turn.ts);
          try {
            await postMark({ subject: turn.subject, kind: 'read', action: 'set', value: !currentlyRead });
          } catch (err) {
            setConvStatus('Read mark failed: ' + err.message);
          }
        };
        marksWrap.append(readBtn);
      }

      const starBtn = document.createElement('button');
      starBtn.type = 'button';
      starBtn.className = 'v2-mark-btn v2-star-btn';
      starBtn.onclick = async () => {
        try {
          await postMark({ subject: turn.subject, kind: 'star', action: 'toggle' });
        } catch (err) {
          setConvStatus('Star failed: ' + err.message);
        }
      };

      const tagBtn = document.createElement('button');
      tagBtn.type = 'button';
      tagBtn.className = 'v2-mark-btn v2-tag-btn';
      tagBtn.textContent = '🏷';
      tagBtn.title = 'Tag turn (shared with V1)';
      tagBtn.onclick = e => {
        e.stopPropagation();
        openTagPopover(tagBtn, turn.subject, 'Turn tags');
      };

      const pills = document.createElement('span');
      pills.className = 'v2-tags-inline v2-turn-tags';

      marksWrap.append(starBtn, tagBtn, pills);
      head.append(marksWrap);
    }

    el.append(head);

    if (turn.thinking) {
      const det = document.createElement('details');
      det.className = 'v2-thinking';
      det.open = state.thinkingAllOpen;
      const sum = document.createElement('summary');
      sum.textContent = `Thinking (${fmtBytes(turn.thinking.length)})`;
      const body = document.createElement('div');
      body.className = 'v2-thinking-body';
      body.textContent = turn.thinking;
      det.append(sum, body);
      el.append(det);
    }

    if (turn.text) {
      const prose = document.createElement('div');
      prose.className = 'v2-prose';
      prose.innerHTML = globalThis.v2RenderMarkdown(turn.text);
      el.append(prose);
    }

    if (turn.tools && turn.tools.length) {
      const wrap = document.createElement('div');
      wrap.className = 'v2-tools';
      for (const tool of turn.tools) {
        const card = document.createElement('div');
        card.className = 'v2-tool-card';
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'v2-tool-head';

        const name = document.createElement('span');
        name.className = 'v2-tool-name';
        name.textContent = tool.name || 'tool';

        const st = document.createElement('span');
        const stName = tool.status || 'unknown';
        st.className = `v2-tool-status v2-tool-status-${stName}`;
        st.textContent = stName;

        const prev = document.createElement('span');
        prev.className = 'v2-tool-preview';
        prev.textContent = tool.in_preview || tool.out_preview || '';

        const bytes = document.createElement('span');
        bytes.className = 'v2-tool-bytes';
        bytes.textContent = `↑${fmtBytes(tool.in_bytes)} ↓${fmtBytes(tool.out_bytes)}`;

        btn.append(name, st, prev, bytes);
        btn.onclick = () => void toggleToolDetail(card, sid, tool);
        card.append(btn);
        wrap.append(card);
      }
      el.append(wrap);
    }

    paintTurnMarkControls(el, turn);
    return el;
  }

  function paintConvContext(ctx) {
    const el = $('v2-conv-context');
    if (!el) return;
    if (!ctx || typeof ctx !== 'object') {
      el.hidden = true;
      el.textContent = '';
      el.removeAttribute('data-level');
      return;
    }
    const used = (typeof ctx.occupancy_tokens === 'number' && Number.isFinite(ctx.occupancy_tokens) && ctx.occupancy_tokens >= 0)
      ? ctx.occupancy_tokens : NaN;
    const rawPlanRef = ctx.planning_reference && ctx.planning_reference.tokens;
    const planRef = (typeof rawPlanRef === 'number' && Number.isFinite(rawPlanRef) && rawPlanRef > 0) ? rawPlanRef : NaN;
    const winTok = (typeof ctx.window_tokens === 'number' && Number.isFinite(ctx.window_tokens) && ctx.window_tokens > 0)
      ? ctx.window_tokens : NaN;
    const cap = Number.isFinite(planRef) ? planRef : (Number.isFinite(winTok) ? winTok : 0);
    const measuredLabel = fmtMeasuredAt(ctx.measured_at);
    if (ctx.state === 'measured' && Number.isFinite(used)) {
      el.hidden = false;
      if (cap > 0) {
        const left = Math.max(0, cap - used);
        const leftPct = Math.max(0, Math.round((left / cap) * 100));
        const usedPct = Math.round((used / cap) * 100);
        el.textContent = `${fmtTok(used)} / ${fmtTok(cap)} used · ${fmtTok(left)} left (${leftPct}%)`;
        el.dataset.level = usedPct >= 88 ? 'high' : usedPct >= 70 ? 'warn' : 'ok';
        const tip = [
          `Context used: ${used.toLocaleString()} / ${cap.toLocaleString()} (${usedPct}%)`,
          `Context left: ${left.toLocaleString()} tokens (${leftPct}%)`,
          Number.isFinite(planRef) && Number.isFinite(winTok) && winTok !== planRef
            ? `Planning ref: ${planRef.toLocaleString()} (reported window: ${winTok.toLocaleString()})`
            : null,
          ctx.advisory && typeof ctx.advisory.target_tokens === 'number' && Number.isFinite(ctx.advisory.target_tokens)
            ? `Advisory target: ${Number(ctx.advisory.target_tokens).toLocaleString()}`
            : null,
          ctx.model ? `Model: ${ctx.model}` : null,
          measuredLabel ? `Measured: ${measuredLabel}` : null,
          ctx.source ? `Source: ${ctx.source}` : null,
        ].filter(Boolean);
        el.title = tip.join('\n');
      } else {
        el.textContent = `${fmtTok(used)} used`;
        el.dataset.level = 'ok';
        const tip = [
          `Context used: ${used.toLocaleString()} tokens (window unknown)`,
          ctx.model ? `Model: ${ctx.model}` : null,
          measuredLabel ? `Measured: ${measuredLabel}` : null,
          ctx.source ? `Source: ${ctx.source}` : null,
        ].filter(Boolean);
        el.title = tip.join('\n');
      }
      return;
    }
    if (ctx.state === 'unknown' && ctx.reason) {
      el.hidden = false;
      el.textContent = 'ctx ?';
      el.removeAttribute('data-level');
      const tip = [
        `Context unknown: ${ctx.reason}`,
        ctx.model ? `Model: ${ctx.model}` : null,
        measuredLabel ? `Measured: ${measuredLabel}` : null,
      ].filter(Boolean);
      el.title = tip.join('\n');
      return;
    }
    el.hidden = true;
    el.textContent = '';
    el.removeAttribute('data-level');
  }

  function paintConvHeader(sess, turnCount, ctx) {
    if (!sess) return;
    state.selectedSession = sess;
    if (sess.marks) {
      if (state.marksLoadedFor !== state.selectedId) {
        state.sessionMarks = { ...state.sessionMarks, ...sess.marks };
      } else if (sess.marks.name && !state.sessionMarks.name) {
        state.sessionMarks = { ...state.sessionMarks, name: sess.marks.name };
      }
    }
    const rt = $('v2-conv-runtime');
    if (rt) {
      rt.hidden = false;
      rt.className = 'v2-badge v2-badge-' + (sess.runtime || 'claude');
      rt.textContent = sess.runtime === 'antigravity' ? 'Neon' : sess.runtime === 'opencode' ? 'OpenCode' : 'Claude';
    }
    const prog = $('v2-conv-program');
    if (prog) {
      prog.hidden = !sess.program;
      prog.textContent = sess.program || '';
    }
    const st = $('v2-conv-state');
    if (st) {
      st.hidden = !sess.state;
      st.textContent = sess.state || '';
    }
    const counts = $('v2-conv-counts');
    if (counts) counts.textContent = `${turnCount} turns`;
    paintConvContext(ctx !== undefined ? ctx : sess.context);
    paintSessionMarksHeader();
  }

  // @beacon[
  //   id=opc-v2@pollConversation,
  //   slice_labels=opc-v2,opc-v2-conversation,
  //   kind=ast,
  //   comment=Incrementally polls /api/v2/sessions/<id>/turns with after_seq and rev, applying only changed/appended turns into the DOM, syncing session/turn marks via Room.marks (conversation name strictly from kind=name), refreshing Room.session context used/left (with measured_at and model tooltip) on every poll, and keeping scroll pinned when Following.,
  // ]
  async function pollConversation(force = false) {
    if (embedMode === 'programs' || !state.selectedId) return;
    if (!force && (document.hidden || !state.visible || state.convBusy)) return;
    const sid = state.selectedId;
    state.convBusy = true;
    try {
      const qs = new URLSearchParams({
        after_seq: String(state.lastSeq),
        rev: String(state.rev),
        limit: '500',
      });
      const shouldRefreshMarks = force || (state.marksTick % 2 === 0);
      state.marksTick += 1;
      const marksPromise = shouldRefreshMarks ? fetchSessionMarks(sid) : Promise.resolve();
      const resp = await fetch(`/api/v2/sessions/${encodeURIComponent(sid)}/turns?${qs}`, { cache: 'no-store' });
      if (sid !== state.selectedId) return;
      if (resp.status === 404) {
        setConvStatus(`Session ${sid} not found in live stores or archive.`);
        return;
      }
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const data = await resp.json();
      if (sid !== state.selectedId) return;
      setConvStatus('');
      if (Object.prototype.hasOwnProperty.call(data, 'context')) {
        paintConvContext(data.context);
      }
      if (!data.changed && data.session_marks && state.marksLoadedFor !== state.selectedId) {
        state.sessionMarks = { ...state.sessionMarks, ...data.session_marks };
        paintSessionMarksHeader();
      }
      if (data.changed) {
        state.rev = Number(data.rev || 0);
        paintConvHeader(data.session, Number(data.turn_count || 0), Object.prototype.hasOwnProperty.call(data, 'context') ? data.context : data.session?.context);
        const list = $('v2-turns-list');
        const vp = $('v2-turns-viewport');
        const incoming = data.turns || [];
        for (const turn of incoming) {
          state.turnDataBySeq.set(turn.seq, turn);
          const prev = state.turnsBySeq.get(turn.seq);
          const sig = JSON.stringify(turn);
          if (prev === sig) continue;
          state.turnsBySeq.set(turn.seq, sig);
          const node = renderTurnNode(sid, turn);
          const existingNode = state.nodesBySeq.get(turn.seq);
          if (existingNode && existingNode.parentNode === list) {
            existingNode.replaceWith(node);
          } else {
            list.append(node);
          }
          state.nodesBySeq.set(turn.seq, node);
          if (turn.seq > state.lastSeq) state.lastSeq = turn.seq;
        }
        updateUnreadSummary();
        if (state.follow && vp) vp.scrollTop = vp.scrollHeight;
        if (data.has_more) {
          state.convBusy = false;
          void pollConversation(true);
          return;
        }
      }
      await marksPromise;
    } catch (err) {
      setConvStatus('V2 read error: ' + err.message);
    } finally {
      state.convBusy = false;
    }
  }

  function closeInlineRename() {
    const form = $('v2-conv-rename-form');
    const title = $('v2-conv-title');
    if (form) form.hidden = true;
    if (title) title.hidden = false;
  }

  function loadConversation(sid) {
    const canonical = extractId(sid);
    if (!canonical) {
      setConvStatus('Could not find a session ID (cc-…, ses_…, agy-…, or UUID).');
      return;
    }
    if (canonical === state.selectedId && state.turnsBySeq.size > 0) {
      highlightSelectedInSidebar();
      void pollConversation(true);
      return;
    }
    state.selectedId = canonical;
    state.selectedSession = null;
    state.rev = 0;
    state.lastSeq = -1;
    state.turnsBySeq.clear();
    state.turnDataBySeq.clear();
    state.nodesBySeq.clear();
    state.turnMarks = {};
    state.sessionMarks = { starred: false, pinned: false, name: null, manager_session: null, tags: [] };
    state.marksLoadedFor = null;
    closeInlineRename();
    closeTagPopover();
    const list = $('v2-turns-list');
    if (list) list.replaceChildren();
    paintConvContext(null);
    paintSessionMarksHeader();
    updateUnreadSummary();
    setFollow(true);
    highlightSelectedInSidebar();
    if (!embedMode) {
      try { history.replaceState(null, '', '#' + canonical); } catch (_) {}
    }
    if (embedMode !== 'programs') {
      setConvStatus(`Loading ${canonical}…`);
      void pollConversation(true);
    }
  }

  function chooseSession(rawId, notifyParent) {
    const canonical = extractId(rawId);
    if (!canonical) {
      setConvStatus('Invalid session ID.');
      return;
    }
    loadConversation(canonical);
    if (notifyParent && embedMode) {
      postToParent({ type: 'v2-select-session', sessionId: canonical });
    }
  }

  // ---------------------------------------------------------------- Wiring & parent bridge
  function wire() {
    const pasteInput = $('v2-paste-input');
    const pasteGo = $('v2-paste-go');
    if (pasteGo && pasteInput) {
      const go = () => {
        const id = extractId(pasteInput.value);
        if (id) { pasteInput.value = id; chooseSession(id, true); }
      };
      pasteGo.onclick = go;
      pasteInput.addEventListener('keydown', e => { if (e.key === 'Enter') go(); });
    }
    const convPasteForm = $('v2-conv-paste-form');
    const convPasteInput = $('v2-conv-paste-input');
    if (convPasteForm && convPasteInput) {
      convPasteForm.onsubmit = e => {
        e.preventDefault();
        const id = extractId(convPasteInput.value);
        if (id) { convPasteInput.value = ''; chooseSession(id, true); }
      };
    }

    const refreshBtn = $('v2-programs-refresh');
    if (refreshBtn) refreshBtn.onclick = () => void pollPrograms(true);
    const detailRefreshBtn = $('v2-detail-refresh');
    if (detailRefreshBtn) detailRefreshBtn.onclick = () => void pollPrograms(true);
    const backBtn = $('v2-program-back');
    if (backBtn) backBtn.onclick = () => closeProgramDetail();

    const filterBar = $('v2-prog-filters');
    if (filterBar) {
      for (const btn of filterBar.querySelectorAll('.v2-filter-btn')) {
        btn.onclick = () => {
          state.programFilter = btn.dataset.filter || 'all';
          if (state.programsData) renderPrograms(state.programsData);
        };
      }
    }

    // Conversation session mark controls
    const convRenameBtn = $('v2-conv-rename-btn');
    const convRenameForm = $('v2-conv-rename-form');
    const convRenameInput = $('v2-conv-rename-input');
    const convRenameCancel = $('v2-conv-rename-cancel');
    if (convRenameBtn && convRenameForm && convRenameInput) {
      convRenameBtn.onclick = () => {
        const title = $('v2-conv-title');
        if (title) title.hidden = true;
        convRenameForm.hidden = false;
        convRenameInput.value = (state.sessionMarks && state.sessionMarks.name) || '';
        convRenameInput.focus();
        convRenameInput.select();
      };
      if (convRenameCancel) convRenameCancel.onclick = () => closeInlineRename();
      convRenameForm.onsubmit = async e => {
        e.preventDefault();
        if (!state.selectedId) return;
        const val = convRenameInput.value.trim();
        try {
          await postMark({
            subject: `session:${state.selectedId}`,
            kind: 'name',
            action: val ? 'set' : 'clear',
            value: val || null,
          });
          closeInlineRename();
        } catch (err) {
          setConvStatus('Rename failed: ' + err.message);
        }
      };
    }
    const convStarBtn = $('v2-conv-star-btn');
    if (convStarBtn) {
      convStarBtn.onclick = async () => {
        if (!state.selectedId) return;
        try { await postMark({ subject: `session:${state.selectedId}`, kind: 'star', action: 'toggle' }); }
        catch (err) { setConvStatus('Session star failed: ' + err.message); }
      };
    }
    const convPinBtn = $('v2-conv-pin-btn');
    if (convPinBtn) {
      convPinBtn.onclick = async () => {
        if (!state.selectedId) return;
        try { await postMark({ subject: `session:${state.selectedId}`, kind: 'showcase', action: 'toggle' }); }
        catch (err) { setConvStatus('Session pin failed: ' + err.message); }
      };
    }
    const convTagBtn = $('v2-conv-tag-btn');
    if (convTagBtn) {
      convTagBtn.onclick = e => {
        e.stopPropagation();
        if (!state.selectedId) return;
        openTagPopover(convTagBtn, `session:${state.selectedId}`, 'Session tags');
      };
    }

    // Unread pill & Mark all read
    const unreadPill = $('v2-unread-pill');
    if (unreadPill) {
      unreadPill.onclick = () => {
        const seqs = [...state.turnDataBySeq.keys()].sort((a, b) => a - b);
        for (const seq of seqs) {
          const t = state.turnDataBySeq.get(seq);
          if (isProseRound(t) && !isTurnRead(t.subject, t.ts)) {
            const node = state.nodesBySeq.get(seq);
            if (node) {
              setFollow(false);
              node.scrollIntoView({ behavior: 'smooth', block: 'start' });
            }
            break;
          }
        }
      };
    }
    const markAllBtn = $('v2-mark-all-read-btn');
    if (markAllBtn) {
      markAllBtn.onclick = async () => {
        if (!state.selectedId) return;
        const items = {};
        for (const t of state.turnDataBySeq.values()) {
          if (isProseRound(t) && !isTurnRead(t.subject, t.ts)) {
            items[t.subject] = true;
          }
        }
        if (!Object.keys(items).length) return;
        try {
          await postMark({ action: 'batch_read', session: state.selectedId, items });
        } catch (err) {
          setConvStatus('Mark all read failed: ' + err.message);
        }
      };
    }

    // Tag popover close & create tag
    const popClose = $('v2-tag-pop-close');
    if (popClose) popClose.onclick = () => closeTagPopover();
    const tagCreateForm = $('v2-tag-create-form');
    if (tagCreateForm) {
      tagCreateForm.onsubmit = async e => {
        e.preventDefault();
        const nameEl = $('v2-tag-create-name');
        const colorEl = $('v2-tag-create-color');
        const name = (nameEl && nameEl.value || '').trim();
        if (!name) return;
        const color = (colorEl && colorEl.value) || 'gray';
        const targetSubj = state.popoverTarget && state.popoverTarget.subject;
        try {
          const created = await postMark({ action: 'create_tag', name, color });
          if (nameEl) nameEl.value = '';
          const newId = created.tag_def && created.tag_def.tag_id;
          if (targetSubj && newId) {
            await postMark({ subject: targetSubj, kind: 'tag', action: 'set', value: newId });
          }
          renderTagPopoverList();
        } catch (err) {
          setConvStatus('Create tag failed: ' + err.message);
        }
      };
    }

    document.addEventListener('click', e => {
      const pop = $('v2-tag-popover');
      if (pop && !pop.hidden && !pop.contains(e.target)) {
        closeTagPopover();
      }
    });
    document.addEventListener('keydown', e => {
      if (e.key !== 'Escape') return;
      const pop = $('v2-tag-popover');
      if (pop && !pop.hidden) { closeTagPopover(); return; }
      const rform = $('v2-conv-rename-form');
      if (rform && !rform.hidden) { closeInlineRename(); return; }
      if (state.activeProgramHandle && document.activeElement?.tagName !== 'INPUT') {
        closeProgramDetail();
      }
    });

    const followBtn = $('v2-follow-btn');
    if (followBtn) followBtn.onclick = () => setFollow(!state.follow);

    const firstBtn = $('v2-first-btn');
    if (firstBtn) firstBtn.onclick = () => {
      setFollow(false);
      const vp = $('v2-turns-viewport');
      if (vp) vp.scrollTop = 0;
    };

    const latestBtn = $('v2-latest-btn');
    if (latestBtn) latestBtn.onclick = () => setFollow(true);

    const thinkBtn = $('v2-thinking-all-btn');
    if (thinkBtn) thinkBtn.onclick = () => {
      state.thinkingAllOpen = !state.thinkingAllOpen;
      thinkBtn.setAttribute('aria-pressed', String(state.thinkingAllOpen));
      thinkBtn.textContent = state.thinkingAllOpen ? 'Thinking ▾' : 'Thinking ▸';
      for (const det of document.querySelectorAll('.v2-thinking')) det.open = state.thinkingAllOpen;
    };

    const requestNewSession = kind => {
      if (embedMode && window.parent && window.parent !== window) {
        postToParent({ type: 'v2-new-session', kind });
        return;
      }
      const target = location.port === '9911' ? '/' : 'http://127.0.0.1:9911/';
      setConvStatus(`New ${kind === 'sub' ? 'sub-session' : 'Manager session'} creation runs through V1's Manager App (${target}).`);
    };
    const newMgrBtn = $('v2-new-manager-btn');
    if (newMgrBtn) newMgrBtn.onclick = () => requestNewSession('manager');
    const newSubBtn = $('v2-new-sub-btn');
    if (newSubBtn) newSubBtn.onclick = () => requestNewSession('sub');

    const vp = $('v2-turns-viewport');
    if (vp) {
      vp.addEventListener('scroll', () => {
        const atBottom = vp.scrollHeight - vp.scrollTop - vp.clientHeight <= 24;
        if (state.follow && !atBottom) setFollow(false);
        else if (!state.follow && atBottom) setFollow(true);
      }, { passive: true });
    }

    // Same-origin bridge with V1 parent frame.
    window.addEventListener('message', event => {
      if (event.origin !== SAME_ORIGIN || !event.data || event.data.schemaVersion !== 1) return;
      const m = event.data;
      if (m.type === 'v2-active-session') {
        if (m.sessionId) loadConversation(m.sessionId);
      } else if (m.type === 'v2-visibility') {
        state.visible = !!m.visible;
        if (state.visible) {
          if (embedMode !== 'conversation') void pollPrograms(true);
          if (embedMode !== 'programs' && state.selectedId) void pollConversation(true);
        }
      } else if (m.type === 'v2-new-session-error' && m.message) {
        setConvStatus(String(m.message));
      }
    });

    document.addEventListener('visibilitychange', () => {
      if (!document.hidden && state.visible) {
        if (embedMode !== 'conversation') void pollPrograms(false);
        if (embedMode !== 'programs' && state.selectedId) void pollConversation(false);
      }
    });

    // Standalone URL hash or initial ?sid=
    const initialSid = params.get('sid') || (location.hash ? location.hash.slice(1) : '');
    if (initialSid) loadConversation(initialSid);
    if (!embedMode) {
      window.addEventListener('hashchange', () => {
        const h = location.hash ? location.hash.slice(1) : '';
        if (h) loadConversation(h);
      });
    }

    if (embedMode !== 'conversation') {
      void pollPrograms(true);
      state.progTimer = setInterval(() => void pollPrograms(false), 3000);
    }
    if (embedMode !== 'programs') {
      state.convTimer = setInterval(() => void pollConversation(false), 2500);
    }
    if (embedMode) postToParent({ type: 'v2-ready', embed: embedMode });
  }

  wire();
})();
