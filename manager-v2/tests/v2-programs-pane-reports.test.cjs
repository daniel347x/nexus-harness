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
    this.href = '';
    this.target = '';
    this.rel = '';
    this._className = '';
    this.classList = new ClassList(this);
    this.tabIndex = 0;
    this.offsetWidth = 320;
    this.offsetHeight = 200;
    this.isConnected = true;
  }
  get childNodes() { return this.children; }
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

function mountReportsHarness({ reportsPayload, cardPayload, callbacks = {} }) {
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
  const fetches = [];

  const programsPayload = {
    ok: true,
    rev: 12,
    tag_defs: [],
    capabilities: { card: true, program_cards: true, reports: true, owed: true, program_sessions: true },
    programs: [
      {
        handle: '[ap:PROG02]',
        name: 'Secondary Program',
        status: 'waiting on review',
        shows: 'waiting on review',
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
    fetches.push(urlStr);
    const parsed = new URL(urlStr, 'http://127.0.0.1:9911');
    if (parsed.pathname === '/api/v2/programs') {
      return { ok: true, status: 200, json: async () => programsPayload };
    }
    if (parsed.pathname === '/api/v2/reports') {
      return { ok: true, status: 200, json: async () => reportsPayload };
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
  const ctrl = sandbox.opcV2Programs.mountV2Programs(host, {
    marksClient,
    mode: 'desktop',
    pollMs: 60000,
    callbacks,
  });
  return { doc, host, timers, fetches, ctrl };
}

test('Proof 8a: Reports popover fetches ?program=...&include_also=1, links landed /r/<ID>/ via address, keeps writing non-clickable', async () => {
  const openedReports = [];
  const reportsPayload = {
    ok: true,
    available: true,
    count: 2,
    items: [
      {
        report_ap: '[ap:RPT001]',
        title: 'Architecture Review',
        home_program: '[ap:PROG01]',
        state: 'landed',
        trigger_kind: 'stop',
        created_at: 1700000000,
        landed_at: 1750000000,
        updated_at: 1800000500,
        artifact_path: 'programs/2026/12/quick/18--PROG01--home/artifacts/RPT001/index.html',
        address: 'https://host1-test.tailnet.ts.net:8505/r/RPT001/',
        links: [{ target_ap: '[ap:PROG02]', link_kind: 'also_program' }],
      },
      {
        report_ap: '[ap:RPT002]',
        title: 'Draft Wave Report',
        home_program: '[ap:PROG02]',
        state: 'writing',
        trigger_kind: 'wave',
        created_at: 1800000600,
        landed_at: null,
        updated_at: null,
        artifact_path: null,
        address: null,
        links: [],
      },
    ],
  };

  const { doc, host, fetches, ctrl } = mountReportsHarness({
    reportsPayload,
    cardPayload: { ok: true, available: true, card: null, owed: [], reports: [] },
    callbacks: { onOpenReport: (item, links) => openedReports.push({ item, links }) },
  });
  await flush();
  await flush();

  const repBtn = host.querySelector('.v2-prog-reports-btn');
  assert.ok(repBtn, 'reports button rendered on program card');
  repBtn.onclick({ stopPropagation() {} });
  await flush();
  await flush();

  const reportFetch = fetches.find(u => u.startsWith('/api/v2/reports'));
  assert.ok(reportFetch, 'reports endpoint fetched');
  const parsed = new URL(reportFetch, 'http://127.0.0.1:9911');
  assert.equal(parsed.searchParams.get('program'), '[ap:PROG02]');
  assert.equal(parsed.searchParams.get('include_also'), '1');
  assert.equal(parsed.searchParams.get('home_program'), null);

  const pop = doc.body.querySelector('.v2-reports-popover');
  assert.ok(pop, 'reports popover mounted');
  const rows = pop.querySelectorAll('.v2-report-row');
  assert.equal(rows.length, 2);

  // Landed --also report RPT001: clickable <a> title, HTML ↗ link beside Page ↗, also chip, non-link artifact_path.
  const row1 = rows[0];
  const title1 = row1.querySelector('.v2-report-title');
  assert.equal(title1.tagName, 'A');
  assert.equal(title1.href, 'https://host1-test.tailnet.ts.net:8505/r/RPT001/');
  assert.equal(title1.target, '_blank');
  assert.equal(title1.rel, 'noopener');

  const chips1 = row1.querySelectorAll('.v2-meta-chip').map(el => el.textContent);
  assert.ok(chips1.includes('also'), `expected also chip on cross-program report, got ${JSON.stringify(chips1)}`);
  assert.ok(chips1.includes('landed'));

  const actions1 = row1.querySelector('.v2-report-actions');
  assert.ok(actions1, 'report actions container present');
  const htmlLink1 = actions1.querySelector('a');
  assert.ok(htmlLink1, 'HTML ↗ anchor rendered for landed report');
  assert.equal(htmlLink1.textContent, 'HTML ↗');
  assert.equal(htmlLink1.href, 'https://host1-test.tailnet.ts.net:8505/r/RPT001/');
  assert.equal(htmlLink1.target, '_blank');
  assert.equal(htmlLink1.rel, 'noopener');

  const pageBtn1 = actions1.querySelector('button');
  assert.ok(pageBtn1, 'Page ↗ button rendered beside HTML ↗');
  assert.equal(pageBtn1.textContent, 'Page ↗');

  const meta1 = row1.querySelector('.v2-report-meta').querySelector('.v2-dim');
  const expectedUpdatedTs = new Date(1800000500 * 1000).toLocaleString([], {
    month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit',
  });
  const oldCreatedTs = new Date(1700000000 * 1000).toLocaleString([], {
    month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit',
  });
  assert.ok(meta1.textContent.includes(expectedUpdatedTs), `expected updated_at (${expectedUpdatedTs}) in ${meta1.textContent}`);
  assert.equal(meta1.textContent.includes(oldCreatedTs), false, `must prefer updated_at over created_at (${oldCreatedTs})`);

  const pathEl1 = row1.querySelector('.v2-report-path');
  assert.ok(pathEl1, 'artifact_path rendered as metadata');
  assert.notEqual(pathEl1.tagName, 'A');
  assert.equal(pathEl1.textContent, 'programs/2026/12/quick/18--PROG01--home/artifacts/RPT001/index.html');
  assert.equal(row1.querySelector('.v2-report-error'), null);

  // Unlanded writing report RPT002: non-clickable <span> title, no HTML ↗ anchor, no also chip, keeps Page ↗.
  const row2 = rows[1];
  const title2 = row2.querySelector('.v2-report-title');
  assert.equal(title2.tagName, 'SPAN');
  const chips2 = row2.querySelectorAll('.v2-meta-chip').map(el => el.textContent);
  assert.equal(chips2.includes('also'), false);
  const actions2 = row2.querySelector('.v2-report-actions');
  assert.ok(actions2);
  assert.equal(actions2.querySelector('a'), null, 'unlanded writing report must not render HTML ↗ link');
  const pageBtn2 = actions2.querySelector('button');
  assert.equal(pageBtn2.textContent, 'Page ↗');

  // Clicking Page ↗ still routes to onOpenReport callback.
  pageBtn1.onclick({ stopPropagation() {} });
  assert.equal(openedReports.length, 1);
  assert.equal(openedReports[0].item.report_ap, '[ap:RPT001]');

  ctrl.destroy();
});

test('Proof 8b: Hover card renders Reports (N) after open Owed with clickable landed links and non-clickable writing entries', async () => {
  const nowSec = Math.floor(Date.now() / 1000);
  const cardPayload = {
    ok: true,
    available: true,
    found: true,
    program: '[ap:PROG02]',
    card: {
      program: '[ap:PROG02]',
      purpose_text: 'Track reports cleanly.',
      purpose_at: nowSec - 3600,
      progress_text: 'In progress.',
      progress_at: nowSec - 120,
      result_text: null,
      result_state: null,
      result_at: null,
      updated_at: nowSec - 60,
    },
    owed: [
      {
        owed_id: 'open-1',
        action_kind: 'action',
        text: 'Review the report.',
        state: 'open',
        owners: ['dan'],
      },
    ],
    reports: [
      {
        report_ap: '[ap:RPT001]',
        title: 'Architecture Review',
        home_program: '[ap:PROG01]',
        state: 'landed',
        address: 'https://host1-test.tailnet.ts.net:8505/r/RPT001/',
      },
      {
        report_ap: '[ap:RPT002]',
        title: 'Draft Wave Report',
        home_program: '[ap:PROG02]',
        state: 'writing',
        address: null,
      },
    ],
  };

  const { doc, host, timers, ctrl } = mountReportsHarness({
    reportsPayload: { ok: true, available: true, count: 0, items: [] },
    cardPayload,
  });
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

  const labels = hoverCard.querySelectorAll('.v2-card-label').map(el => el.textContent);
  const owedIdx = labels.indexOf('Owed (1)');
  const reportsIdx = labels.indexOf('Reports (2)');
  assert.ok(owedIdx >= 0, `expected Owed (1) in ${JSON.stringify(labels)}`);
  assert.ok(reportsIdx > owedIdx, `expected Reports (2) after Owed (1) in ${JSON.stringify(labels)}`);

  const reportRows = hoverCard.querySelectorAll('.v2-card-report-row');
  assert.equal(reportRows.length, 2);

  // Landed cross-program report: clickable link + also chip.
  const link1 = reportRows[0].querySelector('.v2-card-report-link');
  assert.ok(link1, 'landed report renders clickable link in hover card');
  assert.equal(link1.tagName, 'A');
  assert.equal(link1.href, 'https://host1-test.tailnet.ts.net:8505/r/RPT001/');
  assert.equal(link1.target, '_blank');
  assert.equal(link1.rel, 'noopener');
  assert.equal(link1.textContent, 'Architecture Review');
  const row1Chips = reportRows[0].querySelectorAll('.v2-meta-chip').map(el => el.textContent);
  assert.ok(row1Chips.includes('also'));

  // Writing report: non-clickable span + (being written), no <a>, no also chip.
  assert.equal(reportRows[1].querySelector('a'), null);
  const title2 = reportRows[1].querySelector('.v2-card-report-title');
  assert.ok(title2);
  assert.equal(title2.tagName, 'SPAN');
  assert.equal(title2.textContent, 'Draft Wave Report');
  assert.ok(reportRows[1].textContent.includes('(being written)') || reportRows[1].querySelectorAll('.v2-dim').some(el => el.textContent.includes('(being written)')));
  assert.equal(reportRows[1].querySelectorAll('.v2-meta-chip').length, 0);

  ctrl.destroy();
});
