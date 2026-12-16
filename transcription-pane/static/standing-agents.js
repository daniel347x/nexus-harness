// 🎛️ 📥 Standing agents: the Programs pane's group for Dan's two standing operational sessions, the allocator agent and
// the inbox agent, on the desktop sidebar and phone Programs alike. It lives in its own <section id="standing-agents">
// (a child of #sessions-scroll, so the list's own reading anchor covers it) and owns nothing but what it shows:
//   · status: GET /api/standing-agents, each agent's own `oc.sh … status --json`, read every 20 s while Programs shows;
//   · its conversation: the sidebar's own opener (opcSidebar.openRunning) on the desktop, /m's open-session message on
//     the phone (a Claude session through the live host listing's handles, an OpenCode one by its ses_ id);
//   · history: the inbox's from GET /api/standing-agents/inbox-log (Items · Batches · Log, in a sheet over Programs),
//     the allocator's as its Dock [ap:5HJ140] in 📄 View (its wake records; it keeps no message log of its own).
// No store, no second listing: the agents' rows stay where Programs lists them (Quick workers and helpers).
(() => {
  'use strict';
  // Standing roles are the server's declaration (opcAppMetadata standing_agents: id, icon, name, dock, dockName,
  // status_words, history), read at call time; this file keeps no copy of them.
  const meta = () => (typeof globalThis.opcAppMetadata?.get === 'function' ? globalThis.opcAppMetadata.get() : globalThis.opcAppMetadata);
  const agents = () => meta().standing_agents || [];
  const REFRESH_MS = 20000, SLOW_MS = 60000, OPEN_KEY = 'pane_standing_agents_open_v1';
  const WINDOWS = [['24h', '24 h'], ['7d', '7 days'], ['all', 'All']];
  // One page-local diagnostics id, never stored, shared with sessions.js and m.js when they load first.
  const paneTabId = () => globalThis.opcPaneTabId ??= (globalThis.crypto?.randomUUID?.() || 'pane-' + Date.now() + '-' + Math.random().toString(36).slice(2));

  // ---- pure helpers (the Node checks run these)
  // The CLI's minute stamps, "YYYY-MM-DD HH:MM UTC" → epoch ms; anything else → null.
  function parseUtc(text) {
    const m = /^(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2}) UTC$/.exec(String(text || ''));
    return m ? Date.UTC(+m[1], +m[2] - 1, +m[3], +m[4], +m[5]) : null;
  }
  let etFormat = null;
  function etParts(ms) {
    try { etFormat = etFormat || new Intl.DateTimeFormat('en-US', {timeZone: 'America/New_York', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', hourCycle: 'h23'}); }
    catch (_) { return null; }
    const p = {}; for (const part of etFormat.formatToParts(new Date(ms))) p[part.type] = part.value;
    return {day: p.month + ' ' + p.day, time: (p.hour === '24' ? '00' : p.hour) + ':' + p.minute};
  }
  // 24-hour Eastern time, as the Programs rows give it; another day than `now`'s is named.
  function et(ms, now) {
    if (typeof ms !== 'number' || !Number.isFinite(ms)) return '—';
    const a = etParts(ms), b = etParts(now);
    if (!a) return new Date(ms).toISOString().slice(11, 16) + ' UTC';
    return (b && a.day === b.day ? '' : a.day + ' ') + a.time;
  }
  function rel(ms, now) {
    if (typeof ms !== 'number' || !Number.isFinite(ms)) return '';
    const d = ms - now, a = Math.abs(d), min = Math.round(a / 60000);
    const span = a < 60000 ? null : min < 90 ? min + ' min' : (a / 3600000).toFixed(a < 36000000 ? 1 : 0) + ' h';
    return !span ? 'now' : d > 0 ? 'in ' + span : span + ' ago';
  }
  const clip = (s, k = 220) => { const t = String(s ?? '').replace(/\s+/g, ' ').trim(); return t.length > k ? t.slice(0, k - 1) + '…' : t; };
  // One agent's lines from its reading: the status word, who, what it is doing, and (when not covering) the CLI's reason.
  // The accepted words are the agent's own status_words from the App metadata (in_wake included), never a browser list.
  // @beacon[
  //   id=opc-pane@standingAgentsDetail,
  //   slice_labels=opc-app-surface,opc-pane,
  //   kind=ast,
  //   comment=Format one standing agent status row against its own opcAppMetadata standing_agents entry and its declared status_words (in_wake included), with the allocator's and the inbox's own count lines, and carry the holder's recorded engine (the Room's backend) so its conversation opens by that fact and never by the id's shape.,
  // ]
  function detailOf(id, reading, now) {
    if (!reading) return {word: 'unknown', who: '', detail: 'not read yet', reason: '', page: null, session: null};
    if (!reading.ok) return {word: 'unknown', who: '', detail: 'its status could not be read', reason: reading.error || '', page: null, session: null};
    const s = reading.status || {}, words = agents().find(agent => agent.id === id)?.status_words || [], word = words.includes(s.status) ? s.status : 'unknown';
    const last = parseUtc(s.last_wake_at), next = parseUtc(s.next_wake_at), due = parseUtc(s.due_at);
    const bits = [];
    if (id === 'inbox') {
      if (s.out) bits.push(s.out + ' out with the primary');
      if (s.open) bits.push(s.open + ' held' + (due ? ' · batch due ' + et(due, now) + ' (' + rel(due, now) + ')' : ''));
      if (s.unhandled) bits.push(s.unhandled + ' waiting for its disposition');
      if (word === 'covering' && !s.out && !s.open && !s.unhandled) bits.push('nothing waiting');
      if (last) bits.push('last wake ' + et(last, now) + ' (' + rel(last, now) + ')');
    } else {
      if (last) bits.push('last wake ' + et(last, now) + ' (' + rel(last, now) + ')');
      if (next) bits.push('next ' + et(next, now) + ' (' + rel(next, now) + ')');
    }
    const detail = (bits.length ? bits.join(' · ') + ' ET' : word === 'stopped' ? 'not running' : '') ;
    return {word, who: s.title || '', detail, reason: word === 'covering' ? '' : s.reason || '', page: s.page || null,
      session: typeof s.session === 'string' && s.session ? s.session : null, host: s.host || '',
      // The engine the reading itself records for its holder (the Room's own `backend`), never guessed from the id.
      engine: typeof s.backend === 'string' && s.backend ? s.backend : null};
  }
  // The inbox's log as item threads and batches (oc_inbox_agent's events: in · held · urgent · done · replied · batched ·
  // answered · relayed · noted · asked-again · unanswered · unsent · start · stop), oldest first within each.
  function threads(events) {
    const items = new Map(), batches = new Map(), life = [];
    const item = n => { const k = Number(n); if (!items.has(k)) items.set(k, {n: k, in: null, steps: [], state: 'open', at: null}); return items.get(k); };
    const batch = id => { if (!batches.has(id)) batches.set(id, {id, sent: null, items: [], answers: [], relays: [], notes: [], warnings: []}); return batches.get(id); };
    const sorted = [...(Array.isArray(events) ? events : [])].filter(e => e && typeof e === 'object').sort((a, b) => (a.at || 0) - (b.at || 0));
    for (const e of sorted) {
      const ev = e.event, step = kind => ({kind, at: (e.at || 0) * 1000, e});
      if (ev === 'in' && e.n != null) { const it = item(e.n); it.in = e; it.at = (e.at || 0) * 1000; }
      else if ((ev === 'held' || ev === 'urgent') && e.n != null) { const it = item(e.n); it.steps.push(step(ev)); it.state = ev; }
      else if (ev === 'done' && e.n != null) { const it = item(e.n); it.steps.push(step(ev)); it.state = 'settled'; }
      else if (ev === 'replied' && e.n != null) { const it = item(e.n); it.steps.push(step(ev)); it.state = e.rc === 0 ? 'answered' : 'reply-failed'; }
      else if (ev === 'batched' && e.batch) {
        const b = batch(e.batch); b.sent = e; b.items = Array.isArray(e.items) ? e.items : [];
        for (const n of b.items) { const it = item(n); it.steps.push(step(ev)); if (['open', 'held', 'urgent'].includes(it.state)) it.state = 'with-primary'; }
      } else if (ev === 'answered' && e.batch) { const b = batch(e.batch); b.answers.push(e); for (const n of b.items) item(n).steps.push(step(ev)); }
      else if (ev === 'relayed' && e.batch) {
        batch(e.batch).relays.push(e);
        if (e.item != null) { const it = item(e.item); it.steps.push(step(ev)); it.state = e.rc === 0 ? 'relayed' : 'relay-failed'; }
      } else if (ev === 'noted' && e.batch) { batch(e.batch).notes.push(e); if (e.n != null) { const it = item(e.n); it.steps.push(step(ev)); it.state = 'noted'; } }
      else if (['asked-again', 'unanswered', 'unsent'].includes(ev) && e.batch) {
        const b = batch(e.batch); b.warnings.push(e); for (const n of b.items) item(n).steps.push(step(ev));
      } else if (ev === 'start' || ev === 'stop') life.push(e);
    }
    for (const it of items.values()) if (it.at === null) it.at = it.steps[0]?.at ?? 0;
    const newest = (a, b) => b.at - a.at;
    return {items: [...items.values()].sort(newest), batches: [...batches.values()].map(b => ({...b, at: (b.sent?.at || b.answers[0]?.at || b.warnings[0]?.at || 0) * 1000})).sort(newest), life};
  }
  function counts(events) {
    const c = {}; for (const e of Array.isArray(events) ? events : []) if (e?.event) c[e.event] = (c[e.event] || 0) + 1;
    const failed = (Array.isArray(events) ? events : []).filter(e => e?.event === 'relayed' && e.rc !== 0).length;
    return [['in', c.in], ['settled by the inbox', c.done], ['answered by the inbox', c.replied], ['held', c.held], ['urgent', c.urgent],
      ['batches', c.batched], ['answered by the primary', c.answered], ['relayed', c.relayed], ['relays failed', failed], ['noted', c.noted]]
      .filter(([, n]) => n).map(([w, n]) => n + ' ' + w).join(' · ') || 'nothing in this window';
  }
  const STATE_WORDS = {open: 'waiting for the inbox', held: 'held for the batch', urgent: 'straight to the primary', 'with-primary': 'with the primary',
    settled: 'settled by the inbox', answered: 'answered by the inbox', 'reply-failed': 'its reply failed', relayed: 'answered · relayed',
    'relay-failed': 'relay failed', noted: 'noted by the primary'};
  // One step of an item, or one log event, as a line: icon, what happened, the words that matter.
  function stepLine(kind, e) {
    switch (kind) {
      case 'in': return ['📥', 'in from ' + (e.sender || '?') + (e.program ? ' · ' + e.program : ''), e.text];
      case 'held': return ['⏸', 'held for the batch' + (e.recommends ? ' · recommends: ' + e.recommends : ''), e.summary];
      case 'urgent': return ['⚡', 'straight to the primary', e.summary];
      case 'done': return ['✓', 'settled by the inbox, nothing sent (bookkeeping)', e.note];
      case 'replied': return ['↩', 'answered by the inbox → ' + (e.to || '?') + (e.rc === 0 ? '' : ' · FAILED (exit ' + e.rc + ')'), e.text];
      case 'batched': return ['📦', (e.urgent ? 'urgent ' : '') + e.batch + ' → ' + (e.to || 'the primary') + ' · items ' + (e.items || []).join(', '), ''];
      case 'answered': return ['💬', e.batch + ' answered by the primary · ' + (e.lines ?? 0) + ' answer line' + (e.lines === 1 ? '' : 's') + (e.again ? ' (asked again)' : ''), ''];
      case 'relayed': return ['➜', 'relayed to ' + (e.target || '?') + ' · ' + (e.kind || 'writes') + (e.under ? ' under ' + e.under : '') +
        ' · the primary\'s words, verbatim' + (e.rc === 0 ? '' : ' · FAILED (exit ' + e.rc + ')'), e.text];
      case 'noted': return ['✓', 'noted by the primary (' + e.batch + '): no message', ''];
      case 'asked-again': return ['⚠️', e.batch + ': no answer line, asked the primary once again', ''];
      case 'unanswered': return ['⚠️', e.batch + ': still no answer line: its items ride the next batch, nothing guessed', ''];
      case 'unsent': return ['⚠️', e.batch + ' not sent (exit ' + e.rc + '): its items wait', ''];
      case 'start': return ['▶', 'started ' + (e.title || '') + (e.agent ? ' · ' + e.agent : ''), ''];
      case 'stop': return ['■', 'stood down ' + (e.session || ''), ''];
      default: return ['·', kind, ''];
    }
  }

  // ---- the group, mounted into its section
  // @beacon[
  //   id=opc-pane@standingAgentsMount,
  //   slice_labels=opc-pane,opc-allocator-agent,opc-app-surface,
  //   kind=ast,
  //   comment=Programs' Standing agents group (desktop sidebar and phone Programs): builds its rows once into the page's own section and only repaints text, reads GET /api/standing-agents every 20 s while Programs shows (both agents' own status --json), opens a conversation through opcSidebar.openRunning on the desktop or /m's open-session message on the phone (a Claude session through the live host listing's handles, an OpenCode one by its ses_ id), opens the allocator's Dock in View read as a Dock, and the inbox's GET /api/standing-agents/inbox-log as an Items / Batches / Log sheet. Every read is gated on the page and its frame being shown; a failed or unreadable read is said on the group's own 'checked' line and on the row it concerns, never kept silent. A pane server without the routes is named as needing its restart; nothing is stored.,
  // ]
  function mount(root, deps = {}) {
    const doc = root.ownerDocument, view = doc.defaultView;
    const now = deps.now || (() => Date.now());
    const get = deps.fetch || ((url, options = {}) => view.fetch(url, {cache: 'no-store', credentials: 'same-origin', ...options}));
    const phone = deps.phone ?? (doc.body?.dataset?.view === 'programs');
    const sidebar = () => deps.sidebar || view.opcSidebar || null;
    const state = {readings: null, readAt: 0, missing: false, error: '', busy: false, timer: null, open: false, notes: {},
      sheet: null, since: '24h', tab: 'items', log: null, logError: '', logBusy: false, logReq: 0, openKeys: new Set(), back: null};
    const el = (tag, cls, text) => { const n = doc.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; };
    const button = (cls, text, title, act) => { const b = el('button', cls, text); b.type = 'button'; if (title) b.title = title; b.addEventListener('click', event => { event.stopPropagation(); act(event); }); return b; };
    try { state.open = view.localStorage?.getItem(OPEN_KEY) === '1'; } catch (_) { state.open = false; }

    // The skeleton, built once: later reads only change text, classes and hidden, so a press is never lost to a redraw.
    root.classList.add('standing-agents'); root.setAttribute('aria-label', 'Standing agents'); root.replaceChildren();
    const head = button('sa-head', '', 'Standing agents: the allocator agent and the inbox agent, their status, conversations and history', () => setOpen(!state.open));
    const caret = el('span', 'sa-caret'), title = el('span', 'sa-title', 'Standing agents'), sum = el('span', 'sa-sum');
    head.append(caret, title, sum); head.setAttribute('aria-controls', 'sa-body');
    const body = el('div', 'sa-body'); body.id = 'sa-body';
    const rows = {};
    for (const agent of agents()) {
      const row = el('div', 'sa-row'); row.dataset.agent = agent.id;
      const line = el('div', 'sa-line1');
      const word = el('span', 'sa-word'), who = el('span', 'sa-who');
      const acts = el('span', 'sa-actions');
      const talk = button('sa-open', phone ? 'Chat ›' : '▤', 'Open its conversation' + (phone ? ' in Chat (read-only)' : ' in the conversation pane'), () => void openConversation(agent));
      const hist = button('sa-history', phone ? 'History ›' : '📜 History', agent.id === 'inbox' ? 'The inbox\'s history: ' + agent.history : 'The allocator\'s history: ' + agent.history, () => openHistory(agent, hist));
      acts.append(talk, hist);
      line.append(el('span', 'sa-icon', agent.icon), el('span', 'sa-name', agent.name), word, who, acts);
      const detail = el('div', 'sa-detail'), reason = el('div', 'sa-reason'), note = el('div', 'sa-note');
      note.setAttribute('role', 'status');
      row.append(line, detail, reason, note);
      body.append(row);
      rows[agent.id] = {row, word, who, detail, reason, note, talk, hist};
    }
    const foot = el('div', 'sa-foot'), checked = el('span', 'sa-checked');
    const again = button('sa-refresh', '↻', 'Read both agents\' status again now', () => void poll(true));
    foot.append(checked, again);
    body.append(foot);
    root.append(head, body);

    function setOpen(on) {
      state.open = !!on;
      try { view.localStorage?.setItem(OPEN_KEY, state.open ? '1' : '0'); } catch (_) { /* this device only */ }
      paint();
      if (state.open) void poll(false);
    }
    function paint() {
      const t = now();
      caret.textContent = state.open ? '▾' : '▸';
      head.setAttribute('aria-expanded', String(state.open));
      body.hidden = !state.open;
      const parts = [];
      for (const agent of agents()) {
        const r = rows[agent.id], d = state.missing ? {word: 'unknown', who: '', detail: '', reason: '', page: null, session: null, engine: null}
          : detailOf(agent.id, state.readings?.[agent.id], t);
        parts.push(agent.icon + ' ' + (state.missing ? '?' : d.word));
        r.row.dataset.status = d.word;
        r.word.textContent = d.word; r.word.className = 'sa-word sa-' + d.word;
        r.who.textContent = d.who;
        r.detail.textContent = state.missing ? 'Needs the pane server restarted once to read its status. ' + agent.dockName + ': ' + agent.dock
          : [d.detail, d.page ? 'page ' + d.page : ''].filter(Boolean).join(' · ');
        r.reason.textContent = d.reason; r.reason.hidden = !d.reason;
        r.row.title = d.host ? 'host: ' + d.host : '';
        r.talk.disabled = !d.session;
        r.talk.title = d.session ? 'Open ' + (d.who || agent.name) + '\'s conversation' + (phone ? ' in Chat (read-only)' : ' in the conversation pane') + ' · ' + d.session
          : 'No session to open: it is not running';
        r.note.textContent = state.notes[agent.id] || ''; r.note.hidden = !state.notes[agent.id];
      }
      sum.textContent = parts.join(' · ');
      head.dataset.attention = String(!state.missing && agents().some(a => detailOf(a.id, state.readings?.[a.id], t).word === 'overdue'));
      checked.textContent = state.missing ? 'Status needs the pane server restarted once' : state.busy && !state.readAt ? 'Reading…'
        : state.readAt ? 'checked ' + et(state.readAt, t) + ' ET (' + rel(state.readAt, t) + ')' + (state.error ? ' · last read failed: ' + state.error : '') : state.error || '';
    }
    function say(id, text) { state.notes[id] = text; paint(); }

    async function readJson(url, options = undefined) {
      const response = await get(url, options);
      const text = await response.text();
      let data = null;
      // An unreadable reply is its own failure, named with its status: never a null that reads as "no agents".
      try { data = text ? JSON.parse(text) : null; }
      catch (error) { throw new Error('the pane server answered HTTP ' + response.status + ' without readable JSON'); }
      return {status: response.status, data};
    }
    async function poll(refresh) {
      if (state.busy) return;
      state.busy = true; paint();
      try {
        const {status, data} = await readJson('/api/standing-agents' + (refresh ? '?refresh=1' : ''));
        if (status === 404 && !data?.agents) { state.missing = true; state.error = ''; }
        else if (status === 200 && data?.agents) { state.missing = false; state.error = ''; state.readings = data.agents; state.readAt = now(); }
        else state.error = data?.error || 'HTTP ' + status;
      } catch (e) { state.error = e?.message || String(e); }
      finally { state.busy = false; paint(); schedule(); }
    }
    function shown() {
      if (doc.hidden) return false;
      try { if (view.frameElement?.closest?.('[hidden]')) return false; } catch (_) { /* another origin */ }
      try { if (sidebar()?.shown?.() === false) return false; } catch (_) { /* older sidebar */ }
      return true;
    }
    function schedule() {
      view.clearTimeout(state.timer);
      state.timer = view.setTimeout(() => { if (shown()) void poll(false); else schedule(); }, state.missing ? SLOW_MS : REFRESH_MS);
    }
    doc.addEventListener('visibilitychange', () => { if (!doc.hidden && shown()) void poll(false); });
    view.setInterval(() => { if (!doc.hidden) paint(); }, 30000);  // the relative times ("in 12 min") move on their own

    // ---- its conversation: the same openers its Programs row uses
    async function openConversation(agent) {
      const d = detailOf(agent.id, state.readings?.[agent.id], now()), sid = d.session;
      if (!sid) return say(agent.id, 'No session to open: it is not running.');
      const name = d.who || agent.name;
      // Which engine owns the session is the reading's own recorded backend, never a guess from the id's shape.
      if (!d.engine)
        return say(agent.id, name + '\'s reading records no engine for its session ' + sid + ', so its conversation cannot be opened from here.');
      if (d.engine !== 'opencode' && d.engine !== 'claude' && d.engine !== 'antigravity')
        return say(agent.id, name + '\'s reading records an engine this page does not know (' + d.engine + '), so its conversation cannot be opened from here.');
      if (!phone) {
        let opened = null;
        try { opened = sidebar()?.openRunning?.('s:' + sid) || null; }
        catch (error) { return say(agent.id, name + '\'s conversation could not be opened: ' + (error?.message || String(error))); }
        return say(agent.id, opened ? '' : name + ' is not in Programs\' live list right now (still loading, 📦 History, or outside the window): find it under Quick workers and helpers.');
      }
      let session = null;
      if (d.engine === 'opencode') session = {backend: 'opencode', id: sid, title: name, label: 'Quick worker'};
      else {
        say(agent.id, 'Finding its conversation…');
        try { session = await claudeSession(sid, name); }
        catch (error) { return say(agent.id, name + '\'s conversation could not be looked up: ' + (error?.message || String(error))); }
        if (!session) return say(agent.id, name + ' is not live on the host right now: Programs → Quick workers and helpers → its ⋯ → Read › opens its record.');
      }
      say(agent.id, '');
      const up = deps.parent || (view.parent !== view ? view.parent : null);
      up?.postMessage({type: 'open-session', schemaVersion: 1, session}, view.origin || view.location?.origin);  // sessions.js readChip's own target
    }
    // The phone's Read › for a Claude session needs the host listing's own handles: one exact executionId row, never a walk.
    async function claudeSession(sid, title) {
      const {status, data} = await readJson('/api/claude/sessions?' + new URLSearchParams({details: '0', executionId: sid}),
        {headers: {'X-Pane-Tab': paneTabId()}});
      if (status !== 200) throw new Error((data && data.error) || 'the host listing answered HTTP ' + status);
      const row = (data.sessions || []).find(r => r && r.source === 'host' && r.executionId === sid && r.role !== 'subagent' &&
        typeof r.sessionRef === 'string' && Array.isArray(r.scopes) && r.scopes.length);
      if (!row) return null;
      const scope = row.scopes.find(s => s.label === 'main') || row.scopes[0];
      return {backend: 'claude', sessionRef: row.sessionRef, scopeRef: scope.scopeRef, executionId: row.executionId,
        uuid: row.uuid || null, source: row.source, title, label: 'Quick worker',
        ...(typeof row.role === 'string' ? {role: row.role} : {}), ...(typeof row.displayRole === 'string' ? {displayRole: row.displayRole} : {}),
        ...(typeof row.roleSource === 'string' ? {roleSource: row.roleSource} : {})};
    }

    // ---- 📄 View, read as Node, Subtree or Dock: the desktop's own View pane, else /m's View tab
    function openInView(handle, how = 'node') {
      if (deps.openInView) return deps.openInView(handle, how);
      const origin = {from: 'outside', where: 'Programs'};
      const viewOf = frame => { try { return frame?.contentWindow?.opcGlimpseView || null; } catch (_) { return null; } };
      const frame = doc.getElementById('desktop-view-frame');
      if (!phone && frame?.setAttribute && view.opcDesktopView?.show) {
        if (!frame.getAttribute('src')) {
          const viewUrl = '/glimpse.html?' + new URLSearchParams({handle, how, from: 'outside', where: 'Programs'});
          frame.src = (view?.opcSource?.frameUrl || globalThis.opcSource?.frameUrl)?.(viewUrl) ?? viewUrl;
        }
        else if (viewOf(frame)) void viewOf(frame).openHandle(handle, how, origin);
        else frame.addEventListener('load', () => void viewOf(frame)?.openHandle(handle, how, origin), {once: true});
        view.opcDesktopView.show('view');
        return true;
      }
      let up = null; try { up = view.parent !== view && typeof view.parent.opcOpenInView === 'function' ? view.parent : null; } catch (_) { up = null; }
      if (up) {
        up.opcOpenInView(handle, origin);  // shows /m's View tab (a Node read); the loaded View then reads it as asked
        if (how !== 'node') {
          let f = null; try { f = up.document.getElementById('glimpse-frame'); } catch (_) { f = null; }
          if (viewOf(f) && f.contentDocument?.readyState === 'complete') void viewOf(f).openHandle(handle, how, origin);
          else f?.addEventListener('load', () => void viewOf(f)?.openHandle(handle, how, origin), {once: true});
        }
        return true;
      }
      view.open('/glimpse.html?' + new URLSearchParams({handle, how}), 'opc-view');
      return true;
    }
    function openHistory(agent, from) {
      if (agent.id === 'allocator') { say(agent.id, ''); return openInView(agent.dock, 'dock'); }
      return openSheet(from);
    }

    // ---- the inbox's history sheet: a pop-over on the desktop, the whole Programs frame on the phone
    function openSheet(from) {
      if (!state.sheet) state.sheet = buildSheet();
      state.back = from || null;
      state.sheet.box.hidden = false; doc.body.classList.add('sa-sheet-open');
      state.sheet.close.focus?.();
      void readLog(false);
    }
    function closeSheet() {
      if (!state.sheet || state.sheet.box.hidden) return;
      state.sheet.box.hidden = true; doc.body.classList.remove('sa-sheet-open');
      state.back?.focus?.();
    }
    function buildSheet() {
      const box = el('div', 'sa-sheet'); box.hidden = true; box.setAttribute('role', 'dialog'); box.setAttribute('aria-modal', 'true');
      box.setAttribute('aria-labelledby', 'sa-sheet-title');
      const card = el('div', 'sa-sheet-card' + (phone ? ' sa-phone' : ''));
      const top = el('div', 'sa-sheet-head'), name = el('strong', null, '📥 Inbox history'); name.id = 'sa-sheet-title';
      const seg = el('span', 'sa-seg'); seg.setAttribute('role', 'group'); seg.setAttribute('aria-label', 'How far back');
      const windows = WINDOWS.map(([since, label]) => { const b = button('sa-win', label, 'The last ' + label, () => { state.since = since; paintSheet(); void readLog(false); }); b.dataset.since = since; return b; });
      seg.append(...windows);
      const refresh = button('sa-refresh', '↻', 'Read the history again now', () => void readLog(true));
      const close = button('sa-close', '✕', 'Close (Esc)', closeSheet); close.setAttribute('aria-label', 'Close the inbox history');
      top.append(name, seg, refresh, close);
      const tabs = el('div', 'sa-tabs'); tabs.setAttribute('role', 'tablist');
      const tabButtons = [['items', 'Items'], ['batches', 'Batches'], ['log', 'Log']].map(([tab, label]) => {
        const b = button('sa-tab', label, null, () => { state.tab = tab; paintSheet(); }); b.dataset.tab = tab; b.setAttribute('role', 'tab'); return b; });
      tabs.append(...tabButtons);
      const legend = el('p', 'sa-legend', 'The inbox decides nothing. ✓ settled and ↩ answered by the inbox are bookkeeping only: ' +
        'acknowledgements, record-only reports, where a record is. Everything that needs a decision goes to the primary in a 📦 batch, ' +
        'and each ➜ relay carries the primary\'s own words, verbatim, under its own label.');
      const tally = el('p', 'sa-counts'), status = el('p', 'sa-sheet-status'); status.setAttribute('role', 'status');
      const list = el('div', 'sa-sheet-body');
      const where = el('p', 'sa-where');
      card.append(top, tabs, legend, tally, status, list, where);
      box.append(card);
      box.addEventListener('click', event => { if (event.target === box) closeSheet(); });
      doc.addEventListener('keydown', event => { if (event.key === 'Escape' && !box.hidden) { event.preventDefault?.(); closeSheet(); } });
      doc.body.append(box);
      return {box, close, windows, tabButtons, tally, status, list, where};
    }
    async function readLog(refresh) {
      const ask = ++state.logReq, since = state.since;
      state.logBusy = true; paintSheet();
      try {
        const {status, data} = await readJson('/api/standing-agents/inbox-log?' + new URLSearchParams({since, ...(refresh ? {refresh: '1'} : {})}));
        if (ask !== state.logReq) return;  // a newer window or refresh is on its way
        if (status === 200 && Array.isArray(data?.events)) { state.log = {since, events: data.events, readAt: now()}; state.logError = ''; }
        else state.logError = status === 404 && !data?.since ? 'The inbox\'s history needs the pane server restarted once.' : data?.error || 'HTTP ' + status;
      } catch (e) { if (ask === state.logReq) state.logError = e?.message || String(e); }
      finally { if (ask === state.logReq) { state.logBusy = false; paintSheet(); } }
    }
    function paintSheet() {
      const s = state.sheet; if (!s) return;
      const t = now();
      for (const b of s.windows) b.setAttribute('aria-pressed', String(b.dataset.since === state.since));
      for (const b of s.tabButtons) b.setAttribute('aria-selected', String(b.dataset.tab === state.tab));
      const log = state.log && state.log.since === state.since ? state.log : null;
      s.status.textContent = state.logBusy ? 'Reading…' : state.logError ? (log ? 'Still showing the last reading: ' : '') + state.logError
        : log ? 'Read ' + et(log.readAt, t) + ' ET' : '';
      s.tally.textContent = log ? counts(log.events) : '';
      const reading = state.readings?.inbox?.status, page = reading?.page;
      const inbox = agents().find(agent => agent.id === 'inbox');
      s.where.textContent = 'In Workflowy: ' + (page ? 'its session page ' + page + ' (📜 Inbox log · date, 📨 each batch) · ' : '') +
        (inbox ? 'the ' + inbox.dockName + ' Dock ' + inbox.dock : '');
      if (!log) { if (!state.logBusy && !state.logError) s.list.replaceChildren(); return; }
      const keep = s.list.scrollTop, data = threads(log.events), frag = doc.createDocumentFragment();
      if (state.tab === 'items') for (const it of data.items) frag.append(itemCard(it, t));
      else if (state.tab === 'batches') for (const b of data.batches) frag.append(batchCard(b, t));
      else frag.append(logList(log.events, t));
      if (!frag.childNodes.length) frag.append(el('p', 'sa-empty', state.tab === 'batches' ? 'No batch in this window.' : 'Nothing came in during this window.'));
      s.list.replaceChildren(frag); s.list.scrollTop = keep;
    }
    // A long text folds; its open state outlives the next reading (by its key).
    function fold(key, summary, text, openByDefault = false) {
      const d = el('details', 'sa-fold'); d.open = state.openKeys.has(key) || (openByDefault && !state.openKeys.has('!' + key));
      d.addEventListener('toggle', () => { if (d.open) { state.openKeys.add(key); state.openKeys.delete('!' + key); } else { state.openKeys.delete(key); state.openKeys.add('!' + key); } });
      d.append(el('summary', null, summary), el('div', 'sa-text', text));
      return d;
    }
    function stepRow(kind, e, at, t) {
      const [icon, what, words] = stepLine(kind, e), row = el('div', 'sa-step sa-step-' + kind);
      row.append(el('span', 'sa-step-icon', icon), el('span', 'sa-step-time', et(at, t)), el('span', 'sa-step-what', what));
      if (words) row.append(el('div', 'sa-step-text', clip(words, 600)));
      return row;
    }
    function itemCard(it, t) {
      const card = el('article', 'sa-card sa-item'); card.dataset.state = it.state; card.dataset.n = String(it.n);
      const h = el('div', 'sa-card-head');
      h.append(el('span', 'sa-card-id', '📥' + it.n), el('span', 'sa-card-from', it.in ? (it.in.sender || '?') + (it.in.program ? ' · ' + it.in.program : '') : 'arrived before this window'),
        el('span', 'sa-card-time', it.in ? et(it.at, t) : ''), el('span', 'sa-chip sa-state-' + it.state, STATE_WORDS[it.state] || it.state));
      card.append(h);
      if (it.in?.text) card.append(String(it.in.text).length > 280 ? fold('i' + it.n, clip(it.in.text, 200), it.in.text) : el('div', 'sa-text', it.in.text));
      for (const s of it.steps) card.append(stepRow(s.kind, s.e, s.at, t));
      return card;
    }
    function batchCard(b, t) {
      const card = el('article', 'sa-card sa-batch'); card.dataset.batch = b.id;
      const sent = b.sent, h = el('div', 'sa-card-head');
      h.append(el('span', 'sa-card-id', '📦 ' + b.id), el('span', 'sa-card-from', (sent ? (sent.urgent ? 'urgent · ' : '') + b.items.length + ' item' + (b.items.length === 1 ? '' : 's') + ' → ' + (sent.to || 'the primary') : 'sent before this window')),
        el('span', 'sa-card-time', sent ? et(sent.at * 1000, t) : ''),
        el('span', 'sa-chip sa-state-' + (b.answers.length ? 'relayed' : b.warnings.length ? 'relay-failed' : 'with-primary'), b.answers.length ? 'answered' : b.warnings.length ? 'needs a look' : 'with the primary'));
      card.append(h);
      if (b.items.length) card.append(el('div', 'sa-step-text', 'Items: ' + b.items.map(n => '📥' + n).join(' ')));
      if (sent?.text) card.append(fold('b' + b.id, 'The batch as the primary read it', sent.text));
      for (const a of b.answers) card.append(fold('a' + b.id + a.at, '💬 ' + et(a.at * 1000, t) + ' · the primary\'s reply · ' + (a.lines ?? 0) + ' answer line' + (a.lines === 1 ? '' : 's') +
        (Array.isArray(a.ignored) && a.ignored.length ? ' · ' + a.ignored.length + ' other line(s) ignored' : ''), a.text || '(no text recorded)'));
      for (const r of b.relays) card.append(stepRow('relayed', r, r.at * 1000, t));
      for (const n of b.notes) card.append(stepRow('noted', n, n.at * 1000, t));
      for (const w of b.warnings) card.append(stepRow(w.event, w, w.at * 1000, t));
      return card;
    }
    function logList(events, t) {
      const box = el('div', 'sa-log'); let day = null;
      for (const e of [...events].sort((a, b) => (b.at || 0) - (a.at || 0))) {
        const at = (e.at || 0) * 1000, p = etParts(at), d = p ? p.day : new Date(at).toISOString().slice(0, 10);
        if (d !== day) { day = d; box.append(el('h4', 'sa-day', d + ' (ET)')); }
        const [icon, what, words] = stepLine(e.event, e), line = el('div', 'sa-step sa-step-' + e.event);
        line.append(el('span', 'sa-step-icon', icon), el('span', 'sa-step-time', et(at, at)),
          el('span', 'sa-step-what', (e.n != null && e.event !== 'batched' ? '📥' + e.n + ' ' : '') + what));
        if (words) line.append(el('div', 'sa-step-text', clip(words, 400)));
        box.append(line);
      }
      return box;
    }

    paint();
    if (state.open || deps.readAtOnce !== false) void poll(false);
    return {state, poll, paint, setOpen, openConversation, openHistory, openInView, openSheet, closeSheet, readLog, paintSheet, root};
  }

  // The Programs pages (sessions.html, m-programs.html) carry the section: mount there once; a test page mounts its own.
  let instance = null;
  if (typeof document !== 'undefined') {
    const root = document.getElementById('standing-agents');
    if (root && !root.dataset.saMounted) { root.dataset.saMounted = '1'; instance = mount(root); }
  }
  globalThis.opcStandingAgents = Object.freeze({mount, instance, agents, get AGENTS() { return agents(); }, pure: Object.freeze({parseUtc, et, rel, detailOf, threads, counts, stepLine})});
})();
