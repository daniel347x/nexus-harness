// Actual view-history callers, not a second note engine: capture only the values handed to the existing kind.
// Saved views are keyed by the server's opaque view:<view_id> since W5-A; a GET card may be posted back whole.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, '../static/view-history.js'), 'utf8');
const {metadataApi} = require('./_app_metadata_fixture.cjs');
const copy = value => JSON.parse(JSON.stringify(value));
const VID = 'vw_0123456789abcdef', VKEY = 'view:' + VID;

function fixture(withEditor = true) {
  const elements = new Map(), calls = [], values = new Map(), local = new Map();
  const element = () => ({hidden: true, dataset: {}, value: '', children: [], style: {},
    addEventListener() {}, setAttribute() {}, focus() {}, setSelectionRange() {}, before() {},
    append(...nodes) { this.children.push(...nodes); }, replaceChildren(...nodes) { this.children = nodes; },
    querySelector() { return null; }, querySelectorAll() { return []; }});
  const doc = {getElementById(id) { if (!elements.has(id)) elements.set(id, element()); return elements.get(id); },
    createElement: element, addEventListener() {},
    defaultView: {addEventListener() {}, localStorage: {getItem: key => local.get(key) ?? null,
      setItem: (key, value) => local.set(key, value)}}};
  let opened;
  const saved = {available: true, get: key => values.has(key) ? copy(values.get(key)) : null,
    has: key => values.has(key), entries: () => Object.fromEntries(values), subscribe() {},
    set: async (key, value) => { calls.push({key, value: copy(value)}); return true; },
    remove: async key => { calls.push({key, value: null}); return true; }};
  const ctx = {console, TextEncoder, opcAppMetadata: metadataApi(), setTimeout: () => 1, clearTimeout() {}};
  vm.createContext(ctx); vm.runInContext(source, ctx);
  const hist = ctx.opcViewHistory.create({doc, storageKey: 'test-history', render: async () => {}, saved,
    device: 'phone', editor: withEditor ? () => ({open(options) { opened = options; }}) : null});
  const root = {id: 1, root: true, kind: 'node', handle: '[ap:NOTEX1]', how: 'node', from: 'outside'};
  hist.state.entries = [root]; hist.state.cursor = 0; hist.state.viewId = VID;
  values.set(VKEY, {view_id: VID, viewId: VID, root_kind: 'node', root_ref: '[ap:NOTEX1]',
    renderSpec: {node: '[ap:NOTEX1]'}, rootTitle: 'A saved root', rootDescription: null,
    note: 'opened note', device: 'phone', saved: 10, visited: 11});
  return {hist, key: VID, vkey: VKEY, values, calls, opened: () => opened};
}

test('U04 saved note editor sends only captured key and text after a different trail reaches its cache', async () => {
  const f = fixture();
  f.hist.saved.note(f.key);
  const open = f.opened();
  assert.ok(open, 'the saved note opens the shared editor');
  assert.equal(open.text, 'opened note');
  f.values.set(f.vkey, {...f.values.get(f.vkey), root_ref: '[ap:OTHER1]', device: 'desktop', saved: 99});
  await open.save('submitted words');
  const sent = f.calls[0];
  assert.equal(sent.key, f.vkey);
  assert.equal(sent.value.text, 'submitted words');
  assert.equal(sent.value.base, 'opened note');
  assert.equal(typeof sent.value.operationId, 'string');
  assert.equal(sent.value.retry, undefined);
  assert.equal(sent.value.entries, undefined);
  assert.equal(sent.value.whole, undefined);
});

test('U04 saved inline fallback also sends text only, not a cached whole entry', async () => {
  const f = fixture(false);
  f.hist.saved.note(f.key);
  f.hist.outer.editing.text = 'inline submitted words';
  await f.hist.saveNote();
  const sent = f.calls[0];
  assert.equal(sent.key, f.vkey);
  assert.equal(sent.value.text, 'inline submitted words');
  assert.equal(sent.value.base, 'opened note');
  assert.equal(typeof sent.value.operationId, 'string');
  assert.equal(sent.value.entries, undefined);
  assert.equal(sent.value.whole, undefined);
});

test('U04 Save again, first star and Undo explicitly carry whole intent on the existing kind', async () => {
  const f = fixture();
  await f.hist.saved.save();
  assert.equal(f.calls.at(-1).value.whole, true);
  assert.equal(f.calls.at(-1).value.root_kind, 'node');
  assert.equal(f.calls.at(-1).value.root_ref, '[ap:NOTEX1]');
  assert.equal(f.calls.at(-1).value.entries, undefined, 'a typed descriptor never carries a server trail');
  const original = copy(f.values.get(f.vkey));
  await f.hist.saved.unstar(f.key);
  assert.deepEqual(f.calls.at(-1), {key: f.vkey, value: null});
  await f.hist.saved.undo();
  const {view_id: _viewId, viewId: _viewId2, saved: _saved, visited: _visited, ...restored} = original;
  assert.deepEqual(f.calls.at(-1), {key: f.vkey, value: {...restored, whole: true}});
  f.values.delete(f.vkey);
  await f.hist.saved.star(f.hist.cards()[0].key);
  assert.equal(f.calls.at(-1).value.whole, true);
  assert.equal(f.calls.at(-1).value.root_kind, 'node');
  assert.equal(f.calls.at(-1).value.entries, undefined);
});
