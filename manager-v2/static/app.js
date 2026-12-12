/* Manager App v2 thin shell — standalone (:9912) or ?embed=programs sidebar iframe.
 * Conversation and Rounds mount the exact shared direct-mount modules (v2-marks-client.js,
 * v2-conversation-core.js, v2-rounds-pane.js) with zero duplicated conversation/rounds code.
 */
(() => {
  'use strict';

  const M = globalThis.opcV2Marks;
  if (!M) return;

  const params = new URLSearchParams(location.search);
  const embedPrograms = params.get('embed') === 'programs';
  if (embedPrograms) document.body.classList.add('embed-programs');

  const $ = id => document.getElementById(id);
  const SAME_ORIGIN = location.origin;

  const marksClient = M.createMarksClient({ doc: document });
  let convCtrl = null;
  let roundsCtrl = null;

  const state = {
    selectedId: null,
    visible: true,
    programsRev: -1,
    programsData: null,
    activeProgramHandle: null,
    programFilter: 'all', // 'all' | 'starred' | 'pinned' | 'bookmarked'
    progBusy: false,
    roundsOpen: false,
  };

  function postToParent(msg) {
    if (embedPrograms && window.parent && window.parent !== window) {
      try { window.parent.postMessage({ schemaVersion: 1, ...msg }, SAME_ORIGIN); } catch (_) {}
    }
  }

  function currentTagsForSubject(subject) {
    if (!subject || !state.programsData) return [];
    if (subject.startsWith('program:')) {
      const handle = subject.slice('program:'.length);
      const prog = (state.programsData.programs || []).find(p => p.handle === handle);
      return (prog && prog.marks && prog.marks.tags) || [];
    }
    if (subject.startsWith('session:')) {
      const sid = subject.slice('session:'.length);
      for (const p of (state.programsData.programs || [])) {
        const hit = (p.sessions || []).find(s => s.id === sid);
        if (hit && hit.marks) return hit.marks.tags || [];
      }
      const rec = (state.programsData.recent || []).find(s => s.id === sid);
      if (rec && rec.marks) return rec.marks.tags || [];
    }
    return [];
  }

  function setStatus(msg) {
    const st = $('v2-programs-status');
    if (st && msg) st.textContent = msg;
    if (convCtrl && msg) convCtrl.setStatus(msg);
  }

  function highlightSelectedInSidebar() {
    for (const btn of document.querySelectorAll('.v2-sess-row')) {
      btn.classList.toggle('selected', btn.dataset.sid === state.selectedId);
    }
  }

  function chooseSession(rawId, notifyParent = true) {
    const sid = M.extractId(rawId);
    if (!sid) return;
    state.selectedId = sid;
    highlightSelectedInSidebar();
    if (convCtrl) convCtrl.setSession(sid);
    if (roundsCtrl) roundsCtrl.setSession(sid);
    if (embedPrograms && notifyParent) {
      postToParent({ type: 'v2-select-session', sessionId: sid });
    } else if (!embedPrograms && location.hash !== '#' + sid) {
      try { history.replaceState(null, '', '#' + sid); } catch (_) {}
    }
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
    top.append(M.runtimeBadge(document, sess.runtime));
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
          await marksClient.postMark({
            subject: `session:${sess.id}`,
            kind: 'name',
            action: next ? 'set' : 'clear',
            value: next || null,
          });
          form.remove();
        } catch (err) {
          setStatus('Rename failed: ' + err.message);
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
      try { await marksClient.postMark({ subject: `session:${sess.id}`, kind: 'star', action: 'toggle' }); } catch (_) {}
    };

    const pinBtn = document.createElement('button');
    pinBtn.type = 'button';
    pinBtn.className = 'v2-mark-btn' + (sm.pinned ? ' active' : '');
    pinBtn.textContent = '📌';
    pinBtn.title = sm.pinned ? 'Unpin session' : 'Pin session';
    pinBtn.onclick = async e => {
      e.stopPropagation();
      try { await marksClient.postMark({ subject: `session:${sess.id}`, kind: 'showcase', action: 'toggle' }); } catch (_) {}
    };

    const tagBtn = document.createElement('button');
    tagBtn.type = 'button';
    tagBtn.className = 'v2-mark-btn' + ((sm.tags && sm.tags.length) ? ' active' : '');
    tagBtn.textContent = '🏷';
    tagBtn.title = 'Tag session';
    tagBtn.onclick = e => {
      e.stopPropagation();
      marksClient.openTagPopover(tagBtn, `session:${sess.id}`, 'Session tags', {
        getTags: () => currentTagsForSubject(`session:${sess.id}`),
        onError: err => setStatus('Tag write failed: ' + err.message),
      });
    };

    actions.append(renameBtn, starBtn, pinBtn, tagBtn);
    top.append(actions);

    const sub = document.createElement('div');
    sub.className = 'v2-sess-sub';
    const parts = [sess.role, sess.state, sess.turn_count ? `${sess.turn_count}t` : null, M.fmtRelTime(sess.updated_at)].filter(Boolean);
    const metaSpan = document.createElement('span');
    metaSpan.textContent = parts.join(' · ');
    sub.append(metaSpan);
    if (sm.tags && sm.tags.length) {
      const pills = document.createElement('span');
      pills.className = 'v2-tags-inline';
      M.renderTagPills(document, pills, sm.tags, marksClient.getTagDefsMap());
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
    marksClient.closeTagPopover();
    renderProgramDetail();
  }

  function closeProgramDetail() {
    state.activeProgramHandle = null;
    const listView = $('v2-programs-list-view');
    const detailView = $('v2-program-detail-view');
    if (detailView) detailView.hidden = true;
    if (listView) listView.hidden = false;
    marksClient.closeTagPopover();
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
    starBtn.onclick = async () => { try { await marksClient.postMark({ subject: subj, kind: 'star', action: 'toggle' }); } catch (_) {} };

    const keepBtn = document.createElement('button');
    keepBtn.type = 'button';
    keepBtn.className = 'v2-mark-btn' + (pm.keep ? ' active v2-keep-on' : '');
    keepBtn.textContent = pm.keep ? 'Kept ✓' : 'Keep';
    keepBtn.disabled = !pm.starred;
    keepBtn.title = pm.starred ? 'Toggle Keep mark on this starred program' : 'Star the program first (Keep never invents a star)';
    keepBtn.onclick = async () => { try { await marksClient.postMark({ subject: subj, kind: 'keep', action: 'toggle' }); } catch (_) {} };

    const pinBtn = document.createElement('button');
    pinBtn.type = 'button';
    pinBtn.className = 'v2-mark-btn' + (pm.pinned ? ' active' : '');
    pinBtn.textContent = pm.pinned ? '📌 Pinned' : '📌 Pin';
    pinBtn.onclick = async () => { try { await marksClient.postMark({ subject: subj, kind: 'showcase', action: 'toggle' }); } catch (_) {} };

    const bmBtn = document.createElement('button');
    bmBtn.type = 'button';
    bmBtn.className = 'v2-mark-btn' + (pm.bookmarked ? ' active' : '');
    bmBtn.textContent = pm.bookmarked ? '🔖 Bookmarked' : '🔖 Bookmark';
    bmBtn.onclick = async () => { try { await marksClient.postMark({ subject: subj, kind: 'bookmark', action: 'toggle' }); } catch (_) {} };

    const tagBtn = document.createElement('button');
    tagBtn.type = 'button';
    tagBtn.className = 'v2-mark-btn' + ((pm.tags && pm.tags.length) ? ' active' : '');
    tagBtn.textContent = '🏷 Tags';
    tagBtn.onclick = e => {
      e.stopPropagation();
      marksClient.openTagPopover(tagBtn, subj, 'Program tags', {
        getTags: () => currentTagsForSubject(subj),
        onError: err => setStatus('Tag write failed: ' + err.message),
      });
    };

    marksBar.append(starBtn, keepBtn, pinBtn, bmBtn, tagBtn);
    if (pm.tags && pm.tags.length) {
      const pills = document.createElement('span');
      pills.className = 'v2-tags-inline';
      M.renderTagPills(document, pills, pm.tags, marksClient.getTagDefsMap());
      marksBar.append(pills);
    }

    header.append(title, meta, marksBar);

    if (sessHead) sessHead.textContent = `Sessions (${sessions.length})`;
    const frag = document.createDocumentFragment();
    for (const s of sessions) frag.append(buildSessionRow(s));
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
    if (Array.isArray(data.tag_defs)) marksClient.setTagDefs(data.tag_defs);
    if (typeof data.round_reads_since === 'number') marksClient.setRoundReadsSince(data.round_reads_since);

    if (state.activeProgramHandle) renderProgramDetail();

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
      starBtn.onclick = async e => { e.stopPropagation(); try { await marksClient.postMark({ subject: subj, kind: 'star', action: 'toggle' }); } catch (_) {} };

      const pinBtn = document.createElement('button');
      pinBtn.type = 'button';
      pinBtn.className = 'v2-mark-btn' + (pm.pinned ? ' active' : '');
      pinBtn.textContent = '📌';
      pinBtn.title = pm.pinned ? 'Unpin program' : 'Pin program';
      pinBtn.onclick = async e => { e.stopPropagation(); try { await marksClient.postMark({ subject: subj, kind: 'showcase', action: 'toggle' }); } catch (_) {} };

      const bmBtn = document.createElement('button');
      bmBtn.type = 'button';
      bmBtn.className = 'v2-mark-btn' + (pm.bookmarked ? ' active' : '');
      bmBtn.textContent = '🔖';
      bmBtn.title = pm.bookmarked ? 'Remove bookmark' : 'Bookmark program';
      bmBtn.onclick = async e => { e.stopPropagation(); try { await marksClient.postMark({ subject: subj, kind: 'bookmark', action: 'toggle' }); } catch (_) {} };

      const tagBtn = document.createElement('button');
      tagBtn.type = 'button';
      tagBtn.className = 'v2-mark-btn' + ((pm.tags && pm.tags.length) ? ' active' : '');
      tagBtn.textContent = '🏷';
      tagBtn.title = 'Tag program';
      tagBtn.onclick = e => {
        e.stopPropagation();
        marksClient.openTagPopover(tagBtn, subj, 'Program tags', {
          getTags: () => currentTagsForSubject(subj),
          onError: err => setStatus('Tag write failed: ' + err.message),
        });
      };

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
        M.renderTagPills(document, pills, pm.tags, marksClient.getTagDefsMap());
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

  async function pollPrograms(force = false) {
    if (!force && (document.hidden || !state.visible || state.progBusy)) return;
    state.progBusy = true;
    try {
      const data = await marksClient.fetchJson('/api/v2/programs');
      if (force || data.rev !== state.programsRev) {
        state.programsRev = data.rev;
        renderPrograms(data);
      }
    } catch (err) {
      const st = $('v2-programs-status');
      if (st) st.textContent = err.unavailable ? M.UNAVAIL_MSG : ('V2 unavailable: ' + err.message);
    } finally {
      state.progBusy = false;
    }
  }

  function setStandaloneRoundsOpen(on) {
    state.roundsOpen = !!on;
    const pane = $('v2-rounds-pane');
    if (pane) pane.hidden = !state.roundsOpen;
    document.body.classList.toggle('rounds-open', state.roundsOpen);
    if (convCtrl) convCtrl.setRoundsOpenState(state.roundsOpen);
    if (roundsCtrl) roundsCtrl.setVisible(state.roundsOpen);
  }

  function wire() {
    const pasteIn = $('v2-paste-input');
    const pasteGo = $('v2-paste-go');
    const doPaste = () => {
      const id = M.extractId(pasteIn && pasteIn.value);
      if (id) {
        chooseSession(id, true);
        if (pasteIn) pasteIn.value = '';
      } else {
        setStatus('Could not find a session ID (cc-…, ses_…, agy-…, or UUID) in pasted text.');
      }
    };
    if (pasteGo) pasteGo.onclick = doPaste;
    if (pasteIn) pasteIn.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); doPaste(); } });

    const progRefresh = $('v2-programs-refresh');
    if (progRefresh) progRefresh.onclick = () => void pollPrograms(true);
    const detailRefresh = $('v2-detail-refresh');
    if (detailRefresh) detailRefresh.onclick = () => void pollPrograms(true);
    const backBtn = $('v2-program-back');
    if (backBtn) backBtn.onclick = () => closeProgramDetail();

    for (const btn of document.querySelectorAll('#v2-prog-filters .v2-filter-btn')) {
      btn.onclick = () => {
        state.programFilter = btn.dataset.filter || 'all';
        if (state.programsData) renderPrograms(state.programsData);
      };
    }

    document.addEventListener('keydown', e => {
      if (e.key === 'Escape' && state.activeProgramHandle && document.activeElement?.tagName !== 'INPUT') {
        closeProgramDetail();
      }
    });

    if (!embedPrograms && globalThis.opcV2Conversation && globalThis.opcV2Rounds) {
      convCtrl = globalThis.opcV2Conversation.mountV2Conversation($('v2-conv-host'), {
        marksClient,
        showManagersDropdown: true,
        showPasteForm: false,
        showNewButtons: true,
        showRoundsToggle: true,
        callbacks: {
          onSelectSession: sid => chooseSession(sid, false),
          onToggleRounds: () => setStandaloneRoundsOpen(!state.roundsOpen),
          onNewSession: kind => {
            const target = location.port === '9911' ? '/' : 'http://127.0.0.1:9911/';
            setStatus(`New ${kind === 'sub' ? 'sub-session' : 'Manager session'} creation runs through V1's Manager App (${target}).`);
          },
        },
      });
      roundsCtrl = globalThis.opcV2Rounds.mountV2Rounds($('v2-rounds-host'), {
        marksClient,
        visible: false,
        callbacks: {
          onJumpTurn: ({ sessionId, subject, seq }) => {
            if (sessionId) chooseSession(sessionId, false);
            if (convCtrl) convCtrl.jumpToTurn({ sessionId: sessionId || state.selectedId, subject: subject || null, seq: typeof seq === 'number' ? seq : null });
          },
          onJumpLatest: () => {
            if (convCtrl) convCtrl.jumpLatest();
          },
        },
      });
    }

    marksClient.subscribe(ev => {
      if (ev.type === 'marks') {
        void pollPrograms(true);
        if (embedPrograms) postToParent({ type: 'v2-marks-changed', sessionId: state.selectedId || null });
      }
    });

    // Narrow ?embed=programs same-origin bridge (retired in Stage B when Programs moves direct-mount).
    if (embedPrograms) {
      window.addEventListener('message', event => {
        if (event.origin !== SAME_ORIGIN || !event.data || event.data.schemaVersion !== 1) return;
        const m = event.data;
        if (m.type === 'v2-active-session' && m.sessionId) {
          state.selectedId = M.extractId(m.sessionId);
          highlightSelectedInSidebar();
        } else if (m.type === 'v2-marks-changed') {
          void pollPrograms(true);
        } else if (m.type === 'v2-visibility') {
          state.visible = !!m.visible;
          if (state.visible) void pollPrograms(true);
        }
      });
    }

    document.addEventListener('visibilitychange', () => {
      if (!document.hidden && state.visible) void pollPrograms(false);
    });

    const initialSid = params.get('sid') || (location.hash ? location.hash.slice(1) : '');
    if (initialSid) chooseSession(initialSid, false);
    if (!embedPrograms) {
      window.addEventListener('hashchange', () => {
        const h = location.hash ? location.hash.slice(1) : '';
        if (h) chooseSession(h, false);
      });
    }

    void pollPrograms(true);
    setInterval(() => void pollPrograms(false), 3000);
    if (embedPrograms) postToParent({ type: 'v2-ready', embed: 'programs' });
  }

  wire();
})();
