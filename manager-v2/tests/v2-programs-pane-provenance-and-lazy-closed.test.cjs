'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const STATIC_DIR = path.resolve(__dirname, '..', 'static');
const MARKS_SRC = fs.readFileSync(path.join(STATIC_DIR, 'v2-marks-client.js'), 'utf8');
const PROGRAMS_SRC = fs.readFileSync(path.join(STATIC_DIR, 'v2-programs-pane.js'), 'utf8');

class ClassList {
  constructor(el) { this.el = el; this.set = new Set(); }
  add(...names) { names.filter(Boolean).forEach(n => this.set.add(n)); this._sync(); }
  remove(...names) { names.forEach(n => this.set.delete(n)); this._sync(); }
  toggle(name, force) {
    const on = force === undefined ? !this.set.has(name) : Boolean(force);
    if (on) this.set.add(name); else this.set.delete(name);
    this._sync();
    return on;
  }
  contains(name) { return this.set.has(name); }
  _sync() { this.el._className = [...this.set].join(' '); }
}

class FakeNode {
  constructor(tag, doc) {
    this.tagName = String(tag || 'DIV').toUpperCase();
    this.ownerDocument = doc;
    this.parentNode = null;
    this.children = [];
    this.attributes = new Map();
    this.dataset = {};
    this.style = {};
    this.listeners = new Map();
    this.hidden = false;
    this.disabled = false;
    this.value = '';
    this.textContent = '';
    this.title = '';
    this._className = '';
    this.classList = new ClassList(this);
    this.tabIndex = 0;
    this.offsetWidth = 320;
    this.offsetHeight = 200;
    this.isConnected = true;
  }
  get className() { return this._className; }
  set className(val) {
    this.classList.set = new Set(String(val || '').split(/\s+/).filter(Boolean));
    this._className = [...this.classList.set].join(' ');
  }
  get childNodes() { return this.children; }
  append(...items) {
    for (const item of items) {
      if (item == null) continue;
      if (typeof item === 'string') { this.textContent += item; continue; }
      if (item.tagName === '#FRAGMENT') { for (const ch of [...item.children]) this.append(ch); continue; }
      if (item.parentNode) item.remove();
      item.parentNode = this;
      this.children.push(item);
    }
  }
  remove() {
    if (!this.parentNode) return;
    const idx = this.parentNode.children.indexOf(this);
    if (idx >= 0) this.parentNode.children.splice(idx, 1);
    this.parentNode = null;
  }
  replaceChildren(...items) {
    for (const c of [...this.children]) c.parentNode = null;
    this.children = [];
    this.append(...items);
  }
  setAttribute(k, v) { this.attributes.set(String(k), String(v)); }
  getAttribute(k) { return this.attributes.has(String(k)) ? this.attributes.get(String(k)) : null; }
  removeAttribute(k) { this.attributes.delete(String(k)); }
  addEventListener(type, fn) {
    if (!this.listeners.has(type)) this.listeners.set(type, new Set());
    this.listeners.get(type).add(fn);
  }
  removeEventListener(type, fn) { this.listeners.get(type)?.delete(fn); }
  dispatchEvent(ev) {
    for (const fn of [...(this.listeners.get(ev.type) || [])]) fn(ev);
    return true;
  }
  getBoundingClientRect() { return { left: 24, top: 24, right: 344, bottom: 120, width: 320, height: 96 }; }
  focus() {}
  select() {}
  contains(other) {
    let cur = other;
    while (cur) { if (cur === this) return true; cur = cur.parentNode; }
    return false;
  }
  querySelectorAll(sel) {
    const out = [];
    for (const child of this.children) {
      if (matchesSimple(child, sel)) out.push(child);
      out.push(...child.querySelectorAll(sel));
    }
    return out;
  }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  allText() {
    return [this.textContent, ...this.children.map(c => c.allText())].filter(Boolean).join(' ');
  }
}

function matchesSimple(node, sel) {
  if (!sel || !node || !node.classList) return false;
  if (sel.includes(',')) return sel.split(',').some(s => matchesSimple(node, s.trim()));
  if (sel.startsWith('.')) return node.classList.contains(sel.slice(1));
  return node.tagName === sel.toUpperCase();
}

function flush() { return new Promise(resolve => setImmediate(resolve)); }

function buildHarness({
  mode = 'desktop',
  programsPayload,
  sessionsHandler,
  markHandler,
  sessionMarksHandler,
  managersPayload,
}) {
  const doc = {
    hidden: false, body: null, defaultView: null, listeners: new Map(),
    createElement(tag) { return new FakeNode(tag, doc); },
    createDocumentFragment() { return new FakeNode('#FRAGMENT', doc); },
    addEventListener(t, fn) { if (!this.listeners.has(t)) this.listeners.set(t, new Set()); this.listeners.get(t).add(fn); },
    removeEventListener(t, fn) { this.listeners.get(t)?.delete(fn); },
  };
  doc.body = new FakeNode('BODY', doc);
  const timers = [];
  const fetches = [];

  const doFetch = async (urlStr, options = {}) => {
    fetches.push(urlStr);
    const parsed = new URL(urlStr, 'http://127.0.0.1:9911');
    const method = String(options.method || 'GET').toUpperCase();
    if (parsed.pathname === '/api/v2/programs') {
      const payload = typeof programsPayload === 'function' ? programsPayload(parsed) : programsPayload;
      return { ok: true, status: 200, json: async () => payload };
    }
    if (parsed.pathname === '/api/v2/marks' && method === 'POST' && markHandler) {
      return markHandler(JSON.parse(options.body || '{}'), options);
    }
    if (parsed.pathname === '/api/v2/marks' && method === 'GET' && sessionMarksHandler) {
      return sessionMarksHandler(parsed.searchParams.get('session'), parsed);
    }
    if (parsed.pathname === '/api/v2/managers') {
      const payload = typeof managersPayload === 'function' ? managersPayload() : (managersPayload || { ok: true, managers: [] });
      return { ok: true, status: 200, json: async () => payload };
    }
    if (parsed.pathname.endsWith('/card')) {
      return { ok: true, status: 200, json: async () => ({ ok: true, available: true, card: null, owed: [], reports: [] }) };
    }
    if (parsed.pathname.endsWith('/sessions') && sessionsHandler) {
      return sessionsHandler(parsed);
    }
    return { ok: false, status: 404, json: async () => ({ ok: false, error: 'unexpected route ' + parsed.pathname }) };
  };

  const sandbox = {
    console, URL, URLSearchParams, Date, Math, JSON, Number, String, Boolean, Array, Object, Map, Set, Promise, Error, RegExp,
    encodeURIComponent, decodeURIComponent,
    document: doc, innerWidth: mode === 'phone' ? 390 : 1280, innerHeight: 900,
    setTimeout: (fn, ms) => { timers.push({ fn, ms, cleared: false }); return timers.length; },
    clearTimeout: (id) => { if (timers[id - 1]) timers[id - 1].cleared = true; },
    setInterval: (fn, ms) => { timers.push({ fn, ms, interval: true }); return timers.length; }, clearInterval: () => {},
    addEventListener: () => {}, removeEventListener: () => {},
    fetch: doFetch,
  };
  sandbox.globalThis = sandbox;
  sandbox.window = sandbox;
  doc.defaultView = sandbox;

  vm.createContext(sandbox);
  vm.runInContext(MARKS_SRC, sandbox, { filename: 'v2-marks-client.js' });
  vm.runInContext(PROGRAMS_SRC, sandbox, { filename: 'v2-programs-pane.js' });

  const host = doc.createElement('div');
  doc.body.append(host);
  const marksClient = sandbox.opcV2Marks.createMarksClient({ doc, fetchImpl: doFetch });
  const ctrl = sandbox.opcV2Programs.mountV2Programs(host, { marksClient, mode, pollMs: 60000 });
  return { doc, host, ctrl, marksClient, timers, fetches };
}

function sampleProgramsPayload() {
  const nowSec = Math.floor(Date.now() / 1000);
  return {
    ok: true,
    rev: 100,
    tag_defs: [{ tag_id: 't1', name: 'urgent', color: 'red', created_at: nowSec - 9000 }],
    capabilities: { card: true, program_cards: true, reports: true, owed: true, program_sessions: true },
    programs: [
      {
        handle: '[ap:ACT100]',
        name: 'Active Program',
        status: 'RUNNING',
        lifecycle: 'open',
        started_at: nowSec - 7200,
        first_recorded_at: nowSec - 7200,
        first_recorded_ms: (nowSec - 7200) * 1000,
        first_recorded_basis: 'program_birth',
        last_recorded_at: nowSec - 120,
        last_recorded_ms: (nowSec - 120) * 1000,
        last_recorded_basis: 'stance',
        open_count: 2,
        session_count: 2,
        active_sessions: ['ses_oc_act_1', 'agy_neon_act_2'],
        marks: { starred: false, pinned: false, bookmarked: false, keep: false, tags: [] },
        time_spark: { available: false, buckets: [] },
        token_spark: { available: false, buckets: [] },
        sessions: [
          {
            id: 'ses_oc_act_1',
            runtime: 'opencode',
            role: 'worker',
            row: 'IMPL.primary',
            state: 'open',
            model: null,
            requested_model: 'openai/gpt-6.1-sol',
            effort: 'xhigh',
            started_at: nowSec - 900,
            started_ms: (nowSec - 900) * 1000,
            stopped_at: nowSec - 180,
            last_recorded_at: nowSec - 180,
            last_recorded_ms: (nowSec - 180) * 1000,
            last_recorded_basis: 'stopped_at',
            live_state: 'running',
            display_name: 'Builder One',
            marks: { starred: false, pinned: false, name: 'Builder One', tags: [] },
          },
          {
            id: 'agy_neon_act_2',
            runtime: 'antigravity',
            role: 'conductor',
            row: 'CONDUCTOR',
            state: 'open',
            model: 'antigravity/gemini-4-neon',
            requested_model: 'antigravity/gemini-4-neon',
            effort: 'high',
            started_at: nowSec - 3600,
            started_ms: (nowSec - 3600) * 1000,
            context_at: nowSec - 60,
            last_recorded_at: nowSec - 60,
            last_recorded_ms: (nowSec - 60) * 1000,
            last_recorded_basis: 'context_at',
            live_state: 'running',
            display_name: 'Conductor Two',
            marks: { starred: false, pinned: false, name: 'Conductor Two', tags: [] },
          },
        ],
        seat_cards: [
          {
            id: 'ses_oc_act_1',
            runtime: 'opencode',
            role: 'worker',
            row: 'IMPL.primary',
            state: 'open',
            model: null,
            requested_model: 'openai/gpt-6.1-sol',
            effort: 'xhigh',
            started_at: nowSec - 900,
            started_ms: (nowSec - 900) * 1000,
            last_recorded_at: nowSec - 180,
            last_recorded_ms: (nowSec - 180) * 1000,
            last_recorded_basis: 'stopped_at',
            display_name: 'Builder One',
          },
          {
            id: 'agy_neon_act_2',
            runtime: 'antigravity',
            role: 'conductor',
            row: 'CONDUCTOR',
            state: 'open',
            model: 'antigravity/gemini-4-neon',
            requested_model: 'antigravity/gemini-4-neon',
            effort: 'high',
            started_at: nowSec - 3600,
            started_ms: (nowSec - 3600) * 1000,
            last_recorded_at: nowSec - 60,
            last_recorded_ms: (nowSec - 60) * 1000,
            last_recorded_basis: 'context_at',
            display_name: 'Conductor Two',
          },
        ],
        seat_count: 2,
      },
      {
        handle: '[ap:PRE000]',
        name: 'Pre Cutover Finished',
        status: 'DONE',
        lifecycle: null,
        started_at: null,
        first_recorded_at: null,
        first_recorded_ms: null,
        first_recorded_basis: null,
        last_recorded_at: null,
        last_recorded_ms: null,
        last_recorded_basis: null,
        open_count: 0,
        session_count: 0,
        active_sessions: [],
        marks: { starred: false, pinned: false, bookmarked: false, keep: false, tags: [] },
        time_spark: { available: false, buckets: [] },
        token_spark: { available: false, buckets: [] },
        sessions: [],
        seat_cards: [],
        seat_count: 0,
      },
    ],
    recent: [],
  };
}

for (const mode of ['desktop', 'phone', 'standalone']) {
  test(`activity listing: recent default, request pills, UTC hover and no polling (${mode})`, async () => {
    const payload = sampleProgramsPayload();
    payload.programs[0].last_active_at = Date.now() / 1000 - 7200;
    payload.programs[0].last_active_ms = payload.programs[0].last_active_at * 1000;
    const h = buildHarness({ mode, programsPayload: parsed => ({ ...payload, view: parsed.searchParams.get('view') }) });
    await flush();
    await flush();
    assert.equal(h.ctrl.getState().programFilter, '24h');
    assert.equal(new URL(h.fetches[0], 'http://local').searchParams.get('view'), '24h');
    assert.equal(h.timers.filter(t => t.interval).length, 0, 'Programs must not install a polling interval');
    const line = h.host.querySelector('.v2-prog-last-active');
    assert.match(line.textContent, /^Last active: 2 h ago$/);
    assert.match(line.title, /UTC/);
    const handles = h.host.querySelectorAll('.v2-prog-card').map(n => n.dataset.handle);
    assert.deepEqual(handles, payload.programs.map(p => p.handle), 'Use the server order without another browser sort');
    for (const view of ['1h', '6h', '24h', '7d', 'starred', 'pinned', 'bookmarked']) {
      const button = h.host.querySelectorAll('.v2-filter-btn').find(b => b.dataset.filter === view);
      assert.ok(button, `Missing ${view} pill`);
      await button.onclick();
      await flush();
      await flush();
      assert.equal(h.ctrl.getState().programFilter, view);
      assert.equal(new URL(h.fetches.at(-1), 'http://local').searchParams.get('view'), view);
    }
    h.ctrl.destroy();
  });
}

test('activity listing: a late previous-window answer cannot replace the current choice', async () => {
  let release;
  const h = buildHarness({ programsPayload: parsed => {
    if (parsed.searchParams.get('view') === '24h') return new Promise(resolve => { release = resolve; });
    return { ...sampleProgramsPayload(), view: parsed.searchParams.get('view') };
  } });
  await flush();
  const week = h.host.querySelectorAll('.v2-filter-btn').find(b => b.dataset.filter === '7d');
  await week.onclick();
  await flush();
  release({ ...sampleProgramsPayload(), view: '24h', programs: [] });
  await flush();
  await flush();
  assert.equal(h.ctrl.getState().programFilter, '7d');
  assert.equal(h.ctrl.getState().programsCount, sampleProgramsPayload().programs.length);
  h.ctrl.destroy();
});

for (const mode of ['desktop', 'phone']) {
  test(`Programs pane (${mode}): unambiguous open counts, provenance chips, zero eager closed scan, bounded combined load & errors`, async () => {
    const nowSec = Math.floor(Date.now() / 1000);
    let sessionCallMode = 'combined';
    const sessionCalls = [];
    const basePayload = sampleProgramsPayload();
    const openActSessions = basePayload.programs[0].sessions;
    const closedActSessions = [
      {
        id: 'ses_closed_1', runtime: 'opencode', role: 'worker', row: 'AUDIT_IMPL.findings',
        state: 'closed', model: null, requested_model: 'openai/gpt-6.1-sol', effort: 'high',
        started_at: nowSec - 5000, started_ms: (nowSec - 5000) * 1000,
        live_state: 'stopped', last_activity_at: nowSec - 4000, last_recorded_at: nowSec - 4000,
        last_recorded_ms: (nowSec - 4000) * 1000, last_recorded_basis: 'last_activity_at',
        display_name: 'Closed Auditor',
        marks: { starred: false, pinned: false, name: 'Closed Auditor', tags: ['t1'] },
      },
      {
        id: 'cc_closed_2', runtime: 'claude', role: 'worker', row: 'SPEC_AUTHOR.write',
        state: 'closed', model: 'anthropic/claude-opus-5-5', requested_model: 'anthropic/claude-opus-5-5', effort: 'xhigh',
        started_at: nowSec - 6000, started_ms: (nowSec - 6000) * 1000,
        live_state: 'stopped', last_activity_at: nowSec - 5200, last_recorded_at: nowSec - 5200,
        last_recorded_ms: (nowSec - 5200) * 1000, last_recorded_basis: 'last_activity_at',
        display_name: 'Closed Author',
        marks: { starred: false, pinned: false, name: 'Closed Author', tags: [] },
      },
    ];

    const h = buildHarness({
      mode,
      programsPayload: basePayload,
      sessionsHandler(parsed) {
        const scope = parsed.searchParams.get('scope');
        sessionCalls.push(parsed.pathname + parsed.search);
        if (scope === 'open') {
          const isPre = parsed.pathname.includes('PRE000');
          const rows = isPre ? [] : openActSessions;
          return {
            ok: true, status: 200,
            json: async () => ({
              ok: true, program: isPre ? '[ap:PRE000]' : '[ap:ACT100]', scope: 'open', count: rows.length,
              limit: 300, has_more: false, next_cursor: null, sessions: rows,
            }),
          };
        }
        if (sessionCallMode === 'error-503') {
          return { ok: false, status: 503, json: async () => ({ ok: false, error: 'Room unavailable' }) };
        }
        if (sessionCallMode === 'empty') {
          return {
            ok: true, status: 200,
            json: async () => ({
              ok: true, program: '[ap:PRE000]', scope: 'all', count: 0, open_count: 0, closed_count: 0,
              limit: 300, has_more: false, open_capped: false, closed_capped: false, closed_not_loaded: false,
              next_cursor: null, sessions: [],
            }),
          };
        }
        const combined = [...openActSessions, ...closedActSessions];
        return {
          ok: true, status: 200,
          json: async () => ({
            ok: true, program: '[ap:ACT100]', scope: 'all', count: combined.length,
            open_count: openActSessions.length, closed_count: closedActSessions.length, limit: 300,
            has_more: false, open_capped: false, closed_capped: false, closed_not_loaded: false,
            next_cursor: null, sessions: combined,
          }),
        };
      },
    });

    await flush();
    await flush();

    // 1. Unambiguous counts: '2 open' and '0 open', NEVER '0s' or '2 active · 2s'.
    const cards = h.host.querySelectorAll('.v2-prog-card');
    assert.equal(cards.length, 2);
    const actCard = cards.find(c => c.dataset.handle === '[ap:ACT100]');
    const preCard = cards.find(c => c.dataset.handle === '[ap:PRE000]');
    const actText = actCard.allText();
    const preText = preCard.allText();
    assert.match(actText, /\b2 open\b/);
    assert.doesNotMatch(actText, /\b2 active\b|\b2s\b/);
    assert.match(preText, /\b0 open\b/);
    assert.doesNotMatch(preText, /\b0s\b/);

    // 2. Inline seat_cards render display_name (not raw id), confirmed vs (req) model, and effort.
    const seatLines = actCard.querySelectorAll('.v2-seat-line');
    assert.equal(seatLines.length, 2);
    assert.equal(seatLines[0].querySelector('.v2-seat-name').textContent, 'Builder One');
    assert.match(seatLines[0].querySelector('.v2-seat-meta').textContent, /gpt-6\.1-sol \(req\)/);
    assert.match(seatLines[0].querySelector('.v2-seat-meta').textContent, /xhigh/);
    assert.equal(seatLines[1].querySelector('.v2-seat-name').textContent, 'Conductor Two');
    assert.match(seatLines[1].querySelector('.v2-seat-meta').textContent, /gemini-4-neon/);
    assert.doesNotMatch(seatLines[1].querySelector('.v2-seat-meta').textContent, /\(req\)/);

    // 3. Zero eager closed-session fetch on pollPrograms OR openProgramDetail (open detail fetches scope=open only).
    assert.equal(sessionCalls.length, 0);
    actCard.onclick();
    await flush();
    await flush();
    assert.equal(sessionCalls.length, 1, 'Opening program detail reads one bounded scope=open slice');
    assert.match(sessionCalls[0], /scope=open&limit=300&newest_first=1/);
    assert.equal(sessionCalls.filter(u => /scope=(?:closed|all)/.test(u)).length, 0, 'Opening detail must NOT auto-fetch closed sessions');

    // Detail header says '2 open' (NOT '0 sessions' or '2 active · 2 sessions').
    const detailHeader = h.host.querySelector('.v2-detail-header');
    assert.match(detailHeader.allText(), /\b2 open\b/);
    assert.doesNotMatch(detailHeader.allText(), /\b2 active\b/);

    // 4. Explicit tap on Load closed sessions makes ONE bounded scope=all read into ONE unified forest.
    const loadBtn = h.host.querySelector('.v2-load-closed-btn');
    assert.ok(loadBtn, 'Detail view must have Load closed sessions button');
    loadBtn.onclick({ stopPropagation() {} });
    await flush();
    await flush();

    assert.equal(sessionCalls.filter(u => /scope=all/.test(u)).length, 1, 'Load closed issues one bounded scope=all read');
    assert.match(sessionCalls.at(-1), /scope=all&limit=300/);
    assert.match(detailHeader.allText(), /2 open · 2 closed/);

    const forestEl = h.host.querySelector('.v2-program-sessions-list');
    assert.ok(forestEl, 'unified sessions forest must be rendered');
    const closedRows = forestEl.querySelectorAll('.v2-sess-row').filter(r => r.classList.contains('v2-sess-closed'));
    assert.equal(closedRows.length, 2);
    // Closed rows have NO close (⏹) button!
    for (const r of closedRows) {
      assert.equal(r.querySelector('.v2-session-close-btn'), null, 'Closed session must not show ⏹ button');
    }
    assert.match(closedRows[0].allText(), /AUDIT_IMPL\.findings/);
    assert.match(closedRows[0].allText(), /gpt-6\.1-sol \(req\)/);
    assert.match(closedRows[1].allText(), /SPEC_AUTHOR\.write/);
    assert.match(closedRows[1].allText(), /claude-opus-5-5/);

    // Subsequent pollPrograms does NOT auto-refetch closed sessions.
    await h.ctrl.refresh(true);
    await flush();
    assert.equal(sessionCalls.filter(u => /scope=all/.test(u)).length, 1, 'pollPrograms must NEVER auto-refetch closed sessions');

    // 5. Navigating back clears closed state; card-level Closed tap opens detail & triggers load.
    h.ctrl.closeProgram();
    await flush();
    sessionCallMode = 'error-503';
    const cardClosedBtn = actCard.querySelector('.v2-prog-closed-btn');
    assert.ok(cardClosedBtn, 'Program card must have a one-tap Closed button');
    cardClosedBtn.onclick({ stopPropagation() {} });
    await flush();
    await flush();
    const errEl = h.host.querySelector('.v2-closed-error');
    assert.ok(errEl, 'HTTP 503 must render visible error banner');
    assert.match(errEl.allText(), /Room unavailable|503|failed/i);
    assert.ok(h.host.querySelector('.v2-closed-retry-btn'), 'Error banner must provide Retry button');

    // 6. Pre-cutover program empty closed load shows honest empty state + History boundary note.
    h.ctrl.closeProgram();
    await flush();
    sessionCallMode = 'empty';
    const preClosedBtn = preCard.querySelector('.v2-prog-closed-btn');
    preClosedBtn.onclick({ stopPropagation() {} });
    await flush();
    await flush();
    const closedArea = h.host.querySelector('.v2-closed-section');
    assert.match(closedArea.allText(), /No closed sessions recorded in Room/i);
    assert.match(closedArea.allText(), /pre-cutover OpenCode sessions live in History only/i);

    h.ctrl.destroy();
  });
}

// Mirrors manager-v2/marks_bridge.py::read_global_marks() + manager-v2/server.py::_marks_post():
// sessions with zero active marks are omitted from marks.sessions, matching _fold_session_rows.
function createAuthoritativeMarksBackend(initialSessions = {}, tagDefs = null) {
  const nowSec = Math.floor(Date.now() / 1000);
  const defs = tagDefs || [
    { tag_id: 'tag1', name: 'urgent', color: 'red', created_at: nowSec - 9000 },
    { tag_id: 'tag2', name: 'followup', color: 'blue', created_at: nowSec - 8000 },
  ];
  const bySid = new Map();
  for (const [sid, raw] of Object.entries(initialSessions)) {
    bySid.set(sid, {
      starred: Boolean(raw.starred),
      pinned: Boolean(raw.pinned),
      name: raw.name || null,
      manager_session: raw.manager_session || null,
      tags: Array.isArray(raw.tags) ? [...raw.tags] : [],
    });
  }
  const posts = [];

  function cloneEntry(sid) {
    const cur = bySid.get(sid);
    if (!cur) return { starred: false, pinned: false, name: null, manager_session: null, tags: [] };
    return {
      starred: Boolean(cur.starred),
      pinned: Boolean(cur.pinned),
      name: cur.name || null,
      manager_session: cur.manager_session || null,
      tags: [...cur.tags],
    };
  }

  function hasAnyActiveMark(entry) {
    return Boolean(entry.starred || entry.pinned || entry.name || entry.manager_session || entry.tags.length);
  }

  function globalMarksSnapshot() {
    const sessions = {};
    for (const [sid, entry] of bySid.entries()) {
      if (hasAnyActiveMark(entry)) {
        sessions[sid] = cloneEntry(sid);
      }
    }
    return {
      available: true,
      tag_defs: defs.map(d => ({ ...d })),
      round_reads_since: null,
      programs: {},
      sessions,
    };
  }

  function handlePost(body) {
    posts.push(body);
    const subject = String(body.subject || '');
    if (!subject.startsWith('session:')) {
      return { ok: false, status: 400, json: async () => ({ ok: false, error: 'unexpected subject ' + subject }) };
    }
    const sid = subject.slice('session:'.length);
    const entry = cloneEntry(sid);
    let responseFields = {};
    if (body.kind === 'star') {
      entry.starred = body.action === 'toggle' ? !entry.starred : body.action === 'set';
      responseFields = { active: entry.starred };
    } else if (body.kind === 'showcase') {
      entry.pinned = body.action === 'toggle' ? !entry.pinned : body.action === 'set';
      responseFields = { active: entry.pinned };
    } else if (body.kind === 'name') {
      const clearing = body.action === 'clear' || body.value == null || !String(body.value).trim();
      entry.name = clearing ? null : String(body.value).trim();
      responseFields = { value: entry.name };
    } else if (body.kind === 'tag') {
      const want = body.action === 'toggle'
        ? !entry.tags.includes(body.value)
        : body.action === 'set';
      entry.tags = want
        ? [...new Set([...entry.tags, body.value])]
        : entry.tags.filter(t => t !== body.value);
      responseFields = { value: body.value, active: want };
    } else {
      return { ok: false, status: 400, json: async () => ({ ok: false, error: 'unsupported kind ' + body.kind }) };
    }
    if (hasAnyActiveMark(entry)) bySid.set(sid, entry);
    else bySid.delete(sid);

    return {
      ok: true,
      status: 200,
      json: async () => ({
        ok: true,
        subject,
        kind: body.kind,
        ...responseFields,
        scope: 'global',
        marks: globalMarksSnapshot(),
      }),
    };
  }

  return { defs, bySid, posts, cloneEntry, globalMarksSnapshot, handlePost };
}

for (const mode of ['desktop', 'phone']) {
  test(`W1 (${mode}): loaded closed rows adopt authoritative star, pin, name and tag responses (including full clear & inverse tag) without refetching closed history`, async (t) => {
    const nowSec = Math.floor(Date.now() / 1000);
    const witnessSid = 'ses_closed_witness';
    const peerSid = 'ses_closed_peer';

    const mountClosedFixture = async ({ holdProgramsPoll = null } = {}) => {
      const backend = createAuthoritativeMarksBackend({
        [peerSid]: { starred: true, pinned: false, name: 'Peer Closed', tags: ['tag2'] },
      });
      let closedReads = 0;

      const makePrograms = () => {
        const payload = sampleProgramsPayload();
        payload.tag_defs = backend.defs.map(d => ({ ...d }));
        return payload;
      };

      const h = buildHarness({
        mode,
        programsPayload: holdProgramsPoll
          ? () => holdProgramsPoll(makePrograms)
          : makePrograms,
        sessionsHandler(parsed) {
          const scope = parsed.searchParams.get('scope');
          const openRows = makePrograms().programs[0].sessions;
          if (scope === 'open') {
            return {
              ok: true,
              status: 200,
              json: async () => ({
                ok: true,
                program: '[ap:ACT100]',
                scope: 'open',
                count: openRows.length,
                limit: 300,
                has_more: false,
                next_cursor: null,
                sessions: openRows,
              }),
            };
          }
          closedReads += 1;
          const closedRows = [
            {
              id: witnessSid,
              runtime: 'opencode',
              role: 'worker',
              row: 'IMPL.primary',
              state: 'closed',
              label: 'Original Worker Label',
              title: 'Original Worker Label',
              started_at: nowSec - 5000,
              started_ms: (nowSec - 5000) * 1000,
              live_state: 'stopped',
              last_activity_at: nowSec - 4000,
              last_recorded_at: nowSec - 4000,
              last_recorded_ms: (nowSec - 4000) * 1000,
              last_recorded_basis: 'last_activity_at',
              display_name: 'Original Worker Label',
              marks: backend.cloneEntry(witnessSid),
            },
            {
              id: peerSid,
              runtime: 'claude',
              role: 'worker',
              row: 'AUDIT_IMPL.findings',
              state: 'closed',
              label: 'Peer Raw',
              title: 'Peer Raw',
              started_at: nowSec - 6000,
              started_ms: (nowSec - 6000) * 1000,
              live_state: 'stopped',
              last_activity_at: nowSec - 5000,
              last_recorded_at: nowSec - 5000,
              last_recorded_ms: (nowSec - 5000) * 1000,
              last_recorded_basis: 'last_activity_at',
              display_name: 'Peer Closed',
              marks: backend.cloneEntry(peerSid),
            },
          ];
          const combined = [...openRows, ...closedRows];
          return {
            ok: true,
            status: 200,
            json: async () => ({
              ok: true,
              program: '[ap:ACT100]',
              scope: 'all',
              count: combined.length,
              open_count: openRows.length,
              closed_count: closedRows.length,
              limit: 300,
              has_more: false,
              open_capped: false,
              closed_capped: false,
              closed_not_loaded: false,
              next_cursor: null,
              sessions: combined,
            }),
          };
        },
        markHandler: body => backend.handlePost(body),
        sessionMarksHandler: sid => ({
          ok: true,
          status: 200,
          json: async () => ({
            ok: true,
            available: true,
            session_id: sid,
            round_reads_since: null,
            tag_defs: backend.defs.map(d => ({ ...d })),
            session: { starred: true, pinned: true, name: 'External Session Name', manager_session: null, tags: ['tag1'] },
            turns: {},
          }),
        }),
      });

      await flush();
      await flush();
      h.ctrl.openProgram('[ap:ACT100]');
      h.host.querySelector('.v2-load-closed-btn').onclick({ stopPropagation() {} });
      await flush();
      await flush();
      assert.equal(closedReads, 1, 'Closed sessions load once on explicit tap');

      const findClosedRow = sid => h.host
        .querySelector('.v2-program-sessions-list')
        .querySelectorAll('.v2-sess-row')
        .find(r => r.dataset.sid === sid);
      const witnessRow = () => findClosedRow(witnessSid);
      const peerRow = () => findClosedRow(peerSid);
      const actionsOf = row => row.querySelector('.v2-sess-actions').children; // [rename, star, pin, tag]
      return { h, backend, getClosedReads: () => closedReads, witnessRow, peerRow, actionsOf };
    };

    await t.test('star set, open-only poll persistence, and full-clear unstar', async () => {
      const { h, backend, getClosedReads, witnessRow, peerRow, actionsOf } = await mountClosedFixture();
      try {
        assert.equal(actionsOf(witnessRow())[1].textContent, '☆');
        await actionsOf(witnessRow())[1].onclick({ stopPropagation() {} });
        await flush();
        assert.equal(actionsOf(witnessRow())[1].textContent, '★', 'Star must adopt immediately without Reload closed');
        assert.equal(actionsOf(witnessRow())[1].classList.contains('v2-star-on'), true);
        await h.ctrl.refresh(true);
        await flush();
        assert.equal(actionsOf(witnessRow())[1].textContent, '★', 'Star must remain adopted after open-only poll');
        assert.equal(actionsOf(peerRow())[1].textContent, '★', 'Peer closed row must remain intact');

        await actionsOf(witnessRow())[1].onclick({ stopPropagation() {} });
        await flush();
        assert.equal(backend.bySid.has(witnessSid), false, 'Server omits fully cleared session from marks.sessions');
        assert.equal(actionsOf(witnessRow())[1].textContent, '☆', 'Unstar must adopt absence from marks.sessions');
        await h.ctrl.refresh(true);
        await flush();
        assert.equal(actionsOf(witnessRow())[1].textContent, '☆');
        assert.equal(getClosedReads(), 1, 'Star operations must never refetch closed history');
      } finally {
        h.ctrl.destroy();
      }
    });

    await t.test('pin set, open-only poll persistence, and full-clear unpin', async () => {
      const { h, backend, getClosedReads, witnessRow, actionsOf } = await mountClosedFixture();
      try {
        assert.equal(actionsOf(witnessRow())[2].classList.contains('active'), false);
        await actionsOf(witnessRow())[2].onclick({ stopPropagation() {} });
        await flush();
        assert.equal(actionsOf(witnessRow())[2].classList.contains('active'), true, 'Pin must adopt immediately');
        assert.equal(actionsOf(witnessRow())[2].title, 'Unpin session');
        await h.ctrl.refresh(true);
        await flush();
        assert.equal(actionsOf(witnessRow())[2].classList.contains('active'), true);

        await actionsOf(witnessRow())[2].onclick({ stopPropagation() {} });
        await flush();
        assert.equal(backend.bySid.has(witnessSid), false);
        assert.equal(actionsOf(witnessRow())[2].classList.contains('active'), false, 'Unpin must adopt immediately');
        assert.equal(actionsOf(witnessRow())[2].title, 'Pin session');
        assert.equal(getClosedReads(), 1, 'Pin operations must never refetch closed history');
      } finally {
        h.ctrl.destroy();
      }
    });

    await t.test('name set adopts display_name and clear reverts to label', async () => {
      const { h, backend, getClosedReads, witnessRow, actionsOf } = await mountClosedFixture();
      try {
        assert.equal(witnessRow().querySelector('.v2-sess-title').textContent, 'Original Worker Label');
        actionsOf(witnessRow())[0].onclick({ stopPropagation() {} });
        let renameForm = witnessRow().querySelector('.v2-row-rename');
        assert.ok(renameForm, 'Rename inline form must open on closed row');
        renameForm.querySelector('input').value = 'Renamed Closed Witness';
        await renameForm.onsubmit({ preventDefault() {}, stopPropagation() {} });
        await flush();
        assert.equal(witnessRow().querySelector('.v2-sess-title').textContent, 'Renamed Closed Witness');
        assert.equal(actionsOf(witnessRow())[0].classList.contains('active'), true);
        assert.match(witnessRow().title, /Renamed Closed Witness[\s\S]*Raw: Original Worker Label/);
        await h.ctrl.refresh(true);
        await flush();
        assert.equal(witnessRow().querySelector('.v2-sess-title').textContent, 'Renamed Closed Witness');

        actionsOf(witnessRow())[0].onclick({ stopPropagation() {} });
        renameForm = witnessRow().querySelector('.v2-row-rename');
        renameForm.querySelector('input').value = '';
        await renameForm.onsubmit({ preventDefault() {}, stopPropagation() {} });
        await flush();
        assert.equal(backend.bySid.has(witnessSid), false);
        assert.equal(witnessRow().querySelector('.v2-sess-title').textContent, 'Original Worker Label');
        assert.equal(actionsOf(witnessRow())[0].classList.contains('active'), false);
        assert.equal(getClosedReads(), 1, 'Name operations must never refetch closed history');
      } finally {
        h.ctrl.destroy();
      }
    });

    await t.test('tag set adopts in row and open popover, survives poll, and second press sends inverse clear', async () => {
      const { h, backend, getClosedReads, witnessRow, actionsOf } = await mountClosedFixture();
      try {
        actionsOf(witnessRow())[3].onclick({ stopPropagation() {} });
        const firstTagBtn = () => h.doc.body.querySelectorAll('.v2-tag-pop-row')[0];
        assert.equal(firstTagBtn().querySelector('.v2-tag-pop-check').textContent, '');
        await firstTagBtn().onclick({ stopPropagation() {} });
        await flush();
        assert.equal(firstTagBtn().querySelector('.v2-tag-pop-check').textContent, '✓', 'Open tag popover must show checkmark immediately');
        assert.equal(actionsOf(witnessRow())[3].classList.contains('active'), true);
        assert.match(witnessRow().querySelector('.v2-tags-inline').allText(), /\burgent\b/);

        await h.ctrl.refresh(true);
        await flush();
        assert.equal(firstTagBtn().querySelector('.v2-tag-pop-check').textContent, '✓', 'Tag membership must survive open-only poll');
        assert.match(witnessRow().querySelector('.v2-tags-inline').allText(), /\burgent\b/);

        await firstTagBtn().onclick({ stopPropagation() {} });
        await flush();
        assert.equal(backend.bySid.has(witnessSid), false, 'Cleared sole tag omits session from marks.sessions');
        assert.equal(firstTagBtn().querySelector('.v2-tag-pop-check').textContent, '', 'Inverse tag clear must clear popover checkmark');
        assert.equal(actionsOf(witnessRow())[3].classList.contains('active'), false);
        assert.equal(witnessRow().querySelector('.v2-tags-inline'), null);
        await h.ctrl.refresh(true);
        await flush();
        assert.equal(firstTagBtn().querySelector('.v2-tag-pop-check').textContent, '');
        assert.equal(witnessRow().querySelector('.v2-tags-inline'), null);

        const tagActions = backend.posts.filter(p => p.kind === 'tag').map(p => p.action);
        assert.deepEqual(tagActions, ['set', 'clear'], 'Second press on assigned tag must send clear, not set');
        assert.equal(getClosedReads(), 1, 'Tag operations must never refetch closed history');
      } finally {
        h.ctrl.destroy();
      }
    });

    await t.test('external session_marks readback and late in-flight open-only poll preserve adopted closed-row marks', async () => {
      let releaseDelayedPoll = null;
      let delayNextPoll = false;
      const { h, getClosedReads, witnessRow, actionsOf } = await mountClosedFixture({
        holdProgramsPoll(makePayload) {
          if (!delayNextPoll) return makePayload();
          delayNextPoll = false;
          return new Promise(resolve => {
            releaseDelayedPoll = () => resolve(makePayload());
          });
        },
      });
      try {
        // Start an open-only poll that stays in flight across the closed-row mark write.
        delayNextPoll = true;
        const inFlightPoll = h.ctrl.refresh(true);
        await flush();
        assert.equal(typeof releaseDelayedPoll, 'function', 'Delayed open-only poll must be in flight');

        // Acknowledge star while that older open-only poll is still pending.
        await actionsOf(witnessRow())[1].onclick({ stopPropagation() {} });
        await flush();
        assert.equal(actionsOf(witnessRow())[1].textContent, '★', 'Star adopts while open-only poll is in flight');

        // Let the older open-only poll finish afterward; it must NOT clobber the adopted closed row.
        releaseDelayedPoll();
        await inFlightPoll;
        await flush();
        assert.equal(actionsOf(witnessRow())[1].textContent, '★', 'Late open-only poll must preserve adopted closed marks');

        // External single-session marks readback also updates the loaded closed row and open popover.
        actionsOf(witnessRow())[3].onclick({ stopPropagation() {} });
        await h.marksClient.fetchSessionMarks(witnessSid);
        await flush();
        assert.equal(witnessRow().querySelector('.v2-sess-title').textContent, 'External Session Name');
        assert.equal(actionsOf(witnessRow())[1].textContent, '★');
        assert.equal(actionsOf(witnessRow())[2].classList.contains('active'), true);
        assert.match(witnessRow().querySelector('.v2-tags-inline').allText(), /\burgent\b/);
        assert.equal(h.doc.body.querySelectorAll('.v2-tag-pop-row')[0].querySelector('.v2-tag-pop-check').textContent, '✓');
        assert.equal(getClosedReads(), 1, 'No extra closed-history query across poll race or session_marks');
      } finally {
        h.ctrl.destroy();
      }
    });
  });

  test(`W1 (${mode}): open-row marks remain unchanged and closed-row write or snapshot errors fail visibly without guessing state`, async () => {
    const nowSec = Math.floor(Date.now() / 1000);
    const openSid = 'ses_oc_act_1';
    const closedSid = 'ses_closed_err';
    const backend = createAuthoritativeMarksBackend({
      [openSid]: { starred: false, pinned: false, name: 'Builder One', tags: [] },
    });
    let closedReads = 0;
    let markFailureMode = null;

    const makePrograms = () => {
      const payload = sampleProgramsPayload();
      payload.tag_defs = backend.defs.map(d => ({ ...d }));
      const openSess = payload.programs[0].sessions.find(s => s.id === openSid);
      const m = backend.cloneEntry(openSid);
      openSess.marks = m;
      openSess.display_name = m.name || openSess.title || openSess.id;
      return payload;
    };

    const h = buildHarness({
      mode,
      programsPayload: makePrograms,
      sessionsHandler(parsed) {
        const scope = parsed.searchParams.get('scope');
        const openRows = makePrograms().programs[0].sessions;
        if (scope === 'open') {
          return {
            ok: true,
            status: 200,
            json: async () => ({
              ok: true,
              program: '[ap:ACT100]',
              scope: 'open',
              count: openRows.length,
              limit: 300,
              has_more: false,
              next_cursor: null,
              sessions: openRows,
            }),
          };
        }
        closedReads += 1;
        const closedRowObj = {
          id: closedSid,
          runtime: 'opencode',
          role: 'worker',
          row: 'IMPL.primary',
          state: 'closed',
          label: 'Closed Error Witness',
          title: 'Closed Error Witness',
          started_at: nowSec - 5000,
          started_ms: (nowSec - 5000) * 1000,
          live_state: 'stopped',
          last_activity_at: nowSec - 4000,
          display_name: 'Closed Error Witness',
          marks: backend.cloneEntry(closedSid),
        };
        const combined = [...openRows, closedRowObj];
        return {
          ok: true,
          status: 200,
          json: async () => ({
            ok: true,
            program: '[ap:ACT100]',
            scope: 'all',
            count: combined.length,
            open_count: openRows.length,
            closed_count: 1,
            limit: 300,
            has_more: false,
            open_capped: false,
            closed_capped: false,
            closed_not_loaded: false,
            next_cursor: null,
            sessions: combined,
          }),
        };
      },
      markHandler(body) {
        if (markFailureMode === 'dan_door_403') {
          return { ok: false, status: 403, json: async () => ({ ok: false, error: 'dan_door_required' }) };
        }
        if (markFailureMode === 'server_500') {
          return { ok: false, status: 500, json: async () => ({ ok: false, error: 'mark store busy' }) };
        }
        if (markFailureMode === 'snapshot_error') {
          return {
            ok: true,
            status: 200,
            json: async () => ({
              ok: true,
              subject: body.subject,
              kind: body.kind,
              active: true,
              scope: 'global',
              snapshot_error: { code: 503, status: 'StoreError', error: 'readback failed' },
            }),
          };
        }
        return backend.handlePost(body);
      },
    });

    await flush();
    await flush();
    h.ctrl.openProgram('[ap:ACT100]');
    h.host.querySelector('.v2-load-closed-btn').onclick({ stopPropagation() {} });
    await flush();
    await flush();
    assert.equal(closedReads, 1);

    const openRow = () => h.host
      .querySelector('.v2-program-sessions-list')
      .querySelectorAll('.v2-sess-row')
      .find(r => r.dataset.sid === openSid);
    const closedRow = () => h.host
      .querySelector('.v2-program-sessions-list')
      .querySelectorAll('.v2-sess-row')
      .find(r => r.dataset.sid === closedSid);
    const actionsOf = row => row.querySelector('.v2-sess-actions').children;
    const statusText = () => h.host.querySelector('.v2-programs-status').textContent;

    // 1. Open-row star, pin, rename, and tag still work cleanly through pollPrograms without affecting closed rows or refetching closed history.
    assert.equal(actionsOf(openRow())[1].textContent, '☆');
    await actionsOf(openRow())[1].onclick({ stopPropagation() {} });
    await flush();
    await flush();
    assert.equal(actionsOf(openRow())[1].textContent, '★');
    await actionsOf(openRow())[2].onclick({ stopPropagation() {} });
    await flush();
    await flush();
    assert.equal(actionsOf(openRow())[2].classList.contains('active'), true);

    actionsOf(openRow())[0].onclick({ stopPropagation() {} });
    const openRenameForm = openRow().querySelector('.v2-row-rename');
    openRenameForm.querySelector('input').value = 'Builder One Renamed';
    await openRenameForm.onsubmit({ preventDefault() {}, stopPropagation() {} });
    await flush();
    await flush();
    assert.equal(openRow().querySelector('.v2-sess-title').textContent, 'Builder One Renamed');

    actionsOf(openRow())[3].onclick({ stopPropagation() {} });
    await h.doc.body.querySelector('.v2-tag-pop-row').onclick({ stopPropagation() {} });
    await flush();
    await flush();
    assert.match(openRow().querySelector('.v2-tags-inline').allText(), /\burgent\b/);
    h.marksClient.closeTagPopover();

    assert.equal(actionsOf(closedRow())[1].textContent, '☆', 'Open-row marks must not leak onto closed rows');
    assert.equal(closedReads, 1);

    // 2. HTTP 403 dan_door_required on closed row: visible status error, zero mutated marks.
    markFailureMode = 'dan_door_403';
    await actionsOf(closedRow())[1].onclick({ stopPropagation() {} });
    await flush();
    assert.match(statusText(), /requires a Dan door/i);
    assert.equal(actionsOf(closedRow())[1].textContent, '☆');

    await actionsOf(closedRow())[2].onclick({ stopPropagation() {} });
    await flush();
    assert.match(statusText(), /requires a Dan door/i);
    assert.equal(actionsOf(closedRow())[2].classList.contains('active'), false);

    actionsOf(closedRow())[3].onclick({ stopPropagation() {} });
    const tagBtn = h.doc.body.querySelector('.v2-tag-pop-row');
    await tagBtn.onclick({ stopPropagation() {} });
    await flush();
    assert.match(statusText(), /requires a Dan door/i);
    assert.equal(h.doc.body.querySelector('.v2-tag-pop-check').textContent, '');
    assert.equal(closedRow().querySelector('.v2-tags-inline'), null);

    // 3. HTTP 500 on rename: visible status error, display name unchanged.
    markFailureMode = 'server_500';
    actionsOf(closedRow())[0].onclick({ stopPropagation() {} });
    const form = closedRow().querySelector('.v2-row-rename');
    form.querySelector('input').value = 'Should Not Apply';
    await form.onsubmit({ preventDefault() {}, stopPropagation() {} });
    await flush();
    assert.match(statusText(), /mark store busy/i);
    assert.equal(closedRow().querySelector('.v2-sess-title').textContent, 'Closed Error Witness');

    // 4. Missing authoritative marks snapshot (snapshot_error): never infer starred=true from active:true.
    markFailureMode = 'snapshot_error';
    await actionsOf(closedRow())[1].onclick({ stopPropagation() {} });
    await flush();
    await flush();
    assert.equal(actionsOf(closedRow())[1].textContent, '☆', 'Must not infer mark state when authoritative marks snapshot is absent');

    assert.equal(closedReads, 1, 'Error paths must never trigger extra closed-history queries');
    h.ctrl.destroy();
  });
}

// EVMFOY rev 2: every seat line shows Room's own `shows` word for running / idle /
// prompt open / no prompt open, otherwise no turn word; a covering stop's time stays
// (neutral `recorded` prefix, `Last recorded (stopped_at)` tooltip) but never the word
// `stopped`; program spans keep the time with no `(stopped)` parenthetical.
function showsCase(nowSec, id, name, shows, extra = {}) {
  const sess = {
    id,
    runtime: 'opencode',
    role: 'worker',
    row: 'IMPL.primary',
    state: 'open',
    model: null,
    requested_model: 'openai/gpt-6.1-sol',
    effort: 'xhigh',
    started_at: nowSec - 900,
    started_ms: (nowSec - 900) * 1000,
    stopped_at: nowSec - 180,
    last_recorded_at: nowSec - 180,
    last_recorded_ms: (nowSec - 180) * 1000,
    last_recorded_basis: 'stopped_at',
    live_state: 'running',
    display_name: name,
    turn: shows,
    turn_live: shows === 'running' ? true : (typeof shows === 'string' ? false : null),
    marks: { starred: false, pinned: false, name, tags: [] },
    ...extra,
  };
  if (shows !== undefined) sess.shows = shows;
  return sess;
}

function showsPayload() {
  const nowSec = Math.floor(Date.now() / 1000);
  const sessions = [
    showsCase(nowSec, 'ses_sh_running', 'Shows Running', 'running'),
    showsCase(nowSec, 'ses_sh_idle', 'Shows Idle', 'idle'),
    showsCase(nowSec, 'agy_sh_prompt', 'Shows Prompt', 'prompt open', {
      runtime: 'antigravity', model: 'antigravity/gemini-4-neon', requested_model: 'antigravity/gemini-4-neon',
      effort: 'high', stopped_at: null, context_at: nowSec - 240,
      last_recorded_at: nowSec - 240, last_recorded_ms: (nowSec - 240) * 1000, last_recorded_basis: 'context_at',
    }),
    showsCase(nowSec, 'agy_sh_noprompt', 'Shows No Prompt', 'no prompt open', {
      runtime: 'antigravity', model: 'antigravity/gemini-4-neon', requested_model: 'antigravity/gemini-4-neon', effort: 'high',
    }),
    showsCase(nowSec, 'ses_sh_notknown', 'Shows Not Known', 'not known'),
    showsCase(nowSec, 'cc_sh_waitreq', 'Shows Wait Req', 'waiting (requires action)', { runtime: 'claude' }),
    showsCase(nowSec, 'ses_sh_waiton', 'Shows Wait On', 'waiting on x'),
    showsCase(nowSec, 'cc_sh_gone', 'Shows Gone', 'gone', { runtime: 'claude' }),
    showsCase(nowSec, 'ses_sh_missing', 'Shows Missing', undefined),
    showsCase(nowSec, 'ses_sh_null', 'Shows Null', null),
    showsCase(nowSec, 'ses_sh_case', 'Shows Wrong Case', 'Running'),
  ];
  const prog = (handle, name, basis, extra = {}) => ({
    handle,
    name,
    status: 'RUNNING',
    lifecycle: 'open',
    started_at: nowSec - 7200,
    first_recorded_at: nowSec - 7200,
    first_recorded_ms: (nowSec - 7200) * 1000,
    first_recorded_basis: 'program_birth',
    last_recorded_at: nowSec - 180,
    last_recorded_ms: (nowSec - 180) * 1000,
    last_recorded_basis: basis,
    open_count: 0,
    session_count: 0,
    active_sessions: [],
    marks: { starred: false, pinned: false, bookmarked: false, keep: false, tags: [] },
    time_spark: { available: false, buckets: [] },
    token_spark: { available: false, buckets: [] },
    sessions: [],
    seat_cards: [],
    seat_count: 0,
    ...extra,
  });
  return {
    ok: true,
    rev: 200,
    tag_defs: [],
    capabilities: { card: false, program_cards: true, reports: false, owed: false, program_sessions: true },
    programs: [
      prog('[ap:SHW100]', 'Shows Program', 'stopped_at', {
        open_count: sessions.length,
        session_count: sessions.length,
        active_sessions: sessions.map(s => s.id),
        sessions,
        seat_cards: sessions.map(s => ({ ...s })),
        seat_count: sessions.length,
      }),
      prog('[ap:SHW200]', 'Session Stop Program', 'open_session_stop'),
    ],
    recent: [],
  };
}

const TURN_WORDS = /\b(running|idle|prompt open|no prompt open|not known|unknown|waiting|gone|stopped|covered)\b/i;

for (const mode of ['desktop', 'phone']) {
  test(`EVMFOY (${mode}): seat lines show Room's shows word or nothing; stopped_at keeps its time, never the word stopped; spans drop (stopped)`, async () => {
    const nowSec = Math.floor(Date.now() / 1000);
    const payload = showsPayload();
    const h = buildHarness({
      mode,
      programsPayload: payload,
      sessionsHandler(parsed) {
        const scope = parsed.searchParams.get('scope');
        const openRows = payload.programs[0].sessions;
        if (scope === 'open') {
          return {
            ok: true, status: 200,
            json: async () => ({
              ok: true, program: '[ap:SHW100]', scope: 'open', count: openRows.length,
              limit: 300, has_more: false, next_cursor: null, sessions: openRows,
            }),
          };
        }
        const closedRowObj = {
          id: 'ses_sh_closed', runtime: 'opencode', role: 'worker', row: 'AUDIT_IMPL.findings',
          state: 'closed', model: null, requested_model: 'openai/gpt-6.1-sol', effort: 'high',
          started_at: nowSec - 5000, started_ms: (nowSec - 5000) * 1000,
          live_state: 'stopped', last_activity_at: nowSec - 4000, last_recorded_at: nowSec - 4000,
          last_recorded_ms: (nowSec - 4000) * 1000, last_recorded_basis: 'last_activity_at',
          shows: null, turn: null, turn_live: null,
          display_name: 'Closed Shows', marks: { starred: false, pinned: false, name: 'Closed Shows', tags: [] },
        };
        const combined = [...openRows, closedRowObj];
        return {
          ok: true, status: 200,
          json: async () => ({
            ok: true, program: '[ap:SHW100]', scope: 'all', count: combined.length,
            open_count: openRows.length, closed_count: 1, limit: 300,
            has_more: false, open_capped: false, closed_capped: false, closed_not_loaded: false,
            next_cursor: null, sessions: combined,
          }),
        };
      },
    });
    await flush();
    await flush();

    const cards = h.host.querySelectorAll('.v2-prog-card');
    const card = cards.find(c => c.dataset.handle === '[ap:SHW100]');
    const stopCard = cards.find(c => c.dataset.handle === '[ap:SHW200]');
    assert.ok(card && stopCard);

    // Line 1: program-card seat lines.
    const cardLine = name => {
      const srow = card.querySelectorAll('.v2-seat-line').find(r => r.querySelector('.v2-seat-name').textContent === name);
      assert.ok(srow, 'card seat line for ' + name);
      return { text: srow.querySelector('.v2-seat-meta').textContent, tip: srow.title };
    };

    // Line 2: hover / touch-hold program card seat lines.
    if (mode === 'phone') {
      card.querySelector('.v2-prog-card-info-btn').onclick({ stopPropagation() {} });
    } else {
      card.dispatchEvent({ type: 'pointerenter', pointerType: 'mouse' });
      const hoverTimer = [...h.timers].reverse().find(t => !t.cleared && t.ms === 220);
      assert.ok(hoverTimer, 'hover timer armed');
      hoverTimer.fn();
    }
    await flush();
    const hoverCard = h.doc.body.querySelector('.v2-prog-hover-card');
    assert.ok(hoverCard, 'program hover card rendered');
    const hoverLines = new Map();
    for (const item of hoverCard.querySelectorAll('.v2-card-seat-item')) {
      const meta = item.children[item.children.length - 1];
      hoverLines.set(item.querySelector('.v2-card-seat-name').textContent, { text: meta.textContent, tip: meta.title });
    }
    const hoverLine = name => {
      assert.ok(hoverLines.has(name), 'hover seat line for ' + name);
      return hoverLines.get(name);
    };

    // Line 3: program detail session rows (buildSessionRow).
    card.onclick();
    await flush();
    const rowLine = id => {
      const row = h.host.querySelectorAll('.v2-sess-row').find(r => r.dataset.sid === id);
      assert.ok(row, 'session row for ' + id);
      const span = row.querySelector('.v2-sess-sub').querySelector('span');
      return { text: span.textContent, tip: span.title };
    };

    const lines = (id, name) => [
      ['card', cardLine(name)],
      ['hover', hoverLine(name)],
      ['row', rowLine(id)],
    ];

    // Words Room shows are printed verbatim, immediately before the time clause.
    const shown = [
      ['ses_sh_running', 'Shows Running', 'running'],
      ['ses_sh_idle', 'Shows Idle', 'idle'],
      ['agy_sh_noprompt', 'Shows No Prompt', 'no prompt open'],
    ];
    for (const [id, name, word] of shown) {
      for (const [where, line] of lines(id, name)) {
        const ctx = `${mode}/${where}/${name}: ${line.text}`;
        assert.ok(line.text.endsWith(` · ${word} · started 15m · recorded 3m`), ctx);
        const rest = line.text.slice(0, -` · ${word} · started 15m · recorded 3m`.length);
        assert.doesNotMatch(rest, TURN_WORDS, ctx);
        assert.doesNotMatch(line.text, /\bstopped\b/, ctx);
        assert.match(line.tip, /Last recorded \(stopped_at\): /, ctx);
      }
    }
    for (const [where, line] of lines('agy_sh_noprompt', 'Shows No Prompt')) {
      assert.doesNotMatch(line.text.replace('no prompt open', ''), /\bidle\b/, `${mode}/${where}`);
    }

    // Neon prompt open stays Room's words with turn_live false; context_at keeps its ctx clause.
    for (const [where, line] of lines('agy_sh_prompt', 'Shows Prompt')) {
      const ctx = `${mode}/${where}/prompt: ${line.text}`;
      assert.ok(line.text.endsWith(' · prompt open · started 15m · ctx 4m'), ctx);
      assert.doesNotMatch(line.text, /\b(running|idle|stopped)\b/, ctx);
      assert.match(line.tip, /Last recorded \(context_at\): /, ctx);
    }

    // Unknown, waiting, gone, missing, null and off-case shows: no turn word, time kept.
    const silent = [
      ['ses_sh_notknown', 'Shows Not Known'],
      ['cc_sh_waitreq', 'Shows Wait Req'],
      ['ses_sh_waiton', 'Shows Wait On'],
      ['cc_sh_gone', 'Shows Gone'],
      ['ses_sh_missing', 'Shows Missing'],
      ['ses_sh_null', 'Shows Null'],
      ['ses_sh_case', 'Shows Wrong Case'],
    ];
    for (const [id, name] of silent) {
      for (const [where, line] of lines(id, name)) {
        const ctx = `${mode}/${where}/${name}: ${line.text}`;
        assert.ok(line.text.endsWith(' · xhigh · started 15m · recorded 3m') || line.text.endsWith(' · started 15m · recorded 3m'), ctx);
        assert.doesNotMatch(line.text, TURN_WORDS, ctx);
        assert.match(line.tip, /Last recorded \(stopped_at\): /, ctx);
      }
    }

    // Seat-line dataset and open dot unchanged: still driven by turn_live / state only.
    const runningSeat = card.querySelectorAll('.v2-seat-line').find(r => r.dataset.sid === 'ses_sh_running');
    const promptSeat = card.querySelectorAll('.v2-seat-line').find(r => r.dataset.sid === 'agy_sh_prompt');
    assert.equal(runningSeat.dataset.turnLive, 'true');
    assert.equal(promptSeat.dataset.turnLive, 'false');

    // Program span, default branch: time kept, no (stopped) / (stopped_at); session stop preserved.
    const cardTimes = card.querySelector('.v2-prog-times');
    assert.match(cardTimes.textContent, /Last 3m$/);
    assert.doesNotMatch(cardTimes.textContent, /\(stopped|stopped_at/);
    assert.match(cardTimes.title, /Last recorded \(stopped_at\): /);
    const detailTimes = h.host.querySelector('.v2-detail-times');
    assert.match(detailTimes.textContent, /Last 3m$/);
    assert.doesNotMatch(detailTimes.textContent, /\(stopped/);
    assert.match(stopCard.querySelector('.v2-prog-times').textContent, /Last 3m \(session stop\)$/);

    // Program span, closed-loaded branch: newest basis is an open session's stopped_at.
    h.host.querySelector('.v2-load-closed-btn').onclick({ stopPropagation() {} });
    await flush();
    await flush();
    await flush();
    const loadedTimes = h.host.querySelector('.v2-detail-times');
    assert.match(loadedTimes.textContent, /Last recorded: [^()]+$/);
    assert.doesNotMatch(loadedTimes.textContent, /\(stopped|stopped_at/);
    assert.match(loadedTimes.title, /Last recorded \(stopped_at\): /);

    // A stopped row whose projection carries no shows gets no turn word; its activity basis label stays (§2.1 / §2.2).
    const closedRow = h.host.querySelector('.v2-program-sessions-list').querySelectorAll('.v2-sess-row').find(r => r.dataset.sid === 'ses_sh_closed');
    const closedText = closedRow.querySelector('.v2-sess-sub').querySelector('span').textContent;
    assert.match(closedText, /· high · started 1h · activity 1h$/);
    assert.doesNotMatch(closedText, /\b(running|idle|stopped|prompt open)\b/);

    h.ctrl.destroy();
  });
}
