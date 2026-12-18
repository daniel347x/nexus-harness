/* Manager App v2 shared direct-mount Programs pane (Room-only).
 * Mounted directly in desktop sessions.html (#v2-programs-host), phone /m (#m-programs-host),
 * and /v2/ (#v2-programs-host) with zero iframes and strictly .v2-mount-scoped DOM.
 *
 * Strictly Room-only (D-63 / D-94):
 * - Programs, card_summary, seat_cards, time_spark, and capabilities from GET /api/v2/programs.
 * - Hover/touch program card detail from GET /api/v2/programs/<handle>/card (fail-closed until Room.card).
 * - ONE universal HTML-reports interface via GET /api/v2/reports (fail-closed until Room.reports).
 * - Token spark fails closed on Ticket [ap:M89373] (zero :9911 /api/tokens, zero open_meta).
 */
(() => {
  'use strict';

  const DEFAULT_POLL_MS = 3000;
  const HOVER_DELAY_MS = 220;
  const HOLD_DELAY_MS = 450;

  function fmtDuration(ms) {
    const v = Number(ms);
    if (!Number.isFinite(v) || v <= 0) return '<1m';
    const sec = Math.floor(v / 1000);
    if (sec < 60) return sec + 's';
    const min = Math.floor(sec / 60);
    if (min < 60) return min + 'm';
    const hr = Math.floor(min / 60);
    if (hr < 48) return hr + 'h' + (min % 60 ? ' ' + (min % 60) + 'm' : '');
    const days = Math.floor(hr / 24);
    return days + 'd' + (hr % 24 ? ' ' + (hr % 24) + 'h' : '');
  }

  function fmtTimestamp(val) {
    if (typeof val !== 'number' || !Number.isFinite(val) || val <= 0) return '';
    const ms = val < 1e11 ? val * 1000 : val;
    try {
      return new Date(ms).toLocaleString([], {
        month: 'short',
        day: 'numeric',
        hour: '2-digit',
        minute: '2-digit',
      });
    } catch (_) {
      return '';
    }
  }

  function safeReportHref(raw) {
    if (typeof raw !== 'string') return null;
    const s = raw.trim();
    if (!s) return null;
    if (/^https?:\/\//i.test(s) || (s.startsWith('/') && !s.startsWith('//'))) return s;
    return null;
  }

  function buildTimeSparkEl(doc, timeSpark) {
    const wrap = doc.createElement('span');
    wrap.className = 'v2-spark v2-spark-time';
    const avail = !!(timeSpark && timeSpark.available && Array.isArray(timeSpark.buckets) && timeSpark.buckets.length);
    wrap.dataset.available = String(avail);
    if (!avail) {
      const reason = (timeSpark && timeSpark.reason) || 'no Room.sessions window';
      wrap.title = `Time activity unavailable (${reason})`;
      wrap.setAttribute('aria-label', wrap.title);
      const track = doc.createElement('span');
      track.className = 'v2-spark-unavail';
      wrap.append(track);
      return wrap;
    }
    const buckets = timeSpark.buckets;
    const maxVal = Math.max(1, ...buckets.map(v => Number(v) || 0));
    const dur = fmtDuration(timeSpark.duration_ms);
    const seats = Number(timeSpark.seat_count || 0);
    const active = Number(timeSpark.active_count || 0);
    wrap.title = `Time window: ${dur} · ${seats} Room seat${seats === 1 ? '' : 's'}${active ? ` (${active} active)` : ''}`;
    wrap.setAttribute('aria-label', wrap.title);

    const bars = doc.createElement('span');
    bars.className = 'v2-spark-bars';
    bars.setAttribute('aria-hidden', 'true');
    for (const raw of buckets) {
      const val = Number(raw) || 0;
      const col = doc.createElement('span');
      col.className = 'v2-spark-bar' + (val > 0 ? ' lit' : '');
      const pct = val > 0 ? Math.max(18, Math.round((val / maxVal) * 100)) : 8;
      col.style.height = pct + '%';
      bars.append(col);
    }
    wrap.append(bars);
    return wrap;
  }

  function buildTokenSparkEl(doc, tokenSpark) {
    const wrap = doc.createElement('span');
    wrap.className = 'v2-spark v2-spark-token';
    const avail = !!(tokenSpark && tokenSpark.available && Array.isArray(tokenSpark.series) && tokenSpark.series.length);
    wrap.dataset.available = String(avail);
    if (!avail) {
      const reason = (tokenSpark && tokenSpark.reason) || 'D-63 · Ticket [ap:M89373] not served';
      wrap.title = `Token spark unavailable (${reason})`;
      wrap.setAttribute('aria-label', wrap.title);
      const track = doc.createElement('span');
      track.className = 'v2-spark-unavail';
      wrap.append(track);
      return wrap;
    }
    const series = tokenSpark.series;
    const maxVal = Math.max(1, ...series.map(v => Number(v) || 0));
    wrap.title = `Token usage (${series.length} buckets)`;
    wrap.setAttribute('aria-label', wrap.title);
    const bars = doc.createElement('span');
    bars.className = 'v2-spark-bars';
    bars.setAttribute('aria-hidden', 'true');
    for (const raw of series) {
      const val = Number(raw) || 0;
      const col = doc.createElement('span');
      col.className = 'v2-spark-bar v2-spark-bar-tok' + (val > 0 ? ' lit' : '');
      const pct = val > 0 ? Math.max(18, Math.round((val / maxVal) * 100)) : 8;
      col.style.height = pct + '%';
      bars.append(col);
    }
    wrap.append(bars);
    return wrap;
  }

  function positionFloating(doc, el, anchorEl, mode) {
    const win = doc.defaultView || globalThis;
    const vw = Number(win.innerWidth || 800);
    const vh = Number(win.innerHeight || 600);
    if (mode === 'phone' || vw <= 640) {
      el.classList.add('v2-float-sheet');
      el.style.left = '';
      el.style.top = '';
      return;
    }
    el.classList.remove('v2-float-sheet');
    const rect = anchorEl?.getBoundingClientRect?.();
    if (!rect) return;
    const width = el.offsetWidth || 340;
    const height = el.offsetHeight || 220;
    let left = rect.right + 8;
    if (left + width > vw - 8) left = Math.max(8, rect.left - width - 8);
    if (left + width > vw - 8) left = Math.max(8, vw - width - 8);
    let top = rect.top;
    if (top + height > vh - 8) top = Math.max(8, vh - height - 8);
    el.style.left = Math.round(left) + 'px';
    el.style.top = Math.round(top) + 'px';
  }

  // @beacon[
  //   id=opc-v2@mountV2Programs,
  //   slice_labels=opc-v2,opc-v2-programs,opc-programs,opc-cards-reports,
  //   kind=ast,
  //   comment=Direct-mount shared V2 Programs pane mounted identically on desktop (#v2-programs-host), phone /m (#m-programs-host), and /v2/ over /api/v2/programs: reads Room programs, cards (/api/v2/programs/<handle>/card), and reports (/api/v2/reports) fresh per request with zero client-side caches, renders verbatim sessions.row beside role (omitting null cleanly) in buildSessionRow and inline/hover seat_cards while preserving displayName and rename controls, wires Pause/Unpause/Seal/Unseal/Reopen (/api/program-seal) and session Close (/api/session/close), and surfaces all mark and action errors visibly.,
  // ]
  function mountV2Programs(hostEl, options = {}) {
    if (!hostEl) throw new Error('mountV2Programs requires a host element');
    const M = globalThis.opcV2Marks;
    if (!M) throw new Error('opcV2Marks must be loaded before opcV2Programs');

    const doc = hostEl.ownerDocument || document;
    const win = doc.defaultView || globalThis;
    const marksClient = options.marksClient || M.createMarksClient({ doc });
    const mode = options.mode === 'phone' ? 'phone' : options.mode === 'standalone' ? 'standalone' : 'desktop';
    const callbacks = options.callbacks || {};
    const pollMs = Number(options.pollMs) > 0 ? Number(options.pollMs) : DEFAULT_POLL_MS;
    const showPasteForm = options.showPasteForm !== undefined ? !!options.showPasteForm : mode === 'standalone';
    const showNewButtons = options.showNewButtons !== undefined ? !!options.showNewButtons : (typeof callbacks.onNewSession === 'function');

    const state = {
      mode,
      visible: options.visible !== false,
      activeSessionId: options.sessionId ? M.extractId(options.sessionId) : null,
      programsData: null,
      activeProgramHandle: null,
      programFilter: 'all', // 'all' | 'starred' | 'pinned' | 'bookmarked'
      busy: false,
      destroyed: false,
      hoverEl: null,
      hoverHandle: null,
      hoverTimer: null,
      hoverCloseTimer: null,
      reportsEl: null,
      reportsAnchor: null,
    };

    const mkOpId = () => (globalThis.crypto?.randomUUID?.() || (`v2op-${Date.now()}-${Math.random().toString(36).slice(2)}`));

    function describeDoorError(label, err) {
      if (err && (err.status === 403 || err.data?.error === 'dan_door_required')) {
        if (err.data?.error === 'dan_door_required' || /dan_door_required/.test(err.message || '')) {
          return `${label} requires a Dan door (pair this device or use Cloudflare Access).`;
        }
      }
      return `${label} failed: ${err?.message || String(err)}`;
    }

    async function toggleMarkWithFeedback(payload, label) {
      try {
        await marksClient.postMark(payload);
      } catch (err) {
        setStatus(describeDoorError(label, err));
      }
    }

    async function runProgramSealAction(handle, action, label) {
      try {
        await marksClient.fetchJson('/api/program-seal', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ program: handle, action, operationId: mkOpId() }),
        });
        setStatus(`${label} sent for ${handle}.`);
        void pollPrograms(true);
      } catch (err) {
        setStatus(describeDoorError(label, err));
      }
    }

    async function runSessionCloseAction(sid) {
      try {
        await marksClient.fetchJson('/api/session/close', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ targetRef: sid }),
        });
        setStatus(`Close requested for ${sid}.`);
        void pollPrograms(true);
      } catch (err) {
        setStatus(describeDoorError('Session close', err));
      }
    }

    const root = doc.createElement('div');
    root.className = `v2-mount v2-programs-mount v2-programs-mode-${mode}`;
    root.dataset.mode = mode;

    // Optional paste-ID bar (standalone / explicit)
    let pasteIn = null;
    if (showPasteForm) {
      const pasteBar = doc.createElement('div');
      pasteBar.className = 'v2-paste-bar';
      pasteIn = doc.createElement('input');
      pasteIn.type = 'text';
      pasteIn.spellcheck = false;
      pasteIn.autocomplete = 'off';
      pasteIn.placeholder = 'Paste ID (cc-…, ses_…, agy-…, UUID)';
      pasteIn.setAttribute('aria-label', 'Paste session ID');
      const pasteGo = doc.createElement('button');
      pasteGo.type = 'button';
      pasteGo.className = 'v2-mini';
      pasteGo.textContent = 'Go';
      const doPaste = () => {
        const id = M.extractId(pasteIn.value);
        if (id) {
          selectSession(id);
          pasteIn.value = '';
        } else {
          setStatus('Could not find a session ID (cc-…, ses_…, agy-…, or UUID).');
        }
      };
      pasteGo.onclick = doPaste;
      pasteIn.addEventListener('keydown', e => {
        if (e.key === 'Enter') { e.preventDefault(); doPaste(); }
      });
      pasteBar.append(pasteIn, pasteGo);
      root.append(pasteBar);
    }

    // ---- List view ----
    const listView = doc.createElement('div');
    listView.className = 'v2-programs-view v2-programs-list-view';

    const sideMeta = doc.createElement('div');
    sideMeta.className = 'v2-side-meta';
    const statusEl = doc.createElement('span');
    statusEl.className = 'v2-programs-status';
    statusEl.setAttribute('role', 'status');
    statusEl.textContent = 'Loading…';

    const metaActions = doc.createElement('span');
    metaActions.className = 'v2-side-meta-actions';
    if (showNewButtons && typeof callbacks.onNewSession === 'function') {
      const newMgrBtn = doc.createElement('button');
      newMgrBtn.type = 'button';
      newMgrBtn.className = 'v2-mini';
      newMgrBtn.textContent = '＋ New';
      newMgrBtn.title = 'Start a new Manager session';
      newMgrBtn.onclick = () => callbacks.onNewSession('manager');

      const newSubBtn = doc.createElement('button');
      newSubBtn.type = 'button';
      newSubBtn.className = 'v2-mini';
      newSubBtn.textContent = '↳ Sub';
      newSubBtn.title = 'Start a new sub-session';
      newSubBtn.onclick = () => callbacks.onNewSession('sub');
      metaActions.append(newMgrBtn, newSubBtn);
    }
    const refreshBtn = doc.createElement('button');
    refreshBtn.type = 'button';
    refreshBtn.className = 'v2-mini';
    refreshBtn.textContent = '⟳';
    refreshBtn.title = 'Refresh programs';
    refreshBtn.setAttribute('aria-label', 'Refresh programs');
    refreshBtn.onclick = () => void pollPrograms(true);
    metaActions.append(refreshBtn);
    sideMeta.append(statusEl, metaActions);

    const filterBar = doc.createElement('div');
    filterBar.className = 'v2-prog-filters';
    filterBar.setAttribute('role', 'group');
    filterBar.setAttribute('aria-label', 'Filter programs by mark');
    const filterButtons = new Map();
    for (const [key, label, title] of [
      ['all', 'All', 'All active programs'],
      ['starred', '★', 'Starred programs'],
      ['pinned', '📌', 'Pinned programs'],
      ['bookmarked', '🔖', 'Bookmarked programs'],
    ]) {
      const b = doc.createElement('button');
      b.type = 'button';
      b.className = 'v2-filter-btn' + (key === 'all' ? ' active' : '');
      b.dataset.filter = key;
      b.textContent = label;
      b.title = title;
      b.onclick = () => {
        state.programFilter = key;
        if (state.programsData) renderPrograms(state.programsData);
      };
      filterButtons.set(key, b);
      filterBar.append(b);
    }

    const legend = doc.createElement('div');
    legend.className = 'v2-prog-legend';
    legend.title = 'A yellow border means Room reports an active turn (turn_live) on this program right now.';
    const swatch = doc.createElement('span');
    swatch.className = 'v2-legend-swatch';
    swatch.setAttribute('aria-hidden', 'true');
    const legendTxt = doc.createElement('span');
    legendTxt.textContent = 'Yellow border = active turn right now';
    legend.append(swatch, legendTxt);

    const listScroll = doc.createElement('div');
    listScroll.className = 'v2-programs-scroll';
    const progSecHead = doc.createElement('div');
    progSecHead.className = 'v2-section-head';
    progSecHead.textContent = 'Programs';
    const progListEl = doc.createElement('div');
    progListEl.className = 'v2-programs-list';
    const recentSecHead = doc.createElement('div');
    recentSecHead.className = 'v2-section-head';
    recentSecHead.textContent = 'Recent / Freestanding';
    const recentListEl = doc.createElement('div');
    recentListEl.className = 'v2-recent-list';
    listScroll.append(progSecHead, progListEl, recentSecHead, recentListEl);

    listView.append(sideMeta, filterBar, legend, listScroll);

    // ---- Program detail view ----
    const detailView = doc.createElement('div');
    detailView.className = 'v2-programs-view v2-program-detail-view';
    detailView.hidden = true;

    const detailNav = doc.createElement('div');
    detailNav.className = 'v2-detail-nav';
    const backBtn = doc.createElement('button');
    backBtn.type = 'button';
    backBtn.className = 'v2-btn v2-back-btn';
    backBtn.textContent = '← Programs';
    backBtn.title = 'Back to Programs (Esc)';
    backBtn.onclick = () => closeProgramDetail();

    const detailHandleChip = doc.createElement('button');
    detailHandleChip.type = 'button';
    detailHandleChip.className = 'v2-meta-chip v2-detail-handle-btn';
    detailHandleChip.title = 'Open program in View';
    detailHandleChip.onclick = () => {
      if (!state.activeProgramHandle) return;
      if (typeof callbacks.onOpenProgram === 'function') callbacks.onOpenProgram(state.activeProgramHandle);
      else if (typeof callbacks.onOpenView === 'function') callbacks.onOpenView(state.activeProgramHandle, { from: 'programs' });
    };

    const detailSpacer = doc.createElement('span');
    detailSpacer.className = 'v2-spacer';

    const detailReportsBtn = doc.createElement('button');
    detailReportsBtn.type = 'button';
    detailReportsBtn.className = 'v2-mini v2-prog-reports-btn';
    detailReportsBtn.textContent = '📑';
    detailReportsBtn.title = 'HTML reports (Room.reports)';
    detailReportsBtn.setAttribute('aria-label', 'HTML reports');
    detailReportsBtn.onclick = e => {
      e.stopPropagation();
      if (state.activeProgramHandle) void openReportsPopover(state.activeProgramHandle, detailReportsBtn);
    };

    const detailRefreshBtn = doc.createElement('button');
    detailRefreshBtn.type = 'button';
    detailRefreshBtn.className = 'v2-mini';
    detailRefreshBtn.textContent = '⟳';
    detailRefreshBtn.title = 'Refresh';
    detailRefreshBtn.setAttribute('aria-label', 'Refresh program detail');
    detailRefreshBtn.onclick = () => void pollPrograms(true);

    detailNav.append(backBtn, detailHandleChip, detailSpacer, detailReportsBtn, detailRefreshBtn);

    const detailHeader = doc.createElement('div');
    detailHeader.className = 'v2-detail-header';

    const detailScroll = doc.createElement('div');
    detailScroll.className = 'v2-programs-scroll';
    const detailSessHead = doc.createElement('div');
    detailSessHead.className = 'v2-section-head';
    detailSessHead.textContent = 'Sessions';
    const detailSessList = doc.createElement('div');
    detailSessList.className = 'v2-program-sessions-list';
    detailScroll.append(detailSessHead, detailSessList);

    detailView.append(detailNav, detailHeader, detailScroll);

    root.append(listView, detailView);
    hostEl.replaceChildren(root);

    function setStatus(msg) {
      if (statusEl && msg) statusEl.textContent = msg;
    }

    function capabilities() {
      const caps = state.programsData && state.programsData.capabilities;
      return (caps && typeof caps === 'object') ? caps : {
        card: false,
        program_cards: false,
        reports: false,
        owed: false,
        card_summary: false,
      };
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

    function highlightSelected() {
      for (const el of root.querySelectorAll('.v2-sess-row, .v2-seat-line')) {
        el.classList.toggle('selected', !!state.activeSessionId && el.dataset.sid === state.activeSessionId);
      }
    }

    function selectSession(rawId) {
      const sid = M.extractId(rawId) || (typeof rawId === 'string' && rawId.trim() ? rawId.trim() : null);
      if (!sid) return;
      closeHoverCard();
      closeReportsPopover();
      state.activeSessionId = sid;
      highlightSelected();
      if (typeof callbacks.onSelectSession === 'function') callbacks.onSelectSession(sid);
    }

    // ---- Hover / Touch Program Card (Room.card fail-closed) ----
    function clearHoverTimers() {
      if (state.hoverTimer) { clearTimeout(state.hoverTimer); state.hoverTimer = null; }
      if (state.hoverCloseTimer) { clearTimeout(state.hoverCloseTimer); state.hoverCloseTimer = null; }
    }

    function closeHoverCard() {
      clearHoverTimers();
      if (state.hoverEl) {
        state.hoverEl.remove();
        state.hoverEl = null;
      }
      state.hoverHandle = null;
    }

    function scheduleCloseHoverCard() {
      if (state.mode === 'phone') return;
      if (state.hoverCloseTimer) clearTimeout(state.hoverCloseTimer);
      state.hoverCloseTimer = setTimeout(() => closeHoverCard(), 160);
    }

    async function openHoverCard(prog, anchorEl, { pinned = false } = {}) {
      if (state.destroyed || !prog) return;
      clearHoverTimers();
      closeHoverCard();
      state.hoverHandle = prog.handle;

      const cardEl = doc.createElement('section');
      cardEl.className = 'v2-mount v2-prog-hover-card';
      cardEl.setAttribute('role', pinned || mode === 'phone' ? 'dialog' : 'tooltip');
      cardEl.setAttribute('aria-label', `Program card: ${prog.name || prog.handle}`);
      cardEl.dataset.handle = prog.handle;

      if (mode !== 'phone' && !pinned) {
        cardEl.addEventListener('pointerenter', () => {
          if (state.hoverCloseTimer) { clearTimeout(state.hoverCloseTimer); state.hoverCloseTimer = null; }
        });
        cardEl.addEventListener('pointerleave', () => scheduleCloseHoverCard());
      }

      const head = doc.createElement('div');
      head.className = 'v2-float-head';
      const titleWrap = doc.createElement('div');
      titleWrap.className = 'v2-float-title-wrap';
      const titleEl = doc.createElement('strong');
      titleEl.className = 'v2-float-title';
      titleEl.textContent = prog.name || prog.handle;
      const chip = doc.createElement('span');
      chip.className = 'v2-meta-chip';
      chip.textContent = prog.handle;
      const stChip = doc.createElement('span');
      const progStatus = String(prog.status || 'UNKNOWN');
      stChip.className = 'v2-prog-status v2-prog-status-' + progStatus.toLowerCase();
      stChip.textContent = progStatus;
      titleWrap.append(titleEl, chip, stChip);

      const closeBtn = doc.createElement('button');
      closeBtn.type = 'button';
      closeBtn.className = 'v2-mini v2-float-close';
      closeBtn.textContent = '✕';
      closeBtn.setAttribute('aria-label', 'Close program card');
      closeBtn.onclick = e => { e.stopPropagation(); closeHoverCard(); };
      head.append(titleWrap, closeBtn);

      const body = doc.createElement('div');
      body.className = 'v2-float-body';

      // Always show live card_summary from Room.programs() when present.
      if (prog.card_summary && typeof prog.card_summary.text === 'string' && prog.card_summary.text.trim()) {
        const sumBox = doc.createElement('div');
        sumBox.className = 'v2-card-section';
        const lbl = doc.createElement('div');
        lbl.className = 'v2-card-label';
        lbl.textContent = prog.card_summary.source ? `Summary (${prog.card_summary.source})` : 'Summary';
        const txt = doc.createElement('div');
        txt.className = 'v2-card-text';
        txt.textContent = prog.card_summary.text;
        sumBox.append(lbl, txt);
        body.append(sumBox);
      }

      // Dynamic Room.card detail section (auto-lights when capabilities.card === true, fail-closed otherwise).
      const detailSlot = doc.createElement('div');
      detailSlot.className = 'v2-card-detail-slot';
      const caps = capabilities();
      if (caps.card) {
        const loading = doc.createElement('div');
        loading.className = 'v2-dim';
        loading.textContent = 'Reading program card from Room…';
        detailSlot.append(loading);
      } else {
        const unavail = doc.createElement('div');
        unavail.className = 'v2-dim v2-card-unavail';
        unavail.textContent = 'Full card detail unavailable (Room.card not on the running engine).';
        detailSlot.append(unavail);
      }
      body.append(detailSlot);

      // Show RAM seat lines cleanly.
      const seats = Array.isArray(prog.seat_cards) ? prog.seat_cards : [];
      if (seats.length) {
        const seatsBox = doc.createElement('div');
        seatsBox.className = 'v2-card-section';
        const lbl = doc.createElement('div');
        lbl.className = 'v2-card-label';
        lbl.textContent = `Seats (${Number(prog.seat_count || seats.length)})`;
        seatsBox.append(lbl);
        for (const seat of seats) {
          const sline = doc.createElement('div');
          sline.className = 'v2-card-seat-item';
          sline.append(M.runtimeBadge(doc, seat.runtime));
          const sname = doc.createElement('span');
          sname.className = 'v2-card-seat-name';
          sname.textContent = seat.name || seat.id;
          const smeta = doc.createElement('span');
          smeta.className = 'v2-dim';
          smeta.textContent = [seat.role, seat.row, seat.state, M.fmtRelTime(seat.last_ms)].filter(Boolean).join(' · ');
          sline.append(sname, smeta);
          seatsBox.append(sline);
        }
        body.append(seatsBox);
      }

      const foot = doc.createElement('div');
      foot.className = 'v2-float-foot';
      const openSessBtn = doc.createElement('button');
      openSessBtn.type = 'button';
      openSessBtn.className = 'v2-mini';
      openSessBtn.textContent = 'Sessions ›';
      openSessBtn.onclick = e => {
        e.stopPropagation();
        closeHoverCard();
        openProgramDetail(prog.handle);
      };
      const repBtn = doc.createElement('button');
      repBtn.type = 'button';
      repBtn.className = 'v2-mini';
      repBtn.textContent = '📑 Reports';
      repBtn.onclick = e => {
        e.stopPropagation();
        closeHoverCard();
        void openReportsPopover(prog.handle, anchorEl);
      };
      foot.append(openSessBtn, repBtn);
      if (typeof callbacks.onOpenProgram === 'function' || typeof callbacks.onOpenView === 'function') {
        const viewBtn = doc.createElement('button');
        viewBtn.type = 'button';
        viewBtn.className = 'v2-mini';
        viewBtn.textContent = 'View ↗';
        viewBtn.onclick = e => {
          e.stopPropagation();
          closeHoverCard();
          if (typeof callbacks.onOpenProgram === 'function') callbacks.onOpenProgram(prog.handle);
          else callbacks.onOpenView(prog.handle, { from: 'programs' });
        };
        foot.append(viewBtn);
      }

      cardEl.append(head, body, foot);
      doc.body.append(cardEl);
      state.hoverEl = cardEl;
      positionFloating(doc, cardEl, anchorEl, mode);

      if (!caps.card) return;
      let res;
      try {
        res = await marksClient.fetchJson(`/api/v2/programs/${encodeURIComponent(prog.handle)}/card`);
      } catch (err) {
        res = { ok: false, available: false, reason: err.message || 'Card read failed', card: null, owed: [], reports: [] };
      }
      if (state.destroyed || state.hoverEl !== cardEl || state.hoverHandle !== prog.handle) return;
      detailSlot.replaceChildren();
      if (!res || !res.available) {
        const msg = doc.createElement('div');
        msg.className = 'v2-dim v2-card-unavail';
        msg.textContent = (res && res.reason) || 'Program card unavailable.';
        detailSlot.append(msg);
      } else if (!res.card) {
        const msg = doc.createElement('div');
        msg.className = 'v2-dim';
        msg.textContent = 'No typed program card recorded yet.';
        detailSlot.append(msg);
      } else {
        const c = res.card;
        for (const [label, val] of [
          ['Purpose', c.purpose_text],
          ['Progress', c.progress_text],
          ['Result', c.result_text || c.result_state],
        ]) {
          if (!val) continue;
          const sec = doc.createElement('div');
          sec.className = 'v2-card-section';
          const l = doc.createElement('div');
          l.className = 'v2-card-label';
          l.textContent = label;
          const t = doc.createElement('div');
          t.className = 'v2-card-text';
          t.textContent = String(val);
          sec.append(l, t);
          detailSlot.append(sec);
        }
        const owed = Array.isArray(res.owed) ? res.owed : [];
        if (owed.length) {
          const sec = doc.createElement('div');
          sec.className = 'v2-card-section';
          const l = doc.createElement('div');
          l.className = 'v2-card-label';
          l.textContent = `Owed (${owed.length})`;
          sec.append(l);
          for (const item of owed.slice(0, 5)) {
            const row = doc.createElement('div');
            row.className = 'v2-card-owed-row';
            row.textContent = [item.actor, item.summary || item.title || item.action_kind || item.state].filter(Boolean).join(': ');
            sec.append(row);
          }
          detailSlot.append(sec);
        }
      }
      positionFloating(doc, cardEl, anchorEl, mode);
    }

    // ---- ONE Universal HTML-Reports Popover (strictly GET /api/v2/reports) ----
    function closeReportsPopover() {
      if (state.reportsEl) {
        state.reportsEl.remove();
        state.reportsEl = null;
      }
      if (state.reportsAnchor) {
        state.reportsAnchor.setAttribute('aria-expanded', 'false');
        state.reportsAnchor = null;
      }
    }

    async function openReportsPopover(handle, anchorEl) {
      if (state.destroyed || !handle) return;
      const same = state.reportsEl && state.reportsAnchor === anchorEl;
      closeReportsPopover();
      closeHoverCard();
      if (same) return;

      const pop = doc.createElement('section');
      pop.className = 'v2-mount v2-reports-popover';
      pop.setAttribute('role', 'dialog');
      pop.setAttribute('aria-label', `HTML reports for ${handle}`);
      pop.dataset.handle = handle;

      const head = doc.createElement('div');
      head.className = 'v2-float-head';
      const title = doc.createElement('strong');
      title.className = 'v2-float-title';
      title.textContent = `📑 HTML Reports · ${handle}`;
      const closeBtn = doc.createElement('button');
      closeBtn.type = 'button';
      closeBtn.className = 'v2-mini v2-float-close';
      closeBtn.textContent = '✕';
      closeBtn.setAttribute('aria-label', 'Close HTML reports');
      closeBtn.onclick = e => { e.stopPropagation(); closeReportsPopover(); };
      head.append(title, closeBtn);

      const body = doc.createElement('div');
      body.className = 'v2-float-body v2-reports-body';
      const caps = capabilities();
      if (!caps.reports) {
        const msg = doc.createElement('div');
        msg.className = 'v2-dim v2-reports-unavail';
        msg.textContent = 'HTML reports unavailable — Room.reports not on the running engine (D-63 fail-closed).';
        body.append(msg);
      } else {
        const loading = doc.createElement('div');
        loading.className = 'v2-dim';
        loading.textContent = 'Loading HTML reports from Room.reports…';
        body.append(loading);
      }

      pop.append(head, body);
      doc.body.append(pop);
      state.reportsEl = pop;
      state.reportsAnchor = anchorEl || null;
      if (anchorEl) anchorEl.setAttribute('aria-expanded', 'true');
      positionFloating(doc, pop, anchorEl, mode);

      if (!caps.reports) return;
      let res;
      try {
        res = await marksClient.fetchJson(`/api/v2/reports?home_program=${encodeURIComponent(handle)}`);
      } catch (err) {
        res = { ok: false, available: false, reason: err.message || 'Reports read failed', items: [] };
      }
      if (state.destroyed || state.reportsEl !== pop) return;
      body.replaceChildren();
      if (!res || !res.available) {
        const msg = doc.createElement('div');
        msg.className = 'v2-dim v2-reports-unavail';
        msg.textContent = (res && res.reason) || 'HTML reports unavailable.';
        body.append(msg);
      } else if (!Array.isArray(res.items) || !res.items.length) {
        const msg = doc.createElement('div');
        msg.className = 'v2-dim';
        msg.textContent = `No HTML reports recorded for ${handle}.`;
        body.append(msg);
      } else {
        const list = doc.createElement('ul');
        list.className = 'v2-reports-list';
        for (const item of res.items) {
          const li = doc.createElement('li');
          li.className = 'v2-report-row';
          const rowTop = doc.createElement('div');
          rowTop.className = 'v2-report-top';

          const href = safeReportHref(item.artifact_path);
          const nameEl = doc.createElement(href ? 'a' : 'span');
          nameEl.className = 'v2-report-title';
          nameEl.textContent = item.title || item.report_ap || 'Untitled report';
          if (href) {
            nameEl.href = href;
            nameEl.target = '_blank';
            nameEl.rel = 'noopener';
            nameEl.onclick = e => e.stopPropagation();
          }
          const stEl = doc.createElement('span');
          stEl.className = 'v2-meta-chip';
          stEl.textContent = item.state || 'open';
          rowTop.append(nameEl, stEl);

          const metaRow = doc.createElement('div');
          metaRow.className = 'v2-report-meta';
          const parts = [item.report_ap, fmtTimestamp(item.created_at), item.trigger_kind].filter(Boolean);
          const metaTxt = doc.createElement('span');
          metaTxt.className = 'v2-dim';
          metaTxt.textContent = parts.join(' · ');
          metaRow.append(metaTxt);

          const openBtn = doc.createElement('button');
          openBtn.type = 'button';
          openBtn.className = 'v2-mini';
          openBtn.textContent = 'View ↗';
          openBtn.onclick = e => {
            e.stopPropagation();
            closeReportsPopover();
            if (typeof callbacks.onOpenReport === 'function') callbacks.onOpenReport(item, item.links || []);
            else if (typeof callbacks.onOpenView === 'function' && item.report_ap) callbacks.onOpenView(item.report_ap, { from: 'programs' });
          };
          metaRow.append(openBtn);
          li.append(rowTop, metaRow);

          if (Array.isArray(item.links) && item.links.length) {
            const linksRow = doc.createElement('div');
            linksRow.className = 'v2-report-links';
            for (const lk of item.links) {
              if (!lk || !lk.target_ap) continue;
              const lkBtn = doc.createElement('button');
              lkBtn.type = 'button';
              lkBtn.className = 'v2-mini v2-report-link-chip';
              lkBtn.textContent = (lk.link_kind ? `${lk.link_kind}: ` : '') + lk.target_ap;
              lkBtn.onclick = e => {
                e.stopPropagation();
                closeReportsPopover();
                if (typeof callbacks.onOpenView === 'function') callbacks.onOpenView(lk.target_ap, { from: 'programs' });
                else if (typeof callbacks.onOpenReport === 'function') callbacks.onOpenReport(item, item.links);
              };
              linksRow.append(lkBtn);
            }
            if (linksRow.childNodes.length) li.append(linksRow);
          }
          list.append(li);
        }
        body.append(list);
      }
      positionFloating(doc, pop, anchorEl, mode);
    }

    // ---- Session row builder ----
    // @beacon[
    //   id=opc-v2@buildSessionRow,
    //   slice_labels=opc-v2,opc-v2-programs,
    //   kind=ast,
    //   comment=Render one program or recent session row in the V2 Programs pane: displays displayName (name or label or id), rename/star/pin/tag/close actions, and a subline showing role, verbatim sessions.row when non-null, state, turn_count and relative time.,
    // ]
    function buildSessionRow(sess) {
      const row = doc.createElement('div');
      row.className = 'v2-sess-row' + (sess.id === state.activeSessionId ? ' selected' : '');
      row.dataset.sid = sess.id;
      row.tabIndex = 0;
      row.setAttribute('role', 'button');
      const sm = sess.marks || {};
      const displayName = sess.display_name || sm.name || sess.title || sess.id;
      row.title = `${displayName}${sess.title && sess.title !== displayName ? '\nRaw: ' + sess.title : ''}\n${sess.id}`;

      const top = doc.createElement('div');
      top.className = 'v2-sess-top';
      if (sess.state === 'open' || sess.turn_live) {
        const dot = doc.createElement('span');
        dot.className = 'v2-dot-open';
        dot.title = sess.turn_live ? 'Active turn right now' : 'Open session';
        top.append(dot);
      }
      top.append(M.runtimeBadge(doc, sess.runtime));
      const title = doc.createElement('span');
      title.className = 'v2-sess-title';
      title.textContent = displayName;
      top.append(title);

      const actions = doc.createElement('span');
      actions.className = 'v2-sess-actions';

      const renameBtn = doc.createElement('button');
      renameBtn.type = 'button';
      renameBtn.className = 'v2-mark-btn' + (sm.name ? ' active' : '');
      renameBtn.textContent = '✎';
      renameBtn.title = sm.name ? `Rename session (currently "${sm.name}")` : 'Set session display name';
      renameBtn.onclick = e => {
        e.stopPropagation();
        const existing = row.querySelector('.v2-row-rename');
        if (existing) { existing.remove(); return; }
        const form = doc.createElement('form');
        form.className = 'v2-rename-form v2-row-rename';
        const inp = doc.createElement('input');
        inp.type = 'text';
        inp.maxLength = 80;
        inp.value = sm.name || '';
        inp.placeholder = 'Session display name (empty clears)';
        const saveBtn = doc.createElement('button');
        saveBtn.type = 'submit';
        saveBtn.className = 'v2-mini';
        saveBtn.textContent = 'Save';
        const cancelBtn = doc.createElement('button');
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

      const starBtn = doc.createElement('button');
      starBtn.type = 'button';
      starBtn.className = 'v2-mark-btn' + (sm.starred ? ' active v2-star-on' : '');
      starBtn.textContent = sm.starred ? '★' : '☆';
      starBtn.title = sm.starred ? 'Unstar session' : 'Star session';
      starBtn.onclick = async e => {
        e.stopPropagation();
        await toggleMarkWithFeedback({ subject: `session:${sess.id}`, kind: 'star', action: 'toggle' }, 'Session star');
      };

      const pinBtn = doc.createElement('button');
      pinBtn.type = 'button';
      pinBtn.className = 'v2-mark-btn' + (sm.pinned ? ' active' : '');
      pinBtn.textContent = '📌';
      pinBtn.title = sm.pinned ? 'Unpin session' : 'Pin session';
      pinBtn.onclick = async e => {
        e.stopPropagation();
        await toggleMarkWithFeedback({ subject: `session:${sess.id}`, kind: 'showcase', action: 'toggle' }, 'Session pin');
      };

      const tagBtn = doc.createElement('button');
      tagBtn.type = 'button';
      tagBtn.className = 'v2-mark-btn' + ((sm.tags && sm.tags.length) ? ' active' : '');
      tagBtn.textContent = '🏷';
      tagBtn.title = 'Tag session';
      tagBtn.onclick = e => {
        e.stopPropagation();
        marksClient.openTagPopover(tagBtn, `session:${sess.id}`, 'Session tags', {
          getTags: () => currentTagsForSubject(`session:${sess.id}`),
          onError: err => setStatus(describeDoorError('Tag write', err)),
        });
      };

      actions.append(renameBtn, starBtn, pinBtn, tagBtn);
      if (sess.state !== 'closed' && sess.lifecycle !== 'closed' && !sess.close_requested_at) {
        const closeBtn = doc.createElement('button');
        closeBtn.type = 'button';
        closeBtn.className = 'v2-mark-btn v2-session-close-btn';
        closeBtn.textContent = '⏹';
        closeBtn.title = 'Close session';
        closeBtn.setAttribute('aria-label', `Close session ${sess.id}`);
        closeBtn.onclick = async e => {
          e.stopPropagation();
          await runSessionCloseAction(sess.id);
        };
        actions.append(closeBtn);
      }
      top.append(actions);

      const sub = doc.createElement('div');
      sub.className = 'v2-sess-sub';
      const parts = [sess.role, sess.row, sess.state, sess.turn_count ? `${sess.turn_count}t` : null, M.fmtRelTime(sess.updated_at)].filter(Boolean);
      const metaSpan = doc.createElement('span');
      metaSpan.textContent = parts.join(' · ');
      sub.append(metaSpan);
      if (sm.tags && sm.tags.length) {
        const pills = doc.createElement('span');
        pills.className = 'v2-tags-inline';
        M.renderTagPills(doc, pills, sm.tags, marksClient.getTagDefsMap());
        sub.append(pills);
      }

      row.append(top, sub);
      row.onclick = () => selectSession(sess.id);
      row.onkeydown = e => {
        if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); selectSession(sess.id); }
      };
      return row;
    }

    function updateFilterButtons(programs) {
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
      for (const [key, btn] of filterButtons.entries()) {
        btn.textContent = labels[key] || key;
        btn.classList.toggle('active', state.programFilter === key);
      }
    }

    function openProgramDetail(handle) {
      if (!handle) return;
      closeHoverCard();
      closeReportsPopover();
      marksClient.closeTagPopover();
      state.activeProgramHandle = handle;
      listView.hidden = true;
      detailView.hidden = false;
      renderProgramDetail();
    }

    function closeProgramDetail() {
      closeHoverCard();
      closeReportsPopover();
      marksClient.closeTagPopover();
      state.activeProgramHandle = null;
      detailView.hidden = true;
      listView.hidden = false;
      if (state.programsData) renderPrograms(state.programsData);
    }

    function renderProgramDetail() {
      if (!state.activeProgramHandle || !state.programsData) return;
      const handle = state.activeProgramHandle;
      const prog = (state.programsData.programs || []).find(p => p.handle === handle);
      detailHandleChip.textContent = handle;
      if (!prog) {
        detailHeader.dataset.turnLive = 'false';
        detailHeader.replaceChildren();
        const gone = doc.createElement('div');
        gone.className = 'v2-dim';
        gone.textContent = `Program ${handle} is no longer in the active list (sealed or archived).`;
        detailHeader.append(gone);
        detailSessList.replaceChildren();
        return;
      }

      const turnLive = prog.turn_live === true;
      const progStatus = String(prog.status || 'UNKNOWN');
      const pm = prog.marks || {};
      const sessions = prog.sessions || [];
      const activeCount = Array.isArray(prog.active_sessions) ? prog.active_sessions.length : Number(prog.open_count || 0);

      detailHeader.dataset.turnLive = String(turnLive);
      detailHeader.replaceChildren();

      const title = doc.createElement('div');
      title.className = 'v2-detail-title';
      title.textContent = prog.name || handle;

      const meta = doc.createElement('div');
      meta.className = 'v2-detail-meta';
      const stChip = doc.createElement('span');
      stChip.className = 'v2-prog-status v2-prog-status-' + progStatus.toLowerCase();
      stChip.textContent = progStatus;
      const countsSpan = doc.createElement('span');
      countsSpan.textContent = `${activeCount ? activeCount + ' active · ' : ''}${Math.max(sessions.length, Number(prog.session_count || 0))} sessions` + (turnLive ? ' · active turn right now' : '');
      meta.append(stChip, countsSpan);

      if (prog.card_summary && typeof prog.card_summary.text === 'string' && prog.card_summary.text.trim()) {
        const sumEl = doc.createElement('div');
        sumEl.className = 'v2-prog-summary';
        sumEl.textContent = prog.card_summary.text;
        sumEl.title = prog.card_summary.source ? `Room card summary (${prog.card_summary.source})` : 'Room card summary';
        detailHeader.append(title, meta, sumEl);
      } else {
        detailHeader.append(title, meta);
      }

      const sparksRow = doc.createElement('div');
      sparksRow.className = 'v2-detail-sparks';
      sparksRow.append(
        buildTokenSparkEl(doc, prog.token_spark || state.programsData.token_spark),
        buildTimeSparkEl(doc, prog.time_spark),
      );
      detailHeader.append(sparksRow);

      const marksBar = doc.createElement('div');
      marksBar.className = 'v2-detail-marks';
      const subj = `program:${handle}`;

      const starBtn = doc.createElement('button');
      starBtn.type = 'button';
      starBtn.className = 'v2-mark-btn' + (pm.starred ? ' active v2-star-on' : '');
      starBtn.textContent = pm.starred ? '★ Starred' : '☆ Star';
      starBtn.onclick = async () => { await toggleMarkWithFeedback({ subject: subj, kind: 'star', action: 'toggle' }, 'Program star'); };

      const keepBtn = doc.createElement('button');
      keepBtn.type = 'button';
      keepBtn.className = 'v2-mark-btn' + (pm.keep ? ' active v2-keep-on' : '');
      keepBtn.textContent = pm.keep ? 'Kept ✓' : 'Keep';
      keepBtn.disabled = !pm.starred;
      keepBtn.title = pm.starred ? 'Toggle Keep mark on this starred program' : 'Star the program first (Keep never invents a star)';
      keepBtn.onclick = async () => { await toggleMarkWithFeedback({ subject: subj, kind: 'keep', action: 'toggle' }, 'Program keep'); };

      const pinBtn = doc.createElement('button');
      pinBtn.type = 'button';
      pinBtn.className = 'v2-mark-btn' + (pm.pinned ? ' active' : '');
      pinBtn.textContent = pm.pinned ? '📌 Pinned' : '📌 Pin';
      pinBtn.onclick = async () => { await toggleMarkWithFeedback({ subject: subj, kind: 'showcase', action: 'toggle' }, 'Program pin'); };

      const bmBtn = doc.createElement('button');
      bmBtn.type = 'button';
      bmBtn.className = 'v2-mark-btn' + (pm.bookmarked ? ' active' : '');
      bmBtn.textContent = pm.bookmarked ? '🔖 Bookmarked' : '🔖 Bookmark';
      bmBtn.onclick = async () => { await toggleMarkWithFeedback({ subject: subj, kind: 'bookmark', action: 'toggle' }, 'Program bookmark'); };

      const tagBtn = doc.createElement('button');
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

      const cardBtn = doc.createElement('button');
      cardBtn.type = 'button';
      cardBtn.className = 'v2-mark-btn';
      cardBtn.textContent = '📇 Card';
      cardBtn.title = 'Open program card details';
      cardBtn.onclick = e => {
        e.stopPropagation();
        void openHoverCard(prog, cardBtn, { pinned: true });
      };

      marksBar.append(starBtn, keepBtn, pinBtn, bmBtn, tagBtn, cardBtn);
      if (pm.tags && pm.tags.length) {
        const pills = doc.createElement('span');
        pills.className = 'v2-tags-inline';
        M.renderTagPills(doc, pills, pm.tags, marksClient.getTagDefsMap());
        marksBar.append(pills);
      }
      detailHeader.append(marksBar);

      const lifecycleBar = doc.createElement('div');
      lifecycleBar.className = 'v2-detail-marks v2-lifecycle-bar';
      const isPaused = Boolean(prog.paused || progStatus.toLowerCase() === 'paused');
      const isSealed = Boolean(prog.lifecycle === 'sealed' || progStatus.toLowerCase() === 'sealed');
      const pauseBtn = doc.createElement('button');
      pauseBtn.type = 'button';
      pauseBtn.className = 'v2-mark-btn';
      pauseBtn.textContent = isPaused ? 'Resume' : 'Pause';
      pauseBtn.onclick = async () => {
        await runProgramSealAction(handle, isPaused ? 'unpause' : 'pause', isPaused ? 'Unpause' : 'Pause');
      };
      lifecycleBar.append(pauseBtn);
      if (isSealed) {
        const unsealBtn = doc.createElement('button');
        unsealBtn.type = 'button';
        unsealBtn.className = 'v2-mark-btn';
        unsealBtn.textContent = 'Unseal';
        unsealBtn.onclick = async () => { await runProgramSealAction(handle, 'unseal', 'Unseal'); };
        const reopenBtn = doc.createElement('button');
        reopenBtn.type = 'button';
        reopenBtn.className = 'v2-mark-btn';
        reopenBtn.textContent = 'Reopen';
        reopenBtn.onclick = async () => { await runProgramSealAction(handle, 'reopen', 'Reopen'); };
        lifecycleBar.append(unsealBtn, reopenBtn);
      } else {
        const sealBtn = doc.createElement('button');
        sealBtn.type = 'button';
        sealBtn.className = 'v2-mark-btn';
        sealBtn.textContent = 'Seal';
        sealBtn.onclick = async () => { await runProgramSealAction(handle, 'seal', 'Seal'); };
        lifecycleBar.append(sealBtn);
      }
      detailHeader.append(lifecycleBar);

      detailSessHead.textContent = `Sessions (${sessions.length})`;
      const frag = doc.createDocumentFragment();
      for (const s of sessions) frag.append(buildSessionRow(s));
      if (!sessions.length) {
        const empty = doc.createElement('div');
        empty.className = 'v2-dim';
        empty.style.padding = '8px 4px';
        if (prog.conductor_id) {
          empty.textContent = `No indexed sessions in list yet — click to open Conductor ${prog.conductor_id}`;
          empty.style.cursor = 'pointer';
          empty.onclick = () => selectSession(prog.conductor_id);
        } else {
          empty.textContent = 'No sessions recorded for this program.';
        }
        frag.append(empty);
      }
      detailSessList.replaceChildren(frag);
    }

    function renderPrograms(data) {
      state.programsData = data;
      if (Array.isArray(data.tag_defs)) marksClient.setTagDefs(data.tag_defs);
      if (typeof data.round_reads_since === 'number') marksClient.setRoundReadsSince(data.round_reads_since);

      if (state.activeProgramHandle) renderProgramDetail();

      const allPrograms = data.programs || [];
      const recent = data.recent || [];
      const caps = capabilities();
      updateFilterButtons(allPrograms);

      const programs = allPrograms.filter(p => {
        const pm = p.marks || {};
        if (state.programFilter === 'starred') return !!pm.starred;
        if (state.programFilter === 'pinned') return !!pm.pinned;
        if (state.programFilter === 'bookmarked') return !!pm.bookmarked;
        return true;
      });

      setStatus(`${programs.length}${programs.length !== allPrograms.length ? '/' + allPrograms.length : ''} programs · ${recent.length} recent`);

      const progFrag = doc.createDocumentFragment();
      for (const p of programs) {
        const card = doc.createElement('div');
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

        // ---- Row 1: Title + status + counts + universal HTML reports icon + chevron ----
        const top = doc.createElement('div');
        top.className = 'v2-prog-card-top';
        const name = doc.createElement('span');
        name.className = 'v2-prog-name';
        name.textContent = p.name || p.handle;

        const meta = doc.createElement('span');
        meta.className = 'v2-prog-meta';
        const stChip = doc.createElement('span');
        stChip.className = 'v2-prog-status v2-prog-status-' + progStatus.toLowerCase();
        stChip.textContent = progStatus;
        const cnt = doc.createElement('span');
        cnt.textContent = `${activeCount ? activeCount + ' active · ' : ''}${totalSessions}s`;

        const reportsBtn = doc.createElement('button');
        reportsBtn.type = 'button';
        reportsBtn.className = 'v2-mark-btn v2-prog-reports-btn' + (caps.reports ? '' : ' v2-reports-gated');
        reportsBtn.textContent = '📑';
        reportsBtn.setAttribute('aria-haspopup', 'dialog');
        reportsBtn.setAttribute('aria-expanded', 'false');
        reportsBtn.setAttribute('aria-label', `HTML reports for ${p.name || p.handle}`);
        reportsBtn.title = caps.reports
          ? 'HTML reports (Room.reports)'
          : 'HTML reports unavailable (Room.reports not on running engine)';
        reportsBtn.onclick = e => {
          e.stopPropagation();
          void openReportsPopover(p.handle, reportsBtn);
        };

        const chev = doc.createElement('span');
        chev.className = 'v2-prog-chevron';
        chev.textContent = '›';
        meta.append(stChip, cnt, reportsBtn, chev);
        top.append(name, meta);
        card.append(top);

        // ---- Middle: Live Room card_summary + 2–3 Seat cards (Room.sessions RAM projection) ----
        const hasSummary = !!(p.card_summary && typeof p.card_summary.text === 'string' && p.card_summary.text.trim());
        const seats = Array.isArray(p.seat_cards) ? p.seat_cards : [];
        if (hasSummary || seats.length) {
          const mid = doc.createElement('div');
          mid.className = 'v2-prog-mid';
          if (hasSummary) {
            const sumEl = doc.createElement('div');
            sumEl.className = 'v2-prog-summary';
            sumEl.textContent = p.card_summary.text;
            sumEl.title = p.card_summary.source ? `Card ${p.card_summary.source}: ${p.card_summary.text}` : p.card_summary.text;
            mid.append(sumEl);
          }
          if (seats.length) {
            const seatsEl = doc.createElement('div');
            seatsEl.className = 'v2-seat-cards';
            for (const seat of seats) {
              const srow = doc.createElement('button');
              srow.type = 'button';
              srow.className = 'v2-seat-line' + (seat.id === state.activeSessionId ? ' selected' : '');
              srow.dataset.sid = seat.id;
              srow.dataset.turnLive = String(!!seat.turn_live);
              srow.title = [seat.name || seat.id, seat.role || seat.kind || 'seat', seat.row, seat.state].filter(Boolean).join(' · ');
              if (seat.turn_live || seat.state === 'open') {
                const dot = doc.createElement('span');
                dot.className = 'v2-dot-open';
                srow.append(dot);
              }
              srow.append(M.runtimeBadge(doc, seat.runtime));
              const sname = doc.createElement('span');
              sname.className = 'v2-seat-name';
              sname.textContent = seat.name || seat.id;
              const smeta = doc.createElement('span');
              smeta.className = 'v2-seat-meta';
              smeta.textContent = [seat.role || seat.kind, seat.row, seat.phase || seat.state, M.fmtRelTime(seat.last_ms)].filter(Boolean).join(' · ');
              srow.append(sname, smeta);
              srow.onclick = e => {
                e.stopPropagation();
                selectSession(seat.id);
              };
              seatsEl.append(srow);
            }
            const extraSeats = Math.max(0, Number(p.seat_count || 0) - seats.length);
            if (extraSeats > 0) {
              const more = doc.createElement('div');
              more.className = 'v2-seat-more';
              more.textContent = `+${extraSeats} more seat${extraSeats === 1 ? '' : 's'}`;
              seatsEl.append(more);
            }
            mid.append(seatsEl);
          }
          card.append(mid);
        }

        // ---- Row 2: Marks (left) + Two Spark Bars (right: token adjustable, time fixed) ----
        const bottom = doc.createElement('div');
        bottom.className = 'v2-prog-row2';

        const marksRow = doc.createElement('div');
        marksRow.className = 'v2-prog-card-marks';
        const subj = `program:${p.handle}`;

        const starBtn = doc.createElement('button');
        starBtn.type = 'button';
        starBtn.className = 'v2-mark-btn' + (pm.starred ? ' active v2-star-on' : '');
        starBtn.textContent = pm.starred ? '★' : '☆';
        starBtn.title = pm.starred ? 'Unstar program' : 'Star program';
        starBtn.onclick = async e => { e.stopPropagation(); await toggleMarkWithFeedback({ subject: subj, kind: 'star', action: 'toggle' }, 'Program star'); };

        const pinBtn = doc.createElement('button');
        pinBtn.type = 'button';
        pinBtn.className = 'v2-mark-btn' + (pm.pinned ? ' active' : '');
        pinBtn.textContent = '📌';
        pinBtn.title = pm.pinned ? 'Unpin program' : 'Pin program';
        pinBtn.onclick = async e => { e.stopPropagation(); await toggleMarkWithFeedback({ subject: subj, kind: 'showcase', action: 'toggle' }, 'Program pin'); };

        const bmBtn = doc.createElement('button');
        bmBtn.type = 'button';
        bmBtn.className = 'v2-mark-btn' + (pm.bookmarked ? ' active' : '');
        bmBtn.textContent = '🔖';
        bmBtn.title = pm.bookmarked ? 'Remove bookmark' : 'Bookmark program';
        bmBtn.onclick = async e => { e.stopPropagation(); await toggleMarkWithFeedback({ subject: subj, kind: 'bookmark', action: 'toggle' }, 'Program bookmark'); };

        const tagBtn = doc.createElement('button');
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
        if (mode === 'phone') {
          const cardBtn = doc.createElement('button');
          cardBtn.type = 'button';
          cardBtn.className = 'v2-mark-btn v2-prog-card-info-btn';
          cardBtn.textContent = '📇';
          cardBtn.title = 'Open program card';
          cardBtn.setAttribute('aria-label', `Program card for ${p.name || p.handle}`);
          cardBtn.onclick = e => {
            e.stopPropagation();
            void openHoverCard(p, card, { pinned: true });
          };
          marksRow.append(cardBtn);
        }
        if (pm.keep) {
          const keepBadge = doc.createElement('span');
          keepBadge.className = 'v2-keep-pill';
          keepBadge.textContent = 'Keep';
          marksRow.append(keepBadge);
        }
        if (pm.tags && pm.tags.length) {
          const pills = doc.createElement('span');
          pills.className = 'v2-tags-inline';
          M.renderTagPills(doc, pills, pm.tags, marksClient.getTagDefsMap());
          marksRow.append(pills);
        }

        const sparks = doc.createElement('div');
        sparks.className = 'v2-prog-sparks';
        sparks.append(
          buildTokenSparkEl(doc, p.token_spark || data.token_spark),
          buildTimeSparkEl(doc, p.time_spark),
        );

        bottom.append(marksRow, sparks);
        card.append(bottom);

        // Hover card on desktop, touch-hold card on phone.
        if (mode !== 'phone') {
          card.addEventListener('pointerenter', ev => {
            if (ev.pointerType !== 'mouse') return;
            clearHoverTimers();
            state.hoverTimer = setTimeout(() => void openHoverCard(p, card, { pinned: false }), HOVER_DELAY_MS);
          });
          card.addEventListener('pointerleave', ev => {
            if (ev.pointerType !== 'mouse') return;
            if (state.hoverTimer) { clearTimeout(state.hoverTimer); state.hoverTimer = null; }
            scheduleCloseHoverCard();
          });
        } else {
          let holdTimer = null;
          let startX = 0;
          let startY = 0;
          let held = false;
          const cancelHold = () => { if (holdTimer) { clearTimeout(holdTimer); holdTimer = null; } };
          card.addEventListener('pointerdown', ev => {
            if (ev.pointerType !== 'touch' && ev.pointerType !== 'pen') return;
            if (ev.target && ev.target.closest && ev.target.closest('button')) return;
            held = false;
            startX = ev.clientX || 0;
            startY = ev.clientY || 0;
            cancelHold();
            holdTimer = setTimeout(() => {
              held = true;
              void openHoverCard(p, card, { pinned: true });
            }, HOLD_DELAY_MS);
          }, { passive: true });
          card.addEventListener('pointermove', ev => {
            if (!holdTimer) return;
            if (Math.hypot((ev.clientX || 0) - startX, (ev.clientY || 0) - startY) > 10) cancelHold();
          }, { passive: true });
          card.addEventListener('pointerup', cancelHold, { passive: true });
          card.addEventListener('pointercancel', cancelHold, { passive: true });
          card.addEventListener('click', ev => {
            if (held) { ev.preventDefault(); ev.stopPropagation(); held = false; }
          }, true);
        }

        card.onclick = () => openProgramDetail(p.handle);
        card.onkeydown = e => {
          if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); openProgramDetail(p.handle); }
        };
        progFrag.append(card);
      }

      if (!programs.length) {
        const empty = doc.createElement('div');
        empty.className = 'v2-dim';
        empty.style.padding = '8px 4px';
        empty.textContent = state.programFilter === 'all' ? 'No active programs.' : `No ${state.programFilter} programs.`;
        progFrag.append(empty);
      }
      progListEl.replaceChildren(progFrag);

      const recFrag = doc.createDocumentFragment();
      for (const s of recent) recFrag.append(buildSessionRow(s));
      recentListEl.replaceChildren(recFrag);
    }

    async function pollPrograms(force = false) {
      if (state.destroyed) return;
      if (!force && (doc.hidden || !state.visible || state.busy)) return;
      state.busy = true;
      try {
        const data = await marksClient.fetchJson('/api/v2/programs');
        if (state.destroyed) return;
        renderPrograms(data);
      } catch (err) {
        if (!state.destroyed) {
          setStatus(err && err.unavailable ? M.UNAVAIL_MSG : ('V2 unavailable: ' + (err?.message || 'error')));
        }
      } finally {
        state.busy = false;
      }
    }

    function revealSession(keyOrId) {
      if (!keyOrId || !state.programsData) return false;
      const raw = String(keyOrId).trim();
      const progMatch = /^(?:program:|p:)?(?:\[ap:)?([A-Z0-9]{6})\]?$/.exec(raw);
      if (progMatch) {
        const handle = `[ap:${progMatch[1]}]`;
        const hit = (state.programsData.programs || []).find(p => p.handle === handle);
        if (hit) {
          openProgramDetail(handle);
          return true;
        }
      }
      const sid = M.extractId(raw);
      if (sid) {
        for (const p of (state.programsData.programs || [])) {
          if ((p.sessions || []).some(s => s.id === sid) || p.conductor_id === sid) {
            openProgramDetail(p.handle);
            state.activeSessionId = sid;
            highlightSelected();
            return true;
          }
        }
        if ((state.programsData.recent || []).some(s => s.id === sid)) {
          closeProgramDetail();
          state.activeSessionId = sid;
          highlightSelected();
          return true;
        }
      }
      return false;
    }

    const onKeyDown = e => {
      if (e.key !== 'Escape') return;
      if (state.reportsEl) { e.preventDefault(); closeReportsPopover(); return; }
      if (state.hoverEl) { e.preventDefault(); closeHoverCard(); return; }
      if (state.activeProgramHandle && doc.activeElement?.tagName !== 'INPUT') {
        closeProgramDetail();
      }
    };
    const onDocPointerDown = e => {
      if (state.reportsEl && !state.reportsEl.contains(e.target) && (!state.reportsAnchor || !state.reportsAnchor.contains(e.target))) {
        closeReportsPopover();
      }
      if (state.hoverEl && !state.hoverEl.contains(e.target)) {
        closeHoverCard();
      }
    };
    const onVisChange = () => {
      if (!doc.hidden && state.visible) void pollPrograms(false);
    };

    doc.addEventListener('keydown', onKeyDown);
    doc.addEventListener('pointerdown', onDocPointerDown, true);
    doc.addEventListener('visibilitychange', onVisChange);

    const unsubMarks = marksClient.subscribe(ev => {
      if (ev.type === 'marks') void pollPrograms(true);
    });

    const timerId = win.setInterval(() => void pollPrograms(false), pollMs);
    if (state.visible) void pollPrograms(true);

    return {
      root,
      setActiveSession(id) {
        state.activeSessionId = id ? (M.extractId(id) || String(id)) : null;
        highlightSelected();
      },
      setVisible(on) {
        const next = !!on;
        if (state.visible !== next) {
          state.visible = next;
          if (!next) {
            closeHoverCard();
            closeReportsPopover();
          } else {
            void pollPrograms(true);
          }
        }
      },
      refresh(force = true) {
        return pollPrograms(force);
      },
      openProgram(handle) {
        openProgramDetail(handle);
      },
      closeProgram() {
        closeProgramDetail();
      },
      revealSession,
      getState() {
        return {
          mode: state.mode,
          visible: state.visible,
          activeSessionId: state.activeSessionId,
          activeProgramHandle: state.activeProgramHandle,
          programFilter: state.programFilter,
          capabilities: capabilities(),
          programsCount: (state.programsData?.programs || []).length,
          recentCount: (state.programsData?.recent || []).length,
          programs: state.programsData?.programs || [],
        };
      },
      destroy() {
        state.destroyed = true;
        win.clearInterval(timerId);
        closeHoverCard();
        closeReportsPopover();
        unsubMarks();
        doc.removeEventListener('keydown', onKeyDown);
        doc.removeEventListener('pointerdown', onDocPointerDown, true);
        doc.removeEventListener('visibilitychange', onVisChange);
        root.remove();
      },
    };
  }

  globalThis.opcV2Programs = Object.freeze({
    mountV2Programs,
    _fmtDuration: fmtDuration,
  });
})();
