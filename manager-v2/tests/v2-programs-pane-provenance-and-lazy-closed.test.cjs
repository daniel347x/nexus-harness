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

function buildHarness({ mode = 'desktop', programsPayload, sessionsHandler }) {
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

  const doFetch = async (urlStr) => {
    fetches.push(urlStr);
    const parsed = new URL(urlStr, 'http://127.0.0.1:9911');
    if (parsed.pathname === '/api/v2/programs') {
      return { ok: true, status: 200, json: async () => programsPayload };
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
    setInterval: () => 1, clearInterval: () => {},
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
  const marksClient = sandbox.opcV2Marks.createMarksClient({ doc, fetchFn: doFetch });
  const ctrl = sandbox.opcV2Programs.mountV2Programs(host, { marksClient, mode, pollMs: 60000 });
  return { doc, host, ctrl, timers, fetches };
}

function sampleProgramsPayload() {
  const nowSec = Math.floor(Date.now() / 1000);
  return {
    ok: true,
    rev: 100,
    tag_defs: [{ tag_id: 't1', label: 'urgent', color: '#f00' }],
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
            close_requested_at: null,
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
            close_requested_at: null,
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

for (const mode of ['desktop', 'phone']) {
  test(`Programs pane (${mode}): unambiguous open counts, provenance chips, zero eager closed scan, complete 2-page lazy load & errors`, async () => {
    const nowSec = Math.floor(Date.now() / 1000);
    let sessionCallMode = 'two-page';
    const sessionCalls = [];

    const h = buildHarness({
      mode,
      programsPayload: sampleProgramsPayload(),
      sessionsHandler(parsed) {
        const cursor = parsed.searchParams.get('cursor');
        sessionCalls.push(parsed.pathname + parsed.search);
        if (sessionCallMode === 'error-503') {
          return { ok: false, status: 503, json: async () => ({ ok: false, error: 'Room unavailable' }) };
        }
        if (sessionCallMode === 'repeat-cursor') {
          return {
            ok: true, status: 200,
            json: async () => ({
              ok: true, program: '[ap:ACT100]', scope: 'closed', count: 1,
              has_more: true, next_cursor: 'cur-stuck',
              sessions: [{
                id: 'ses_c_stuck', runtime: 'opencode', role: 'worker', row: 'IMPL.primary',
                state: 'closed', close_requested_at: nowSec - 500, started_at: nowSec - 800, started_ms: (nowSec - 800) * 1000,
                display_name: 'Stuck', marks: { starred: false, pinned: false, name: null, tags: [] },
              }],
            }),
          };
        }
        if (sessionCallMode === 'empty') {
          return {
            ok: true, status: 200,
            json: async () => ({ ok: true, program: '[ap:PRE000]', scope: 'closed', count: 0, has_more: false, next_cursor: null, sessions: [] }),
          };
        }
        if (!cursor) {
          return {
            ok: true, status: 200,
            json: async () => ({
              ok: true, program: '[ap:ACT100]', scope: 'closed', count: 1,
              has_more: true, next_cursor: 'cur-p2',
              sessions: [{
                id: 'ses_closed_1', runtime: 'opencode', role: 'worker', row: 'AUDIT_IMPL.findings',
                state: 'closed', model: null, requested_model: 'openai/gpt-6.1-sol', effort: 'high',
                started_at: nowSec - 5000, started_ms: (nowSec - 5000) * 1000,
                close_requested_at: nowSec - 4000, last_recorded_at: nowSec - 4000,
                last_recorded_ms: (nowSec - 4000) * 1000, last_recorded_basis: 'close_requested_at',
                display_name: 'Closed Auditor',
                marks: { starred: false, pinned: false, name: 'Closed Auditor', tags: ['t1'] },
              }],
            }),
          };
        }
        return {
          ok: true, status: 200,
          json: async () => ({
            ok: true, program: '[ap:ACT100]', scope: 'closed', count: 1,
            has_more: false, next_cursor: null,
            sessions: [{
              id: 'cc_closed_2', runtime: 'claude', role: 'worker', row: 'SPEC_AUTHOR.write',
              state: 'closed', model: 'anthropic/claude-opus-5-5', requested_model: 'anthropic/claude-opus-5-5', effort: 'xhigh',
              started_at: nowSec - 6000, started_ms: (nowSec - 6000) * 1000,
              close_requested_at: nowSec - 5200, last_recorded_at: nowSec - 5200,
              last_recorded_ms: (nowSec - 5200) * 1000, last_recorded_basis: 'close_requested_at',
              display_name: 'Closed Author',
              marks: { starred: false, pinned: false, name: 'Closed Author', tags: [] },
            }],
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

    // 3. Zero eager closed-session fetch on pollPrograms OR openProgramDetail!
    assert.equal(sessionCalls.length, 0);
    actCard.onclick();
    await flush();
    assert.equal(sessionCalls.length, 0, 'Opening program detail must NOT auto-fetch closed sessions');

    // Detail header says '2 open' (NOT '0 sessions' or '2 active · 2 sessions').
    const detailHeader = h.host.querySelector('.v2-detail-header');
    assert.match(detailHeader.allText(), /\b2 open\b/);
    assert.doesNotMatch(detailHeader.allText(), /\b2 active\b/);

    // 4. Explicit tap on Load closed sessions drains both pages completely.
    const loadBtn = h.host.querySelector('.v2-load-closed-btn');
    assert.ok(loadBtn, 'Detail view must have Load closed sessions button');
    loadBtn.onclick({ stopPropagation() {} });
    await flush();
    await flush();
    await flush();

    assert.equal(sessionCalls.length, 2, 'Two-page pagination must drain all pages');
    assert.match(sessionCalls[0], /scope=closed&limit=500/);
    assert.match(sessionCalls[1], /cursor=cur-p2/);
    assert.match(detailHeader.allText(), /2 open · 2 closed/);

    const closedListEl = h.host.querySelector('.v2-closed-sessions-list');
    assert.ok(closedListEl, 'closed sessions list must be rendered');
    const closedRows = closedListEl.querySelectorAll('.v2-sess-row');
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
    assert.equal(sessionCalls.length, 2, 'pollPrograms must NEVER auto-refetch closed sessions');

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

    // 6. Repeated cursor transitions to visible error (never infinite loop / silent truncation).
    sessionCallMode = 'repeat-cursor';
    const retryBtn = h.host.querySelector('.v2-closed-retry-btn');
    assert.ok(retryBtn, 'Error banner must provide Retry button');
    retryBtn.onclick({ stopPropagation() {} });
    await flush();
    await flush();
    await flush();
    const repeatErr = h.host.querySelector('.v2-closed-error');
    assert.ok(repeatErr, 'Repeated cursor must show visible error');
    assert.match(repeatErr.allText(), /cursor/i);

    // 7. Pre-cutover program empty closed load shows honest empty state + History boundary note.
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
