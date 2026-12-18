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
  constructor(el) {
    this.el = el;
    this.set = new Set();
  }
  add(...names) { names.filter(Boolean).forEach(n => this.set.add(n)); this._sync(); }
  remove(...names) { names.forEach(n => this.set.delete(n)); this._sync(); }
  toggle(name, force) {
    const on = force === undefined ? !this.set.has(name) : Boolean(force);
    if (on) this.set.add(name);
    else this.set.delete(name);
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
  append(...items) {
    for (const item of items) {
      if (item == null) continue;
      if (typeof item === 'string') {
        this.textContent += item;
        continue;
      }
      if (item.tagName === '#FRAGMENT') {
        for (const ch of [...item.children]) this.append(ch);
        continue;
      }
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
    while (cur) {
      if (cur === this) return true;
      cur = cur.parentNode;
    }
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
}

function matchesSimple(node, sel) {
  if (!sel || !node || !node.classList) return false;
  if (sel.startsWith('.')) return node.classList.contains(sel.slice(1));
  return node.tagName === sel.toUpperCase();
}

function flushMicrotasks() {
  return new Promise(resolve => setImmediate(resolve));
}

test('Stage 2 V2 Programs pane renders verbatim sessions.row beside role across inline seat_cards, hover card, and buildSessionRow while omitting null cleanly and preserving controls', async () => {
  const doc = {
    hidden: false,
    body: null,
    defaultView: null,
    listeners: new Map(),
    createElement(tag) { return new FakeNode(tag, doc); },
    createDocumentFragment() { return new FakeNode('#FRAGMENT', doc); },
    addEventListener(t, fn) {
      if (!this.listeners.has(t)) this.listeners.set(t, new Set());
      this.listeners.get(t).add(fn);
    },
    removeEventListener(t, fn) { this.listeners.get(t)?.delete(fn); },
  };
  doc.body = new FakeNode('BODY', doc);

  const timers = [];
  const programsPayload = {
    ok: true,
    rev: 42,
    tag_defs: [],
    capabilities: { card: true, reports: true, owed: true },
    programs: [
      {
        handle: '[ap:ROWUI1]',
        name: 'Row Display Program',
        status: 'ACTIVE',
        lifecycle: 'open',
        open_count: 2,
        session_count: 2,
        active_sessions: ['ses_impl_ui_1', 'ses_cond_ui_1'],
        marks: { starred: false, pinned: false, bookmarked: false, keep: false, tags: [] },
        time_spark: { available: false, buckets: [] },
        token_spark: { available: false, buckets: [] },
        sessions: [
          {
            id: 'ses_impl_ui_1',
            runtime: 'opencode',
            role: 'worker',
            row: 'IMPL.primary',
            state: 'open',
            label: 'impl-lbl',
            title: 'impl-lbl',
            display_name: 'Named Impl',
            marks: { starred: true, pinned: false, name: 'Named Impl', tags: [] },
            turn_count: 3,
            updated_at: null,
            last_ms: null,
          },
          {
            id: 'ses_cond_ui_1',
            runtime: 'antigravity',
            role: 'conductor',
            row: null,
            state: 'open',
            label: null,
            title: null,
            display_name: 'ses_cond_ui_1',
            marks: { starred: false, pinned: false, name: null, tags: [] },
            turn_count: 0,
            updated_at: null,
            last_ms: null,
          },
        ],
        seat_cards: [
          {
            id: 'ses_impl_ui_1',
            runtime: 'opencode',
            role: 'worker',
            row: 'IMPL.primary',
            state: 'open',
            name: 'Named Impl',
            last_ms: null,
          },
          {
            id: 'ses_cond_ui_1',
            runtime: 'antigravity',
            role: 'conductor',
            row: null,
            state: 'open',
            name: null,
            last_ms: null,
          },
        ],
        seat_count: 2,
      },
    ],
    recent: [
      {
        id: 'ses_recent_ui_1',
        runtime: 'claude',
        role: 'helper',
        row: 'HELPER.legwork',
        state: 'open',
        display_name: 'ses_recent_ui_1',
        marks: { starred: false, pinned: false, name: null, tags: [] },
        turn_count: 0,
        updated_at: null,
      },
    ],
  };

  const doFetch = async (urlStr) => {
    const parsed = new URL(urlStr, 'http://127.0.0.1:9911');
    if (parsed.pathname === '/api/v2/programs') {
      return { ok: true, status: 200, json: async () => programsPayload };
    }
    if (parsed.pathname === '/api/v2/programs/%5Bap%3AROWUI1%5D/card' || parsed.pathname === '/api/v2/programs/[ap:ROWUI1]/card') {
      return { ok: true, status: 200, json: async () => ({ ok: true, found: false, card: null, owed: [], reports: [] }) };
    }
    return { ok: true, status: 200, json: async () => ({ ok: true }) };
  };

  const sandbox = {
    console, URL, URLSearchParams, Date, Math, JSON, Number, String, Boolean, Array, Object, Map, Set, Promise, Error, RegExp,
    encodeURIComponent, decodeURIComponent,
    document: doc,
    innerWidth: 1280,
    innerHeight: 900,
    setTimeout: (fn, ms) => { timers.push({ fn, ms, cleared: false }); return timers.length; },
    clearTimeout: (id) => { if (timers[id - 1]) timers[id - 1].cleared = true; },
    setInterval: () => 1,
    clearInterval: () => {},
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
  const marksClient = sandbox.opcV2Marks.createMarksClient({ doc, fetchFn: doFetch });
  const ctrl = sandbox.opcV2Programs.mountV2Programs(host, { marksClient, mode: 'desktop', pollMs: 60000 });
  await flushMicrotasks();
  await flushMicrotasks();

  // 1. Inline seat_cards on the program card.
  const seatLines = host.querySelectorAll('.v2-seat-line');
  assert.equal(seatLines.length, 2);
  const implInline = seatLines.find(el => el.dataset.sid === 'ses_impl_ui_1');
  const condInline = seatLines.find(el => el.dataset.sid === 'ses_cond_ui_1');
  assert.ok(implInline && condInline);
  assert.equal(implInline.querySelector('.v2-seat-meta').textContent, 'worker · IMPL.primary · open');
  assert.equal(implInline.title, 'Named Impl · worker · IMPL.primary · open');
  assert.equal(condInline.querySelector('.v2-seat-meta').textContent, 'conductor · open');
  assert.equal(condInline.title, 'ses_cond_ui_1 · conductor · open');
  assert.equal(condInline.querySelector('.v2-seat-meta').textContent.includes('null'), false);

  // 2. Recent session row uses buildSessionRow and renders raw row verbatim.
  const recentRows = host.querySelectorAll('.v2-sess-row');
  assert.equal(recentRows.length, 1);
  assert.equal(recentRows[0].querySelector('.v2-sess-sub').children[0].textContent, 'helper · HELPER.legwork · open');

  // 3. Hover card seat_cards renders verbatim row and omits null cleanly.
  const progCard = host.querySelector('.v2-prog-card');
  assert.ok(progCard);
  progCard.dispatchEvent({ type: 'pointerenter', pointerType: 'mouse' });
  const pendingHover = timers.find(t => !t.cleared);
  assert.ok(pendingHover, 'hover timer scheduled');
  await pendingHover.fn();
  await flushMicrotasks();

  const hoverCard = doc.body.querySelector('.v2-prog-hover-card');
  assert.ok(hoverCard, 'hover card mounted');
  const hoverSeatItems = hoverCard.querySelectorAll('.v2-card-seat-item');
  assert.equal(hoverSeatItems.length, 2);
  assert.equal(hoverSeatItems[0].querySelector('.v2-dim').textContent, 'worker · IMPL.primary · open');
  assert.equal(hoverSeatItems[1].querySelector('.v2-dim').textContent, 'conductor · open');

  // 4. Program detail view buildSessionRow renders raw row, omits null, and preserves displayName & all controls.
  progCard.onclick();
  await flushMicrotasks();
  const detailRows = host.querySelectorAll('.v2-sess-row');
  const implRow = detailRows.find(r => r.dataset.sid === 'ses_impl_ui_1');
  const condRow = detailRows.find(r => r.dataset.sid === 'ses_cond_ui_1');
  assert.ok(implRow && condRow);
  assert.equal(implRow.querySelector('.v2-sess-title').textContent, 'Named Impl');
  assert.equal(implRow.querySelector('.v2-sess-sub').children[0].textContent, 'worker · IMPL.primary · open · 3t');
  assert.equal(condRow.querySelector('.v2-sess-title').textContent, 'ses_cond_ui_1');
  assert.equal(condRow.querySelector('.v2-sess-sub').children[0].textContent, 'conductor · open');
  assert.equal(condRow.querySelector('.v2-sess-sub').children[0].textContent.includes('null'), false);

  // Controls preserved: rename, star, pin, tag, close (5 action buttons on open session row).
  const implButtons = implRow.querySelectorAll('.v2-mark-btn');
  assert.equal(implButtons.length, 5);
  assert.deepEqual(implButtons.map(b => b.textContent), ['✎', '★', '📌', '🏷', '⏹']);

  ctrl.destroy();
});
