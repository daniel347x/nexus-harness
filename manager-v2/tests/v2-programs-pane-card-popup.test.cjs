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
}

function matchesSimple(node, sel) {
  if (!sel || !node || !node.classList) return false;
  if (sel.startsWith('.')) return node.classList.contains(sel.slice(1));
  return node.tagName === sel.toUpperCase();
}

function flush() { return new Promise(resolve => setImmediate(resolve)); }

function mountCardHarness(cardPayload) {
  const doc = {
    hidden: false,
    body: null,
    defaultView: null,
    listeners: new Map(),
    createElement(tag) { return new FakeNode(tag, doc); },
    createDocumentFragment() { return new FakeNode('#FRAGMENT', doc); },
    addEventListener(t, fn) { if (!this.listeners.has(t)) this.listeners.set(t, new Set()); this.listeners.get(t).add(fn); },
    removeEventListener(t, fn) { this.listeners.get(t)?.delete(fn); },
  };
  doc.body = new FakeNode('BODY', doc);
  const timers = [];
  const programsPayload = {
    ok: true,
    rev: 7,
    tag_defs: [],
    capabilities: { card: true, program_cards: true, reports: true, owed: true, program_sessions: true },
    programs: [
      {
        handle: '[ap:X36V6H]',
        name: 'Destination 2 follow-up',
        status: 'waiting on timer',
        shows: 'waiting on timer',
        lifecycle: 'open',
        open_count: 1,
        session_count: 1,
        has_running_sessions: true,
        marks: { starred: false, pinned: false, bookmarked: false, keep: false, tags: [] },
        time_spark: { available: false, buckets: [] },
        token_spark: { available: false, buckets: [] },
        sessions: [],
        seat_cards: [],
        seat_count: 0,
      },
    ],
    recent: [],
    recent_seats: [],
  };

  const doFetch = async (urlStr) => {
    const parsed = new URL(urlStr, 'http://127.0.0.1:9911');
    if (parsed.pathname === '/api/v2/programs') {
      return { ok: true, status: 200, json: async () => programsPayload };
    }
    if (parsed.pathname.endsWith('/card')) {
      return { ok: true, status: 200, json: async () => cardPayload };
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
  return { doc, host, timers, ctrl };
}

test('V2 program card popup renders first-class Room timestamps and filters Owed to open rows with owners+text', async () => {
  const nowSec = Math.floor(Date.now() / 1000);
  const progressAt = nowSec - 180; // 3m ago
  const updatedAt = nowSec - 120;  // 2m ago
  const purposeAt = nowSec - 7200; // 2h ago

  const cardPayload = {
    ok: true,
    available: true,
    found: true,
    program: '[ap:X36V6H]',
    card: {
      program: '[ap:X36V6H]',
      card_ap: '[ap:IM2GOI]',
      purpose_text: 'Keep every post-cutover fix in one spec.',
      purpose_at: purposeAt,
      progress_text: '~97% of the current tranche ready for the one stop.',
      progress_at: progressAt,
      result_text: null,
      result_state: null,
      result_at: null,
      updated_at: updatedAt,
      version: 240,
    },
    owed: [
      {
        owed_id: 'done-1',
        action_kind: 'action',
        text: 'Manager: Already finished old task.',
        state: 'done',
        urgency: 'immediate',
        owners: ['manager'],
      },
      {
        owed_id: 'withdrawn-1',
        action_kind: 'action',
        text: 'Dan: Withdrawn item.',
        state: 'withdrawn',
        urgency: 'batch',
        owners: ['dan'],
      },
      {
        owed_id: 'open-1',
        action_kind: 'action',
        text: 'Dan: Reload the desktop Manager App and /m browser tabs.',
        state: 'open',
        urgency: 'batch',
        owners: ['dan', 'manager'],
      },
      {
        owed_id: 'open-2',
        action_kind: 'action',
        text: 'Manager: Run combined -m4 one-stop maintenance window.',
        state: 'open',
        urgency: 'immediate',
        owners: ['manager'],
      },
      {
        owed_id: 'open-3',
        action_kind: 'decision',
        text: 'Approve C9 Desk page edit before applying.',
        state: 'open',
        urgency: 'batch',
        owners: ['dan'],
      },
      {
        owed_id: 'open-4',
        action_kind: 'action',
        text: 'Apply three Toolkit wording edits at wake-rings activation.',
        state: 'open',
        urgency: 'batch',
        owners: ['manager'],
      },
      {
        owed_id: 'open-5',
        action_kind: 'action',
        text: 'Verify oc-history-sweep deletions at 00:00 EST.',
        state: 'open',
        urgency: 'batch',
        owners: ['manager'],
      },
      {
        owed_id: 'open-6',
        action_kind: 'action',
        text: 'Sixth open item should appear only in overflow count.',
        state: 'open',
        urgency: 'batch',
        owners: ['manager'],
      },
    ],
    reports: [],
  };

  const { doc, host, timers, ctrl } = mountCardHarness(cardPayload);
  await flush();
  await flush();

  const progCard = host.querySelector('.v2-prog-card');
  assert.ok(progCard, 'program card rendered');
  progCard.dispatchEvent({ type: 'pointerenter', pointerType: 'mouse' });
  const pendingHover = timers.find(t => !t.cleared);
  assert.ok(pendingHover, 'hover timer scheduled');
  await pendingHover.fn();
  await flush();
  await flush();

  const hoverCard = doc.body.querySelector('.v2-prog-hover-card');
  assert.ok(hoverCard, 'hover card mounted');

  // 1. Card-level updated_at timestamp shown with exact UTC title.
  const updatedEl = hoverCard.querySelector('.v2-card-updated');
  assert.ok(updatedEl, 'card updated timestamp line rendered from Room updated_at');
  assert.match(updatedEl.textContent, /^Card updated \d+[smhd] ago · /);
  assert.match(updatedEl.title, /UTC$/);

  // 2. Per-section Room timestamps (purpose_at and progress_at) rendered on their own labels.
  const sectionTs = hoverCard.querySelectorAll('.v2-card-ts');
  assert.equal(sectionTs.length, 2, 'Purpose and Progress both show their recorded Room timestamps');
  assert.match(sectionTs[0].textContent, /2h ago · /);
  assert.match(sectionTs[1].textContent, /3m ago · /);

  // 3. Owed section filters strictly to state === 'open' (6 open, not 8 total).
  const labels = hoverCard.querySelectorAll('.v2-card-label').map(el => el.textContent);
  assert.ok(labels.includes('Owed (6)'), `expected Owed (6), got: ${JSON.stringify(labels)}`);

  const owedRows = hoverCard.querySelectorAll('.v2-card-owed-row');
  assert.equal(owedRows.length, 5, 'shows first 5 open Owed items');

  // Must NEVER render bare "action" rows or leak done/withdrawn items.
  for (const row of owedRows) {
    assert.notEqual(row.textContent.trim().toLowerCase(), 'action');
    assert.equal(row.textContent.includes('Already finished old task'), false);
    assert.equal(row.textContent.includes('Withdrawn item'), false);
  }

  // Real owners + text formatting, without double single-owner prefix ("manager: Manager: ...").
  assert.equal(owedRows[0].textContent, 'dan + manager: Dan: Reload the desktop Manager App and /m browser tabs.');
  assert.equal(owedRows[1].textContent, 'Manager: Run combined -m4 one-stop maintenance window.');
  assert.equal(owedRows[2].textContent, 'dan: Approve C9 Desk page edit before applying.');
  assert.equal(owedRows[0].title, owedRows[0].textContent);

  // Overflow indicator for >5 open items.
  const moreEl = hoverCard.querySelector('.v2-card-owed-more');
  assert.ok(moreEl, 'overflow line shown when >5 open Owed items exist');
  assert.equal(moreEl.textContent, '+1 more open');

  ctrl.destroy();
});

test('V2 program card popup omits null Room timestamps honestly and omits Owed when zero items are open', async () => {
  const cardPayload = {
    ok: true,
    available: true,
    found: true,
    program: '[ap:X36V6H]',
    card: {
      program: '[ap:X36V6H]',
      purpose_text: 'Unstamped purpose.',
      purpose_at: null,
      progress_text: 'Unstamped progress.',
      progress_at: null,
      result_text: null,
      result_state: null,
      result_at: null,
      updated_at: null,
    },
    owed: [
      {
        owed_id: 'done-only',
        action_kind: 'action',
        text: 'Manager: Closed item.',
        state: 'done',
        owners: ['manager'],
      },
    ],
    reports: [],
  };

  const { doc, host, timers, ctrl } = mountCardHarness(cardPayload);
  await flush();
  await flush();

  const progCard = host.querySelector('.v2-prog-card');
  progCard.dispatchEvent({ type: 'pointerenter', pointerType: 'mouse' });
  await timers.find(t => !t.cleared).fn();
  await flush();
  await flush();

  const hoverCard = doc.body.querySelector('.v2-prog-hover-card');
  assert.ok(hoverCard);
  assert.equal(hoverCard.querySelector('.v2-card-updated'), null, 'no invented card updated timestamp when updated_at is null');
  assert.equal(hoverCard.querySelectorAll('.v2-card-ts').length, 0, 'no invented section timestamps when *_at are null');
  assert.equal(hoverCard.querySelectorAll('.v2-card-owed-row').length, 0, 'done-only Owed items do not render');
  const labels = hoverCard.querySelectorAll('.v2-card-label').map(el => el.textContent);
  assert.equal(labels.some(l => l.startsWith('Owed')), false, 'Owed section omitted when 0 open items');

  ctrl.destroy();
});
