'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, '../static/view-history.js'), 'utf8');
const code = source.match(/    function noteApi\(\) \{[\s\S]*?\n    \}/)?.[0];
assert.ok(code, 'the exact current noteApi body is present');
function editor(context) {
  return vm.runInNewContext('(' + code + ')()', context);
}
test('View recognises a local shared note editor by open without a versions API', () => {
  const local = {open() {}}, parent = {open() {}};
  assert.equal(editor({opcNoteEditor: local, parent: {opcNoteEditor: parent}}), local);
  assert.equal('registerVersions' in local, false);
});
test('View keeps the existing parent note editor fallback when no local open exists', () => {
  const parent = {open() {}};
  assert.equal(editor({opcNoteEditor: {}, parent: {opcNoteEditor: parent}}), parent);
});
test('View keeps the existing null answer for an inaccessible parent', () => {
  const context = {};
  Object.defineProperty(context, 'parent', {get() {throw Error('Different origin.');}});
  assert.equal(editor(context), null);
});
test('View keeps Saved switch visible and reports unavailable on rebuilt marks.js cold error status', () => {
  const nodes = new Map();
  const makeEl = () => ({hidden: true, dataset: {}, value: '', textContent: '', className: '', children: [],
    style: {setProperty() {}}, addEventListener() {}, setAttribute() {}, getAttribute() { return null; },
    before() {}, append(...kids) { this.children.push(...kids); }, replaceChildren(...kids) { this.children = kids; },
    querySelector() { return null; }, querySelectorAll() { return []; }, closest() { return null; },
    focus() {}, setSelectionRange() {}, getBoundingClientRect() { return {height: 0, bottom: 0}; }});
  const doc = {
    getElementById(id) { if (!nodes.has(id)) nodes.set(id, makeEl()); return nodes.get(id); },
    createElement: makeEl, addEventListener() {},
    defaultView: {addEventListener() {}, localStorage: {getItem() { return null; }, setItem() {}}},
  };
  let gone = false, status = 'error';
  const saved = {
    available: false, gone: () => gone, status: () => status,
    entries: () => ({}), has: () => false, get: () => null, subscribe() { return () => {}; },
  };
  const ctx = {console, TextEncoder, setTimeout: () => 1, clearTimeout() {}};
  ctx.globalThis = ctx;
  vm.createContext(ctx);
  vm.runInContext(source, ctx, {filename: 'view-history.js'});
  const history = ctx.opcViewHistory.create({doc, storageKey: 'test-saved-error', render: async () => {}, saved, device: 'phone'});
  history.openRoots('saved');
  assert.equal(doc.getElementById('g-roots-show').hidden, false, 'cold read error keeps Saved switch visible while not gone');
  assert.equal(doc.getElementById('g-roots-status').textContent, '⚠ unavailable', 'cold read error reports unavailable in Saved view');
  gone = true; status = 'unavailable';
  history.paint();
  assert.equal(doc.getElementById('g-roots-show').hidden, true, 'a 404 gone kind hides the Saved switch');
});
