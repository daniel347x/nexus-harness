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
    rev: 0,
    lastSeq: -1,
    turnsBySeq: new Map(),
    nodesBySeq: new Map(),
    follow: true,
    thinkingAllOpen: false,
    visible: true,
    programsRev: -1,
    openPrograms: new Set(),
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

  // ---------------------------------------------------------------- Programs view
  // @beacon[
  //   id=opc-v2@renderPrograms,
  //   slice_labels=opc-v2,opc-v2-programs,
  //   kind=ast,
  //   comment=Renders the V2 Programs accordion (archived/sealed excluded) using Room's canonical status word and turn_live boolean (yellow border strictly for active turn_live with tooltip + legend) plus Recent/Freestanding list, forwarding session clicks to V1's single selection state when embedded.,
  // ]
  function renderPrograms(data) {
    const progList = $('v2-programs-list');
    const recentList = $('v2-recent-list');
    if (!progList || !recentList) return;

    const programs = data.programs || [];
    const recent = data.recent || [];
    $('v2-programs-status').textContent = `${programs.length} programs · ${recent.length} recent`;

    const buildSessionButton = sess => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'v2-sess-row' + (sess.id === state.selectedId ? ' selected' : '');
      btn.dataset.sid = sess.id;
      btn.title = `${sess.title || sess.id}\n${sess.id}`;
      const top = document.createElement('div');
      top.className = 'v2-sess-top';
      if (sess.state === 'open') {
        const dot = document.createElement('span');
        dot.className = 'v2-dot-open';
        top.append(dot);
      }
      top.append(runtimeBadge(sess.runtime));
      const title = document.createElement('span');
      title.className = 'v2-sess-title';
      title.textContent = sess.title || sess.id;
      top.append(title);

      const sub = document.createElement('div');
      sub.className = 'v2-sess-sub';
      const parts = [sess.role, sess.state, sess.turn_count ? `${sess.turn_count}t` : null, fmtRelTime(sess.updated_at)].filter(Boolean);
      sub.textContent = parts.join(' · ');

      btn.append(top, sub);
      btn.onclick = () => chooseSession(sess.id, true);
      return btn;
    };

    const progFrag = document.createDocumentFragment();
    for (const p of programs) {
      const det = document.createElement('details');
      det.className = 'v2-prog';
      const turnLive = p.turn_live === true;
      const progStatus = String(p.status || 'UNKNOWN');
      det.dataset.turnLive = String(turnLive);
      det.dataset.status = progStatus;
      const hasSelected = (p.sessions || []).some(s => s.id === state.selectedId);
      if (state.openPrograms.has(p.handle) || hasSelected) det.open = true;
      det.addEventListener('toggle', () => {
        if (det.open) state.openPrograms.add(p.handle);
        else state.openPrograms.delete(p.handle);
      });

      const sum = document.createElement('summary');
      sum.className = 'v2-prog-head';
      const activeCount = Array.isArray(p.active_sessions) ? p.active_sessions.length : Number(p.open_count || 0);
      sum.title = (turnLive
        ? 'Yellow border: active turn right now (Room turn_live=true)'
        : 'No active turn right now (Room turn_live=false)')
        + ` · Room status: ${progStatus}`
        + (activeCount ? ` · ${activeCount} active` : '')
        + ` · ${p.handle}`;
      const arrow = document.createElement('span');
      arrow.className = 'v2-prog-arrow';
      arrow.textContent = '▸';
      const name = document.createElement('span');
      name.className = 'v2-prog-name';
      name.textContent = p.name || p.handle;
      const meta = document.createElement('span');
      meta.className = 'v2-prog-meta';
      const stChip = document.createElement('span');
      stChip.className = 'v2-prog-status v2-prog-status-' + progStatus.toLowerCase();
      stChip.textContent = progStatus;
      const cnt = document.createElement('span');
      cnt.textContent = `${activeCount ? activeCount + ' active · ' : ''}${(p.sessions || []).length}s`;
      meta.append(stChip, cnt);
      sum.append(arrow, name, meta);
      det.append(sum);

      const body = document.createElement('div');
      body.className = 'v2-prog-body';
      for (const s of (p.sessions || [])) body.append(buildSessionButton(s));
      if (!(p.sessions || []).length) {
        const empty = document.createElement('div');
        empty.className = 'v2-dim';
        empty.style.padding = '4px 6px';
        empty.textContent = p.conductor_id ? `Conductor ${p.conductor_id}` : 'No sessions indexed yet';
        if (p.conductor_id) {
          empty.style.cursor = 'pointer';
          empty.onclick = () => chooseSession(p.conductor_id, true);
        }
        body.append(empty);
      }
      det.append(body);
      progFrag.append(det);
    }
    progList.replaceChildren(progFrag);

    const recFrag = document.createDocumentFragment();
    for (const s of recent) recFrag.append(buildSessionButton(s));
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
  //   comment=Builds one V2 conversation turn element with full Markdown prose, collapsible full thinking block, and compact tool cards wired to on-demand native detail fetch.,
  // ]
  function renderTurnNode(sid, turn) {
    const el = document.createElement('article');
    el.className = `v2-turn v2-turn-${turn.role || 'assistant'}`;
    el.dataset.seq = String(turn.seq);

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
    const used = Number(ctx.occupancy_tokens);
    const planRef = Number(ctx.planning_reference && ctx.planning_reference.tokens);
    const winTok = Number(ctx.window_tokens);
    const cap = (Number.isFinite(planRef) && planRef > 0) ? planRef : (Number.isFinite(winTok) && winTok > 0 ? winTok : 0);
    if (ctx.state === 'measured' && Number.isFinite(used) && used >= 0) {
      el.hidden = false;
      if (cap > 0) {
        const left = Math.max(0, cap - used);
        const leftPct = Math.max(0, Math.round((left / cap) * 100));
        const usedPct = Math.round((used / cap) * 100);
        el.textContent = `${fmtTok(left)} left (${leftPct}%) · ${fmtTok(used)}/${fmtTok(cap)}`;
        el.dataset.level = usedPct >= 88 ? 'high' : usedPct >= 70 ? 'warn' : 'ok';
        const tip = [
          `Context left: ${left.toLocaleString()} tokens (${leftPct}%)`,
          `Used: ${used.toLocaleString()} / ${cap.toLocaleString()} (${usedPct}%)`,
          Number.isFinite(planRef) && planRef > 0 && Number.isFinite(winTok) && winTok !== planRef
            ? `Planning ref: ${planRef.toLocaleString()} (reported window: ${winTok.toLocaleString()})`
            : null,
          ctx.advisory && Number.isFinite(ctx.advisory.target_tokens)
            ? `Advisory target: ${Number(ctx.advisory.target_tokens).toLocaleString()}`
            : null,
          ctx.model ? `Model: ${ctx.model}` : null,
          ctx.source ? `Source: ${ctx.source}` : null,
        ].filter(Boolean);
        el.title = tip.join('\n');
      } else {
        el.textContent = `${fmtTok(used)} used`;
        el.dataset.level = 'ok';
        el.title = `Context used: ${used.toLocaleString()} tokens (window unknown)`;
      }
      return;
    }
    if (ctx.state === 'unknown' && ctx.reason) {
      el.hidden = false;
      el.textContent = 'ctx ?';
      el.removeAttribute('data-level');
      el.title = `Context unknown: ${ctx.reason}`;
      return;
    }
    el.hidden = true;
    el.textContent = '';
    el.removeAttribute('data-level');
  }

  function paintConvHeader(sess, turnCount, ctx) {
    if (!sess) return;
    const rt = $('v2-conv-runtime');
    if (rt) {
      rt.hidden = false;
      rt.className = 'v2-badge v2-badge-' + (sess.runtime || 'claude');
      rt.textContent = sess.runtime === 'antigravity' ? 'Neon' : sess.runtime === 'opencode' ? 'OpenCode' : 'Claude';
    }
    const title = $('v2-conv-title');
    if (title) {
      title.textContent = sess.title || sess.id;
      title.title = `${sess.title || sess.id}\n${sess.id}`;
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
  }

  // @beacon[
  //   id=opc-v2@pollConversation,
  //   slice_labels=opc-v2,opc-v2-conversation,
  //   kind=ast,
  //   comment=Incrementally polls /api/v2/sessions/<id>/turns with after_seq and rev, applying only changed/appended turns into the DOM, refreshing Room context-left numbers on every poll, and keeping scroll pinned when Following.,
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
      if (!data.changed) return;

      state.rev = Number(data.rev || 0);
      paintConvHeader(data.session, Number(data.turn_count || 0), Object.prototype.hasOwnProperty.call(data, 'context') ? data.context : data.session?.context);
      const list = $('v2-turns-list');
      const vp = $('v2-turns-viewport');
      const incoming = data.turns || [];
      for (const turn of incoming) {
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
      if (state.follow && vp) vp.scrollTop = vp.scrollHeight;
      if (data.has_more) {
        // Drain next page immediately without waiting for poll tick.
        state.convBusy = false;
        void pollConversation(true);
        return;
      }
    } catch (err) {
      setConvStatus('V2 read error: ' + err.message);
    } finally {
      state.convBusy = false;
    }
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
    state.rev = 0;
    state.lastSeq = -1;
    state.turnsBySeq.clear();
    state.nodesBySeq.clear();
    const list = $('v2-turns-list');
    if (list) list.replaceChildren();
    paintConvContext(null);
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
