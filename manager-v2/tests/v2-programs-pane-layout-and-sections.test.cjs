'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const STATIC_DIR = path.resolve(__dirname, '..', 'static');
const MARKS_SRC = fs.readFileSync(path.join(STATIC_DIR, 'v2-marks-client.js'), 'utf8');
const PROGRAMS_SRC = fs.readFileSync(path.join(STATIC_DIR, 'v2-programs-pane.js'), 'utf8');
const CONV_SRC = fs.readFileSync(path.join(STATIC_DIR, 'v2-conversation-core.js'), 'utf8');
const CSS_SRC = fs.readFileSync(path.join(STATIC_DIR, 'v2-widgets.css'), 'utf8');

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
    this.innerHTML = '';
    this.title = '';
    this._className = '';
    this.classList = new ClassList(this);
    this.tabIndex = 0;
    this.offsetWidth = 320;
    this.offsetHeight = 200;
    this.scrollHeight = 400;
    this.scrollTop = 0;
    this.clientHeight = 400;
    this.isConnected = true;
  }
  get className() { return this._className; }
  set className(val) {
    this.classList.set = new Set(String(val || '').split(/\s+/).filter(Boolean));
    this._className = [...this.classList.set].join(' ');
  }
  get childNodes() { return this.children; }
  get firstChild() { return this.children[0] || null; }
  get nextSibling() {
    if (!this.parentNode) return null;
    const idx = this.parentNode.children.indexOf(this);
    return idx >= 0 ? (this.parentNode.children[idx + 1] || null) : null;
  }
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
  insertBefore(item, ref) {
    if (!item) return item;
    if (item.parentNode) item.remove();
    item.parentNode = this;
    const idx = ref ? this.children.indexOf(ref) : -1;
    if (idx >= 0) this.children.splice(idx, 0, item);
    else this.children.push(item);
    return item;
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
  closest(sel) {
    let cur = this;
    while (cur) {
      if (matchesSimple(cur, sel)) return cur;
      cur = cur.parentNode;
    }
    return null;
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
    return [this.textContent, ...this.children.map(c => c.allText())].filter(Boolean).join('');
  }
}

function matchesSimple(node, sel) {
  if (!sel || !node || !node.classList) return false;
  if (sel.includes(',')) return sel.split(',').some(s => matchesSimple(node, s.trim()));
  if (sel.startsWith('.')) return node.classList.contains(sel.slice(1));
  return node.tagName === sel.toUpperCase();
}

function flush() { return new Promise(resolve => setImmediate(resolve)); }

function makeStorage(initial = {}) {
  const map = new Map(Object.entries(initial));
  return {
    getItem: k => (map.has(String(k)) ? map.get(String(k)) : null),
    setItem: (k, v) => { map.set(String(k), String(v)); },
    removeItem: k => { map.delete(String(k)); },
    _map: map,
  };
}

function mountHarness({ mode = 'desktop', payload, storage = null, onSelectSession = null, extraRoutes = null }) {
  const doc = {
    hidden: false,
    body: null,
    defaultView: null,
    listeners: new Map(),
    createElement(tag) { return new FakeNode(tag, doc); },
    createDocumentFragment() { return new FakeNode('#FRAGMENT', doc); },
    addEventListener(t, fn) { if (!this.listeners.has(t)) this.listeners.set(t, new Set()); this.listeners.get(t).add(fn); },
    removeEventListener(t, fn) { this.listeners.get(t)?.delete(fn); },
    getSelection() { return { isCollapsed: true }; },
  };
  doc.body = new FakeNode('BODY', doc);
  const timers = [];
  const fetches = [];
  const localStorage = storage || makeStorage();

  const doFetch = async (urlStr) => {
    fetches.push(urlStr);
    const parsed = new URL(urlStr, 'http://127.0.0.1:9911');
    if (extraRoutes) {
      const custom = await extraRoutes(parsed);
      if (custom) return custom;
    }
    if (parsed.pathname === '/api/v2/programs') {
      const data = typeof payload === 'function' ? payload(parsed) : payload;
      return { ok: true, status: 200, json: async () => data };
    }
    if (parsed.pathname === '/api/v2/reports') {
      return { ok: true, status: 200, json: async () => ({ ok: true, available: true, items: [] }) };
    }
    if (parsed.pathname.endsWith('/card')) {
      return { ok: true, status: 200, json: async () => ({ ok: true, available: true, card: null, owed: [], reports: [] }) };
    }
    if (parsed.pathname.endsWith('/sessions')) {
      return { ok: true, status: 200, json: async () => ({ ok: true, scope: 'closed', count: 0, has_more: false, next_cursor: null, sessions: [] }) };
    }
    return { ok: false, status: 404, json: async () => ({ ok: false, error: 'not_found' }) };
  };

  const sandbox = {
    console, URL, URLSearchParams, Date, Math, JSON, Number, String, Boolean, Array, Object, Map, Set, Promise, Error, RegExp,
    encodeURIComponent, decodeURIComponent,
    document: doc,
    localStorage,
    innerWidth: mode === 'phone' ? 390 : 1280,
    innerHeight: 900,
    setTimeout: (fn, ms) => { timers.push({ fn, ms, cleared: false, interval: false }); return timers.length; },
    clearTimeout: (id) => { if (timers[id - 1]) timers[id - 1].cleared = true; },
    setInterval: (fn, ms) => { timers.push({ fn, ms, cleared: false, interval: true }); return timers.length; },
    clearInterval: (id) => { if (timers[id - 1]) timers[id - 1].cleared = true; },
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
  vm.runInContext(CONV_SRC, sandbox, { filename: 'v2-conversation-core.js' });

  const host = doc.createElement('div');
  doc.body.append(host);
  const marksClient = sandbox.opcV2Marks.createMarksClient({ doc, fetchImpl: doFetch });
  const ctrl = sandbox.opcV2Programs.mountV2Programs(host, {
    marksClient,
    mode,
    callbacks: onSelectSession ? { onSelectSession } : {},
  });
  return { doc, host, ctrl, marksClient, sandbox, timers, fetches, localStorage };
}

function makePayload(nowSec = Math.floor(Date.now() / 1000)) {
  return {
    ok: true,
    view: '24h',
    rev: 1,
    tag_defs: [],
    capabilities: { card: true, program_cards: true, reports: true, owed: true, program_sessions: true },
    programs: [
      {
        handle: '[ap:WAIT11]',
        name: 'A very long program title that should wrap cleanly onto multiple lines without any right-side controls crowding it',
        status: 'waiting on covered:33030',
        shows: 'waiting on covered:33030',
        lifecycle: 'open',
        has_running_sessions: true,
        last_active_at: nowSec - 180,
        last_active_ms: (nowSec - 180) * 1000,
        open_count: 2,
        session_count: 2,
        sessions: [
          { id: 'ses_run_1', runtime: 'opencode', role: 'conductor', state: 'open', live_state: 'running', display_name: 'Conductor' },
          { id: 'agy-11111111-1111-1111-1111-111111111111', runtime: 'antigravity', role: 'worker', state: 'open', live_state: 'running', display_name: 'Worker' },
        ],
        seat_cards: [],
        seat_count: 2,
        marks: { starred: false, pinned: false, bookmarked: false, keep: false, tags: [] },
        time_spark: { available: false, buckets: [] },
        token_spark: { available: false, buckets: [] },
      },
      {
        handle: '[ap:WAIT22]',
        name: 'Program waiting on two items',
        status: 'waiting on covered:33030, at:2026-12-22T05:20:00Z',
        shows: 'waiting on covered:33030, at:2026-12-22T05:20:00Z',
        lifecycle: 'open',
        has_running_sessions: true,
        last_active_at: nowSec - 600,
        last_active_ms: (nowSec - 600) * 1000,
        open_count: 1,
        session_count: 1,
        sessions: [
          { id: 'ses_run_2', runtime: 'opencode', role: 'conductor', state: 'open', live_state: 'running', display_name: 'Conductor 2' },
        ],
        seat_cards: [],
        seat_count: 1,
        marks: { starred: false, pinned: false, bookmarked: false, keep: false, tags: [] },
        time_spark: { available: false, buckets: [] },
        token_spark: { available: false, buckets: [] },
      },
      {
        handle: '[ap:RUN333]',
        name: 'Actively running program',
        status: 'running',
        shows: 'running',
        lifecycle: 'open',
        has_running_sessions: true,
        last_active_at: nowSec - 60,
        last_active_ms: (nowSec - 60) * 1000,
        open_count: 3,
        session_count: 3,
        sessions: [],
        seat_cards: [],
        seat_count: 3,
        marks: { starred: false, pinned: false, bookmarked: false, keep: false, tags: [] },
        time_spark: { available: false, buckets: [] },
        token_spark: { available: false, buckets: [] },
      },
      {
        handle: '[ap:DONE44]',
        name: 'Recently finished program',
        status: 'sealed',
        shows: 'sealed',
        lifecycle: 'sealed',
        has_running_sessions: false,
        last_active_at: nowSec - 3600,
        last_active_ms: (nowSec - 3600) * 1000,
        open_count: 0,
        session_count: 0,
        sessions: [],
        seat_cards: [],
        seat_count: 0,
        marks: { starred: false, pinned: false, bookmarked: false, keep: false, tags: [] },
        time_spark: { available: false, buckets: [] },
        token_spark: { available: false, buckets: [] },
      },
    ],
    recent: [
      {
        id: 'cc-22222222-2222-2222-2222-222222222222',
        runtime: 'claude',
        role: 'manager',
        state: 'open',
        live_state: 'running',
        display_name: 'Manager-Session-467',
        marks: { starred: false, pinned: false, name: 'Manager-Session-467', tags: [] },
      },
    ],
  };
}

test('CSS lets program titles wrap without ellipsis clipping', () => {
  const m = /\.v2-programs-mount\s+\.v2-prog-name\s*\{([^}]*)\}/.exec(CSS_SRC);
  assert.ok(m, 'Missing .v2-programs-mount .v2-prog-name rule');
  const body = m[1];
  assert.doesNotMatch(body, /white-space\s*:\s*nowrap/);
  assert.doesNotMatch(body, /text-overflow\s*:\s*ellipsis/);
  assert.match(body, /white-space\s*:\s*normal/);
});

for (const mode of ['desktop', 'phone']) {
  test(`Part A card layout (${mode}): uncrowded full title, waiting-on lines beneath title, open count on Last active row, buttons & arrow on bottom row`, async () => {
    const h = mountHarness({ mode, payload: makePayload() });
    await flush();
    await flush();

    // Zero extra requests and zero polling timers on initial mount.
    assert.equal(h.fetches.length, 1);
    assert.equal(h.fetches[0], '/api/v2/programs?view=24h');
    assert.equal(h.timers.filter(t => t.interval).length, 0);

    const cards = h.host.querySelectorAll('.v2-prog-card');
    const wait1 = cards.find(c => c.dataset.handle === '[ap:WAIT11]');
    const wait2 = cards.find(c => c.dataset.handle === '[ap:WAIT22]');
    const run3 = cards.find(c => c.dataset.handle === '[ap:RUN333]');
    assert.ok(wait1 && wait2 && run3);

    // 1. Title row holds ONLY the program title — nothing crowds it.
    for (const card of [wait1, wait2, run3]) {
      const top = card.querySelector('.v2-prog-card-top');
      assert.ok(top);
      assert.equal(top.children.length, 1, 'Title row must hold only the title element');
      assert.equal(top.children[0].classList.contains('v2-prog-name'), true);
      assert.equal(top.querySelector('.v2-prog-meta'), null);
      assert.equal(top.querySelector('button'), null);
      assert.equal(top.querySelector('.v2-prog-chevron'), null);
    }
    assert.equal(
      wait1.querySelector('.v2-prog-name').textContent,
      'A very long program title that should wrap cleanly onto multiple lines without any right-side controls crowding it',
    );

    // 2. Waiting-on lines directly beneath the title; none when not waiting.
    const w1Lines = wait1.querySelectorAll('.v2-prog-waiting-line');
    assert.deepEqual(w1Lines.map(el => el.textContent), ['waiting on covered:33030']);
    assert.equal(wait1.children[0].classList.contains('v2-prog-card-top'), true);
    assert.equal(wait1.children[1].classList.contains('v2-prog-waiting-lines'), true);

    const w2Lines = wait2.querySelectorAll('.v2-prog-waiting-line');
    assert.deepEqual(w2Lines.map(el => el.textContent), [
      'waiting on covered:33030',
      'waiting on at:2026-12-22T05:20:00Z',
    ]);

    assert.equal(run3.querySelector('.v2-prog-waiting-lines'), null, 'Non-waiting program gets no waiting line');
    assert.equal(run3.querySelectorAll('.v2-prog-waiting-line').length, 0);

    // 3. Open count sits right of Last active with a bullet delimiter.
    const w1Act = wait1.querySelector('.v2-prog-activity-row');
    assert.ok(w1Act, 'Program card must render .v2-prog-activity-row');
    assert.equal(w1Act.allText(), 'Last active: 3 min ago • 2 open');
    assert.match(w1Act.querySelector('.v2-prog-last-active').title, /UTC/);

    const r3Act = run3.querySelector('.v2-prog-activity-row');
    assert.equal(r3Act.allText(), 'Last active: 1 min ago • 3 open');

    // 4. Closed/card, HTML reports, and zoom/arrow live on the bottom row with the other buttons.
    const bottom = wait1.querySelector('.v2-prog-row2');
    assert.ok(bottom);
    assert.ok(bottom.querySelector('.v2-prog-closed-btn'), 'Closed/card button must be on bottom row');
    assert.ok(bottom.querySelector('.v2-prog-reports-btn'), 'HTML reports button must be on bottom row');
    assert.ok(bottom.querySelector('.v2-prog-chevron'), 'Zoom/arrow chevron must be on bottom row');
    if (mode === 'phone') {
      assert.ok(bottom.querySelector('.v2-prog-card-info-btn'), 'Phone card info button stays on bottom row');
    }

    h.ctrl.destroy();
  });

  test(`Part A four expandable sections (${mode}): order, classification, (none) headers, and persisted fold state`, async () => {
    const storage = makeStorage();
    const h = mountHarness({ mode, payload: makePayload(), storage });
    await flush();
    await flush();

    const sections = h.host.querySelectorAll('.v2-prog-section');
    assert.deepEqual(
      sections.map(s => s.dataset.section),
      ['running_programs', 'running_seats', 'recent_programs', 'recent_seats'],
    );
    assert.deepEqual(
      sections.map(s => s.querySelector('.v2-section-title').textContent),
      ['Running Programs', 'Running Seats', 'Recent Programs', 'Recent Seats'],
    );
    assert.deepEqual(
      sections.map(s => s.querySelector('.v2-section-count').textContent),
      ['(3)', '(1)', '(1)', '(none)'],
    );

    // Classification check.
    assert.deepEqual(
      sections[0].querySelectorAll('.v2-prog-card').map(c => c.dataset.handle),
      ['[ap:WAIT11]', '[ap:WAIT22]', '[ap:RUN333]'],
    );
    assert.deepEqual(
      sections[1].querySelectorAll('.v2-sess-row').map(r => r.dataset.sid),
      ['cc-22222222-2222-2222-2222-222222222222'],
    );
    assert.deepEqual(
      sections[2].querySelectorAll('.v2-prog-card').map(c => c.dataset.handle),
      ['[ap:DONE44]'],
    );
    assert.equal(sections[3].querySelectorAll('.v2-sess-row').length, 0);

    // All four start expanded by default.
    for (const sec of sections) {
      assert.equal(sec.querySelector('.v2-section-toggle').getAttribute('aria-expanded'), 'true');
      assert.equal(sec.querySelector('.v2-section-body').hidden, false);
    }

    // Collapse Running Programs and Recent Seats; verify DOM and persistence across refresh & remount.
    sections[0].querySelector('.v2-section-toggle').onclick();
    sections[3].querySelector('.v2-section-toggle').onclick();
    assert.equal(sections[0].querySelector('.v2-section-toggle').getAttribute('aria-expanded'), 'false');
    assert.equal(sections[0].querySelector('.v2-section-body').hidden, true);
    assert.equal(sections[3].querySelector('.v2-section-toggle').getAttribute('aria-expanded'), 'false');
    assert.equal(sections[3].querySelector('.v2-section-body').hidden, true);

    await h.ctrl.refresh(true);
    await flush();
    assert.equal(sections[0].querySelector('.v2-section-body').hidden, true, 'Refresh must keep collapsed state');
    assert.equal(sections[1].querySelector('.v2-section-body').hidden, false, 'Refresh must keep expanded state');
    h.ctrl.destroy();

    // Remount with the same storage remembers fold state.
    const h2 = mountHarness({ mode, payload: makePayload(), storage });
    await flush();
    await flush();
    const sections2 = h2.host.querySelectorAll('.v2-prog-section');
    assert.equal(sections2[0].querySelector('.v2-section-body').hidden, true);
    assert.equal(sections2[1].querySelector('.v2-section-body').hidden, false);
    assert.equal(sections2[2].querySelector('.v2-section-body').hidden, false);
    assert.equal(sections2[3].querySelector('.v2-section-body').hidden, true);
    h2.ctrl.destroy();
  });
}

test('Empty Running Programs, Running Seats, Recent Programs, and Recent Seats all stay visible with (none)', async () => {
  const emptyPayload = {
    ok: true,
    view: '24h',
    rev: 2,
    tag_defs: [],
    capabilities: { card: true, program_cards: true, reports: true, owed: true, program_sessions: true },
    programs: [],
    recent: [],
  };
  const h = mountHarness({ mode: 'desktop', payload: emptyPayload });
  await flush();
  await flush();

  const sections = h.host.querySelectorAll('.v2-prog-section');
  assert.equal(sections.length, 4);
  assert.deepEqual(
    sections.map(s => `${s.querySelector('.v2-section-title').textContent} ${s.querySelector('.v2-section-count').textContent}`),
    [
      'Running Programs (none)',
      'Running Seats (none)',
      'Recent Programs (none)',
      'Recent Seats (none)',
    ],
  );
  h.ctrl.destroy();
});

test('Clicking a purged session whose transcript is unavailable fails quietly without crashing Programs or Conversation', async () => {
  const purgedSid = 'cc-99999999-9999-9999-9999-999999999999';
  const payload = makePayload();
  payload.recent_seats = [
    {
      id: purgedSid,
      runtime: 'claude',
      role: 'worker',
      state: 'closed',
      live_state: 'stopped',
      purge_state: 'purged',
      display_name: 'Purged Worker',
      marks: { starred: false, pinned: false, name: null, tags: [] },
    },
  ];
  const selected = [];
  const h = mountHarness({
    mode: 'desktop',
    payload,
    onSelectSession: sid => selected.push(sid),
    extraRoutes: async (parsed) => {
      if (parsed.pathname === `/api/v2/sessions/${purgedSid}/turns`) {
        return {
          ok: false,
          status: 404,
          json: async () => ({
            ok: false,
            status: 'copy_unavailable',
            error: `${purgedSid} is recorded purged and History holds no archived copy`,
          }),
        };
      }
      if (parsed.pathname === '/api/v2/marks') {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            ok: true,
            available: true,
            session_id: purgedSid,
            tag_defs: [],
            session: { starred: false, pinned: false, name: null, tags: [] },
            turns: {},
          }),
        };
      }
      return null;
    },
  });
  await flush();
  await flush();

  const recentSeatsSec = h.host.querySelectorAll('.v2-prog-section')[3];
  assert.equal(recentSeatsSec.querySelector('.v2-section-count').textContent, '(1)');
  const purgedRow = recentSeatsSec.querySelector('.v2-sess-row');
  assert.ok(purgedRow);
  assert.equal(purgedRow.querySelector('.v2-session-close-btn'), null, 'Purged row omits close button');

  // Clicking the purged row fires onSelectSession cleanly without throwing.
  purgedRow.onclick();
  assert.deepEqual(selected, [purgedSid]);

  // Passing the purged session into V2 Conversation handles 404 copy_unavailable calmly.
  const convHost = h.doc.createElement('div');
  h.doc.body.append(convHost);
  const convCtrl = h.sandbox.opcV2Conversation.mountV2Conversation(convHost, {
    marksClient: h.marksClient,
    showManagersDropdown: false,
    sessionId: purgedSid,
  });
  await flush();
  await flush();
  await flush();

  const statusEl = convHost.querySelector('.v2-conv-status');
  assert.ok(statusEl);
  assert.match(statusEl.textContent, /not found in live stores or archive/i);
  assert.equal(convCtrl.getState().turnCount, 0);

  convCtrl.destroy();
  h.ctrl.destroy();
});

test('Part B filter pills omit All completely and show honest cap notices when programs or recent seats are capped', async () => {
  const cappedPayload = makePayload();
  cappedPayload.programs_capped = true;
  cappedPayload.programs_limit = 1000;
  cappedPayload.recent_seats = [
    {
      id: 'cc-77777777-7777-7777-7777-777777777777',
      runtime: 'claude',
      role: 'worker',
      state: 'closed',
      live_state: 'stopped',
      display_name: 'Closed Seat 1',
      marks: { starred: false, pinned: false, name: null, tags: [] },
    },
    {
      id: 'cc-88888888-8888-8888-8888-888888888888',
      runtime: 'claude',
      role: 'worker',
      state: 'closed',
      live_state: 'stopped',
      display_name: 'Closed Seat 2',
      marks: { starred: false, pinned: false, name: null, tags: [] },
    },
  ];
  cappedPayload.recent_seats_capped = true;
  cappedPayload.recent_seats_limit = 200;
  cappedPayload.recent_seats_next_cursor = 'cur-more';

  const h = mountHarness({ mode: 'desktop', payload: cappedPayload });
  await flush();
  await flush();

  const filters = h.host.querySelectorAll('.v2-filter-btn').map(b => b.dataset.filter);
  assert.deepEqual(filters, ['1h', '6h', '24h', '7d', 'starred', 'pinned', 'bookmarked']);
  assert.equal(filters.includes('all'), false, 'All pill must be completely removed');

  const capNotice = h.host.querySelector('.v2-prog-cap-notice');
  assert.ok(capNotice && !capNotice.hidden, 'Visible cap notice must render when capped');
  assert.match(capNotice.textContent, /1,000|1000/);
  assert.match(capNotice.textContent, /2/);

  const recentSeatsSec = h.host.querySelectorAll('.v2-prog-section')[3];
  assert.equal(recentSeatsSec.querySelector('.v2-section-count').textContent, '(2 · capped)');
  h.ctrl.destroy();

  // Uncapped payload hides cap notice and uses plain counts.
  const uncapped = makePayload();
  uncapped.programs_capped = false;
  uncapped.recent_seats_capped = false;
  const h2 = mountHarness({ mode: 'desktop', payload: uncapped });
  await flush();
  await flush();
  const notice2 = h2.host.querySelector('.v2-prog-cap-notice');
  assert.ok(!notice2 || notice2.hidden, 'Uncapped payload must hide cap notice');
  h2.ctrl.destroy();
});
