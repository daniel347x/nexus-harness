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

function makeSess(id, extra = {}) {
  const nowSec = Math.floor(Date.now() / 1000);
  const closed = extra.live_state === 'stopped' || extra.state === 'closed';
  return {
    id,
    runtime: 'opencode',
    role: 'worker',
    row: 'IMPL.primary',
    parent: null,
    parent_id: null,
    state: closed ? 'closed' : 'open',
    live_state: closed ? 'stopped' : 'running',
    started_at: nowSec - 3000,
    started_ms: (nowSec - 3000) * 1000,
    last_activity_at: nowSec - 60,
    last_recorded_at: nowSec - 60,
    last_recorded_ms: (nowSec - 60) * 1000,
    last_recorded_basis: 'last_activity_at',
    display_name: extra.display_name || id,
    marks: { starred: false, pinned: false, name: null, tags: [] },
    ...extra,
  };
}

function makeProgramsPayload(nowSec = Math.floor(Date.now() / 1000)) {
  const cond = makeSess('ses_cond', {
    role: 'conductor',
    row: 'CONDUCTOR',
    parent: 'cc-ext-mgr-0001',
    parent_id: 'cc-ext-mgr-0001',
    display_name: 'Conductor',
    last_activity_at: nowSec - 10,
  });
  const child = makeSess('agy-child-1', {
    runtime: 'antigravity',
    parent: 'ses_cond',
    parent_id: 'ses_cond',
    display_name: 'Worker Child',
    last_activity_at: nowSec - 20,
  });
  return {
    ok: true,
    view: '24h',
    rev: 1,
    tag_defs: [],
    capabilities: { card: true, program_cards: true, reports: true, owed: true, program_sessions: true },
    programs: [
      {
        handle: '[ap:TRE100]',
        name: 'Tree Program One',
        status: 'running',
        lifecycle: 'open',
        has_running_sessions: true,
        open_count: 2,
        session_count: 2,
        sessions: [cond, child],
        seat_cards: [cond],
        seat_count: 2,
        marks: { starred: false, pinned: false, bookmarked: false, keep: false, tags: [] },
        time_spark: { available: false, buckets: [] },
        token_spark: { available: false, buckets: [] },
      },
      {
        handle: '[ap:TRE200]',
        name: 'Tree Program Two',
        status: 'running',
        lifecycle: 'open',
        has_running_sessions: true,
        open_count: 1,
        session_count: 1,
        sessions: [makeSess('ses_p2_root', { display_name: 'P2 Root' })],
        seat_cards: [makeSess('ses_p2_root', { display_name: 'P2 Root' })],
        seat_count: 1,
        marks: { starred: false, pinned: false, bookmarked: false, keep: false, tags: [] },
        time_spark: { available: false, buckets: [] },
        token_spark: { available: false, buckets: [] },
      },
    ],
    recent: [],
    recent_seats: [],
  };
}

function buildHarness({ mode = 'desktop', programsPayload, sessionsHandler, visible = true }) {
  const doc = {
    hidden: false,
    body: null,
    defaultView: null,
    listeners: new Map(),
    createElement(tag) { return new FakeNode(tag, doc); },
    createDocumentFragment() { return new FakeNode('#FRAGMENT', doc); },
    addEventListener(t, fn) { if (!this.listeners.has(t)) this.listeners.set(t, new Set()); this.listeners.get(t).add(fn); },
    removeEventListener(t, fn) { this.listeners.get(t)?.delete(fn); },
    dispatchEvent(ev) {
      for (const fn of [...(this.listeners.get(ev.type) || [])]) fn(ev);
      return true;
    },
  };
  doc.body = new FakeNode('BODY', doc);
  const timers = [];
  const fetches = [];

  const doFetch = async (urlStr) => {
    fetches.push(urlStr);
    const parsed = new URL(urlStr, 'http://127.0.0.1:9911');
    if (parsed.pathname === '/api/v2/programs') {
      const payload = typeof programsPayload === 'function' ? programsPayload(parsed) : programsPayload;
      return { ok: true, status: 200, json: async () => payload };
    }
    if (parsed.pathname.endsWith('/sessions') && sessionsHandler) {
      return sessionsHandler(parsed);
    }
    return { ok: false, status: 404, json: async () => ({ ok: false, error: 'unexpected ' + parsed.pathname }) };
  };

  const sandbox = {
    console, URL, URLSearchParams, Date, Math, JSON, Number, String, Boolean, Array, Object, Map, Set, Promise, Error, RegExp,
    encodeURIComponent, decodeURIComponent,
    document: doc,
    innerWidth: mode === 'phone' ? 390 : 1280,
    innerHeight: 900,
    setTimeout: (fn, ms) => {
      const rec = { id: timers.length + 1, fn, ms, cleared: false, interval: false, fired: false };
      timers.push(rec);
      return rec.id;
    },
    clearTimeout: (id) => { const rec = timers[id - 1]; if (rec) rec.cleared = true; },
    setInterval: (fn, ms) => {
      const rec = { id: timers.length + 1, fn, ms, cleared: false, interval: true, fired: false };
      timers.push(rec);
      return rec.id;
    },
    clearInterval: (id) => { const rec = timers[id - 1]; if (rec) rec.cleared = true; },
    addEventListener: () => {},
    removeEventListener: () => {},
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
  const ctrl = sandbox.opcV2Programs.mountV2Programs(host, { marksClient, mode, visible });
  return { doc, host, ctrl, marksClient, timers, fetches };
}

for (const mode of ['desktop', 'phone']) {
  test(`Leg 3 (${mode}): open forest on detail open (1 bounded read), outside-set parent as root fact, unified open+closed forest, and zero list fan-out`, async () => {
    const nowSec = Math.floor(Date.now() / 1000);
    const openResp = [
      makeSess('ses_cond', { role: 'conductor', parent: 'cc-ext-mgr-0001', display_name: 'Conductor', last_activity_at: nowSec - 10 }),
      makeSess('agy-child-1', { parent: 'ses_cond', display_name: 'Open Child', last_activity_at: nowSec - 20 }),
      makeSess('cc-orphan-open', { parent: 'ses_closed_parent', display_name: 'Open Of Closed Parent', last_activity_at: nowSec - 30 }),
    ];
    const combinedResp = [
      ...openResp,
      makeSess('ses_closed_parent', {
        live_state: 'stopped', state: 'closed', parent: 'ses_cond', display_name: 'Closed Middle Parent', last_activity_at: nowSec - 200,
      }),
      makeSess('ses_closed_root', {
        live_state: 'stopped', state: 'closed', parent: 'ses_missing_old_9999', display_name: 'Truncated Parent Root', last_activity_at: nowSec - 400,
      }),
    ];

    const h = buildHarness({
      mode,
      programsPayload: makeProgramsPayload(nowSec),
      sessionsHandler(parsed) {
        const scope = parsed.searchParams.get('scope');
        if (scope === 'open') {
          return {
            ok: true, status: 200,
            json: async () => ({
              ok: true, program: '[ap:TRE100]', scope: 'open', count: openResp.length,
              has_more: false, next_cursor: null, sessions: openResp,
            }),
          };
        }
        if (scope === 'all') {
          return {
            ok: true, status: 200,
            json: async () => ({
              ok: true, program: '[ap:TRE100]', scope: 'all',
              count: combinedResp.length, open_count: 3, closed_count: 2, limit: 300,
              has_more: false, open_capped: false, closed_capped: false, closed_not_loaded: false,
              next_cursor: null, sessions: combinedResp,
            }),
          };
        }
        return { ok: false, status: 400, json: async () => ({ ok: false, error: 'unexpected scope ' + scope }) };
      },
    });
    await flush();
    await flush();

    // Card preview uses top-level root from list payload with zero per-program queries.
    assert.deepEqual(h.fetches, ['/api/v2/programs?view=24h']);
    const card = h.host.querySelectorAll('.v2-prog-card').find(c => c.dataset.handle === '[ap:TRE100]');
    assert.equal(card.querySelectorAll('.v2-seat-line').length, 1);
    assert.equal(card.querySelector('.v2-seat-name').textContent, 'Conductor');
    assert.match(card.querySelector('.v2-seat-more').textContent, /\+1 more seat/);

    // 1. Open detail view -> makes ONE bounded scope=open read, builds open forest strictly from parent.
    card.onclick();
    await flush();
    await flush();

    const sessFetches = h.fetches.filter(u => u.includes('/sessions'));
    assert.equal(sessFetches.length, 1);
    assert.match(sessFetches[0], /\/api\/v2\/programs\/%5Bap%3ATRE100%5D\/sessions\?scope=open&limit=300&newest_first=1/);
    assert.equal(h.fetches.filter(u => u.startsWith('/api/v2/programs?')).length, 1, 'Opening detail must not refetch /api/v2/programs');

    const treeList = h.host.querySelector('.v2-program-sessions-list');
    // Top-level roots in open-only mode: ses_cond (external mgr parent) and cc-orphan-open (closed parent outside set).
    const topNodes = treeList.children.filter(c => c.classList.contains('v2-tree-node'));
    assert.deepEqual(topNodes.map(n => n.dataset.sid), ['ses_cond', 'cc-orphan-open']);

    // agy-child-1 is nested inside ses_cond's .v2-tree-children.
    const condChildren = topNodes[0].querySelector('.v2-tree-children');
    assert.ok(condChildren, 'Conductor root must have nested .v2-tree-children');
    assert.deepEqual(
      condChildren.children.filter(c => c.classList.contains('v2-tree-node')).map(n => n.dataset.sid),
      ['agy-child-1'],
    );
    // Outside-set parent appears as a plain fact on the root row (never fetched).
    assert.match(topNodes[1].allText(), /parent\s+ses_closed_p|ses_closed_parent/i);

    // Detail manual refresh (⟳) fetches ONLY that one program, NEVER /api/v2/programs.
    const detailRefreshBtn = h.host.querySelector('.v2-detail-nav').querySelectorAll('button').find(b => b.textContent === '⟳');
    detailRefreshBtn.onclick();
    await flush();
    await flush();
    assert.equal(h.fetches.filter(u => u.startsWith('/api/v2/programs?')).length, 1, 'Detail refresh must not poll /api/v2/programs');
    assert.equal(h.fetches.filter(u => u.includes('/sessions')).length, 2);

    // 2. Click "Load closed sessions" -> ONE bounded scope=all read renders ONE unified forest!
    const loadBtn = h.host.querySelector('.v2-load-closed-btn');
    assert.ok(loadBtn);
    loadBtn.onclick({ stopPropagation() {} });
    await flush();
    await flush();

    const allFetches = h.fetches.filter(u => u.includes('scope=all'));
    assert.equal(allFetches.length, 1);
    assert.match(allFetches[0], /scope=all&limit=300/);

    // In unified forest: cc-orphan-open now nests under ses_closed_parent, which nests under ses_cond!
    const combinedTop = treeList.children.filter(c => c.classList.contains('v2-tree-node'));
    assert.deepEqual(combinedTop.map(n => n.dataset.sid), ['ses_cond', 'ses_closed_root']);
    const condChildNodes = combinedTop[0].querySelector('.v2-tree-children').children.filter(c => c.classList.contains('v2-tree-node'));
    assert.deepEqual(condChildNodes.map(n => n.dataset.sid), ['agy-child-1', 'ses_closed_parent']);
    const closedParentChildNodes = condChildNodes[1].querySelector('.v2-tree-children').children.filter(c => c.classList.contains('v2-tree-node'));
    assert.deepEqual(closedParentChildNodes.map(n => n.dataset.sid), ['cc-orphan-open']);

    // Closed rows have .v2-sess-closed and omit ⏹; open child still has ⏹.
    const closedRowEl = condChildNodes[1].querySelector('.v2-sess-row');
    assert.equal(closedRowEl.classList.contains('v2-sess-closed'), true);
    assert.equal(closedRowEl.querySelector('.v2-session-close-btn'), null);
    const openGrandchildRow = closedParentChildNodes[0].querySelector('.v2-sess-row');
    assert.ok(openGrandchildRow.querySelector('.v2-session-close-btn'));

    h.ctrl.destroy();
  });
}

test('Leg 3 cap notices honestly distinguish closed_capped, open_capped + closed_not_loaded, exact-fill closed_not_loaded, and open-only cap', async () => {
  const scenarios = [
    {
      name: 'closed_capped',
      scope: 'all',
      resp: {
        ok: true, program: '[ap:TRE100]', scope: 'all', count: 300, open_count: 16, closed_count: 284, limit: 300,
        has_more: true, open_capped: false, closed_capped: true, closed_not_loaded: false, next_cursor: null,
        sessions: [makeSess('ses_o1'), makeSess('ses_c1', { live_state: 'stopped', state: 'closed' })],
      },
      mustMatch: [/16 open/, /284 newest closed/, /300-session bound/, /older closed sessions exist/i],
      mustNotMatch: [/globally most recent|most recent 300 sessions/i, /No closed sessions recorded/i],
    },
    {
      name: 'open_capped_and_closed_not_loaded',
      scope: 'all',
      resp: {
        ok: true, program: '[ap:TRE100]', scope: 'all', count: 300, open_count: 300, closed_count: 0, limit: 300,
        has_more: true, open_capped: true, closed_capped: false, closed_not_loaded: true, next_cursor: null,
        sessions: [makeSess('ses_o1')],
      },
      mustMatch: [/300 newest open/, /300-session bound/, /more open sessions exist/i, /closed history was not loaded/i],
      mustNotMatch: [/No closed sessions recorded/i],
    },
    {
      name: 'open_exact_fill_closed_not_loaded',
      scope: 'all',
      resp: {
        ok: true, program: '[ap:TRE100]', scope: 'all', count: 300, open_count: 300, closed_count: 0, limit: 300,
        has_more: false, open_capped: false, closed_capped: false, closed_not_loaded: true, next_cursor: null,
        sessions: [makeSess('ses_o1')],
      },
      mustMatch: [/300 open/, /300-session bound reached/i, /closed history was not loaded/i],
      mustNotMatch: [/No closed sessions recorded/i, /more open sessions exist/i],
    },
    {
      name: 'open_only_capped',
      scope: 'open',
      resp: {
        ok: true, program: '[ap:TRE100]', scope: 'open', count: 300, open_count: 300, limit: 300,
        has_more: true, next_cursor: 'cur-more',
        sessions: [makeSess('ses_o1')],
      },
      mustMatch: [/300 newest open/, /300-session bound/, /more open sessions exist/i],
      mustNotMatchNotice: [/closed/i],
      mustNotMatch: [/No closed sessions recorded/i],
    },
  ];

  for (const sc of scenarios) {
    const h = buildHarness({
      mode: 'desktop',
      programsPayload: makeProgramsPayload(),
      sessionsHandler(parsed) {
        const reqScope = parsed.searchParams.get('scope');
        if (sc.scope === 'open' && reqScope === 'open') {
          return { ok: true, status: 200, json: async () => sc.resp };
        }
        if (reqScope === 'open') {
          return { ok: true, status: 200, json: async () => ({ ok: true, program: '[ap:TRE100]', scope: 'open', count: 1, has_more: false, next_cursor: null, sessions: [makeSess('ses_o1')] }) };
        }
        return { ok: true, status: 200, json: async () => sc.resp };
      },
    });
    await flush();
    await flush();
    h.ctrl.openProgram('[ap:TRE100]');
    await flush();
    await flush();
    if (sc.scope === 'all') {
      h.host.querySelector('.v2-load-closed-btn').onclick({ stopPropagation() {} });
      await flush();
      await flush();
    }
    const notice = h.host.querySelector('.v2-detail-cap-notice');
    assert.ok(notice && !notice.hidden, `${sc.name}: expected visible .v2-detail-cap-notice`);
    const allDetailText = h.host.querySelector('.v2-program-detail-view').allText();
    for (const re of sc.mustMatch) assert.match(notice.textContent, re, `${sc.name}: notice=${notice.textContent}`);
    for (const re of (sc.mustNotMatchNotice || [])) assert.doesNotMatch(notice.textContent, re, `${sc.name}: notice=${notice.textContent}`);
    for (const re of sc.mustNotMatch) assert.doesNotMatch(allDetailText, re, `${sc.name}: detail=${allDetailText}`);
    h.ctrl.destroy();
  }
});

test('Leg 3 Optional C minute refresh: zero list timers, 60s single-shot on visible detail only, stops on close/hide/doc.hidden/destroy, and discards stale responses', async () => {
  let pendingP1 = null;
  let holdP1 = false;
  const h = buildHarness({
    mode: 'desktop',
    programsPayload: makeProgramsPayload(),
    sessionsHandler(parsed) {
      if (parsed.pathname.includes('TRE100') && holdP1) {
        holdP1 = false;
        return new Promise(resolve => { pendingP1 = resolve; });
      }
      const isP2 = parsed.pathname.includes('TRE200');
      return {
        ok: true, status: 200,
        json: async () => ({
          ok: true,
          program: isP2 ? '[ap:TRE200]' : '[ap:TRE100]',
          scope: 'open',
          count: 1,
          has_more: false,
          next_cursor: null,
          sessions: [makeSess(isP2 ? 'ses_p2_fresh' : 'ses_p1_fresh', { display_name: isP2 ? 'P2 Fresh' : 'P1 Fresh' })],
        }),
      };
    },
  });
  await flush();
  await flush();

  const activeRefreshTimers = () => h.timers.filter(t => !t.cleared && !t.fired && t.ms === 60000);
  // 1. List view: ZERO timers and ZERO intervals.
  assert.equal(h.timers.filter(t => t.interval).length, 0);
  assert.equal(activeRefreshTimers().length, 0);

  // 2. Open detail view -> arms ONE 60s single-shot setTimeout (zero setInterval).
  h.ctrl.openProgram('[ap:TRE100]');
  await flush();
  await flush();
  assert.equal(h.timers.filter(t => t.interval).length, 0);
  assert.equal(activeRefreshTimers().length, 1);

  // Firing the 60s timer reads ONLY /api/v2/programs/[ap:TRE100]/sessions (never /api/v2/programs).
  const listBefore = h.fetches.filter(u => u.startsWith('/api/v2/programs?')).length;
  const sessBefore = h.fetches.filter(u => u.includes('/sessions')).length;
  const t1 = activeRefreshTimers()[0];
  t1.fired = true;
  t1.fn();
  await flush();
  await flush();
  assert.equal(h.fetches.filter(u => u.startsWith('/api/v2/programs?')).length, listBefore, 'Minute refresh must never poll /api/v2/programs');
  assert.equal(h.fetches.filter(u => u.includes('/sessions')).length, sessBefore + 1);
  assert.equal(activeRefreshTimers().length, 1, 'Next single-shot timer armed after settle');

  // 3. setVisible(false) stops timer immediately; setVisible(true) refreshes detail and re-arms.
  h.ctrl.setVisible(false);
  assert.equal(activeRefreshTimers().length, 0, 'setVisible(false) must clear detail refresh timer');
  h.ctrl.setVisible(true);
  await flush();
  await flush();
  assert.equal(activeRefreshTimers().length, 1, 'setVisible(true) re-arms detail refresh timer');

  // 4. document hidden stops timer immediately; returning visible re-arms.
  h.doc.hidden = true;
  h.doc.dispatchEvent({ type: 'visibilitychange' });
  assert.equal(activeRefreshTimers().length, 0, 'doc.hidden must clear detail refresh timer');
  h.doc.hidden = false;
  h.doc.dispatchEvent({ type: 'visibilitychange' });
  await flush();
  await flush();
  assert.equal(activeRefreshTimers().length, 1);

  // 5. Stale response from TRE100 cannot overwrite TRE200 after switching programs!
  holdP1 = true;
  const t2 = activeRefreshTimers()[0];
  t2.fired = true;
  t2.fn();
  await flush();
  assert.equal(typeof pendingP1, 'function');

  h.ctrl.openProgram('[ap:TRE200]');
  await flush();
  await flush();
  assert.equal(h.host.querySelector('.v2-sess-row').dataset.sid, 'ses_p2_fresh');

  // Resolve stale TRE100 response late -> must be discarded!
  pendingP1({
    ok: true, status: 200,
    json: async () => ({
      ok: true, program: '[ap:TRE100]', scope: 'open', count: 1, has_more: false, next_cursor: null,
      sessions: [makeSess('ses_p1_STALE', { display_name: 'Stale P1' })],
    }),
  });
  await flush();
  await flush();
  assert.equal(h.host.querySelector('.v2-sess-row').dataset.sid, 'ses_p2_fresh', 'Stale TRE100 response must not overwrite TRE200');

  // 6. closeProgramDetail() stops timer immediately.
  h.ctrl.closeProgram();
  assert.equal(activeRefreshTimers().length, 0, 'closeProgramDetail must clear timer');

  // 7. Reopen and destroy() stops timer immediately.
  h.ctrl.openProgram('[ap:TRE200]');
  await flush();
  await flush();
  assert.equal(activeRefreshTimers().length, 1);
  h.ctrl.destroy();
  assert.equal(activeRefreshTimers().length, 0, 'destroy() must clear timer');
});
