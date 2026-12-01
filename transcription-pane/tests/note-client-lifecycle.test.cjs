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
  const ctx = {console, TextEncoder, URL, URLSearchParams, crypto, setTimeout: fn => { fn?.(); return 1; }, clearTimeout() {},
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
  hist.outer.list = [{key, note: 'current C', device: 'desktop'}];
  const panel = doc.getElementById('g-roots-panel'); panel.hidden = true;
  const vkey = 'view:' + key;
  values.set(vkey, {entries: hist.state.entries, cursor: 0, note: 'saved S', device: 'desktop', saved: 10, noted: 11});
  const list = () => doc.getElementById('g-roots-list');
  const area = () => list().querySelector('textarea');
  return {hist, key, vkey, calls, notes, values, list, area, versions,
    release() { waiting.shift()?.(setResult); },
    fail(nextReceived = true) { setResult = false; received = nextReceived; },
    succeed() { setResult = true; received = true; }};
}

test('W2 saved inline: acknowledging S leaves typed N in the same editor', async () => {
  const f = viewHistory();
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
  const ctx = {console, TextEncoder, URL, URLSearchParams, crypto, setTimeout: () => 1, clearTimeout() {}};
  vm.createContext(ctx); vm.runInContext(source, ctx);
  const key = ctx.opcViewHistory.rootKey({handle: '[ap:NOTEX1]', how: 'node'});
  const openedHist = ctx.opcViewHistory.create({doc, storageKey: 'ed', render: async () => {}, saved, device: 'phone',
    editor: () => ({open(options) { opened = options; return true; }})});
  openedHist.state.entries = [{id: 1, root: true, handle: '[ap:NOTEX1]', how: 'node'}];
  openedHist.saved.note(key);
  setResult = false; received = false;
  await assert.rejects(() => opened.save('line A', {text: 'line A', base: 'opened B', operationId: 'op-1', retry: false}), error => error.received === false);
  setResult = true; received = true;
  noteResult = {[ 'view:' + key ]: {outcome: 'keptBoth', current: 'line C', keptVersionId: 'id-c', snapshotRevision: 'rev-9'}};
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

function editorPage(sharedStore) {
  const body = node('body');
  body.classList = {add() {}, remove() {}, contains: () => false};
  const active = {current: body};
  const store = sharedStore || new Map();
  const document = {
    body, activeElement: body, createElement: tag => { const n = node(tag); n.owner = document; return n; },
    addEventListener() {}, removeEventListener() {},
    querySelector(sel) { return body.querySelector(sel); },
    querySelectorAll(sel) { return body.querySelectorAll(sel); },
  };
  Object.defineProperty(document, 'activeElement', {get() { return active.current; }, set(v) { active.current = v; }});
  body.owner = document;
  const listeners = [];
  const window = {document, innerHeight: 800, innerWidth: 1200,
    localStorage: {
      getItem: k => store.has(k) ? store.get(k) : null, setItem: (k, v) => store.set(k, String(v)), removeItem: k => store.delete(k),
      key: i => [...store.keys()][i] ?? null, get length() { return store.size; },
    },
    addEventListener(type, fn) { listeners.push({type, fn}); }, removeEventListener() {}};
  const ctx = {console, TextEncoder, URL, URLSearchParams, crypto, setTimeout: (fn, ms) => { if (!ms) fn(); return 1; }, clearTimeout() {},
    document, window, localStorage: window.localStorage, confirm: () => false, performance: {now: () => 0}};
  ctx.globalThis = ctx;
  vm.createContext(ctx);
  vm.runInContext(read('refine-defaults.js') + '\n' + read('refine-core.js') + '\n' + read('refine-settings.js') + '\n' + read('context-service.js') + '\n' + read('edit-records.js') + '\n' + read('note-editor.js'), ctx);
  // Dan, 2026-11-21: a run's outcome away from its window goes to the host's status line (captured here), never a floating toast.
  const said = [];
  ctx.opcNoteEditor.configure({notify: (text, error) => said.push({text, error})});
  return {ctx, document, store, body, window, listeners, said};
}

function noteRecords(store, key) {
  const found = [];
  for (const [storageKey, value] of store) {
    if (!String(storageKey).startsWith('opc_note_draft_v1:') || value == null || value === 'null') continue;
    try {
      const record = JSON.parse(value);
      if (record && record.key === key && typeof record.text === 'string') found.push(record);
    } catch (_) { /* not a record */ }
  }
  return found.sort((a, b) => (b.rev - a.rev) || (b.at - a.at) || String(a.id).localeCompare(String(b.id)));
}

test('W4 standalone saved-note fallback: the versions door lists exact words and Use/join go through the saved setter', async () => {
  const f = viewHistory();
  f.versions.body = {schemaVersion: 1, versions: [{id: 'a', text: 'saved A'}, {id: 'b', text: 'saved B'}], current: 'saved B', versionCount: 2};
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

test('W1 shared editor: Use this version and an in-limit join keep prior current off an equal base and leave distinct U', async () => {
  const page = editorPage();
  const posts = [];
  let versions = {versions: [{id: 'r', text: 'retained R'}, {id: 'v', text: 'chosen V'}, {id: 'c', text: 'unique C'}], current: 'unique C', versionCount: 3};
  const load = async () => versions;
  const saver = async (text, capture) => {
    posts.push(JSON.parse(JSON.stringify({text, capture})));
    if (capture?.base === 'unique C') return {outcome: 'applied', current: text, snapshotRevision: 'rev'};
    return {outcome: 'keptBoth', current: text, keptVersionId: 'prior', snapshotRevision: 'rev'};
  };
  let after = 0;
  assert.equal(page.ctx.opcNoteEditor.open({title: 'Note', text: 'unique C', key: 'item:life', save: saver, versions: load, afterSave: () => { after++; }}), true);
  const box = page.document.querySelector('textarea');
  box.value = 'unsent U'; box.fire('input');
  await flush();
  const door = page.document.querySelector('.opc-note-versions-btn');
  assert.ok(door && !door.hidden, 'versions door is visible after the read');
  door.click();
  await flush();
  const use = page.document.querySelectorAll('.opc-note-version-use');
  const chosen = [...use].find(button => button.parentNode.querySelector('.opc-note-version-text').textContent === 'chosen V');
  chosen.click();
  await flush();
  assert.equal(posts.at(-1).capture.base, undefined);
  assert.equal(posts.at(-1).capture.retry, false);
  assert.equal(posts.at(-1).text, 'chosen V');
  assert.equal(page.document.querySelector('textarea'), box);
  assert.equal(box.value, 'unsent U');
  assert.equal(after, 0, 'the version acknowledgement is not a save of U');
  const draft = noteRecords(page.store, 'item:life')[0];
  assert.equal(draft.text, 'unsent U');
  page.document.querySelector('.opc-note-versions-join').click();
  await flush();
  assert.equal(posts.at(-1).text, 'unique C\n\n---\n\nretained R\n\n---\n\nchosen V');
  assert.equal(posts.at(-1).capture.base, undefined);
  assert.equal(box.value, 'unsent U');
  posts.length = 0;
  const failing = async () => false;
  page.ctx.opcNoteEditor.close();
  page.ctx.opcNoteEditor.open({title: 'Note', text: 'unique C', key: 'item:life', save: failing, versions: load});
  const again = page.document.querySelector('textarea');
  again.value = 'still U'; again.fire('input');
  await Promise.resolve();
  page.document.querySelector('.opc-note-versions-btn').click();
  await flush();
  page.document.querySelector('.opc-note-version-use').click();
  await flush();
  assert.equal(page.document.querySelector('textarea'), again);
  assert.equal(again.value, 'still U');
});

test('W3 shared editor: Escape/reopen and a supplied Open keep the unsettled operation; a restored draft saves its own base', async () => {
  const page = editorPage();
  const posts = [];
  let fail = true;
  const saver = async (text, capture) => {
    posts.push(JSON.parse(JSON.stringify(capture)));
    if (fail) { const error = new Error('no reply'); error.received = false; error.status = 0; throw error; }
    return {outcome: 'applied', current: text, snapshotRevision: 'rev'};
  };
  page.ctx.opcNoteEditor.open({title: 'Note', text: 'base B', key: 'item:retry', save: saver});
  const box = page.document.querySelector('textarea');
  box.value = 'line A'; box.fire('input');
  page.document.querySelector('.opc-note-save').click();
  await flush();
  const first = posts[0];
  const escape = page.listeners.find(entry => entry.type === 'keydown');
  escape.fn({key: 'Escape', preventDefault() {}, stopPropagation() {}});
  page.ctx.opcNoteEditor.open({title: 'Note', text: 'base B', key: 'item:retry', save: saver});
  const reopened = page.document.querySelector('textarea');
  assert.equal(reopened.value, 'line A');
  fail = false;
  page.document.querySelector('.opc-note-save').click();
  await flush();
  const retry = posts.at(-1);
  assert.equal(retry.operationId, first.operationId);
  assert.equal(retry.base, 'base B');
  assert.equal(retry.retry, true);
  assert.equal(retry.text, 'line A');
  // Supplied Open identity, even if the draft text is what a background error kept.
  page.store.set('opc_note_draft_v1:item:open', JSON.stringify({text: 'line A', base: 'base B', editId: 9, at: 1}));
  const opened = [];
  page.ctx.opcNoteEditor.open({title: 'Note', text: 'fetched C', key: 'item:open', save: async (text, capture) => { opened.push(capture); return {ok: true}; },
    editId: 9, base: 'base B', operationId: 'op-open'});
  assert.equal(page.document.querySelector('textarea').value, 'line A');
  page.document.querySelector('.opc-note-save').click();
  await flush();
  assert.equal(opened[0].operationId, 'op-open');
  assert.equal(opened[0].base, 'base B');
  assert.equal(opened[0].retry, true);
  // Restored draft, no unsettled operation: Save without input sends the draft base and clears that draft.
  page.store.set('opc_note_draft_v1:item:draft', JSON.stringify({text: 'draft U', base: 'base B', editId: 4, at: 2}));
  const draftPosts = [];
  page.ctx.opcNoteEditor.open({title: 'Note', text: 'fetched other', key: 'item:draft', save: async (text, capture) => { draftPosts.push(capture); return {outcome: 'applied', current: text}; }});
  assert.equal(page.document.querySelector('textarea').value, 'draft U');
  page.document.querySelector('.opc-note-save').click();
  await flush();
  assert.equal(draftPosts[0].base, 'base B');
  assert.equal(draftPosts[0].text, 'draft U');
  assert.equal(noteRecords(page.store, 'item:draft').some(record => record.text === 'draft U' && record.text !== record.base), false);
});

// F12: a held Save, Escape, and a same-key reopen. The real input/Save/Escape handlers drive it.
function heldEditor() {
  const page = editorPage();
  const posts = [];
  const waiting = [];
  let callbacks = 0;
  const saver = (text, capture) => {
    posts.push(JSON.parse(JSON.stringify(capture)));
    return new Promise(resolve => waiting.push(resolve));
  };
  return {
    page, posts, saver,
    callbacks: () => callbacks,
    afterSave: () => { callbacks++; },
    release(result) {
      const resolve = waiting.shift();
      if (!resolve) throw new Error('no held acknowledgement');
      resolve(result || {outcome: 'applied', current: posts.at(-1).text, snapshotRevision: 'rev'});
    },
    escape() {
      page.listeners.find(entry => entry.type === 'keydown').fn({key: 'Escape', preventDefault() {}, stopPropagation() {}});
    },
    type(text) {
      const box = page.document.querySelector('textarea');
      box.value = text;
      box.fire('input');
      return box;
    },
    clickSave() { page.document.querySelector('.opc-note-save').click(); },
    draft(key) { return noteRecords(page.store, key)[0] || null; },
  };
}

test('F12 shared editor: delayed S leaves reopened N in the same editor, its draft and the next Save', async () => {
  const h = heldEditor();
  const key = 'item:held';
  h.page.ctx.opcNoteEditor.open({title: 'Note', text: 'base B', key, save: h.saver, afterSave: h.afterSave});
  h.type('submitted S');
  h.clickSave();
  await flush();
  assert.equal(h.posts.length, 1);
  assert.equal(h.posts[0].text, 'submitted S');
  const firstId = h.posts[0].operationId;
  h.escape();
  assert.equal(h.page.ctx.opcNoteEditor.open({title: 'Note', text: 'base B', key, save: h.saver, afterSave: h.afterSave}), true);
  const box = h.type('unsent N');
  assert.equal(box.readOnly, false);
  assert.equal(h.draft(key).text, 'unsent N');
  h.release();
  await flush();
  assert.equal(h.callbacks(), 1, 'S acknowledgement still runs its callback once');
  assert.equal(h.page.ctx.opcNoteEditor.isOpen(), true);
  assert.equal(h.page.document.querySelector('textarea'), box);
  assert.equal(box.isConnected, true);
  assert.equal(box.value, 'unsent N');
  assert.equal(box.readOnly, false);
  assert.equal(h.draft(key).text, 'unsent N');
  h.clickSave();
  await flush();
  assert.equal(h.posts.length, 2);
  assert.equal(h.posts[1].text, 'unsent N');
  assert.equal(h.posts[1].base, 'base B');
  assert.equal(h.posts[1].retry, false);
  assert.notEqual(h.posts[1].operationId, firstId);
  h.release();
  await flush();
  assert.equal(h.page.ctx.opcNoteEditor.isOpen(), false);
  assert.equal(h.draft(key), null);
});

test('F12 shared editor: an older acknowledgement does not settle a newer issued submission', async () => {
  const h = heldEditor();
  const key = 'item:newer';
  h.page.ctx.opcNoteEditor.open({title: 'Note', text: 'base B', key, save: h.saver, afterSave: h.afterSave});
  h.type('submitted S');
  h.clickSave();
  await flush();
  h.escape();
  h.page.ctx.opcNoteEditor.open({title: 'Note', text: 'base B', key, save: h.saver, afterSave: h.afterSave});
  const box = h.type('unsent N');
  h.clickSave();
  await flush();
  assert.equal(h.posts[1].text, 'unsent N');
  assert.notEqual(h.posts[1].operationId, h.posts[0].operationId);
  h.release();
  await flush();
  assert.equal(h.callbacks(), 1);
  assert.equal(h.page.ctx.opcNoteEditor.isOpen(), true);
  assert.equal(h.page.document.querySelector('textarea'), box);
  assert.equal(box.value, 'unsent N');
  assert.equal(h.draft(key).text, 'unsent N');
  assert.equal(h.posts.length, 2, 'the newer submission is still held');
  h.release();
  await flush();
  assert.equal(h.page.ctx.opcNoteEditor.isOpen(), false);
  assert.equal(h.draft(key), null);
  assert.equal(h.callbacks(), 2);
});

test('F12 shared editor: a different-key editor keeps N when the older acknowledgement lands', async () => {
  const h = heldEditor();
  h.page.ctx.opcNoteEditor.open({title: 'Note', text: 'base B', key: 'item:held', save: h.saver, afterSave: h.afterSave});
  h.type('submitted S');
  h.clickSave();
  await flush();
  h.escape();
  h.page.ctx.opcNoteEditor.open({title: 'Note', text: 'base B', key: 'item:other', save: h.saver, afterSave: h.afterSave});
  const box = h.type('unsent N');
  h.release();
  await flush();
  assert.equal(h.callbacks(), 1);
  assert.equal(h.page.document.querySelector('textarea'), box);
  assert.equal(box.value, 'unsent N');
  assert.equal(h.draft('item:other').text, 'unsent N');
  assert.equal(h.page.ctx.opcNoteEditor.isOpen(), true);
});

test('F12 shared editor: an unchanged reopened submission still settles, and delete still clears', async () => {
  const h = heldEditor();
  const key = 'item:same';
  h.page.ctx.opcNoteEditor.open({title: 'Note', text: 'base B', key, save: h.saver, afterSave: h.afterSave});
  h.type('submitted S');
  h.clickSave();
  await flush();
  h.escape();
  h.page.ctx.opcNoteEditor.open({title: 'Note', text: 'base B', key, save: h.saver, afterSave: h.afterSave});
  assert.equal(h.page.document.querySelector('textarea').value, 'submitted S');
  const capturedKey = [...h.page.store.keys()].find(storageKey => {
    try {
      const record = JSON.parse(h.page.store.get(storageKey));
      return record && record.key === key && record.text === 'submitted S' && record.text !== record.base;
    } catch (_) { return false; }
  });
  assert.ok(capturedKey, 'the held Save captured a recoverable version');
  h.release();
  await flush();
  assert.equal(h.callbacks(), 1);
  // The acknowledgement settles the captured version. A reopened window may stay, holding a fresh record of the saved words.
  assert.equal(h.page.ctx.opcNoteEditor.isOpen(), true);
  assert.equal(h.page.document.querySelector('textarea').value, 'submitted S');
  assert.equal(h.page.store.has(capturedKey), false, 'the acknowledgement settles the captured version and its witness is gone');
  h.type('submitted S plus');
  h.clickSave();
  await flush();
  assert.equal(h.posts.at(-1).text, 'submitted S plus');
  assert.equal(h.posts.at(-1).base, 'submitted S');
  assert.notEqual(h.posts.at(-1).operationId, h.posts[0].operationId);
  h.release();
  await flush();
  h.page.ctx.confirm = () => true;
  h.page.ctx.opcNoteEditor.open({title: 'Note', text: 'saved note', key: 'item:delete', save: h.saver, afterSave: h.afterSave});
  h.type('saved note plus');
  h.page.document.querySelector('.opc-note-delete').click();
  await flush();
  assert.equal(h.posts.at(-1).text, '');
  h.release();
  await flush();
  assert.equal(h.page.ctx.opcNoteEditor.isOpen(), false);
  assert.equal(h.draft('item:delete'), null);
});

test('F12 shared editor: leaving again after N keeps that draft when S acknowledges', async () => {
  const h = heldEditor();
  const key = 'item:left';
  h.page.ctx.opcNoteEditor.open({title: 'Note', text: 'base B', key, save: h.saver, afterSave: h.afterSave});
  h.type('submitted S');
  h.clickSave();
  await flush();
  h.escape();
  h.page.ctx.opcNoteEditor.open({title: 'Note', text: 'base B', key, save: h.saver, afterSave: h.afterSave});
  h.type('unsent N');
  h.escape();
  h.release();
  await flush();
  assert.equal(h.callbacks(), 1);
  assert.equal(h.draft(key).text, 'unsent N');
  h.page.ctx.opcNoteEditor.open({title: 'Note', text: 'base B', key, save: h.saver, afterSave: h.afterSave});
  const box = h.page.document.querySelector('textarea');
  assert.equal(box.value, 'unsent N');
  assert.equal(box.readOnly, false);
  h.clickSave();
  await flush();
  assert.equal(h.posts.at(-1).text, 'unsent N');
  assert.equal(h.posts.at(-1).retry, false);
});

test('writeAndSave keeps the device copy over the buffer base and edit id, not the fetched note', async () => {
  const page = editorPage();
  const key = 'item:write-then-save';
  page.ctx.AbortController = AbortController;
  page.ctx.fetch = () => new Promise(() => {});
  page.store.set('opc_note_draft_v1:' + key, JSON.stringify({text: 'buffer words', base: 'older base', editId: 7, at: 1}));
  assert.equal(page.ctx.opcNoteEditor.open({
    title: 'Note', text: 'fetched note', key, context: {item: key}, message: {text: 'the item'},
    save: async () => ({ok: true}),
  }), true);
  const box = page.document.querySelector('textarea');
  assert.equal(box.value, 'buffer words');
  const writeThen = page.document.querySelector('.opc-note-ras-write-full');
  assert.ok(writeThen, 'a note with a subject offers ✍️ Full, then Save');
  writeThen.click();
  const draft = noteRecords(page.store, key).find(record => record.text === 'buffer words');
  assert.equal(draft.text, 'buffer words');
  assert.equal(draft.base, 'older base');
  assert.equal(draft.id, '7');
  assert.notEqual(draft.base, 'fetched note');
  assert.equal(page.ctx.opcNoteEditor.isOpen(), false);
});

test('T1 ruling path: after the older acknowledgement the next Save posts the acknowledged words as its base', async () => {
  async function followUp(next, label) {
    const h = heldEditor();
    const key = 'item:' + label;
    h.page.ctx.opcNoteEditor.open({title: 'Note', text: 'base B', key, save: h.saver, afterSave: h.afterSave});
    h.type('submitted S');
    h.clickSave();
    await flush();
    const firstId = h.posts[0].operationId;
    h.escape();
    assert.equal(h.page.ctx.opcNoteEditor.open({title: 'Note', text: 'base B', key, save: h.saver, afterSave: h.afterSave}), true);
    assert.equal(h.page.document.querySelector('textarea').value, 'submitted S');
    h.release();
    await flush();
    assert.equal(h.callbacks(), 1, 'the older acknowledgement runs afterSave once');
    assert.equal(h.page.ctx.opcNoteEditor.isOpen(), true);
    assert.equal(h.page.document.querySelector('textarea').value, 'submitted S');
    h.type(next);
    h.clickSave();
    await flush();
    const post = h.posts.at(-1);
    assert.equal(post.text, next);
    assert.equal(post.base, 'submitted S', label + ' posts the acknowledged words, not the pre-save base');
    assert.equal(post.retry, false);
    assert.notEqual(post.operationId, firstId);
    return h;
  }
  await followUp('submitted S and eggs', 'addition');
  await followUp('base B', 'correction');
});

test('T2 later session: a reload that lost a landed save posts the fetched note as its base', async () => {
  const store = new Map();
  const page1 = editorPage(store);
  page1.ctx.opcNoteEditor.open({
    title: 'Note', text: 'base B', key: 'item:reload',
    save: () => new Promise(() => {}),
  });
  const box = page1.document.querySelector('textarea');
  box.value = 'submitted S'; box.fire('input');
  page1.document.querySelector('.opc-note-save').click();
  await flush();
  const page2 = editorPage(store);
  const posts = [];
  assert.equal(page2.ctx.opcNoteEditor.open({
    title: 'Note', text: 'submitted S', key: 'item:reload',
    save: async (text, capture) => { posts.push(JSON.parse(JSON.stringify(capture))); return {outcome: 'applied', current: text}; },
  }), true);
  assert.equal(page2.document.querySelector('textarea').value, 'submitted S');
  const again = page2.document.querySelector('textarea');
  again.value = 'submitted S and more'; again.fire('input');
  page2.document.querySelector('.opc-note-save').click();
  await flush();
  assert.equal(posts.length, 1);
  assert.equal(posts[0].text, 'submitted S and more');
  assert.equal(posts[0].base, 'submitted S');
  assert.notEqual(posts[0].base, 'base B');
});

test('both sides: Save posts text, base and operationId, and settles only the captured version', async () => {
  const page = editorPage();
  const key = 'item:both';
  const posts = [];
  assert.equal(page.ctx.opcNoteEditor.open({
    title: 'Note', text: 'saved', key,
    save: async (text, capture) => { posts.push({text, capture}); return {ok: true}; },
  }), true);
  const box = page.document.querySelector('textarea');
  box.value = 'mine'; box.fire('input');
  const other = page.ctx.opcEditRecords.create({
    storage: () => page.window.localStorage, tabId: 'other-tab', random: () => 'other-edit',
  });
  const foreign = other.begin({targetKind: 'note', key, base: 'saved', text: 'other tab words'});
  assert.equal(foreign.outcome, 'kept');
  page.document.querySelector('.opc-note-save').click();
  await flush();
  assert.equal(posts.length, 1);
  assert.equal(posts[0].text, 'mine');
  assert.equal(posts[0].capture.text, 'mine');
  assert.equal(posts[0].capture.base, 'saved');
  assert.equal(typeof posts[0].capture.operationId, 'string');
  assert.ok(posts[0].capture.operationId);
  assert.equal(page.store.get(foreign.witness.key), foreign.witness.value, 'another tab\'s version survives this Save');
  assert.equal(noteRecords(page.store, key).some(record => record.text === 'mine' && record.text !== record.base), false);
});

// T4/T5/T6: a landed Save whose reply the discarded page never saw. Page 1's saver never resolves.
async function lostReply(key) {
  const store = new Map();
  const page1Posts = [];
  const page1 = editorPage(store);
  page1.ctx.opcNoteEditor.open({
    title: 'Note', text: 'base B', key,
    save: (text, capture) => { page1Posts.push(JSON.parse(JSON.stringify(capture))); return new Promise(() => {}); },
  });
  const box = page1.document.querySelector('textarea');
  box.value = 'submitted S'; box.fire('input');
  page1.document.querySelector('.opc-note-save').click();
  await flush();
  assert.equal(page1Posts.length, 1);
  assert.equal(page1Posts[0].text, 'submitted S');
  assert.equal(page1Posts[0].base, 'base B');
  return { store, key, page1Posts };
}

test('T4 lost reply then Save: the next open shows the saved note, and the leftover has ended', async () => {
  const { store, key, page1Posts } = await lostReply('item:t4');
  const page2 = editorPage(store);
  const posts = [];
  let afterSave = 0;
  assert.equal(page2.ctx.opcNoteEditor.open({
    title: 'Note', text: 'submitted S', key,
    save: async (text, capture) => { posts.push(JSON.parse(JSON.stringify(capture))); return { outcome: 'applied', current: text }; },
    afterSave: () => { afterSave++; },
  }), true);
  assert.equal(page2.document.querySelector('textarea').value, 'submitted S');
  const again = page2.document.querySelector('textarea');
  again.value = 'submitted S and more'; again.fire('input');
  page2.document.querySelector('.opc-note-save').click();
  await flush();
  assert.equal(posts.length, 1);
  assert.equal(posts[0].text, 'submitted S and more');
  assert.equal(posts[0].base, 'submitted S');
  assert.equal(posts[0].retry, false);
  assert.notEqual(posts[0].operationId, page1Posts[0].operationId);
  assert.equal(afterSave, 1);
  assert.equal(noteRecords(store, key).some(record => record.text === 'submitted S' && record.base === 'base B'), false,
    'a stored record still holds the discarded page leftover');
  async function nextOpen(page, label) {
    const follow = [];
    assert.equal(page.ctx.opcNoteEditor.open({
      title: 'Note', text: 'submitted S and more', key,
      save: async (text, capture) => { follow.push(JSON.parse(JSON.stringify(capture))); return { outcome: 'applied', current: text }; },
    }), true, label);
    assert.equal(page.document.querySelector('textarea').value, 'submitted S and more', label + ' did not show the saved note');
    assert.equal(page.document.querySelector('.opc-note-restored'), null, label + ' offered Unsaved text');
    page.document.querySelector('.opc-note-save').click();
    await flush();
    assert.equal(follow.length, 1, label);
    assert.equal(follow[0].text, 'submitted S and more', label);
    assert.equal(follow[0].base, 'submitted S and more', label);
  }
  await nextOpen(page2, 'page 2');
  await nextOpen(editorPage(store), 'page 3');
});

test('T5 lost reply then Cancel: no false notice, the leftover ends, and a later note is not covered', async () => {
  const { store, key } = await lostReply('item:t5');
  const page2 = editorPage(store);
  assert.equal(page2.ctx.opcNoteEditor.open({
    title: 'Note', text: 'submitted S', key,
    save: async () => ({ outcome: 'applied' }),
  }), true);
  assert.equal(page2.document.querySelector('textarea').value, 'submitted S');
  page2.document.querySelector('.opc-note-cancel').click();
  const toasts = page2.said.map(entry => entry.text);
  assert.equal(toasts.some(text => text.includes('not kept locally')), false, 'Cancel showed a false notice: ' + toasts.join(' | '));
  assert.equal(noteRecords(store, key).some(record => record.text === 'submitted S' && record.base === 'base B'), false,
    'Cancel left the discarded page leftover');
  const later = editorPage(store);
  assert.equal(later.ctx.opcNoteEditor.open({
    title: 'Note', text: 'other', key,
    save: async () => ({ ok: true }),
  }), true);
  assert.equal(later.document.querySelector('textarea').value, 'other');
  assert.equal(later.document.querySelector('.opc-note-restored'), null, 'a later note was covered by the leftover');
});

test('T6 lost reply, type, Escape and reopen: the Save posts the base that window began from', async () => {
  const { store, key } = await lostReply('item:t6');
  const page2 = editorPage(store);
  const posts = [];
  const save = async (text, capture) => { posts.push(JSON.parse(JSON.stringify(capture))); return { outcome: 'applied', current: text }; };
  assert.equal(page2.ctx.opcNoteEditor.open({ title: 'Note', text: 'submitted S', key, save }), true);
  const box = page2.document.querySelector('textarea');
  assert.equal(box.value, 'submitted S');
  box.value = 'submitted S typed'; box.fire('input');
  page2.listeners.find(entry => entry.type === 'keydown').fn({ key: 'Escape', preventDefault() {}, stopPropagation() {} });
  assert.equal(page2.ctx.opcNoteEditor.isOpen(), false);
  assert.equal(page2.ctx.opcNoteEditor.open({ title: 'Note', text: 'submitted S', key, save }), true);
  assert.equal(page2.document.querySelector('textarea').value, 'submitted S typed');
  page2.document.querySelector('.opc-note-save').click();
  await flush();
  assert.equal(posts.length, 1);
  assert.equal(posts[0].text, 'submitted S typed');
  assert.equal(posts[0].base, 'submitted S', 'Escape and reopen posted the pre-save base');
  assert.notEqual(posts[0].base, 'base B');
});

function falseNotice(page) {
  return page.said.map(entry => entry.text).filter(text => text.includes('not kept locally'));
}

// T7/T8: the same leftover, finished by a Save that types nothing and by Delete. The leftover is read
// immediately after that acknowledgement, before any later Save.
test('T7 lost reply then Save without typing: the post uses the saved note as its base, the leftover ends, and a later open is not covered', async () => {
  const { store, key, page1Posts } = await lostReply('item:t7');
  const page2 = editorPage(store);
  const posts = [];
  let afterSave = 0;
  assert.equal(page2.ctx.opcNoteEditor.open({
    title: 'Note', text: 'submitted S', key,
    save: async (text, capture) => { posts.push(JSON.parse(JSON.stringify(capture))); return { outcome: 'applied', current: text }; },
    afterSave: () => { afterSave++; },
  }), true);
  assert.equal(page2.document.querySelector('textarea').value, 'submitted S');
  page2.document.querySelector('.opc-note-save').click();
  await flush();
  assert.equal(posts.length, 1);
  assert.equal(posts[0].text, 'submitted S');
  assert.equal(posts[0].base, 'submitted S');
  assert.equal(posts[0].retry, false);
  assert.notEqual(posts[0].operationId, page1Posts[0].operationId);
  assert.equal(afterSave, 1);
  assert.equal(falseNotice(page2).length, 0, 'plain Save showed a false notice: ' + falseNotice(page2).join(' | '));
  assert.equal(noteRecords(store, key).some(record => record.text === 'submitted S' && record.base === 'base B'), false,
    'a stored record still holds the discarded page leftover');
  const later = editorPage(store);
  const follow = [];
  assert.equal(later.ctx.opcNoteEditor.open({
    title: 'Note', text: 'other', key,
    save: async (text, capture) => { follow.push(JSON.parse(JSON.stringify(capture))); return { outcome: 'applied', current: text }; },
  }), true);
  assert.equal(later.document.querySelector('textarea').value, 'other');
  assert.equal(later.document.querySelector('.opc-note-restored'), null, 'a later note was covered by the leftover');
  later.document.querySelector('.opc-note-save').click();
  await flush();
  assert.equal(follow.length, 1);
  assert.equal(follow[0].text, 'other');
  assert.equal(follow[0].base, 'other');
});

test('T8 lost reply then Delete: one question, empty text on the saved base, the leftover ends, and the deleted words are not offered back', async () => {
  const { store, key } = await lostReply('item:t8');
  const page2 = editorPage(store);
  const posts = [];
  let afterSave = 0;
  let asked = 0;
  assert.equal(page2.ctx.opcNoteEditor.open({
    title: 'Note', text: 'submitted S', key,
    save: async (text, capture) => { posts.push(JSON.parse(JSON.stringify(capture))); return { outcome: 'applied', current: text }; },
    afterSave: () => { afterSave++; },
  }), true);
  assert.equal(page2.document.querySelector('textarea').value, 'submitted S');
  page2.ctx.confirm = () => { asked++; return true; };
  page2.document.querySelector('.opc-note-delete').click();
  await flush();
  assert.equal(asked, 1, 'Delete asked ' + asked + ' times');
  assert.equal(posts.length, 1);
  assert.equal(posts[0].text, '');
  assert.equal(posts[0].base, 'submitted S');
  assert.equal(afterSave, 1);
  assert.equal(falseNotice(page2).length, 0, 'Delete showed a false notice: ' + falseNotice(page2).join(' | '));
  assert.equal(noteRecords(store, key).some(record => record.text === 'submitted S' && record.base === 'base B'), false,
    'a stored record still holds the discarded page leftover');
  const later = editorPage(store);
  assert.equal(later.ctx.opcNoteEditor.open({
    title: 'Note', text: '', key,
    save: async () => ({ ok: true }),
  }), true);
  assert.equal(later.document.querySelector('textarea').value, '');
  assert.equal(later.document.querySelector('.opc-note-restored'), null, 'the deleted note was offered back');
});

// The other window has already ended the leftover. These must not gain a false notice. The second
// Cancel is CV-121; the Save and Delete rows are the same face on the acknowledgement that closes first.
async function twoWindows(key) {
  const lost = await lostReply(key);
  const pageA = editorPage(lost.store);
  const pageB = editorPage(lost.store);
  const open = page => page.ctx.opcNoteEditor.open({
    title: 'Note', text: 'submitted S', key,
    save: async () => ({ outcome: 'applied' }),
  });
  assert.equal(open(pageA), true);
  assert.equal(open(pageB), true);
  return { ...lost, pageA, pageB };
}

test('two windows: a later plain Save does not say not kept locally after the other window ended the leftover', async () => {
  const { store, key, pageA, pageB } = await twoWindows('item:two-save');
  pageA.document.querySelector('.opc-note-cancel').click();
  assert.equal(noteRecords(store, key).some(record => record.text === 'submitted S' && record.base === 'base B'), false);
  pageB.document.querySelector('.opc-note-save').click();
  await flush();
  assert.equal(falseNotice(pageB).length, 0, 'plain Save showed a false notice: ' + falseNotice(pageB).join(' | '));
  assert.equal(noteRecords(store, key).some(record => record.text === 'submitted S' && record.base === 'base B'), false);
});

test('two windows: a later Delete does not say not kept locally after the other window ended the leftover', async () => {
  const { store, key, pageA, pageB } = await twoWindows('item:two-delete');
  pageA.document.querySelector('.opc-note-cancel').click();
  assert.equal(noteRecords(store, key).some(record => record.text === 'submitted S' && record.base === 'base B'), false);
  let asked = 0;
  pageB.ctx.confirm = () => { asked++; return true; };
  pageB.document.querySelector('.opc-note-delete').click();
  await flush();
  assert.equal(asked, 1);
  assert.equal(falseNotice(pageB).length, 0, 'Delete showed a false notice: ' + falseNotice(pageB).join(' | '));
  assert.equal(noteRecords(store, key).some(record => record.text === 'submitted S' && record.base === 'base B'), false);
});

test('two windows: a typed Save does not say not kept locally after the other window ended the leftover', async () => {
  const { pageA, pageB } = await twoWindows('item:two-typed');
  pageA.document.querySelector('.opc-note-cancel').click();
  const box = pageB.document.querySelector('textarea');
  box.value = 'submitted S two'; box.fire('input');
  pageB.document.querySelector('.opc-note-save').click();
  await flush();
  assert.equal(falseNotice(pageB).length, 0, 'typed Save showed a false notice: ' + falseNotice(pageB).join(' | '));
});

test('two windows: the second Cancel does not say not kept locally after the other window ended the leftover', async () => {
  const { store, key, pageA, pageB } = await twoWindows('item:two-cancel');
  pageA.document.querySelector('.opc-note-cancel').click();
  assert.equal(noteRecords(store, key).some(record => record.text === 'submitted S' && record.base === 'base B'), false);
  pageB.document.querySelector('.opc-note-cancel').click();
  assert.equal(falseNotice(pageB).length, 0, 'the second Cancel showed a false notice: ' + falseNotice(pageB).join(' | '));
  assert.equal(noteRecords(store, key).some(record => record.text === 'submitted S' && record.base === 'base B'), false);
});

// U06-A7 (bake-off reconnaissance [ap:607QV9]): Cancel stays enabled while a typed Save reads Saving…. It closes at once but
// leaves those typed words to that Save: its acknowledgement settles them, and a failure leaves them for the next open's
// Unsaved text banner, exactly as Escape does. Desktop panel and phone sheet share this one handler.
async function cancelDuringSave({ sheet, finish, received = false }) {
  const page = editorPage();
  page.ctx.addEventListener = () => {}; page.ctx.removeEventListener = () => {};  // the phone text entry's resize listener
  page.ctx.opcNoteEditor.configure({ sheet });
  const key = 'item:cancel-during-save', posts = [];
  let resolve, reject, afterSave = 0;
  const save = (text, capture) => { posts.push(JSON.parse(JSON.stringify(capture))); return new Promise((yes, no) => { resolve = yes; reject = no; }); };
  const options = { title: 'Note', text: 'Saved base B', key, save, afterSave: () => { afterSave++; } };
  assert.equal(page.ctx.opcNoteEditor.open(options), true);
  const box = page.document.querySelector('textarea');
  box.value = 'Typed words R'; box.fire('input');
  page.document.querySelector('.opc-note-save').click();
  await flush();
  const cancel = page.document.querySelector('.opc-note-cancel');
  assert.equal(posts.length, 1);
  assert.equal(posts[0].text, 'Typed words R');
  assert.equal(page.document.querySelector('.opc-note-status').textContent, 'Saving…');
  assert.equal(box.readOnly, true);
  assert.equal(cancel.disabled, false, 'Cancel stays enabled during Saving…');
  if (finish === 'escape') page.listeners.find(entry => entry.type === 'keydown').fn({ key: 'Escape', preventDefault() {}, stopPropagation() {} });
  else cancel.click();
  assert.equal(page.ctx.opcNoteEditor.isOpen(), false, 'it closes at once');
  const afterClose = noteRecords(page.store, key);
  if (finish === 'ack') resolve({ outcome: 'applied', current: 'Typed words R' });
  else reject(Object.assign(new Error(received ? 'Server refused the save' : 'Network failed before delivery'), { received, status: received ? 503 : 0 }));
  await flush();
  const afterReply = noteRecords(page.store, key);
  const reopenPosts = [];
  assert.equal(page.ctx.opcNoteEditor.open({ ...options, text: finish === 'ack' ? 'Typed words R' : 'Saved base B', afterSave: null,
    save: async (text, capture) => { reopenPosts.push(JSON.parse(JSON.stringify(capture))); return { outcome: 'applied', current: text }; } }), true);
  const result = { afterClose, afterReply, afterSave, said: page.said, reopenedText: page.document.querySelector('textarea').value,
    banner: page.document.querySelector('.opc-note-restored')?.textContent || null };
  page.document.querySelector('.opc-note-save').click();
  await flush();
  result.reopenPosts = reopenPosts;
  return result;
}

for (const sheet of [false, true]) {
  const layout = sheet ? 'phone sheet' : 'desktop panel';
  for (const received of [false, true]) {
    test('U06-A7 Cancel during a typed Save that then fails: the next open offers the typed words, ' + layout + (received ? ', refused' : ', reply lost'), async () => {
      const r = await cancelDuringSave({ sheet, finish: 'cancel', received });
      assert.equal(r.afterClose.some(record => record.text === 'Typed words R' && record.base === 'Saved base B'), true, 'Cancel cleared the words its Save still owned');
      assert.equal(r.afterReply.some(record => record.text === 'Typed words R' && record.base === 'Saved base B'), true, 'the failed Save left no record of the typed words');
      assert.equal(r.reopenedText, 'Typed words R', 'the next open did not offer the typed words');
      assert.match(r.banner || '', /Unsaved text/);
      assert.equal(r.afterSave, 0, 'a failed Save ran the caller\'s after-save');
      assert.equal(r.reopenPosts.length, 1);
      assert.equal(r.reopenPosts[0].text, 'Typed words R');
      assert.equal(r.reopenPosts[0].base, 'Saved base B', 'the offered words keep their own base');
    });
  }
  test('U06-A7 control: Escape during the same failed Save keeps the typed words, ' + layout, async () => {
    const r = await cancelDuringSave({ sheet, finish: 'escape' });
    assert.equal(r.reopenedText, 'Typed words R');
    assert.match(r.banner || '', /Unsaved text/);
    assert.equal(r.afterSave, 0);
  });
  test('U06-A7 control: an acknowledgement after Cancel saves once and leaves no unsaved draft, ' + layout, async () => {
    const r = await cancelDuringSave({ sheet, finish: 'ack' });
    assert.equal(r.afterSave, 1, 'after-save runs once, on the acknowledgement');
    assert.equal(r.afterReply.some(record => record.text !== record.base), false, 'the acknowledged words were left as an unsaved draft');
    assert.equal(r.reopenedText, 'Typed words R');
    assert.equal(r.banner, null);
    assert.equal(r.reopenPosts[0].base, 'Typed words R', 'the next Save stands on the saved words');
    assert.equal(r.said.some(entry => /not kept locally/.test(entry.text)), false);
  });
}

test('U06-A7 control: Cancel during an untyped Save still finishes the take-over set at once (an equal-text copy)', async () => {
  const { store, key } = await lostReply('item:u06-equal-copy');
  const page2 = editorPage(store);
  let reject;
  assert.equal(page2.ctx.opcNoteEditor.open({ title: 'Note', text: 'submitted S', key,
    save: () => new Promise((_, no) => { reject = no; }) }), true);
  assert.equal(page2.document.querySelector('textarea').value, 'submitted S');
  page2.document.querySelector('.opc-note-save').click();
  await flush();
  page2.document.querySelector('.opc-note-cancel').click();
  assert.equal(noteRecords(store, key).some(record => record.text === 'submitted S' && record.base === 'base B'), false,
    'Cancel of an untyped Save left the taken-over leftover');
  reject(Object.assign(new Error('refused'), { received: true, status: 503 }));
  await flush();
  assert.equal(falseNotice(page2).length, 0);
  const later = editorPage(store);
  assert.equal(later.ctx.opcNoteEditor.open({ title: 'Note', text: 'submitted S', key, save: async () => ({ ok: true }) }), true);
  assert.equal(later.document.querySelector('.opc-note-restored'), null, 'the finished leftover was offered back');
});
