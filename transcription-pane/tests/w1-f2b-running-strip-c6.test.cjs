// W1-F2b P4. Real running-strip.js and program-shape.js in the sibling test's
// small DOM and deterministic timer harness, on desktop and phone root IDs.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, '../static/running-strip.js'), 'utf8');
const shapeSource = fs.readFileSync(path.join(__dirname, '../static/program-shape.js'), 'utf8');

class Node {
  constructor(tag = 'div', doc = null) {
    this.tag = tag; this.doc = doc; this.children = []; this.parentNode = null;
    this.dataset = {}; this.attributes = {}; this.hidden = false; this.content = '';
    this.className = ''; this.title = ''; this.listeners = new Map();
    this.style = {setProperty(key, value) { this[key] = value; }};
  }
  get textContent() { return this.content + this.children.map(child => child.textContent).join(''); }
  set textContent(value) { this.content = String(value); for (const child of this.children) child.parentNode = null; this.children = []; }
  get firstChild() { return this.children[0] || null; }
  get lastChild() { return this.children.at(-1) || null; }
  get isConnected() { let node = this; while (node.parentNode) node = node.parentNode; return node === this.doc?.root; }
  get offsetWidth() { return 300; }
  get offsetHeight() { return 80; }
  append(...nodes) { for (const node of nodes) { node.remove(); node.parentNode = this; this.children.push(node); } }
  replaceChildren(...nodes) { for (const child of this.children) child.parentNode = null; this.children = []; this.append(...nodes); }
  remove() { if (this.parentNode) { const parent = this.parentNode; parent.children.splice(parent.children.indexOf(this), 1); this.parentNode = null; } }
  setAttribute(key, value) { this.attributes[key] = String(value); }
  getAttribute(key) { return this.attributes[key] ?? null; }
  addEventListener(name, callback) { this.listeners.set(name, callback); }
  querySelector(selector) {
    const cls = selector.slice(1);
    const walk = node => {
      if (String(node.className).split(' ').includes(cls)) return node;
      for (const child of node.children) { const result = walk(child); if (result) return result; }
      return null;
    };
    return walk(this);
  }
  getBoundingClientRect() { return {left: 10, top: 40, bottom: 56}; }
  contains(node) { for (let at = node; at; at = at.parentNode) if (at === this) return true; return false; }
}

function fixture({snapshot, recent = null, phone = false, now = 100_000_000} = {}) {
  const state = {snapshot, recent, now, timers: new Map(), nextId: 0};
  const doc = {hidden: false, listeners: new Map(),
    body: {classList: {contains: name => name === 'claude-mode' && !phone}},
    location: {pathname: phone ? '/m' : '/'}, defaultView: {innerWidth: 1200, innerHeight: 800, addEventListener() {}},
    addEventListener(name, callback) { this.listeners.set(name, callback); }};
  doc.createElement = tag => new Node(tag, doc);
  doc.createTextNode = text => { const node = new Node('#text', doc); node.textContent = text; return node; };
  const root = new Node('body', doc); doc.root = root;
  const box = new Node('section', doc); box.id = phone ? 'm-running-strip' : 'running-strip'; box.hidden = true;
  const head = new Node('div', doc); head.className = 'rs-head';
  const toggle = new Node('button', doc); toggle.className = 'rs-toggle'; toggle.textContent = '▾ Running';
  const summary = new Node('span', doc); summary.className = 'rs-summary dim'; head.append(toggle, summary);
  const list = new Node('div', doc); list.className = 'rs-list';
  const card = new Node('div', doc); card.className = 'rs-card'; card.hidden = true;
  root.append(box); box.append(head, list, card);
  doc.getElementById = id => id === box.id ? box : null;
  const sidebar = {
    running() { if (state.snapshot === 'throws') throw new Error('Fixture running feed threw'); return state.snapshot; },
    recent() { if (state.recent === 'throws') throw new Error('Fixture recent feed threw'); return state.recent; },
    openRunning: key => ({key, role: 'conductor', name: 'Fixture Conductor'}),
    runningEntry: () => null,
  };
  const schedule = (callback, ms, every = 0) => {
    state.timers.set(++state.nextId, {callback, at: state.now + ms, every});
    return state.nextId;
  };
  const timers = {
    setTimeout: (callback, ms) => schedule(callback, ms), clearTimeout: id => state.timers.delete(id),
    setInterval: (callback, ms) => schedule(callback, ms, ms), clearInterval: id => state.timers.delete(id),
  };
  const advance = ms => {
    const end = state.now + ms;
    for (;;) {
      const next = [...state.timers].filter(([, timer]) => timer.at <= end).sort((a, b) => a[1].at - b[1].at)[0];
      if (!next) break;
      const [id, timer] = next; state.now = timer.at;
      if (timer.every) timer.at += timer.every; else state.timers.delete(id);
      timer.callback();
    }
    state.now = end;
  };
  const storage = {getItem: () => null, setItem() {}};
  const context = {JSON, Date: class extends Date { static now() { return state.now; } }, Math, Object, String, Number, Map, Array};
  context.globalThis = context;
  vm.runInNewContext(shapeSource + '\n' + source, context);
  const strip = context.opcRunningStrip.mount(doc, {
    rootId: box.id,
    frame: () => ({contentWindow: {opcSidebar: state.snapshot === 'none' ? undefined : sidebar}}),
    storage, timers, clock: () => state.now, gauges: null, revealPane() {},
    ...(phone ? {enabled: () => true, visible: () => !doc.hidden, touch: true,
      showEntry() {}, openEntry: key => ({key, role: 'conductor', name: 'Fixture Conductor'})} : {}),
  });
  return {doc, box, toggle, summary, list, card, strip, state, advance};
}

const live = items => ({schemaVersion: 1, source: 'live', items});
function conductorProgram(core, backend, number) {
  const name = backend + ' program', handle = '[ap:' + core + ']';
  return {key: 'p:' + core, kind: 'full', name, handle, busy: 1, waiting: 0, title: name,
    lines: [handle + ' · full program · 1 session', backend + ' · Conductor -' + String(number).padStart(3, '0')],
    sessions: [{key: 's:' + backend + number,
      text: 'Conductor: ' + handle + '-' + String(number).padStart(3, '0') + ' · busy', waits: []}],
    opens: 'its Conductor'};
}
const SNAP = live([
  conductorProgram('CLAUDE', 'Claude Code', 69),
  conductorProgram('OPEN12', 'OpenCode', 12),
  conductorProgram('NEON72', 'Neon', 72),
]);
const rows = f => f.list.children.filter(node => node.className === 'rs-line');
const names = f => rows(f).map(row => row.querySelector('.rs-name').textContent);

test('retained_rows_stay_marked_stale_never_relabeled_live_on_unavailable_or_throw', () => {
  const f = fixture({snapshot: SNAP}), mounted = rows(f), errors = [];
  assert.equal(mounted.length, 3);
  for (const snapshot of [
    'throws',
    {schemaVersion: 1, source: 'unavailable', error: 'Fixture inventory is unreadable', items: []},
    {schemaVersion: 1, source: 'stale', error: 'Fixture Antigravity feed is silent', items: SNAP.items.slice(0, 1)},
    {schemaVersion: 1, source: 'loading', items: [conductorProgram('NOISE1', 'Not observed', 1)]},
    'none',
    {schemaVersion: 2, items: []},
  ]) {
    f.state.snapshot = snapshot;
    f.strip.tick();
    f.advance(45_000);
    assert.equal(f.box.hidden, false);
    assert.deepEqual(rows(f), mounted, 'Failed reads cannot remove, replace or reorder the held rows');
    assert.deepEqual(names(f), SNAP.items.map(item => item.name));
    const label = typeof snapshot === 'string' ? snapshot : snapshot.source || 'invalid schema';
    if (f.box.dataset.source !== 'stale') errors.push(label + ': dataset.source is ' + f.box.dataset.source + '; expected stale');
    if (f.summary.textContent !== '· 3 · stale') errors.push(label + ': summary is ' + f.summary.textContent + '; expected · 3 · stale');
    if (!f.summary.title) errors.push(label + ': stale diagnostic title is empty');
  }
  f.state.snapshot = SNAP; f.strip.tick();
  assert.deepEqual(rows(f), mounted);
  if (f.box.dataset.source !== 'live') errors.push('Recovery did not restore dataset.source to live');
  assert.equal(f.summary.textContent, '· 3');
  assert.equal(f.summary.title, '');
  // A later live absence must get its own entire hold, not inherit a failed tick's age.
  f.state.snapshot = live([SNAP.items[0]]); f.strip.tick();
  f.advance(29_999); assert.deepEqual(rows(f), mounted);
  f.advance(1); assert.deepEqual(rows(f), [mounted[0]]);
  assert.deepEqual(errors, []);
});

test('initial_throw_or_error_surfaces_unavailable_while_initial_loading_stays_hidden', () => {
  const errors = [];
  for (const snapshot of [
    'throws', {schemaVersion: 1, source: 'unavailable', error: 'Fixture first inventory failed', items: []},
  ]) {
    const f = fixture({snapshot});
    if (f.box.hidden !== false) errors.push('Initial explicit failure is hidden');
    if (f.box.dataset.source !== 'unavailable') errors.push('Initial explicit failure has no unavailable source marker');
    if (f.summary.textContent !== '· Programs list not loaded') errors.push('Initial explicit failure lacks unavailable status text');
    if (!f.summary.title) errors.push('Initial explicit failure has no diagnostic title');
  }
  for (const snapshot of [
    {schemaVersion: 1, source: 'loading', items: []}, 'none', {schemaVersion: 2, items: []},
  ]) assert.equal(fixture({snapshot}).box.hidden, true, 'Keep the existing initial-load hidden rules');

  const recent = live([{key: 'p:DONE01', kind: 'quick', name: 'Finished fixture',
    title: 'Finished fixture', busy: 0, waiting: 0, lines: [], sessions: [], opens: 'its Conductor',
    endedAt: 100_000 - 60, lastAt: 100_000 - 60}]);
  const f = fixture({snapshot: SNAP, recent});
  const recentSummary = f.list.querySelector('.rs-recent-summary');
  assert.ok(recentSummary, 'The healthy finished list is mounted before its reader throws');
  f.state.recent = 'throws'; f.strip.tick();
  if (!recentSummary.title.includes('Fixture recent feed threw')) errors.push('readRecent silently swallowed its exception');
  f.state.recent = recent; f.strip.tick();
  assert.equal(recentSummary.title, '', 'A valid recent read clears the diagnostic');
  assert.deepEqual(errors, []);
});

test('desktop_and_phone_running_strip_preserve_conductor_names_and_stale_banner', () => {
  const errors = [], projections = [];
  for (const phone of [false, true]) {
    const f = fixture({snapshot: SNAP, phone}), label = phone ? 'phone /m' : 'desktop';
    assert.equal(f.box.id, phone ? 'm-running-strip' : 'running-strip');
    assert.equal(f.doc.getElementById(f.box.id), f.box);
    assert.equal(f.box.hidden, false);
    assert.deepEqual(names(f), SNAP.items.map(item => item.name));
    const mounted = rows(f), conductorNames = [];
    for (const [index, row] of mounted.entries()) {
      if (phone) row.onclick(); else row.onfocus();
      const line = f.card.querySelector('.rs-card-session');
      assert.ok(line, label + ': the real details card must name its Conductor');
      assert.equal(line.textContent, SNAP.items[index].sessions[0].text);
      conductorNames.push(line.textContent);
    }
    projections.push(conductorNames);
    f.state.snapshot = {schemaVersion: 1, source: 'stale', error: 'Fixture Antigravity feed is silent', items: []};
    f.strip.tick(); f.advance(45_000);
    assert.equal(f.box.hidden, false);
    assert.deepEqual(rows(f), mounted);
    assert.deepEqual(names(f), SNAP.items.map(item => item.name));
    if (f.box.dataset.source !== 'stale') errors.push(label + ': retained rows are not marked stale');
    if (f.summary.textContent !== '· 3 · stale') errors.push(label + ': stale banner is missing');
    if (!f.summary.title) errors.push(label + ': stale diagnostic title is empty');
  }
  assert.deepEqual(projections[0], projections[1], 'Both containers preserve exactly the same Conductor names');
  assert.deepEqual(errors, []);
});
