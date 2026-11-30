'use strict';

// T25m: U25 §§6 and 14, P5.9. Load the shipped viewer and its real model as
// claude-sessions.test.cjs does. Only the DOM, transport and scoped counters are fixtures.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const staticRoot = path.join(__dirname, '../static');
const read = name => fs.readFileSync(path.join(staticRoot, name), 'utf8');
const scripts = [
  ['conversation-reader.js', read('conversation-reader.js')],
  ['conversation-row.js', read('conversation-row.js')],
  ['conversation.js', read('conversation.js')],
  ['conversation-rounds.js', read('conversation-rounds.js')],
  ['tool-record-text.js', fs.readFileSync(path.join(__dirname,
    '../../chrome-extension/codenomad-session-watcher/tool-record-text.js'), 'utf8')],
  ['tool-preview-core.js', fs.readFileSync(path.join(__dirname,
    '../../chrome-extension/codenomad-session-watcher/tool-preview-core.js'), 'utf8')],
  ['conversation-presenter.js', read('conversation-presenter.js')],
  ['conversation-selection.js', read('conversation-selection.js')],
  ['sessions.js', read('sessions.js')]
];
const envelope = fields => ({schemaVersion: 1, backend: 'claude', ...fields});
const session = {sessionRef: 'activity-session', uuid: 'activity-native', title: 'Activity boundary',
  source: 'host', role: 'Manager', executionId: 'activity-host', generation: 1,
  lifecycle: 'live', state: 'ready', scopes: [{scopeRef: 'activity-main', label: 'main'}]};
const row = (key, seq) => ({recordRef: key, uuid: 'uuid-' + key, seq, kind: 'assistant',
  status: 'stored', text: 'The primary turn ' + key, calls: []});
const activity = (key, after) => ({key, after, agent: 'activity-agent', ordinal: Number(key.slice(1)),
  type: 'text', text: 'The subagent is working.', time: 1800000000});

function fixture({events, entries, limits = {}}) {
  const elements = new Map();
  let response = {events, entries}, measuring = null, doc, api;
  // The exported renderActivity call and a real rows publication use the same
  // function. Stack scoping excludes the rest of presentRun, without patching it.
  const inActivity = () => measuring && /\bat renderActivity \(/.test(new Error().stack);
  const countMove = (host, node) => {
    if (host.id === 'history-events' && node.classList.contains('subagent-run') && inActivity())
      measuring.runMoves++;
  };
  class Element {
    constructor(tag = 'div') {
      this.tag = tag; this.nodeType = 1; this._children = []; this.parentNode = null;
      this.dataset = {}; this.attributes = {}; this._classes = new Set(); this._text = '';
      this.scrollTop = 0; this.clientHeight = 100; this.hidden = false; this.value = '';
      this.style = {setProperty: (key, value) => { this.attributes[key] = value; }};
      this.classList = {
        contains: key => this._classes.has(key),
        add: (...keys) => { for (const key of keys) this._classes.add(key); },
        remove: (...keys) => { for (const key of keys) this._classes.delete(key); },
        toggle: (key, force = !this._classes.has(key)) => {
          if (force) this._classes.add(key); else this._classes.delete(key);
          return !!force;
        }
      };
    }
    get children() {
      if (this.id === 'history-events' && inActivity()) measuring.childrenReads++;
      return this._children;
    }
    get nextElementSibling() {
      const siblings = this.parentNode?._children;
      return siblings ? siblings[siblings.indexOf(this) + 1] || null : null;
    }
    get ownerDocument() { return doc; }
    get className() { return [...this._classes].join(' '); }
    set className(value) { this._classes = new Set(String(value).split(/\s+/).filter(Boolean)); }
    get textContent() { return this._text + this._children.map(node => node.textContent).join(''); }
    set textContent(value) { this.replaceChildren(); this._text = String(value ?? ''); }
    append(...nodes) {
      for (const node of nodes) {
        if (node.tag === 'fragment') { this.append(...node._children.slice()); continue; }
        countMove(this, node);
        node.remove(); node.parentNode = this; this._children.push(node);
      }
    }
    prepend(node) { node.remove(); node.parentNode = this; this._children.unshift(node); }
    insertBefore(node, reference) {
      countMove(this, node);
      if (node === reference) return node;
      if (reference !== null && reference.parentNode !== this)
        throw Error('The insert reference is not a child of this host.');
      node.remove();
      const at = reference === null ? this._children.length : this._children.indexOf(reference);
      node.parentNode = this; this._children.splice(at, 0, node); return node;
    }
    replaceChildren(...nodes) {
      for (const node of this._children) node.parentNode = null;
      this._children = []; this._text = ''; this.append(...nodes);
    }
    replaceWith(node) {
      const parent = this.parentNode;
      if (parent) { parent.insertBefore(node, this); this.remove(); }
    }
    remove() {
      if (!this.parentNode) return;
      const siblings = this.parentNode._children;
      siblings.splice(siblings.indexOf(this), 1); this.parentNode = null;
    }
    setAttribute(key, value) { this.attributes[key] = String(value); }
    getAttribute(key) { return this.attributes[key] ?? null; }
    removeAttribute(key) { delete this.attributes[key]; }
    toggleAttribute(key, force = this.getAttribute(key) === null) {
      if (force) this.setAttribute(key, ''); else this.removeAttribute(key);
      return !!force;
    }
    hidePopover() {}
    matches() { return false; }
    get scrollHeight() {
      return this.id === 'history-viewport' ? el('history-events')._children.length * 100 : 100;
    }
    getBoundingClientRect() {
      const top = this.parentNode?.id === 'history-events'
        ? this.parentNode._children.indexOf(this) * 100 - el('history-viewport').scrollTop : 0;
      return {top, bottom: top + 100, height: 100};
    }
  }
  const el = name => {
    if (!elements.has(name)) { const node = new Element(); node.id = name; elements.set(name, node); }
    return elements.get(name);
  };
  doc = {hidden: false, defaultView: null, getElementById: el,
    createElement: tag => new Element(tag), createDocumentFragment: () => new Element('fragment')};
  const context = vm.createContext({
    TextEncoder, TextDecoder, AbortController, URLSearchParams, Response,
    Date: class extends Date { static now() { return 1800000000000; } },
    setTimeout: (callback, ms) => { if (ms === 0) queueMicrotask(callback); return 0; },
    clearTimeout() {}, setInterval() {},
    fetch: async url => {
      let data;
      if (url.startsWith('/api/claude/events')) data = envelope({
        sessionRef: session.sessionRef, scopeRef: 'activity-main', fileEpoch: 'activity-epoch',
        leafRef: 'activity-leaf', targetRef: 'activity-target', events: response.events,
        subagentActivity: response.entries,
        subagents: [{agent: 'activity-agent', index: 0, description: 'Activity boundary worker', state: 'running'}],
        branches: [], traces: [], diagnostics: [], status: 'complete', change: 'snapshot',
        hasMore: false, deltaCursor: 'activity-delta'
      });
      else if (url.startsWith('/api/opencode/')) data = {schemaVersion: 1, backend: 'opencode',
        sessions: [], status: 'complete', hasMore: false};
      else if (url.startsWith('/api/claude/sessions')) data = envelope({
        sessions: [session], status: 'complete', hasMore: false});
      else if (url === '/api/showcase') data = {schemaVersion: 1, showcase: {}};
      else data = envelope({epoch: 'activity-mail', revision: 1, selection: null});
      return new Response(JSON.stringify(data));
    }
  });
  // As in claude-sessions.test.cjs, attach the document only after loading the
  // shipped modules, so sessions.js does not auto-start an unrelated page.
  for (const [filename, source] of scripts) vm.runInContext(source, context, {filename});
  context.document = doc;
  api = context.opcClaudeHistory.create(doc, {limits});
  const arrayPrototype = vm.runInContext('Array.prototype', context);
  async function measure(action) {
    assert.equal(measuring, null, 'Counter scopes must not overlap.');
    const counts = {childrenReads: 0, runMoves: 0, orderIndexOf: 0};
    const order = api.conversationSnapshot().order;
    const descriptor = Object.getOwnPropertyDescriptor(arrayPrototype, 'indexOf');
    Object.defineProperty(arrayPrototype, 'indexOf', {...descriptor, value: function (...args) {
      if (this === order && inActivity()) counts.orderIndexOf++;
      return Reflect.apply(descriptor.value, this, args);
    }});
    measuring = counts;
    try { await action(); }
    finally {
      measuring = null;
      Object.defineProperty(arrayPrototype, 'indexOf', descriptor);
    }
    return counts;
  }
  return {api, el, measure, open: () => api.browse(session),
    next: (events, entries) => { response = {events, entries}; return api.page('delta', 'activity-delta'); }};
}

function childOrder(f) {
  const names = new Map([
    ...Array.from(f.api.state.rows, ([key, value]) => [value.node, key]),
    ...Array.from(f.api.state.runs, ([after, run]) => [run.node, 'run:' + (after || 'start')])
  ]);
  return f.el('history-events').children.map(node => names.get(node) ?? 'unexpected element');
}

async function prove(t, f, counts, expectedOrder, expectedCounts) {
  const order = childOrder(f);
  t.diagnostic(JSON.stringify({case: t.name, order, counts, expectedCounts}));
  await t.test('D1: the final element order is the expected placement', () => {
    assert.deepEqual(order, expectedOrder);
  });
  await t.test('D2: only misplaced activity runs move', () => {
    assert.equal(counts.runMoves, expectedCounts.runMoves);
  });
  await t.test('D2: placement never reads the conversation host children', () => {
    assert.equal(counts.childrenReads, expectedCounts.childrenReads);
  });
  await t.test('D2: order indexOf runs once per position mismatch, never per matching position', () => {
    assert.equal(counts.orderIndexOf, expectedCounts.orderIndexOf);
  });
}

test('T25m P5.9: runs after numeric seq rows use their model positions', async t => {
  const f = fixture({events: [row('r41', 41), row('r42', 42), row('r43', 43), row('r44', 44)],
    entries: [activity('a1', 'r41'), activity('a2', 'r43'), activity('a3', 'r44')]});
  const counts = await f.measure(f.open);
  await prove(t, f, counts, ['r41', 'run:r41', 'r42', 'r43', 'run:r43', 'r44', 'run:r44'],
    {childrenReads: 0, runMoves: 3, orderIndexOf: 0});
});

test('T25m P5.9: null seq rows fall back only when position zero holds another key', async t => {
  const f = fixture({events: [row('n0', null), row('n1', null), row('n2', null)],
    entries: [activity('a1', 'n0'), activity('a2', 'n1'), activity('a3', 'n2')]});
  const counts = await f.measure(f.open);
  assert.equal(f.api.conversationSnapshot().coverage.lo, null);
  await prove(t, f, counts, ['n0', 'run:n0', 'n1', 'run:n1', 'n2', 'run:n2'],
    {childrenReads: 0, runMoves: 3, orderIndexOf: 2});
});

test('T25m P5.9: placeNew appends a numeric row after a null seq tail and lookup falls back', async t => {
  const entries = [activity('a1', 'r30'), activity('a2', 'null-tail')];
  const f = fixture({events: [row('r30', 30), row('null-tail', null)], entries});
  await f.open();
  const counts = await f.measure(() => f.next([row('r31', 31)], [...entries, activity('a3', 'r31')]));
  const {order, rowsById, coverage} = f.api.conversationSnapshot();
  assert.deepEqual(Array.from(order), ['r30', 'null-tail', 'r31'], 'Use the real placeNew order.');
  assert.equal(rowsById.get('r31').seq - coverage.lo, 1, 'The numeric position is not its actual index 2.');
  await prove(t, f, counts, ['r30', 'run:r30', 'null-tail', 'run:null-tail', 'r31', 'run:r31'],
    {childrenReads: 0, runMoves: 1, orderIndexOf: 2});
});

test('T25m P5.9: unknown and genuinely evicted after keys skip placement', async t => {
  // A fixture-only resident limit drives the existing eviction path; this test
  // does not demand a product cap or change any production limit.
  const entries = [activity('a1', 'r0'), activity('a2', 'never-resident'), activity('a3', 'r1')];
  const f = fixture({events: [row('r0', 0), row('r1', 1)], entries, limits: {maxResidentRows: 2}});
  await f.open();
  const evictedRun = f.api.state.runs.get('r0').node;
  const counts = await f.measure(() => f.next([row('r2', 2)], entries));
  assert.equal(f.api.conversationSnapshot().rowsById.has('r0'), false, 'The actual model evicted r0.');
  assert.equal(f.api.state.runs.has('never-resident'), false);
  assert.equal(f.api.state.runs.has('r0'), false);
  assert.equal(evictedRun.parentNode, null);
  await prove(t, f, counts, ['r1', 'run:r1', 'r2'],
    {childrenReads: 0, runMoves: 0, orderIndexOf: 2});
});

test('T25m P5.9: the session-start run uses coverage atStart without an after lookup', async t => {
  const f = fixture({events: [row('r0', 0), row('r1', 1)], entries: [activity('a1', null)]});
  const counts = await f.measure(f.open);
  assert.equal(f.api.conversationSnapshot().coverage.atStart, true);
  await prove(t, f, counts, ['run:start', 'r0', 'r1'],
    {childrenReads: 0, runMoves: 1, orderIndexOf: 0});
});

test('T25m P5.9: a second rows page leaves every already placed run unmoved', async t => {
  const events = [row('r0', 0), row('r1', 1), row('r2', 2), row('r3', 3)];
  const entries = [activity('a1', null), activity('a2', 'r0'), activity('a3', 'r2'), activity('a4', 'r3')];
  const f = fixture({events, entries});
  await f.open();
  const expectedOrder = ['run:start', 'r0', 'run:r0', 'r1', 'r2', 'run:r2', 'r3', 'run:r3'];
  assert.deepEqual(childOrder(f), expectedOrder, 'Every run is already in its expected position.');
  const version = f.api.conversationSnapshot().version;
  const counts = await f.measure(() => f.next(events, entries));
  assert.ok(f.api.conversationSnapshot().version > version, 'A real second page was published.');
  await prove(t, f, counts, expectedOrder, {childrenReads: 0, runMoves: 0, orderIndexOf: 0});
});
