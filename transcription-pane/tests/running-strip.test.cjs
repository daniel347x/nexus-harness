// The Running strip (static/running-strip.js) at the top of the desktop dictation pane: the production module in a small
// DOM double, fed opcSidebar.running snapshots as sessions.js shapes them (its own side: claude-live-sessions.test.cjs,
// "Running strip:"). No server, no frame page, no network.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const {inject} = require('./_app_metadata_fixture.cjs');
const source = fs.readFileSync(path.join(__dirname, '../static/running-strip.js'), 'utf8');
const shapeSource = fs.readFileSync(path.join(__dirname, '../static/program-shape.js'), 'utf8');
const html = fs.readFileSync(path.join(__dirname, '../static/index.html'), 'utf8');

class Node {
  constructor(tag = 'div', doc = null) { this.tag = tag; this.doc = doc; this.children = []; this.parentNode = null; this.dataset = {}; this.attributes = {}; this.style = {setProperty(k, v) { this[k] = v; }}; this.hidden = false; this.content = ''; this.className = ''; this.listeners = new Map(); }
  get textContent() { return this.content + this.children.map(c => c.textContent).join(''); }
  set textContent(v) { this.content = String(v); for (const c of this.children) c.parentNode = null; this.children = []; }
  get firstChild() { return this.children[0] || null; }
  get lastChild() { return this.children.at(-1) || null; }
  get isConnected() { let n = this; while (n.parentNode) n = n.parentNode; return n === this.doc?.root; }
  get offsetWidth() { return 300; }
  get offsetHeight() { return 80; }
  append(...nodes) { for (const n of nodes) { n.remove(); n.parentNode = this; this.children.push(n); } }
  replaceChildren(...nodes) { for (const c of this.children) c.parentNode = null; this.children = []; this.append(...nodes); }
  remove() { if (this.parentNode) { const p = this.parentNode; p.children.splice(p.children.indexOf(this), 1); this.parentNode = null; } }
  setAttribute(k, v) { this.attributes[k] = String(v); }
  getAttribute(k) { return this.attributes[k] ?? null; }
  addEventListener(name, f) { this.listeners.set(name, f); }
  querySelector(sel) { const cls = sel.slice(1); const walk = n => { if (String(n.className).split(' ').includes(cls)) return n; for (const c of n.children) { const hit = walk(c); if (hit) return hit; } return null; }; return walk(this); }
  getBoundingClientRect() { return {left: 10, top: 40, bottom: 56}; }
  contains(node) { for (let at = node; at; at = at.parentNode) if (at === this) return true; return false; }
}

function fixture({snapshot = null, recent = null, entries = {}, mode = true, opened = key => ({key, role: 'conductor', name: 'x'}), stored = {}, withGauges = false, missingGauges = [], now = 0, phone = false, shape = null, metadata = null} = {}) {
  const doc = {hidden: false, listeners: new Map(), body: {classList: {contains: c => c === 'claude-mode' && fixture.mode}},
    defaultView: {innerWidth: 1200, innerHeight: 800, addEventListener() {}}, addEventListener(name, f) { this.listeners.set(name, f); }};
  fixture.mode = mode;
  doc.createElement = tag => new Node(tag, doc);
  doc.createTextNode = text => { const node = new Node('#text', doc); node.textContent = text; return node; };
  // The strip's markup exactly as index.html carries it (classes and order).
  const root = new Node('body', doc); doc.root = root;
  const box = new Node('section', doc); box.id = 'running-strip'; box.hidden = true; root.append(box);
  const head = new Node('div', doc); head.className = 'rs-head';
  const toggle = new Node('button', doc); toggle.className = 'rs-toggle'; toggle.textContent = '▾ Running';
  const summary = new Node('span', doc); summary.className = 'rs-summary dim'; head.append(toggle, summary);
  const list = new Node('div', doc); list.className = 'rs-list';
  const card = new Node('div', doc); card.className = 'rs-card'; card.hidden = true;
  box.append(head, list, card);
  doc.getElementById = id => (id === 'running-strip' ? box : null);
  const state = {snapshot, recent, entries, actions: [], programs: [], reveals: [], opens: [], reportOpens: [], mobileOpens: [], reads: 0, shown: true, timers: new Map(), id: 0, now};
  const sidebar = {running: () => { state.reads++; if (state.snapshot === 'throws') throw new Error('frame is changing'); return state.snapshot; },
    openRunning: key => { state.opens.push(key); return opened(key); }, recent: () => state.recent,
    openReports: (core, anchor) => state.reportOpens.push([core, anchor]),
    runningEntry: key => state.entries[key] || null,
    runningAction: async (key, action) => { state.actions.push([key, action]); if (action === 'star') state.entries[key].starred = !state.entries[key].starred; if (action === 'pin') state.entries[key].pinned = !state.entries[key].pinned; }};
  const schedule = (f, ms, every = 0) => { state.timers.set(++state.id, {f, at: state.now + ms, every}); return state.id; };
  const timers = {setTimeout: (f, ms) => schedule(f, ms), clearTimeout: id => state.timers.delete(id),
    setInterval: (f, ms) => schedule(f, ms, ms), clearInterval: id => state.timers.delete(id)};
  const advance = ms => {
    const end = state.now + ms;
    for (;;) {
      const next = [...state.timers].filter(([, timer]) => timer.at <= end).sort((a, b) => a[1].at - b[1].at)[0];
      if (!next) break;
      const [id, timer] = next; state.now = timer.at;
      if (timer.every) timer.at += timer.every; else state.timers.delete(id);
      timer.f();
    }
    state.now = end;
  };
  const gauges = withGauges ? {syncs: [], drops: [], slots: new Map(),
    slot(key) { if (missingGauges.includes(key)) return null; if (this.slots.has(key)) return this.slots.get(key); const node = new Node('canvas', doc); node.style.width = '48px'; this.slots.set(key, node); return node; },
    sync(items, visible, ended = []) { this.syncs.push({items: Array.from(items), visible, ...(ended.length ? {ended: Array.from(ended)} : {})}); return false; },
    drop(key) { this.drops.push(key); this.slots.delete(key); }} : null;
  if (phone && gauges) {
    gauges.roles = new Node('span', doc); gauges.key = new Node('div', doc);
    gauges.card = key => { const n = new Node('div', doc); n.textContent = 'Tokens for ' + key; return [n]; };
    gauges.keyCard = () => { const n = new Node('div', doc); n.textContent = 'Token gauges: the key'; return [n]; };
  }
  const storage = {data: new Map(Object.entries(stored)), getItem(k) { return this.data.get(k) ?? null; }, setItem(k, v) { this.data.set(k, v); }};
  const ctx = {JSON, Date: class extends Date { static now() { return state.now; } }, Math, Object, String, Number, Map, Array}; ctx.globalThis = ctx;
  inject(ctx);                     // the page's one App metadata payload, as app-metadata.js provides it
  if (metadata) ctx.opcAppMetadata = {get: () => metadata};   // a payload that declares a grammar of its own
  // MA: the sidebar's opcSidebar.programShape (a read per pinned program card) and the page's program-shape.js renderer.
  if (shape) { state.shapeReads = []; sidebar.programShape = core => { state.shapeReads.push(core); return shape(core); }; vm.runInNewContext(shapeSource, ctx); }
  vm.runInNewContext(source, ctx);
  const strip = ctx.opcRunningStrip.mount(doc, {frame: () => ({contentWindow: {opcSidebar: state.snapshot === 'none' ? undefined : sidebar}}), storage, timers,
    revealPane: pane => state.reveals.push(pane), gauges, clock: () => state.now,
    ...(phone ? {enabled: () => true, visible: () => state.shown && !doc.hidden, touch: true,
      revealPane: () => {}, showEntry: key => state.programs.push(key), openEntry: key => { state.mobileOpens.push(key); return opened(key); }} : {})});
  const fire = () => advance(120);
  return {doc, box, toggle, summary, list, card, strip, state, storage, fire, advance, gauges, api: ctx.opcRunningStrip};
}
const program = (key, kind, name, extra = {}) => ({key, kind, name, handle: '[ap:' + key.slice(2) + ']', busy: 1, waiting: 0, title: name,
  lines: ['[ap:' + key.slice(2) + '] · ' + kind + ' program · from Manager-Session-305 · 3 sessions', 'First: Wed Nov 18, 4:20 PM ET', 'Last: Wed Nov 18, 4:31 PM ET'],
  sessions: [{key: 's:cc-1', text: 'Conductor: [ap:' + key.slice(2) + ']-001 · waiting', waits: ['🔔 waits on build it · Quick worker · [ap:' + key.slice(2) + '] · socket [ap:SOCKQW] — not blocking']},
    {key: 's:cc-2', text: 'Quick worker: [ap:SOCKQW] · build it · busy', waits: []}], opens: 'its Conductor', ...extra});
const live = items => ({schemaVersion: 1, source: 'live', items});
const SNAP = live([program('p:FULL01', 'full', 'Full one'), program('p:QUIK01', 'quick', 'Quick one', {busy: 1, waiting: 1}),
  {key: 's:cc-9', kind: 'quick-worker', name: 'Strip job', handle: '[ap:SOCKST]', busy: 0, waiting: 1, title: 'Strip job', lines: ['Quick worker · Claude Code · [ap:SOCKST]'], sessions: [], opens: 'it'}]);
// An rs-line is now a group: its content cells live inside the one entry button (the select box, ⋯ menu and seal are its siblings).
const entry = row => row.children.find(c => c.className === 'rs-entry');
const names = f => f.list.children.map(r => [r.dataset.kind, entry(r).children.find(c => c.className === 'rs-name').textContent, r.querySelector('.rs-state').textContent]);
const cell = row => entry(row).children.find(c => c.className === 'rs-progress');

test('index.html carries the strip at the top of the dictation pane, right under its title, with its stylesheet and script', () => {
  const at = html.indexOf('<div class="pane-title">Dictation</div>'), strip = html.indexOf('<section id="running-strip"'), target = html.indexOf('<section id="target-row"');
  assert.ok(at > 0 && at < strip && strip < target, 'title, then the strip, then the target row');
  assert.match(html, /<link rel="stylesheet" href="running-strip\.css">/);
  assert.ok(html.indexOf('<script src="running-strip.js"></script>') > html.indexOf('<script src="app.js"></script>'));
  for (const cls of ['rs-head', 'rs-toggle', 'rs-summary', 'rs-list', 'rs-card']) assert.match(html.slice(strip, target), new RegExp('class="' + cls + '[" ]'));
});

test('Claude mode shows one small line per running item, in the order Programs gives, coloured by kind; OpenCode mode hides it', () => {
  const f = fixture({snapshot: SNAP});
  assert.equal(f.box.hidden, false);
  assert.equal(f.toggle.textContent, '▾ Running'); assert.equal(f.toggle.getAttribute('aria-expanded'), 'true');
  assert.equal(f.summary.textContent, '· 3');
  assert.deepEqual(names(f), [['full', 'Full one', 'busy'], ['quick', 'Quick one', '1 busy · 1 waiting'], ['quick-worker', 'Strip job', 'waiting']]);
  assert.equal(f.list.hidden, false);
  assert.match(f.list.children[1].getAttribute('aria-label'), /^quick program: Quick one, 1 busy · 1 waiting\. Opens its Conductor in the Conversation pane$/);
  fixture.mode = false; f.strip.tick(true); assert.equal(f.box.hidden, true, 'the legacy OpenCode surface has no Programs list to read');
});

test('spanText floors the first-to-latest activity span at every unit boundary and keeps two units from an hour up', () => {
  const {spanText} = fixture({snapshot: SNAP}).api, first = 1700000000;
  for (const [seconds, expected] of [
    [0, '<1m'], [0.5, '<1m'], [59.999, '<1m'], [60, '1m'], [119.999, '1m'], [3599.999, '59m'],
    [3600, '1h 0m'], [3659.999, '1h 0m'], [3660, '1h 1m'], [7 * 3600 + 30 * 60 + 59, '7h 30m'],
    [86400 - 1, '23h 59m'], [86400, '1d 0h'], [86400 + 3599, '1d 0h'], [3 * 86400 + 7 * 3600 + 3599, '3d 7h'],
    [7 * 86400 - 1, '6d 23h'], [7 * 86400, '1w 0d'], [8 * 86400 - 1, '1w 0d'],
    [14 * 86400, '2w 0d'], [17 * 86400 + 86399, '2w 3d'],
  ]) assert.equal(spanText(first, first + seconds), expected, String(seconds) + ' seconds');
  assert.equal(spanText(0, 3600), '1h 0m', 'zero is a valid numeric endpoint');
  for (const invalid of [undefined, null, '', '1700000000', NaN, Infinity, -Infinity]) {
    assert.equal(spanText(invalid, first), null, 'unknown first: ' + String(invalid));
    assert.equal(spanText(first, invalid), null, 'unknown last: ' + String(invalid));
  }
  assert.equal(spanText(first, first - 0.5), null, 'inverted, even within a minute');
  assert.equal(spanText(-Number.MAX_VALUE, Number.MAX_VALUE), null, 'a non-finite difference');
});

for (const withGauges of [false, true]) test('activity spans are appended last, labelled and updated on running and Recently finished rows ' + (withGauges ? 'with gauges' : 'without gauges'), () => {
  const now = 100_000_000, lastAt = now / 1000 - 600, firstAt = lastAt - 7 * 3600 - 30 * 60;
  const running = program('p:SPAN01', 'full', 'Span one', {firstAt, lastAt});
  const recent = live([finished('p:DONE01', 'quick', 'Done one', lastAt, {firstAt: lastAt - 86400, lastAt}),
    finished('p:NONE01', 'full', 'Unknown span', lastAt - 1)]);
  const f = fixture({snapshot: live([running, SNAP.items[2]]), recent, now, withGauges});
  const row = f.list.children[0], span = row.querySelector('.rs-span'), listR = f.list.querySelector('.rs-recent-list'), ended = listR.children[0];
  assert.equal(span, entry(row).lastChild); assert.equal(span.textContent, '7h 30m'); assert.equal(span.hidden, false);
  assert.equal(span.title, '7h 30m from first to latest activity');
  assert.match(row.getAttribute('aria-label'), /, 7h 30m from first to latest activity\. Opens/);
  assert.deepEqual(entry(row).children.map(c => c.className), [...(withGauges ? [''] : []), 'rs-name', 'rs-progress', 'rs-note', 'rs-span']);
  assert.ok(row.querySelector('.rs-row-marks').contains(row.querySelector('.rs-state')), 'marks sit beside the Reports button, outside the entry button');
  assert.equal(entry(row).firstChild.tag, withGauges ? 'canvas' : 'span', 'the gauge stays first; without it, the name stays first');
  assert.equal(f.list.children[1].querySelector('.rs-span').hidden, true, 'an unknown running span is hidden');
  assert.equal(entry(ended).lastChild.className, 'rs-span'); assert.equal(entry(ended).lastChild.textContent, '1d 0h'); assert.equal(entry(ended).lastChild.hidden, false);
  assert.match(ended.getAttribute('aria-label'), /, 1d 0h from first to latest activity\. Opens/);
  assert.equal(entry(ended).lastChild.title, '1d 0h from first to latest activity');
  assert.equal(listR.children[1].querySelector('.rs-span').hidden, true, 'an unknown finished span is hidden too');
  f.state.snapshot = live([{...running, lastAt: lastAt + 60}, SNAP.items[2]]); f.strip.tick();
  assert.equal(f.list.children[0], row); assert.equal(span.textContent, '7h 31m', 'the existing row follows latest activity');
  f.state.snapshot = live([{...running, lastAt: null}, SNAP.items[2]]); f.strip.tick();
  assert.equal(span.hidden, true); assert.equal(span.textContent, ''); assert.equal(span.title, '');
  assert.doesNotMatch(row.getAttribute('aria-label'), /from first to latest activity/);
  f.state.recent = live([{...recent.items[0], lastAt: null}, recent.items[1]]); f.strip.tick();
  assert.equal(listR.children[0], ended); assert.equal(entry(ended).lastChild.hidden, true);
  assert.doesNotMatch(ended.getAttribute('aria-label'), /from first to latest activity/);
});

test('one shared gauge track reserves the widest running or finished gauge, including rows with no slot', () => {
  const now = 100_000_000, last = now / 1000 - 60, running = SNAP.items.slice(0, 2);
  const recent = live([finished('s:worker-ended', 'quick-worker', 'Ended worker', last, {firstAt: last - 60, lastAt: last})]);
  const f = fixture({snapshot: live(running), recent, now, withGauges: true, missingGauges: [running[1].key]});
  assert.equal(f.box.style['--rs-gauge-track'], '54px', '48 pixels plus its existing 6 pixel gap');
  assert.equal(entry(f.list.children[1]).firstChild.className, 'rs-name', 'no placeholder was inserted in the DOM');
  f.gauges.slots.get('s:worker-ended').style.width = '62px'; f.strip.tick();
  assert.equal(f.box.style['--rs-gauge-track'], '68px', 'a wider finished canvas owns the same column on every row');
  f.gauges.slots.get('s:worker-ended').style.width = '50px'; f.strip.tick();
  assert.equal(f.box.style['--rs-gauge-track'], '56px', 'a changed bucket width is picked up by the existing tick');
  assert.equal(fixture({snapshot: SNAP}).box.style['--rs-gauge-track'], '0px', 'no gauges anywhere need no gauge column');
});

test('each span unit has its own class on running and finished rows, with the same plain text, title and accessible label', () => {
  const now = 100_000_000, end = now / 1000 - 600;
  const cases = [
    [17 * 86400, '2w 3d', [['rs-u-w', '2w'], ['rs-u-d', '3d']]],
    [3 * 86400 + 7 * 3600, '3d 7h', [['rs-u-d', '3d'], ['rs-u-h', '7h']]],
    [7 * 3600 + 30 * 60, '7h 30m', [['rs-u-h', '7h'], ['rs-u-m', '30m']]],
    [3600, '1h 0m', [['rs-u-h', '1h'], ['rs-u-m', '0m']]],
    [27 * 60, '27m', [['rs-u-m', '27m']]],
    [30, '<1m', [['rs-u-m', '<1m']]],
    [null, null, []],
  ];
  const running = cases.map(([seconds], i) => program('p:TONE0' + i, 'full', 'Tone ' + i, {firstAt: seconds === null ? null : end - seconds, lastAt: end}));
  const recent = cases.map(([seconds], i) => finished('p:ENDU0' + i, 'quick', 'Ended tone ' + i, end, {firstAt: seconds === null ? null : end - seconds, lastAt: end}));
  const f = fixture({snapshot: live(running), recent: live(recent), now, stored: {pane_running_recent_count: '30'}});
  const rows = [...f.list.children.filter(row => row.className === 'rs-line'), ...f.list.querySelector('.rs-recent-list').children];
  for (const [i, row] of rows.entries()) {
    const [, text, units] = cases[i % cases.length], span = row.querySelector('.rs-span');
    assert.equal(span.className, 'rs-span'); assert.equal(span.textContent, text || '');
    assert.deepEqual(span.children.filter(n => n.tag === 'span').map(n => [n.className, n.textContent]), units);
    assert.deepEqual(span.children.filter(n => n.tag === '#text').map(n => n.textContent), units.length === 2 ? [' '] : [], 'exactly one space between parts');
    assert.equal(span.hidden, text === null); assert.equal(span.title, text ? text + ' from first to latest activity' : '');
    if (text) assert.ok(row.getAttribute('aria-label').includes(', ' + text + ' from first to latest activity. Opens'));
    else { assert.deepEqual(span.children, []); assert.doesNotMatch(row.getAttribute('aria-label'), /from first to latest activity/); }
  }
  f.state.snapshot = live([{...running[0], firstAt: null}]); f.strip.tick();
  assert.deepEqual(entry(f.list.children[0]).lastChild.children, [], 'an update to unknown removes the old tinted children');
});

test('phone mounting can run outside Claude mode and reads no source or tokens while its view or tab is hidden', () => {
  const f = fixture({snapshot: SNAP, phone: true, mode: false, withGauges: true}), rows = [...f.list.children], reads = f.state.reads;
  assert.equal(f.box.hidden, false); assert.equal(rows.length, 3);
  f.state.shown = false; f.state.snapshot = live([]); f.advance(60_000); f.strip.tick(true);
  assert.equal(f.state.reads, reads); assert.deepEqual(f.list.children, rows); assert.equal(f.gauges.syncs.at(-1).visible, false);
  f.state.shown = true; f.doc.hidden = true; f.advance(60_000); f.strip.tick(true);
  assert.equal(f.state.reads, reads, 'force does not bypass the phone visibility boundary');
  f.doc.hidden = false; f.state.snapshot = SNAP; f.strip.tick(true);
  assert.ok(f.state.reads > reads); assert.deepEqual(f.list.children, rows);
});

test('phone chart and key taps keep their own cards; an entry tap pins its full details without opening Chat', () => {
  const f = fixture({snapshot: SNAP, phone: true, mode: false, withGauges: true}), row = f.list.children[0], gauge = entry(row).firstChild;
  let stopped = false;
  gauge.onclick({stopPropagation() { stopped = true; }});
  assert.equal(stopped, true); assert.equal(f.card.hidden, false); assert.match(f.card.textContent, /Tokens for p:FULL01/);
  row.onpointerleave(); gauge.onpointerleave(); assert.equal(f.card.hidden, false, 'touch pointerleave does not erase a pinned card');
  assert.equal(f.card.lastChild.textContent, 'Close'); f.card.lastChild.onclick(); assert.equal(f.card.hidden, true);
  gauge.onclick({stopPropagation() {}}); gauge.onclick({stopPropagation() {}}); assert.equal(f.card.hidden, true, 'a second chart tap closes it');
  f.gauges.roles.onclick(); assert.equal(f.card.hidden, false); assert.match(f.card.textContent, /Token gauges: the key/);
  f.doc.listeners.get('pointerdown')({target: f.doc.root}); assert.equal(f.card.hidden, true);
  row.onclick(); assert.deepEqual(f.state.mobileOpens, []); assert.deepEqual(f.state.reveals, []);
  assert.equal(f.card.hidden, false); assert.equal(f.card.firstChild.textContent, 'Full one');
  assert.match(f.card.textContent, /from Manager-Session-305/); assert.match(f.card.textContent, /Active now/);
  assert.match(row.getAttribute('aria-label'), /Tap for details/);
  f.doc.listeners.get('keydown')({key: 'Escape'}); assert.equal(f.card.hidden, true);
  row.onclick(); f.card.querySelector('.rs-card-open').onclick();
  assert.deepEqual(f.state.mobileOpens, ['p:FULL01']); assert.equal(f.card.hidden, true);
});

test('phone running and Recently finished details carry complete names, progress and Programs lines, with every dismissal path', () => {
  const now = 100_000_000, name = 'The full program name that must never be cropped in its details';
  const progress = {text: '~45% · The complete progress line, including its long final clause', at: now / 1000 - 60, by: 'Conductor -001'};
  const f = fixture({snapshot: live([program('p:FULL01', 'full', name, {progress})]),
    recent: live([finished('p:DONE01', 'quick', 'The complete finished program name', now / 1000 - 60, {progress})]), now, phone: true});
  const row = f.list.children[0], ended = f.list.querySelector('.rs-recent-list').children[0];
  row.onclick(); assert.equal(f.card.firstChild.textContent, name); assert.ok(f.card.textContent.includes(progress.text));
  assert.ok(f.card.textContent.includes('First: Wed Nov 18, 4:20 PM ET'));
  row.onpointerleave(); f.strip.tick(true); assert.equal(f.card.hidden, false);
  f.card.lastChild.onclick(); assert.equal(f.card.hidden, true);
  row.onclick(); row.onclick(); assert.equal(f.card.hidden, true);
  ended.onclick(); assert.match(f.card.textContent, /The complete finished program name/); assert.match(f.card.textContent, /not running/);
  assert.ok(f.card.textContent.includes(progress.text)); assert.deepEqual(f.state.mobileOpens, []);
  f.doc.listeners.get('pointerdown')({target: f.doc.root}); assert.equal(f.card.hidden, true);
});

// MA (spec [ap:VXED27] §25 MA): Meta's shape of one program, as GET /api/program-shape answers it.
const T = 1_800_000_000;
const SHAPE = {program: '[ap:FULL01]', name: 'Full one', kind: 'full', shape_version: 1, as_of: T + 7200, t0: T,
  tenures: [{n: 1, sid: 'cc-1', from: T, to: null}],
  lanes: [{name: 'build', legs: [{n: 1, socket: 'SOCK01', dispatched: T + 60, started: T + 90, landed: T + 3600, status: 'done', sessions: []},
                                {n: 2, socket: 'SOCK02', dispatched: T + 3700, started: T + 3720, landed: null, status: 'running', sessions: []}]},
          {name: '<b>audit</b>', legs: [{n: 1, socket: 'SOCK03', dispatched: T + 4000, started: null, landed: null, status: 'dispatched', sessions: []}]}],
  support: [], markers: [], unplaced: [], coverage: "the store's journal (30 days)"};
const walk = (n, out = []) => { out.push(n); for (const c of n.children || []) walk(c, out); return out; };

test('MA: a pinned program card reads its shape once per tap (phone) or Details (desktop), never on a hover, and draws it by hand', async () => {
  const f = fixture({snapshot: SNAP, phone: true, mode: false, shape: async () => SHAPE}), row = f.list.children[0];
  row.onclick();
  assert.deepEqual(f.state.shapeReads, ['FULL01']); assert.match(f.card.textContent, /Shape · loading…/);
  await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
  const section = f.card.querySelector('.rs-card-shape');
  assert.match(section.textContent, /^Shape · 2 lines · 3 legs · 2 open/);
  const nodes = walk(section), bars = nodes.filter(n => n.tag === 'rect');
  assert.equal(nodes.filter(n => n.tag === 'svg').length, 1, 'one hand-built SVG');
  assert.deepEqual(bars.map(n => n.getAttribute('data-status')), ['done', 'running', 'dispatched'], 'a bar per leg, by status');
  assert.ok(nodes.some(n => n.tag === 'text' && n.textContent === '<b>audit</b>'), 'a line name is text, never markup');
  assert.match(section.textContent, /Open now: build · Leg 2 \(running\); <b>audit<\/b> · Leg 1 \(dispatched\)/);
  assert.equal(f.card.lastChild.textContent, 'Close');
  f.strip.tick(true); assert.deepEqual(f.state.shapeReads, ['FULL01'], 'the strip cycle repaints the card, never reads again');
  f.card.lastChild.onclick(); assert.equal(f.card.hidden, true);
  row.onclick(); assert.deepEqual(f.state.shapeReads, ['FULL01', 'FULL01'], 'the next tap reads it again');
  const failed = fixture({snapshot: SNAP, phone: true, mode: false, shape: async () => { throw new Error('Meta could not answer'); }});
  failed.list.children[0].onclick(); await Promise.resolve(); await Promise.resolve(); await Promise.resolve();
  assert.match(failed.card.textContent, /Shape · Meta could not answer/);
  const desk = fixture({snapshot: SNAP, shape: async () => SHAPE}), deskRow = desk.list.children[0];
  deskRow.querySelector('.rs-span').onpointerenter(); desk.fire(); assert.equal(desk.card.hidden, false); assert.deepEqual(desk.state.shapeReads, [], 'a hover never reads');
  deskRow.children.find(c => c.className === 'rs-menu').onclick({stopPropagation() {}});
  menuAction(desk, 'details').onclick(); assert.deepEqual(desk.state.shapeReads, ['FULL01']);
  const worker = fixture({snapshot: live([{key: 's:cc-1', kind: 'quick-worker', name: 'w', handle: '[ap:SOCK09]', busy: 1, waiting: 0}]), phone: true, shape: async () => SHAPE});
  worker.list.children[0].onclick(); assert.deepEqual(worker.state.shapeReads, [], 'only a program has a shape');
  assert.equal(fixture({snapshot: SNAP, phone: true}).card.querySelector('.rs-card-shape'), null, 'an older frame: no section');
});

test('MA: the shape lookup compiles the App metadata\'s Anchor Point grammar, never a literal of its own', async () => {
  const wide = program('p:WIDE001', 'full', 'Wide one');            // a seven-character core: not the declared six
  const strict = fixture({snapshot: live([wide]), phone: true, mode: false, shape: async () => SHAPE});
  strict.list.children[0].onclick();
  assert.deepEqual(strict.state.shapeReads, [], 'the server declares ^\\[ap:([A-Z0-9]{6})\\]$: a longer core is no handle');
  const declared = {identities: {anchor: {pattern: '^\\[ap:([A-Za-z0-9]{3,})\\]$'}}};
  const loose = fixture({snapshot: live([wide]), phone: true, mode: false, shape: async () => SHAPE, metadata: declared});
  loose.list.children[0].onclick();
  assert.deepEqual(loose.state.shapeReads, ['WIDE001'], 'the core comes from the pattern the payload declares');
});

// MA Leg 2 (ruling [ap:H0ZWT9] 1-2): while the card stays pinned, the shape follows the Programs cycle through the strip's
// own repaint of that card, only when the pinned item's facts changed, one read at a time, in place, with its as-of time.
test('MA: a pinned program card re-reads its shape from the repaint only when its own facts change, one read in flight, in place, with its as-of time', async () => {
  const asks = [], settle = () => new Promise(resolve => setImmediate(resolve));
  const f = fixture({snapshot: SNAP, phone: true, mode: false, shape: () => new Promise((resolve, reject) => asks.push({resolve, reject}))});
  const hhmm = t => { const d = new Date(t * 1000); return String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0'); };
  const others = SNAP.items.slice(1), facts = extra => live([program('p:FULL01', 'full', 'Full one', extra), ...others]);
  f.list.children[0].onclick(); assert.equal(f.state.shapeReads.length, 1);
  asks.shift().resolve(SHAPE); await settle();
  const section = f.card.querySelector('.rs-card-shape'), head = () => section.querySelector('.rs-shape-head').textContent;
  assert.equal(head(), 'Shape · 2 lines · 3 legs · 2 open · as of ' + hhmm(T + 7200), 'the head line names the time of Meta\'s answer');
  f.advance(5000); f.strip.tick(true); f.advance(60000);
  assert.equal(f.state.shapeReads.length, 1, 'the 1 s tick, a forced repaint and the minute\'s repaint read nothing while the item is unchanged');
  f.state.entries['p:FULL01'] = {starred: true}; f.advance(1000);
  assert.equal(f.state.shapeReads.length, 1, 'a mark is the strip\'s own, not the program\'s facts');
  f.state.snapshot = facts({busy: 0, waiting: 1}); f.advance(1000);
  assert.deepEqual(f.state.shapeReads, ['FULL01', 'FULL01'], 'the item\'s own facts changed in that list read: one re-read');
  f.state.snapshot = facts({busy: 0, waiting: 0}); f.advance(3000);
  assert.equal(f.state.shapeReads.length, 2, 'one read in flight, never a second beside it');
  const landed = {...SHAPE, as_of: T + 9000, lanes: [{name: 'build', legs: [SHAPE.lanes[0].legs[0], {...SHAPE.lanes[0].legs[1], landed: T + 8000, status: 'done'}]}]};
  asks.shift().resolve(landed); await settle();
  assert.equal(f.card.querySelector('.rs-card-shape'), section, 'the same section, its children replaced in place');
  assert.equal(head(), 'Shape · 1 line · 2 legs · as of ' + hhmm(T + 9000));
  assert.match(section.textContent, /Nothing open now\./);
  assert.equal(f.state.shapeReads.length, 2, 'the answer itself starts nothing');
  f.advance(60000);
  assert.equal(f.state.shapeReads.length, 3, 'the change seen while a read was in flight is read at the next repaint of the card');
  asks.shift().reject(new Error('Meta could not answer')); await settle();
  assert.equal(f.card.querySelector('.rs-card-shape'), section);
  assert.equal(head(), 'Shape · 1 line · 2 legs · as of ' + hhmm(T + 9000), 'a failed re-read keeps the last drawing and its time');
  f.state.snapshot = facts({busy: 1, waiting: 0, progress: {text: '60% · audit', at: 1, by: 'Conductor'}}); f.advance(1000);
  assert.equal(f.state.shapeReads.length, 4, 'the next change reads again');
  f.card.lastChild.onclick(); assert.equal(f.card.hidden, true);
  asks.shift().resolve(SHAPE); await settle();
  f.state.snapshot = facts({busy: 0, waiting: 1}); f.advance(5000);
  assert.equal(f.state.shapeReads.length, 4, 'a closed card reads nothing');
  const desk = fixture({snapshot: SNAP, shape: async () => SHAPE}), deskRow = desk.list.children[0];
  deskRow.querySelector('.rs-span').onpointerenter(); desk.fire();
  desk.state.snapshot = live([program('p:FULL01', 'full', 'Full one', {busy: 0, waiting: 1}), ...others]); desk.advance(1000);
  assert.deepEqual(desk.state.shapeReads, [], 'a hover card never reads, whatever changes');
  deskRow.children.find(c => c.className === 'rs-menu').onclick({stopPropagation() {}});
  menuAction(desk, 'details').onclick(); await settle(); assert.deepEqual(desk.state.shapeReads, ['FULL01']);
  desk.state.snapshot = live([program('p:FULL01', 'full', 'Full one', {busy: 1, waiting: 1}), ...others]); desk.advance(1000);
  assert.deepEqual(desk.state.shapeReads, ['FULL01', 'FULL01'], 'desktop Details follows the same cycle');
});

const finger = (row, extra = {}) => ({target: row, isPrimary: true, button: 0, pointerId: 1, clientX: 20, clientY: 30, ...extra});
const menuAction = (f, name) => f.card.children.find(node => node.dataset.action === name);
test('phone hold uses the existing gesture timing, keeps its menu through the release tap and delegates every entry action', async () => {
  const key = SNAP.items[2].key, entry = {markKey: 'session:claude:cc-worker', canStar: true, canPin: true, starred: false, pinned: false, noteKey: 'session:claude:cc-worker', note: 'One note\nSecond line', revealKey: key};
  const f = fixture({snapshot: SNAP, phone: true, entries: {[key]: entry}}), row = f.list.children[2];
  const hold = () => { row.listeners.get('pointerdown')(finger(row)); f.advance(450); row.listeners.get('pointerup')(finger(row)); row.onclick(); };
  row.listeners.get('pointerdown')(finger(row)); f.advance(449); assert.equal(f.card.hidden, true);
  f.advance(1); assert.equal(f.card.getAttribute('role'), 'menu');
  row.listeners.get('pointerup')(finger(row)); row.onclick();
  assert.equal(f.card.getAttribute('role'), 'menu'); assert.deepEqual(f.state.mobileOpens, []);
  assert.deepEqual(f.card.children.filter(node => node.dataset.action).map(node => node.textContent),
    ['Details', 'View session', 'Star', 'Pin', 'Show in Programs', 'View note']);
  const starButton = menuAction(f, 'star');
  f.state.snapshot = live(SNAP.items.map(item => ({...item, busy: 2}))); f.strip.tick(true);
  assert.equal(f.card.getAttribute('role'), 'menu', 'a live repaint retains the menu');
  assert.equal(menuAction(f, 'star'), starButton, 'a source update does not replace the button under a finger');
  menuAction(f, 'star').onclick(); await Promise.resolve(); await Promise.resolve();
  assert.deepEqual(f.state.actions, [[key, 'star']]); assert.equal(entry.starred, true);
  hold(); assert.equal(menuAction(f, 'star').textContent, 'Unstar'); menuAction(f, 'star').onclick(); await Promise.resolve();
  assert.equal(entry.starred, false);
  hold(); menuAction(f, 'pin').onclick(); await Promise.resolve();
  hold(); assert.equal(menuAction(f, 'pin').textContent, 'Unpin'); menuAction(f, 'pin').onclick(); await Promise.resolve(); assert.equal(entry.pinned, false);
  hold(); menuAction(f, 'note').onclick(); assert.deepEqual(f.state.actions.at(-1), [key, 'note']);
  hold(); menuAction(f, 'programs').onclick(); assert.deepEqual(f.state.programs, [key]);
  hold(); menuAction(f, 'details').onclick(); assert.equal(f.card.getAttribute('role'), 'dialog'); assert.match(f.card.textContent, /One note\nSecond line/);
  hold(); menuAction(f, 'session').onclick(); assert.deepEqual(f.state.mobileOpens, [key]);
});

test('phone hold cancels on finger slop, scroll, lift or pointer cancellation; the chart never starts an entry hold', () => {
  const f = fixture({snapshot: SNAP, phone: true, withGauges: true}), row = f.list.children[0], gauge = entry(row).firstChild;
  const down = extra => row.listeners.get('pointerdown')(finger(row, extra));
  down(); row.listeners.get('pointermove')(finger(row, {clientX: 31})); f.advance(500); assert.equal(f.card.hidden, true);
  down(); row.listeners.get('pointerup')(finger(row)); f.advance(500); assert.equal(f.card.hidden, true);
  down(); row.listeners.get('pointercancel')(finger(row)); f.advance(500); assert.equal(f.card.hidden, true);
  down(); f.list.listeners.get('scroll')(); f.advance(500); assert.equal(f.card.hidden, true);
  down({target: gauge}); f.advance(500); assert.equal(f.card.hidden, true);
  gauge.onclick({stopPropagation() {}}); assert.match(f.card.textContent, /Tokens for/);
  row.listeners.get('contextmenu')({target: row, preventDefault() {}}); assert.equal(f.card.getAttribute('role'), 'menu');
  f.doc.listeners.get('keydown')({key: 'Escape'}); assert.equal(f.card.hidden, true);
});

for (const phone of [false, true]) test('only existing notes get a one-line preview on running and finished entries ' + (phone ? 'on phone' : 'on desktop'), () => {
  const now = 100_000_000, key = SNAP.items[2].key, endedKey = 's:ended-worker', withNote = note => ({note});
  const f = fixture({snapshot: SNAP, recent: live([finished(endedKey, 'quick-worker', 'Finished worker', now / 1000 - 60)]),
    entries: {[key]: withNote('First line\n\nSecond line'), [endedKey]: withNote('Finished note')}, now, phone});
  const row = f.list.children[2], note = row.querySelector('.rs-note'), ended = f.list.querySelector('.rs-recent-list').children[0];
  assert.equal(note.textContent, 'First line Second line'); assert.equal(note.hidden, false); assert.equal(ended.querySelector('.rs-note').textContent, 'Finished note');
  assert.equal(f.list.children[0].querySelector('.rs-note').hidden, true, 'no program-level note is invented from a Conductor');
  f.state.entries[key].note = 'Edited note'; f.strip.tick(); assert.equal(row.querySelector('.rs-note').textContent, 'Edited note');
  f.state.entries[key].note = ''; f.strip.tick(); assert.equal(note.hidden, true);
  assert.equal(entry(row).lastChild.className, 'rs-span', 'the span stays last in the entry, in DOM order');
});

test('partial live reads update listed rows but keep absent rows and their data until 30 seconds, then remove them', () => {
  const f = fixture({snapshot: SNAP}), rows = [...f.list.children];
  f.strip.tick(); assert.deepEqual(f.list.children, rows);
  f.state.snapshot = live([SNAP.items[0], {...SNAP.items[2], busy: 1, waiting: 0}]); f.strip.tick();
  assert.deepEqual(f.list.children, rows, 'every row keeps its node and position during the hold');
  assert.deepEqual(names(f), [['full', 'Full one', 'busy'], ['quick', 'Quick one', '1 busy · 1 waiting'], ['quick-worker', 'Strip job', 'busy']]);
  f.advance(29_999); assert.deepEqual(f.list.children, rows, 'not even a millisecond early');
  f.advance(1);
  assert.equal(f.list.children[0], rows[0]); assert.equal(f.list.children[1], rows[2], 'the quick worker line is still the same node');
  assert.deepEqual(names(f), [['full', 'Full one', 'busy'], ['quick-worker', 'Strip job', 'busy']]);
  assert.equal(f.summary.textContent, '· 2');
});

test('unavailable and loading reads keep a live strip mounted as stale with its count, diagnostic and no removals', () => {
  const f = fixture({snapshot: SNAP}), rows = [...f.list.children];
  rows[1].onfocus();
  for (const [label, snapshot] of [['none', 'none'], ['throws', 'throws'], ['invalid schema', {schemaVersion: 2, items: []}],
    ['unavailable', {schemaVersion: 1, source: 'unavailable', items: []}],
    ['loading', {schemaVersion: 1, source: 'loading', items: [program('p:NOISE1', 'quick', 'Not live yet')]}]]) {
    f.state.snapshot = snapshot; f.advance(45_000);
    assert.equal(f.box.hidden, false, label + ': a held strip stays mounted');
    assert.equal(f.list.hidden, false, label + ': its rows stay listed');
    assert.deepEqual(f.list.children, rows, label + ': the held rows keep their nodes and order');
    assert.equal(f.box.dataset.source, 'stale', label + ': the strip is marked stale, never live');
    assert.equal(f.summary.textContent, '· 3 · stale', label + ': the summary says how many and that it is stale');
    assert.ok(f.summary.title, label + ': the tooltip carries the reason');
    assert.equal(f.card.hidden, false); assert.equal(f.card.children[0].textContent, 'Quick one');
  }
  f.state.snapshot = SNAP; f.strip.tick();
  assert.equal(f.box.dataset.source, 'live'); assert.equal(f.summary.textContent, '· 3'); assert.equal(f.summary.title, '');
  f.state.snapshot = live([SNAP.items[0]]); f.strip.tick();
  assert.deepEqual(f.list.children, rows, 'the hold starts with the first live absence, not the failed reads');
  f.advance(29_000); assert.deepEqual(f.list.children, rows);
  f.advance(1_000); assert.deepEqual(f.list.children, [rows[0]]);
});

test('returning keys cancel removal and keep their row and place even when live order changes; new keys append at once', () => {
  const f = fixture({snapshot: SNAP}), rows = [...f.list.children];
  f.state.snapshot = live([SNAP.items[2], SNAP.items[0]]); f.strip.tick(); f.advance(29_000);
  const returned = {...SNAP.items[1], name: 'Quick one, updated', busy: 0};
  f.state.snapshot = live([returned, SNAP.items[2], SNAP.items[0]]); f.strip.tick();
  assert.deepEqual(f.list.children, rows); assert.equal(entry(rows[1]).firstChild.textContent, 'Quick one, updated');
  const added = program('p:ADDED1', 'full', 'New full program');
  f.state.snapshot = live([added, SNAP.items[2], SNAP.items[0], returned]); f.strip.tick();
  assert.deepEqual(f.list.children.slice(0, 3), rows, 'an addition does not move the existing lines');
  assert.equal(f.list.children[3].dataset.key, added.key); assert.equal(f.summary.textContent, '· 4');
  f.state.snapshot = live([added, SNAP.items[2], SNAP.items[0]]); f.strip.tick(); f.advance(29_999);
  assert.equal(f.list.children[1], rows[1], 'a later absence gets its own full hold');
  f.advance(1); assert.equal(rows[1].isConnected, false);
});

test('a missing producer cannot expire an existing hold; a return still cancels it after a long gap', () => {
  const f = fixture({snapshot: SNAP}), rows = [...f.list.children];
  f.state.snapshot = live([SNAP.items[0]]); f.strip.tick();
  f.state.snapshot = 'none'; f.advance(60_000); assert.deepEqual(f.list.children, rows);
  f.state.snapshot = SNAP; f.strip.tick(); assert.deepEqual(f.list.children, rows);
  f.advance(30_000); assert.deepEqual(f.list.children, rows);
});

test('gauges sync the displayed items, keep held slots and drop only when live absence really removes a row', () => {
  const f = fixture({snapshot: SNAP, withGauges: true}), rows = [...f.list.children], slot = f.gauges.slots.get(SNAP.items[1].key);
  f.state.snapshot = live([SNAP.items[0], SNAP.items[2]]); f.strip.tick(); f.advance(29_000);
  assert.deepEqual(f.gauges.syncs.at(-1).items, SNAP.items); assert.equal(f.gauges.syncs.at(-1).visible, true);
  assert.equal(f.gauges.slots.get(SNAP.items[1].key), slot); assert.deepEqual(f.gauges.drops, []);
  f.advance(1_000); assert.deepEqual(f.gauges.drops, [SNAP.items[1].key]);
  assert.deepEqual(f.gauges.syncs.at(-1).items, [SNAP.items[0], SNAP.items[2]]);
  assert.deepEqual(f.list.children, [rows[0], rows[2]]);
  f.state.snapshot = live([]); f.strip.tick(); f.advance(29_000);
  assert.equal(f.list.children.length, 2); assert.equal(f.summary.textContent, '· 2');
  f.advance(1_000); assert.equal(f.list.children.length, 0); assert.equal(f.summary.textContent, '· nothing running');
  assert.equal(f.list.hidden, true); assert.equal(f.box.hidden, false);
  assert.deepEqual(f.gauges.drops, [SNAP.items[1].key, SNAP.items[0].key, SNAP.items[2].key]);
  assert.deepEqual(f.gauges.syncs.at(-1), {items: [], visible: false});
  f.advance(60_000); assert.equal(f.gauges.drops.length, 3, 'each gauge is dropped exactly once');
});

test('History still pauses the list without dropping held gauges; hidden pages do not read and non-Claude mode still hides it', () => {
  const f = fixture({snapshot: SNAP, withGauges: true}), rows = [...f.list.children];
  f.state.snapshot = {schemaVersion: 1, source: 'history', items: []}; f.strip.tick();
  assert.equal(f.summary.textContent, '· paused while Programs shows 📦 History'); assert.equal(f.list.hidden, true);
  assert.deepEqual(f.list.children, rows); assert.deepEqual(f.gauges.drops, []);
  assert.equal(f.gauges.syncs.at(-1).visible, false);
  f.state.snapshot = SNAP; f.strip.tick(); assert.equal(f.list.hidden, false);
  f.doc.hidden = true; f.state.snapshot = live([]); const calls = f.gauges.syncs.length;
  f.advance(60_000); assert.deepEqual(f.list.children, rows); assert.equal(f.gauges.syncs.length, calls);
  f.doc.hidden = false; f.doc.listeners.get('visibilitychange')();
  assert.deepEqual(f.list.children, rows, 'hidden time did not start an absence');
  fixture.mode = false; f.strip.tick();
  assert.equal(f.box.hidden, true); assert.equal(f.gauges.syncs.at(-1).visible, false); assert.deepEqual(f.gauges.drops, []);
});

test('▾/▸ folds it to the header line with counts by kind, remembered in this browser', () => {
  const f = fixture({snapshot: SNAP});
  f.toggle.onclick();
  assert.equal(f.list.hidden, true); assert.equal(f.toggle.textContent, '▸ Running'); assert.equal(f.toggle.getAttribute('aria-expanded'), 'false');
  assert.equal(f.summary.textContent, '· 1 full program, 1 quick program, 1 quick worker');
  assert.equal(f.storage.data.get('pane_running_strip_open'), 'false');
  const again = fixture({snapshot: SNAP, stored: {pane_running_strip_open: 'false'}});
  assert.equal(again.list.hidden, true, 'a reload keeps it folded');
});

test('the time widget hover shows Programs facts and active sessions; the row body has no hover opener', () => {
  const f = fixture({snapshot: SNAP}), row = f.list.children[1];
  assert.equal(row.onpointerenter, undefined, 'crossing the row body opens nothing');
  row.querySelector('.rs-span').onpointerenter(); assert.equal(f.card.hidden, true, 'the existing short delay before it shows'); f.fire();
  assert.equal(f.card.hidden, false);
  const lines = f.card.children.map(c => [c.className, c.textContent]);
  assert.deepEqual(lines.slice(0, 2), [['rs-card-title', 'Quick one'], ['rs-card-kind', 'quick program · 1 busy · 1 waiting']]);
  assert.ok(lines.some(([c, t]) => c === 'rs-card-line' && /^\[ap:QUIK01\] · quick program · from Manager-Session-305/.test(t)));
  assert.deepEqual(lines.filter(([c]) => ['rs-card-head', 'rs-card-session', 'rs-card-wait'].includes(c)).map(([, t]) => t),
    ['Active now', 'Conductor: [ap:QUIK01]-001 · waiting', '🔔 waits on build it · Quick worker · [ap:QUIK01] · socket [ap:SOCKQW] — not blocking', 'Quick worker: [ap:SOCKQW] · build it · busy']);
  assert.deepEqual(lines.at(-1), ['rs-card-foot', 'Click: open its Conductor in the Conversation pane']);
  assert.equal(f.card.style.top, '58px'); assert.equal(f.card.style.left, '10px');
  f.state.snapshot = live([SNAP.items[0], {...SNAP.items[1], title: 'Quick one, renamed'}]); f.strip.tick();
  assert.equal(f.card.children[0].textContent, 'Quick one, renamed', 'an open hover follows its entry');
  row.onpointerleave(); assert.equal(f.card.hidden, true);
  row.querySelector('.rs-span').onpointerenter(); f.fire(); f.state.snapshot = live([SNAP.items[0]]); f.strip.tick();
  assert.equal(f.card.hidden, false, 'a held row keeps its hover');
  f.advance(31_000); assert.equal(f.card.hidden, true, 'real removal takes its hover with it');
});

test('a click shows the Conversation pane and asks Programs to open the entry; an entry gone meanwhile says so', () => {
  const f = fixture({snapshot: SNAP});
  f.list.children[0].onclick();
  assert.deepEqual(f.state.reveals, ['conversation']); assert.deepEqual(f.state.opens, ['p:FULL01']);
  const g = fixture({snapshot: SNAP, opened: () => null});
  g.list.children[2].onclick();
  assert.deepEqual(g.state.opens, ['s:cc-9']); assert.equal(g.summary.textContent, '· that entry is not listed any more');
});

test('the first load stays hidden until live; an empty live list and History still say plainly what they show', () => {
  assert.equal(fixture({snapshot: live([])}).summary.textContent, '· nothing running');
  const empty = fixture({snapshot: live([])}); assert.equal(empty.list.hidden, true);
  assert.equal(fixture({snapshot: {schemaVersion: 1, source: 'history', items: []}}).summary.textContent, '· paused while Programs shows 📦 History');
  assert.equal(fixture({snapshot: {schemaVersion: 1, source: 'loading', items: []}}).box.hidden, true, 'loading is not yet a live list');
  assert.equal(fixture({snapshot: 'none'}).box.hidden, true, 'no Programs list to read (frame loading, older page): no strip');
  assert.equal(fixture({snapshot: {schemaVersion: 2, items: []}}).box.hidden, true, 'an unknown shape is not read');
  const back = fixture({snapshot: 'none'}); back.state.snapshot = SNAP; back.strip.tick();
  assert.equal(back.box.hidden, false); assert.equal(back.list.children.length, 3, 'it appears once the list answers');
});

test('progressParts tells a percentage from a sentence by how the line starts; ageText reads its age at every bound', () => {
  const {progressParts, ageText} = fixture({snapshot: SNAP}).api;
  const cases = [
    ['35%', 35, '35%', ''],
    ['~35%', 35, '~35%', ''],
    ['~ 35 %', 35, '~35%', ''],
    ['~40% · follow-up 3 (Leg 8): the App rows', 40, '~40%', 'follow-up 3 (Leg 8): the App rows'],
    ['40%: building the rows', 40, '40%', 'building the rows'],
    ['100% - done, waiting for Dan', 100, '100%', 'done, waiting for Dan'],
    ['0%', 0, '0%', ''],
    ['two lines: the parser ~60%, the App rows just started', null, null, 'two lines: the parser ~60%, the App rows just started'],
    ['120%', null, null, '120%'],
    ['35%ish', null, null, '35%ish'],
    ['', null, null, ''],
  ];
  for (const [line, percent, label, words] of cases) assert.deepEqual({...progressParts(line)}, {percent, label, words}, JSON.stringify(line));
  assert.equal(progressParts(undefined).words, '', 'no line, no words: no cell');
  const at = 1700000000, now = n => at * 1000 + n;
  for (const [value, expected] of [[undefined, null], [null, null], ['1700000000', null], [NaN, null]]) assert.equal(ageText(value, now(0)), expected, String(value));
  assert.equal(ageText(at, now(0)), 'now');
  assert.equal(ageText(at, now(59999)), 'now');
  assert.equal(ageText(at, now(60000)), '1m');
  assert.equal(ageText(at, now(3599999)), '59m');
  assert.equal(ageText(at, now(3600000)), '1h');
  assert.equal(ageText(at, now(47 * 3600000)), '47h');
  assert.equal(ageText(at, now(48 * 3600000)), '2d');
  assert.equal(ageText(at, now(50 * 3600000)), '2d');
});

test('a program\'s progress has its own cell (its second line): a bar and the number for a percentage, the words for a sentence, no cell without progress', () => {
  const now = 1800000000000, at = now / 1000 - 2405; // A minute boundary, so the next minute repaint has the next age.
  const f = fixture({now, snapshot: live([program('p:FULL01', 'full', 'Full one', {progress: {text: '~40% · follow-up 3 (Leg 8): the App rows', at, by: 'Conductor -001'}}),
    program('p:QUIK01', 'quick', 'Quick one', {progress: {text: 'two lines: the parser ~60%', at, by: 'Conductor -002'}}), SNAP.items[2]])});
  const pct = cell(f.list.children[0]);
  assert.equal(pct.hidden, false);
  const bar = pct.children.find(c => c.className === 'rs-progress-bar'), fill = bar.children[0];
  assert.equal(fill.className, 'rs-progress-fill'); assert.equal(fill.style.width, '40%');
  assert.deepEqual(pct.children.map(c => c.className), ['rs-progress-bar', 'rs-progress-pct', 'rs-progress-text', 'rs-progress-age'], 'the bar, the number, the words, then how old it is');
  assert.equal(pct.children.find(c => c.className === 'rs-progress-pct').textContent, '~40%');
  assert.equal(pct.children.find(c => c.className === 'rs-progress-text').textContent, 'follow-up 3 (Leg 8): the App rows');
  assert.equal(pct.children.find(c => c.className === 'rs-progress-age').textContent, '· 40m');
  assert.match(f.list.children[0].getAttribute('aria-label'), /, progress ~40% · follow-up 3 \(Leg 8\): the App rows$/);
  const words = cell(f.list.children[1]);
  assert.equal(words.children.some(c => c.className === 'rs-progress-bar'), false, 'a sentence gets no bar');
  assert.equal(words.children.find(c => c.className === 'rs-progress-text').textContent, 'two lines: the parser ~60%');
  const none = cell(f.list.children[2]);
  assert.equal(none.hidden, true); assert.deepEqual(none.children, []);
  assert.doesNotMatch(f.list.children[2].getAttribute('aria-label'), /progress/);
  const row = f.list.children[0]; f.advance(60000);
  assert.equal(f.list.children[0], row, 'the minute age update keeps the row');
  assert.equal(cell(row).children.find(c => c.className === 'rs-progress-age').textContent, '· 41m');
});

test('the hover carries the progress line whole, with its writer and age; a new estimate repaints the same row', () => {
  const at = Math.floor(Date.now() / 1000) - 7205, base = program('p:FULL01', 'full', 'Full one', {progress: {text: '~40% · the App rows', at, by: 'Conductor -001'}});
  const f = fixture({now: Date.now(), snapshot: live([base])}), row = f.list.children[0];
  row.querySelector('.rs-span').onpointerenter(); f.fire();
  const line = f.card.children.find(c => c.className === 'rs-card-progress');
  assert.equal(f.card.children[1].className, 'rs-card-kind'); assert.equal(f.card.children[2], line, 'right after the kind line');
  assert.equal(line.textContent, 'Progress · ~40% · the App rows · Conductor -001, 2h ago');
  f.state.snapshot = live([{...base, progress: {text: '~55% · the App rows', at, by: 'Conductor -001'}}]); f.strip.tick();
  assert.equal(f.list.children[0], row, 'the same row node');
  assert.equal(cell(row).children.find(c => c.className === 'rs-progress-pct').textContent, '~55%');
  assert.equal(f.card.children.find(c => c.className === 'rs-card-progress').textContent, 'Progress · ~55% · the App rows · Conductor -001, 2h ago', 'an open hover follows it');
  const fresh = fixture({now: Date.now(), snapshot: live([{...base, progress: {text: '35%', at: Math.floor(Date.now() / 1000), by: 'Conductor -001'}}])});
  fresh.list.children[0].querySelector('.rs-span').onpointerenter(); fresh.fire();
  assert.equal(fresh.card.children.find(c => c.className === 'rs-card-progress').textContent, 'Progress · 35% · Conductor -001, just now');
});

// Recently finished: opcSidebar.recent snapshots as sessions.js recentItems shapes them (endedAt in seconds).
const finished = (key, kind, name, endedAt, extra = {}) => ({key, kind, name, handle: '[ap:' + key.slice(2) + ']', endedAt, title: name,
  lines: ['[ap:' + key.slice(2) + '] · ' + kind + ' program · from Manager-Session-333 · 2 sessions'], opens: 'its Conductor', progress: null, ...extra});

test('recentView keeps what finished within the window, newest first, never an entry still listed as running, at most 100', () => {
  const {api} = fixture({snapshot: SNAP}), now = 100_000_000, s = now / 1000;
  const items = [finished('p:AAAA01', 'quick', 'Ten minutes', s - 600), finished('p:BBBB01', 'full', 'Two hours', s - 7200), finished('p:FULL01', 'full', 'Still listed', s - 60),
    finished('p:CCCC01', 'quick', 'Two days', s - 2 * 86400), {key: 'p:DDDD01', kind: 'quick', name: 'No time'}];
  const one = api.recentView(items, '1h', now, new Set(['p:FULL01']));
  assert.deepEqual([one.items.map(i => i.name), one.total], [['Ten minutes'], 1]);
  assert.deepEqual(api.recentView(items, '3d', now, new Set(['p:FULL01'])).items.map(i => i.name), ['Ten minutes', 'Two hours', 'Two days']);
  assert.deepEqual(api.recentView(items, 'nonsense', now).items.map(i => i.name), ['Still listed', 'Ten minutes', 'Two hours'], 'an unknown window is the default day');
  const many = Array.from({length: 45}, (_, i) => finished('p:M' + String(i).padStart(5, '0'), 'quick', 'M' + i, s - i));
  const capped = api.recentView(many, '1h', now);
  assert.deepEqual([capped.items.length, capped.total, capped.items[0].name, capped.items[29].name], [45, 45, 'M0', 'M29']);
  assert.deepEqual([api.recentView(many, '1h', now, new Set(), 5).items.length, api.recentView(many, '1h', now, new Set(), 5).total], [5, 45]);
  assert.deepEqual([api.agoText(s - 30, now), api.agoText(s - 600, now), api.agoText(null, now)], ['just now', '10m ago', 'unknown']);
});

test('Recently finished mixes workers and programs by latest activity under the same default show count', () => {
  const now = 100_000_000, s = now / 1000, workers = Array.from({length: 5}, (_, i) => finished('s:worker-' + i, 'quick-worker', 'Worker ' + i, s - i - 1));
  const program = finished('p:OLDER1', 'full', 'Older program', s - 100);
  const f = fixture({snapshot: live([]), recent: live([program, ...workers]), now});
  const list = f.list.querySelector('.rs-recent-list');
  assert.deepEqual(list.children.map(row => row.dataset.key), workers.map(item => item.key), 'five newer workers occupy all five slots, without a kind preference');
  assert.equal(f.list.querySelector('.rs-recent-summary').textContent, '· 5 of 6 in 1d');
  list.children[0].onfocus(); assert.match(f.card.textContent, /quick worker · not running · last active just now/);
  list.children[0].onclick(); assert.deepEqual(f.state.opens, [workers[0].key]);
  f.state.snapshot = live([{...workers[0], busy: 1}]); f.strip.tick();
  assert.ok(!list.children.some(row => row.dataset.key === workers[0].key), 'a worker now held as running is not repeated');
  assert.equal(list.children.at(-1).dataset.key, program.key);
  assert.match(f.list.querySelector('.rs-recent-toggle').title, /programs and freestanding workers/);
});

test('Recently finished: under the entries, past a dotted line, a folding section with its window at the right; hover and click as for a running entry', () => {
  const now = 100_000_000, s = now / 1000;
  const recent = live([finished('p:DONE01', 'quick', 'Done one', s - 600, {progress: {text: '100% · waiting on Dan', at: s - 650, by: 'Conductor -001'}}),
    finished('p:OLDX01', 'full', 'Old one', s - 2 * 86400), finished('p:QUIK01', 'quick', 'Quick one', s - 30)]);
  const f = fixture({snapshot: SNAP, recent, now});
  const box = f.list.children.at(-1), toggleR = box.querySelector('.rs-recent-toggle'), summaryR = box.querySelector('.rs-recent-summary'),
    select = box.querySelector('.rs-recent-range'), listR = box.querySelector('.rs-recent-list');
  assert.equal(box.className, 'rs-recent'); assert.equal(f.list.children.length, 4, 'the three running entries, then the section');
  assert.equal(f.summary.textContent, '· 3', 'the header still counts what is running');
  assert.equal(toggleR.textContent, '▾ Recently finished'); assert.equal(summaryR.textContent, '· 1 in 1d'); assert.equal(select.value, '1d');
  const rowsR = () => listR.children.map(r => [r.dataset.kind, entry(r).children.find(c => c.className === 'rs-name').textContent, r.querySelector('.rs-state').textContent]);
  assert.deepEqual(rowsR(), [['quick', 'Done one', '10m ago']], 'Quick one is still running, so it is not repeated here');
  assert.equal(listR.children[0].className, 'rs-line rs-ended');
  assert.equal(cell(listR.children[0]).textContent, '100%waiting on Dan· 10m');
  select.value = '3d'; select.onchange();
  assert.deepEqual(rowsR().map(r => r[1]), ['Done one', 'Old one']); assert.equal(summaryR.textContent, '· 2 in 3d');
  assert.equal(f.storage.getItem('pane_running_recent_range'), '3d');
  const count = box.querySelector('.rs-recent-count'); assert.equal(count.value, '5', 'show 5 by default');
  assert.deepEqual(box.querySelector('.rs-recent-head').children.map(c => c.className), ['rs-recent-toggle', 'rs-recent-summary', 'rs-recent-kinds', 'rs-recent-hide-sealed', 'rs-recent-count', 'rs-recent-range'], 'kind toggle, Hide sealed, then how many, left of the window');
  count.value = '1'; count.onchange();
  assert.deepEqual(rowsR().map(r => r[1]), ['Done one']); assert.equal(summaryR.textContent, '· 1 of 2 in 3d'); assert.equal(f.storage.getItem('pane_running_recent_count'), '1');
  count.value = '30'; count.onchange(); assert.deepEqual(rowsR().map(r => r[1]), ['Done one', 'Old one']);
  listR.children[0].querySelector('.rs-span').onpointerenter(); f.fire(); assert.equal(f.card.hidden, false);
  assert.match(f.card.textContent, /Done one/); assert.match(f.card.textContent, /not running · last active 10m ago/);
  listR.children[0].onclick(); assert.deepEqual(f.state.opens, ['p:DONE01']);
  toggleR.onclick(); assert.equal(listR.hidden, true); assert.equal(toggleR.textContent, '▸ Recently finished');
  assert.equal(f.storage.getItem('pane_running_recent_open'), 'false');
});

test('Recently finished stays away when nothing finished within three days, or the frame gives no recent list', () => {
  const now = 100_000_000, s = now / 1000;
  const f = fixture({snapshot: SNAP, recent: live([finished('p:OLDX01', 'full', 'Old one', s - 5 * 86400)]), now});
  assert.equal(f.list.children.length, 3); assert.equal(f.list.children.some(c => c.className === 'rs-recent'), false);
  assert.equal(fixture({snapshot: SNAP, now}).list.children.length, 3);
  const g = fixture({snapshot: live([]), recent: live([finished('p:DONE01', 'quick', 'Done one', s - 60)]), now});
  assert.equal(g.list.hidden, false, 'nothing running, but something just finished: the list shows the section');
  assert.equal(g.summary.textContent, '· nothing running');
});

test('Recently finished cycles four filters over enriched candidates before the count, remembers each choice and never filters Running', () => {
  const now = 100_000_000, s = now / 1000;
  const recent = live([finished('s:newest', 'fork', 'Newest fork', s - 10), finished('p:OLDER1', 'full', 'Older full', s - 60),
    finished('s:worker', 'quick-worker', 'Worker', s - 70), finished('p:QUICK1', 'quick', 'Quick program', s - 80),
    finished('s:lift', 'forklift', 'Finished forklift', s - 90)]);
  const entries = {'p:OLDER1': {pinned: true}, 's:worker': {pinned: true, starred: true},
    'p:QUICK1': {starred: true}, 's:lift': {starred: true, pinned: true}};
  const f = fixture({snapshot: SNAP, recent, entries, now, withGauges: true, stored: {pane_running_recent_count: '1'}});
  const toggle = f.list.querySelector('.rs-recent-kinds'), list = f.list.querySelector('.rs-recent-list'), rows = [...f.list.children.slice(0, 3)];
  assert.equal(toggle.textContent, 'All'); assert.equal(list.firstChild.dataset.key, 's:newest');
  for (const [label, next, key, total] of [['Programs', 'Pinned', 'p:OLDER1', 2], ['Pinned', 'Favorites', 'p:OLDER1', 3],
    ['Favorites', 'All', 's:worker', 3], ['All', 'Programs', 's:newest', 5]]) {
    toggle.onclick();
    assert.equal(toggle.textContent, label); assert.equal(toggle.dataset.filter, label.toLowerCase());
    assert.equal(toggle.getAttribute('aria-pressed'), null, 'a cycling button is not a boolean pressed state');
    assert.match(toggle.title, new RegExp('Recently finished: ' + label + '; click to show ' + next));
    assert.equal(toggle.getAttribute('aria-label'), toggle.title);
    assert.equal(list.firstChild.dataset.key, key);
    assert.equal(f.list.querySelector('.rs-recent-summary').textContent, '· 1 of ' + total + ' in 1d');
    assert.equal(f.gauges.syncs.at(-1).ended[0].key, key, 'the gauges receive only the filtered rows');
    assert.deepEqual(f.list.children.slice(0, 3), rows, 'running rows keep their nodes through every filter');
    assert.equal(f.storage.getItem('pane_running_recent_programs_only'), label.toLowerCase());
    const again = fixture({snapshot: SNAP, recent, entries, now, stored: Object.fromEntries(f.storage.data)});
    assert.equal(again.list.querySelector('.rs-recent-kinds').textContent, label);
    assert.equal(again.list.querySelector('.rs-recent-list').firstChild.dataset.key, key);
  }
  assert.deepEqual([...f.storage.data.keys()].sort(), ['pane_running_recent_count', 'pane_running_recent_programs_only'], 'no extra preference key');
});

test('Recently finished reads legacy true as Programs and false, missing or unknown as All without rewriting storage', () => {
  const now = 100_000_000, recent = live([finished('s:worker', 'quick-worker', 'Worker', now / 1000 - 1),
    finished('p:PROG01', 'quick', 'Program', now / 1000 - 2)]);
  for (const [saved, label, key] of [['true', 'Programs', 'p:PROG01'], ['false', 'All', 's:worker'],
    [null, 'All', 's:worker'], ['unknown', 'All', 's:worker']]) {
    const stored = saved === null ? {} : {pane_running_recent_programs_only: saved}, f = fixture({snapshot: live([]), recent, now, stored});
    assert.equal(f.list.querySelector('.rs-recent-kinds').textContent, label);
    assert.equal(f.list.querySelector('.rs-recent-list').firstChild.dataset.key, key);
    assert.deepEqual(Object.fromEntries(f.storage.data), stored, 'reading does not migrate or add a preference');
  }
});

for (const [filter, mark, empty] of [['pinned', 'pinned', 'none pinned'], ['favorites', 'starred', 'no favorites']]) {
  test('Recently finished ' + filter + ' repaints late and changed marks on the existing timer, including hidden candidates', () => {
    const now = 100_000_000, s = now / 1000, items = [finished('s:new', 'fork', 'Newer unmarked', s - 1),
      finished('s:marked', 'quick-worker', 'Older marked', s - 100), finished('p:old', 'full', 'Outside window', s - 2 * 86400)];
    const f = fixture({snapshot: SNAP, recent: live(items), now, stored: {pane_running_recent_programs_only: filter, pane_running_recent_count: '1'}});
    const list = f.list.querySelector('.rs-recent-list'), summary = f.list.querySelector('.rs-recent-summary'), button = f.list.querySelector('.rs-recent-kinds');
    assert.equal(list.hidden, true); assert.equal(summary.textContent, '· ' + empty + ' in 1d'); assert.equal(button.isConnected, true);
    f.state.entries = {'s:marked': {[mark]: true}, 'p:old': {[mark]: true}};
    f.advance(1000);
    assert.equal(list.firstChild.dataset.key, 's:marked', 'marks arriving alone fill the empty filter without a forced paint');
    assert.equal(summary.textContent, '· 1 in 1d', 'the existing time window still applies');
    f.state.recent = null; f.state.entries = {'s:new': {[mark]: true}, 's:marked': {[mark]: true}};
    f.advance(1000);
    assert.equal(list.firstChild.dataset.key, 's:new', 'held candidates still take fresh marks while the recent read is missing');
    assert.equal(summary.textContent, '· 1 of 2 in 1d');
    f.state.entries = {}; f.advance(1000);
    assert.equal(list.hidden, true); assert.equal(button.isConnected, true); assert.equal(summary.textContent, '· ' + empty + ' in 1d');
  });
}

test('an Unstar or Unpin from the existing entry menu drops the finished entry immediately under its filter', async () => {
  for (const [filter, action, mark] of [['favorites', 'star', 'starred'], ['pinned', 'pin', 'pinned']]) {
    const key = 's:worker', now = 100_000_000;
    const f = fixture({snapshot: live([]), recent: live([finished(key, 'quick-worker', 'Worker', now / 1000 - 1)]),
      entries: {[key]: {[mark]: true, canStar: true, canPin: true}}, now, stored: {pane_running_recent_programs_only: filter}});
    const list = f.list.querySelector('.rs-recent-list');
    list.firstChild.querySelector('.rs-menu').onclick({stopPropagation() {}});
    await menuAction(f, action).onclick();
    assert.deepEqual(f.state.actions, [[key, action]]); assert.equal(list.hidden, true); assert.equal(list.children.length, 0);
    assert.equal(f.card.hidden, true); assert.equal(f.list.querySelector('.rs-recent-kinds').isConnected, true);
  }
});

test('empty Programs, Pinned and Favorites filters keep one reachable button and can cycle back to All', () => {
  const now = 100_000_000, f = fixture({snapshot: live([]), recent: live([finished('s:worker', 'quick-worker', 'Worker', now / 1000 - 1)]),
    now, stored: {pane_running_recent_programs_only: 'true'}});
  const button = f.list.querySelector('.rs-recent-kinds'), list = f.list.querySelector('.rs-recent-list');
  for (const [label, empty] of [['Programs', 'no programs'], ['Pinned', 'none pinned'], ['Favorites', 'no favorites']]) {
    assert.equal(button.textContent, label); assert.equal(button.isConnected, true); assert.equal(f.list.hidden, false); assert.equal(list.hidden, true);
    assert.equal(f.list.querySelector('.rs-recent-summary').textContent, '· ' + empty + ' in 1d');
    button.onclick();
  }
  assert.equal(button.textContent, 'All'); assert.equal(list.hidden, false); assert.equal(list.firstChild.dataset.key, 's:worker');
});

test('star and pin indicators reflect current marks on running and finished entries without changing their click behavior', () => {
  const now = 100_000_000, key = SNAP.items[0].key, endedKey = 's:finished';
  const f = fixture({snapshot: SNAP, recent: live([finished(endedKey, 'quick-worker', 'Ended worker', now / 1000 - 60)]),
    entries: {[key]: {starred: true, pinned: true}, [endedKey]: {pinned: true}}, now});
  const row = f.list.children[0], ended = f.list.querySelector('.rs-recent-list').firstChild;
  assert.equal(row.querySelector('.rs-marks').textContent, '★ 📌'); assert.equal(row.querySelector('.rs-marks').getAttribute('aria-label'), 'Starred · Pinned');
  assert.equal(ended.querySelector('.rs-marks').textContent, '📌'); assert.equal(f.list.children[1].querySelector('.rs-marks'), null);
  row.onclick(); assert.deepEqual(f.state.opens, [key]);
  f.state.entries[key] = {}; f.state.entries[endedKey] = {starred: true}; f.strip.tick();
  assert.equal(row.querySelector('.rs-marks'), null); assert.equal(ended.querySelector('.rs-marks').textContent, '★');
});

test('Recently finished gauges sync only the shown rows, keep their slots through folding, and drop on removal or transfer ownership to running', () => {
  const now = 100_000_000, s = now / 1000, one = finished('p:DONE01', 'quick', 'Done one', s - 600), two = finished('p:DONE02', 'full', 'Done two', s - 900);
  const f = fixture({snapshot: live([]), recent: live([one, two]), now, withGauges: true});
  const box = f.list.children[0], list = box.querySelector('.rs-recent-list'), toggle = box.querySelector('.rs-recent-toggle'), count = box.querySelector('.rs-recent-count');
  assert.equal(entry(list.children[0]).firstChild.tag, 'canvas', 'the same gauge slot at the left of the finished row');
  assert.deepEqual(f.gauges.syncs.at(-1), {items: [], visible: true, ended: [one, two]});
  const slot = f.gauges.slots.get(one.key);
  toggle.onclick();
  assert.deepEqual(f.gauges.syncs.at(-1), {items: [], visible: true});
  assert.equal(f.gauges.slots.get(one.key), slot, 'folding keeps the slot but stops the finished reads');
  toggle.onclick(); count.value = '1'; count.onchange();
  assert.deepEqual(f.gauges.syncs.at(-1).ended, [one]); assert.deepEqual(f.gauges.drops, [two.key]);
  f.state.snapshot = live([program(one.key, one.kind, one.name)]); f.strip.tick();
  assert.equal(f.gauges.slots.get(one.key), slot, 'returning to running transfers its slot without dropping it');
  assert.equal(entry(f.list.children[0]).firstChild, slot);
  assert.ok(!f.gauges.drops.includes(one.key));
});

for (const phone of [false, true]) test('Reports delegate for ' + (phone ? 'phone' : 'desktop') + ' uses the same icons in both lists without a row open or detail card', () => {
  const reports = [{id: 'RPT001', name: 'A report', address: 'https://example.invalid/r/RPT001/'}], now = 100_000_000;
  const f = fixture({phone, now, snapshot: live([program('p:FULL01', 'full', 'Running', {reports})]),
    recent: live([{...finished('p:DONE01', 'quick', 'Finished', now / 1000 - 60), reports}])});
  const rows = [f.list.children[0], f.list.querySelector('.rs-recent-list').firstChild];
  for (const [index, row] of rows.entries()) {
    const icon = row.querySelector('.rs-reports'); assert.equal(icon.hidden, false);
    assert.equal(entry(row).contains(icon), false, 'native buttons never nest');
    let stopped = false; icon.onclick({stopPropagation() { stopped = true; }});
    assert.equal(stopped, true); assert.deepEqual(f.state.reportOpens.at(-1), [index ? 'DONE01' : 'FULL01', icon]);
    assert.equal(f.card.hidden, true); assert.equal(f.state.opens.length + f.state.mobileOpens.length, 0);
  }
  const icon = rows[0].querySelector('.rs-reports'), before = f.state.reportOpens.length;
  rows[0].querySelector('.rs-span').onpointerenter(); icon.onpointerenter({pointerType: 'mouse'});
  f.advance(119); assert.equal(f.state.reportOpens.length, before);
  f.advance(1); assert.equal(f.state.reportOpens.length, before + (phone ? 0 : 1));
  assert.equal(f.card.hidden, true, 'Reports hover does not reveal the separate Details card');
  f.state.snapshot = live([program('p:FULL01', 'full', 'Running', {reports: []})]); f.strip.tick(true);
  assert.equal(rows[0].querySelector('.rs-reports').hidden, true, 'a removed Reports part hides the same kept button');
});
