// rounds-timing.js's switch (node, offline): /m?timing=1 turns the readout on and remembers it, ?timing=0 turns it off and
// forgets it, no flag leaves it as stored; while off the module returns null without touching the page (no document, no
// listener, no observer, no frame clock), so the iPhone, the iPad and the desktop pages run exactly as without it.
const test = require('node:test'), assert = require('node:assert'), fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const SOURCE = fs.readFileSync(path.join(__dirname, '..', 'static', 'rounds-timing.js'), 'utf8');

function run(search, stored = null) {
  const store = new Map(stored === null ? [] : [['pane_m_v1:rounds_timing', stored]]), touched = [];
  const tripwire = name => new Proxy(function () {}, {get: (_, key) => { touched.push(name + '.' + String(key)); return tripwire(name + '.' + String(key)); },
    apply: () => { touched.push(name + '()'); return tripwire(name + '()'); }, construct: () => { touched.push('new ' + name); return tripwire(name); }});
  const context = {location: {search, pathname: '/m', origin: 'http://127.0.0.1'},
    localStorage: {getItem: k => store.get(k) ?? null, setItem: (k, v) => store.set(k, String(v)), removeItem: k => store.delete(k)},
    document: tripwire('document'), addEventListener: tripwire('addEventListener'), requestAnimationFrame: tripwire('requestAnimationFrame'),
    MutationObserver: tripwire('MutationObserver'), PerformanceObserver: tripwire('PerformanceObserver'), performance: tripwire('performance'), URLSearchParams};
  context.globalThis = context;
  vm.runInNewContext(SOURCE, context);
  return {api: context.opcRoundsTiming, stored: store.get('pane_m_v1:rounds_timing') ?? null, touched};
}

test('off by default: null, nothing stored, the page untouched', () => {
  const r = run('');
  assert.strictEqual(r.api, null); assert.strictEqual(r.stored, null); assert.deepStrictEqual(r.touched, []);
});
test('?timing=0 forgets a stored flag and stays off without touching the page', () => {
  const r = run('?timing=0', '1');
  assert.strictEqual(r.api, null); assert.strictEqual(r.stored, null); assert.deepStrictEqual(r.touched, []);
});
test('?timing=1 remembers the flag and starts the readout (it then uses the page)', () => {
  const r = run('?timing=1');
  assert.strictEqual(r.stored, '1'); assert.ok(r.touched.length > 0);
});
test('a stored flag keeps it on across reloads without the query', () => {
  const r = run('?other=1', '1');
  assert.strictEqual(r.stored, '1'); assert.ok(r.touched.length > 0);
});
test('another stored value or a broken storage is off', () => {
  assert.strictEqual(run('', 'yes').api, null);
  const store = {getItem() { throw new Error('denied'); }, setItem() { throw new Error('denied'); }, removeItem() {}};
  const context = {location: {search: '?timing=1'}, localStorage: store, URLSearchParams};
  context.globalThis = context;
  vm.runInNewContext(SOURCE, context);
  assert.strictEqual(context.opcRoundsTiming, null);
});
