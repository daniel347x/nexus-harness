// U05 Chain 1 W1–W4 discriminators. Loads the modules under test from NOTE_CLIENT_MODULE_DIR
// (default: ../static) so the same assertions can run against the 3406a11 copies.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const flush = async () => { for (let i = 0; i < 8; i++) await Promise.resolve(); };
const moduleDir = process.env.NOTE_CLIENT_MODULE_DIR || path.join(__dirname, '../static');
const read = name => fs.readFileSync(path.join(moduleDir, name), 'utf8');
const {metadataApi} = require('./_app_metadata_fixture.cjs');

function node(tag) {
  const n = {
    tagName: String(tag || 'div').toUpperCase(), className: '', _text: '', value: '', hidden: false, title: '',
    type: '', disabled: false, readOnly: false, placeholder: '', maxLength: 0, spellcheck: false, tabIndex: 0,
    dataset: {}, style: {}, children: [], attrs: {}, listeners: {}, parentNode: null, isConnected: true,
    setAttribute(k, v) { this.attrs[k] = String(v); },
    getAttribute(k) { return this.attrs[k] ?? null; },
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); },
    removeEventListener() {},
    append(...nodes) { for (const child of nodes) { child.parentNode = this; this.children.push(child); } },
    replaceChildren(...nodes) { this.children = []; this._text = ''; this.append(...nodes); },
    remove() { this.isConnected = false; if (this.parentNode) this.parentNode.children = this.parentNode.children.filter(c => c !== this); },
    focus() { if (this.owner) this.owner.activeElement = this; },
    setSelectionRange(a, b) { this.selectionStart = a; this.selectionEnd = b; },
    click() { for (const fn of this.listeners.click || []) fn({preventDefault() {}, stopPropagation() {}, target: this}); },
    fire(type) { for (const fn of this.listeners[type] || []) fn({preventDefault() {}, stopPropagation() {}, target: this, bubbles: true}); },
    closest(sel) { return matches(this, sel) ? this : null; },
    contains(other) { return this === other || this.children.some(c => c.contains?.(other)); },
    querySelector(sel) { return find(this, sel); },
    querySelectorAll(sel) { const out = []; collect(this, sel, out); return out; },
  };
  Object.defineProperty(n, 'textContent', {
    get() { return this._text + this.children.map(c => c.textContent || '').join(''); },
    set(v) { this._text = String(v ?? ''); this.children = []; },
  });
  return n;
}
function matches(n, sel) {
  if (sel === 'textarea') return n.tagName === 'TEXTAREA';
  if (sel.startsWith('.')) return String(n.className).split(/\s+/).includes(sel.slice(1));
  return false;
}
function find(n, sel) {
  if (matches(n, sel)) return n;
  for (const child of n.children || []) { const hit = find(child, sel); if (hit) return hit; }
  return null;
}
function collect(n, sel, out) {
  if (matches(n, sel)) out.push(n);
  for (const child of n.children || []) collect(child, sel, out);
}

function viewHistory() {
  const elements = new Map(), calls = [], notes = [];
  const VID = 'vw_0123456789abcdef';
  const doc = {
    getElementById(id) { if (!elements.has(id)) elements.set(id, node('div')); return elements.get(id); },
    createElement: tag => node(tag), addEventListener() {},
    defaultView: {addEventListener() {}, localStorage: {getItem: () => null, setItem() {}, removeItem() {}}},
  };
  const waiting = [];
  let setResult = true, received = true;
  const values = new Map();
  const saved = {
    available: true,
    get: key => values.has(key) ? JSON.parse(JSON.stringify(values.get(key))) : null,
    has: key => values.has(key),
    entries: () => Object.fromEntries(values),
    subscribe() {},
    set: (key, value) => {
      calls.push(JSON.parse(JSON.stringify({key, value})));
      return new Promise(resolve => waiting.push(resolve));
    },
    received: () => received,
    error: () => 'not saved',
    noteResult: () => ({}),
    lookup: async () => versions.fail ? {ok: false, error: 'versions unavailable'} : {ok: true, data: versions.body},
  };
  const roots = {write: body => { notes.push(JSON.parse(JSON.stringify(body))); return Promise.resolve({ok: true, status: 200, data: {schemaVersion: 1, roots: [], outcome: 'keptBoth', current: body.text, keptVersionId: 'kept', snapshotRevision: 'rev-1'}}); },
    read: async () => ({ok: true, status: 200, data: {schemaVersion: 1, roots: []}})};
  const versions = {fail: false, body: {schemaVersion: 1, versions: [{id: 'v', text: 'kept V'}, {id: 'c', text: 'current C'}], current: 'current C', versionCount: 2, snapshotRevision: 'rev-1'}};
  const ctx = {console, TextEncoder, URL, URLSearchParams, crypto, opcAppMetadata: metadataApi(), setTimeout: fn => { fn?.(); return 1; }, clearTimeout() {},
    fetch: async url => {
      const u = new URL(String(url), 'http://fixture.test');
      if (u.searchParams.get('versions') !== '1') throw new Error('unexpected ' + url);
      if (versions.fail) return {ok: false, status: 503, json: async () => ({error: 'versions unavailable'})};
      return {ok: true, status: 200, json: async () => versions.body};
    }};
  vm.createContext(ctx); vm.runInContext(read('view-history.js'), ctx);
  const key = 'node:ap:NOTEX1';
  const hist = ctx.opcViewHistory.create({doc, storageKey: 'life', render: async () => {}, saved, roots, device: 'desktop', editor: null});
  hist.state.entries = [{id: 1, root: true, kind: 'node', handle: '[ap:NOTEX1]', how: 'node', from: 'outside'}];
  hist.state.viewId = VID;
  hist.outer.list = [{key, note: 'current C', device: 'desktop'}];
  const panel = doc.getElementById('g-roots-panel'); panel.hidden = true;
  const vkey = 'view:' + VID;
  values.set(vkey, {entries: hist.state.entries, cursor: 0, note: 'saved S', device: 'desktop', saved: 10, noted: 11});
  const list = () => doc.getElementById('g-roots-list');
  const area = () => list().querySelector('textarea');
  return {hist, key, vid: VID, vkey, calls, notes, values, list, area, versions,
    release() { waiting.shift()?.(setResult); },
    fail(nextReceived = true) { setResult = false; received = nextReceived; },
    succeed() { setResult = true; received = true; }};
}

test('W2 saved inline: acknowledging S leaves typed N in the same editor', async () => {
  const f = viewHistory();
  f.hist.saved.show('saved');
  f.hist.saved.note(f.key);
  const box = f.area(), editing = f.hist.outer.editing;
  box.value = 'submitted S'; box.fire('input');
  const pending = f.hist.saveNote();
  await Promise.resolve();
  box.value = 'unsent N'; box.fire('input');
  f.release();
  assert.equal(await pending, true);
  assert.equal(f.calls[0].value.text, 'submitted S');
  assert.equal(f.calls[0].value.entries, undefined);
  assert.equal(f.hist.outer.editing, editing);
  assert.equal(f.area(), box);
  assert.equal(box.value, 'unsent N');
  assert.equal(editing.text, 'unsent N');
});

test('W2 saved inline: an older queued acknowledgement cannot close a newer submission', async () => {
  const f = viewHistory();
  f.hist.saved.show('saved');
  f.hist.saved.note(f.key);
  const box = f.area(), editing = f.hist.outer.editing;
  box.value = 'first S'; box.fire('input');
  const first = f.hist.saveNote();
  await Promise.resolve();
  box.value = 'second N'; box.fire('input');
  const second = f.hist.saveNote();
  await Promise.resolve();
  f.release();
  assert.equal(await first, true);
  assert.equal(f.hist.outer.editing, editing);
  assert.equal(box.value, 'second N');
  f.release();
  assert.equal(await second, true);
  assert.equal(f.hist.outer.editing, null);
  assert.equal(f.calls.map(c => c.value.text).join('|'), 'first S|second N');
});

test('W2 saved inline: a decided failure does not settle, and the trail fields stay off the note', async () => {
  const f = viewHistory();
  f.values.set(f.vkey, {...f.values.get(f.vkey), entries: [{handle: '[ap:TRAIL1]'}], saved: 40});
  f.hist.saved.show('saved');
  f.hist.saved.note(f.key);
  const editing = f.hist.outer.editing;
  f.area().value = 'failed S'; f.area().fire('input');
  f.fail(true);
  const pending = f.hist.saveNote();
  await Promise.resolve();
  f.release();
  assert.equal(await pending, false);
  assert.equal(f.hist.outer.editing, editing);
  assert.equal(f.calls[0].value.entries, undefined);
  assert.equal(f.calls[0].value.whole, undefined);
});

test('W3 saved inline: a lost reply keeps the operation id, base and retry', async () => {
  const f = viewHistory();
  f.hist.saved.show('saved');
  f.hist.saved.note(f.key);
  f.area().value = 'phone words'; f.area().fire('input');
  f.fail(false);
  const pending = f.hist.saveNote();
  await Promise.resolve();
  f.release();
  assert.equal(await pending, false);
  f.succeed();
  const retry = f.hist.saveNote();
  await Promise.resolve();
  f.release();
  assert.equal(await retry, true);
  assert.equal(f.calls[1].value.operationId, f.calls[0].value.operationId);
  assert.equal(f.calls[1].value.retry, true);
  assert.equal(f.calls[1].value.base, 'saved S');
  assert.equal(f.calls[1].value.text, 'phone words');
});

test('W3 saved-view editor adapter: lost reply is not a decided false, and success returns C8', async () => {
  let opened;
  const f = viewHistory();
  const hist = f.hist;
  // Recreate with an editor so noteSaved uses the shared window, not the inline box.
  const source = read('view-history.js');
  const elements = new Map();
  const doc = {getElementById(id) { if (!elements.has(id)) elements.set(id, node('div')); return elements.get(id); },
    createElement: tag => node(tag), addEventListener() {}, defaultView: {addEventListener() {}, localStorage: {getItem: () => null, setItem() {}}}};
  const calls = [];
  let setResult = true, received = true, noteResult = {};
  const values = new Map([[f.vkey, {entries: [{handle: '[ap:NOTEX1]'}], cursor: 0, note: 'opened B', saved: 1, noted: 2}]]);
  const saved = {available: true, get: key => values.get(key) ? JSON.parse(JSON.stringify(values.get(key))) : null,
    has: key => values.has(key), entries: () => ({}), subscribe() {},
    set: async (key, value) => { calls.push(JSON.parse(JSON.stringify({key, value}))); return setResult; },
    received: () => received, error: () => 'lost', noteResult: () => noteResult};
  const ctx = {console, TextEncoder, URL, URLSearchParams, crypto, opcAppMetadata: metadataApi(), setTimeout: () => 1, clearTimeout() {}};
  vm.createContext(ctx); vm.runInContext(source, ctx);
  const key = ctx.opcViewHistory.rootKey({handle: '[ap:NOTEX1]', how: 'node'});
  const openedHist = ctx.opcViewHistory.create({doc, storageKey: 'ed', render: async () => {}, saved, device: 'phone',
    editor: () => ({open(options) { opened = options; return true; }})});
  openedHist.state.entries = [{id: 1, root: true, handle: '[ap:NOTEX1]', how: 'node'}];
  openedHist.state.viewId = f.vid;
  openedHist.saved.note(key);
  setResult = false; received = false;
  await assert.rejects(() => opened.save('line A', {text: 'line A', base: 'opened B', operationId: 'op-1', retry: false}), error => error.received === false);
  setResult = true; received = true;
  noteResult = {[f.vkey]: {outcome: 'keptBoth', current: 'line C', keptVersionId: 'id-c', snapshotRevision: 'rev-9'}};
  const result = await opened.save('line A', {text: 'line A', base: 'opened B', operationId: 'op-1', retry: true});
  assert.equal(result.outcome, 'keptBoth');
  assert.equal(result.current, 'line C');
  assert.equal(result.keptVersionId, 'id-c');
  assert.equal(result.snapshotRevision, 'rev-9');
  assert.equal(calls.at(-1).value.retry, true);
  assert.equal(calls.at(-1).value.base, 'opened B');
  assert.equal(calls.at(-1).value.entries, undefined);
  assert.equal(hist.outer.editing, null);
});

test('W4 desktop inline versions door: Use and an in-limit join omit base and keep a distinct buffer; a failed read still Saves', async () => {
  const f = viewHistory();
  f.hist.startNote(f.key);
  const box = f.area();
  box.value = 'unsent U'; box.fire('input');
  const door = f.list().querySelector('.opc-note-versions-btn');
  assert.ok(door, 'desktop inline note has a visible versions door');
  door.click();
  await flush();
  const words = f.list().querySelectorAll('.opc-note-version-text').map(n => n.textContent);
  assert.deepEqual(words, ['kept V', 'current C']);
  f.list().querySelector('.opc-note-version-use').click();
  await f.hist.settled();
  assert.equal(f.notes.at(-1).text, 'kept V');
  assert.equal(f.notes.at(-1).base, undefined);
  assert.equal(f.area(), box);
  assert.equal(box.value, 'unsent U');
  f.list().querySelector('.opc-note-versions-join').click();
  await f.hist.settled();
  assert.equal(f.notes.at(-1).text, 'current C\n\n---\n\nkept V');
  assert.equal(f.notes.at(-1).base, undefined);
  assert.equal(box.value, 'unsent U');
  f.versions.fail = true;
  f.list().querySelector('.opc-note-versions-btn').click();
  f.list().querySelector('.opc-note-versions-btn').click();
  await flush();
  assert.match(f.list().querySelector('.opc-note-versions-status').textContent, /unavailable/i);
  box.value = 'ordinary save'; box.fire('input');
  const saved = f.hist.saveNote();
  await f.hist.settled();
  assert.equal(await saved, true);
  assert.equal(f.notes.at(-1).text, 'ordinary save');
  assert.equal(f.notes.at(-1).base, 'current C');
  await f.hist.settled();
  await flush();
});

test('W4 standalone saved-note fallback: the versions door lists exact words and Use/join go through the saved setter', async () => {
  const f = viewHistory();
  f.versions.body = {schemaVersion: 1, versions: [{id: 'a', text: 'saved A'}, {id: 'b', text: 'saved B'}], current: 'saved B', versionCount: 2};
  f.hist.saved.show('saved');
  f.hist.saved.note(f.key);
  const box = f.area();
  box.value = 'buffer U'; box.fire('input');
  const door = f.list().querySelector('.opc-note-versions-btn');
  assert.ok(door, 'saved inline fallback has a versions door');
  door.click();
  await flush();
  assert.deepEqual(f.list().querySelectorAll('.opc-note-version-text').map(n => n.textContent), ['saved A', 'saved B']);
  f.succeed();
  f.list().querySelector('.opc-note-version-use').click();
  await flush();
  assert.equal(f.calls.at(-1).value.text, 'saved A');
  assert.equal(f.calls.at(-1).value.base, undefined);
  assert.equal(f.calls.at(-1).value.entries, undefined);
  assert.equal(box.value, 'buffer U');
  f.list().querySelector('.opc-note-versions-join').click();
  await flush();
  assert.equal(f.calls.at(-1).value.text, 'saved B\n\n---\n\nsaved A');
  assert.equal(box.value, 'buffer U');
});

// The shared window's former immutable edit-record, Recovery, versions and
// take-over claims are replaced by composer-notes.test.cjs under [ap:OKO11S].
// The seven deferred inline/transport cases and their fixture above stay exact.
