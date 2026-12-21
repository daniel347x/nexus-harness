/* Immutable W5-A acceptance, P5. Actual production modules in isolated Node VMs;
 * only DOM, localStorage, clock and HTTP peers are local scenario fixtures.
 * No source rewriting, visible browser, provider, or live App is involved. */
'use strict';
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {webcrypto} = require('node:crypto');
const {page, element, settle, clock} = require('./dictation-scopes-fixture.cjs');
const read = name => fs.readFileSync(path.join(__dirname, '../static', name), 'utf8');
const plain = value => JSON.parse(JSON.stringify(value));
const VID = 'vw_0123456789abcdef', VIEW = 'view:' + VID;
const ROOT = '[ap:9VKC60]';
const ITEM = 'item:claude:cc-11111111-2222-4333-8444-555555555555@msg_1';
const SESSION = 'session:claude:cc-11111111-2222-4333-8444-555555555555';

function descriptor() {
  return {view_id: VID, viewId: VID, root_kind: 'node', root_ref: ROOT,
    rootKind: 'node', rootRef: ROOT, renderSpec: {node: ROOT},
    rootTitle: 'The actual root title', rootDescription: 'The root description',
    saved: 1000, visited: 1000, device: 'desktop', note: ''};
}

function browserPeer(storage = new Map()) {
  const timers = clock(), requests = [], docs = new Map(), elements = new Map();
  let status = 200, revision = 1;
  docs.set('view-saved', {[VIEW]: descriptor()});
  docs.set('item-tags', {'tag:tag001': {name: 'Important', color: 'blue', created: 1},
    [VIEW]: {tags: ['tag001']}});
  const localStorage = {getItem: key => storage.get(key) ?? null,
    setItem: (key, value) => storage.set(key, String(value)), removeItem: key => storage.delete(key),
    key: n => [...storage.keys()][n] ?? null, get length() { return storage.size; }};
  const document = {visibilityState: 'visible', hidden: false, baseURI: require('node:url').pathToFileURL(path.join(__dirname, '../static/')).href,
    currentScript: {src: require('node:url').pathToFileURL(path.join(__dirname, '../static/item-tags.js')).href},
    addEventListener() {}};
  document.body = element('body', document);
  document.head = element('head', document);
  document.createElement = tag => element(tag, document);
  document.getElementById = id => {
    if (!elements.has(id)) {
      const node = document.createElement('div');
      node.id = id; node.hidden = true;
      elements.set(id, node);
    }
    return elements.get(id);
  };
  document.defaultView = {localStorage, addEventListener() {}, ...timers};
  const reply = (code, data) => ({ok: code < 400, status: code,
    text: async () => JSON.stringify(data), json: async () => plain(data)});
  async function fetch(url, init = {}) {
    const u = new URL(url, 'http://fixture.invalid'), method = init.method || 'GET';
    const body = init.body ? JSON.parse(init.body) : null;
    requests.push({path: u.pathname, query: u.search, method, body});
    if (status !== 200) return reply(status, {schemaVersion: 1,
      status: 'mark_migration_pending', error: 'The local fixture import is pending.'});
    const kind = u.pathname.split('/').at(-1);
    if (kind === 'view-roots') {
      const root = {id: 1, root: true, kind: 'node', how: 'node', handle: ROOT,
        name: 'The actual root title', description: 'The root description'};
      const card = {key: VID, ...descriptor(), root, count: 1};
      return reply(200, {schemaVersion: 1, kind, revision: String(revision),
        roots: [card], entries: {[VIEW]: descriptor()}, limit: 30,
        limits: [10, 20, 30, 50, 100], notedMax: null,
        opened: {key: VID, ...descriptor(), root}});
    }
    const entries = docs.get(kind) || {};
    if (method === 'POST') {
      for (const [key, value] of Object.entries(body.set || {})) {
        if (value === null) delete entries[key];
        else if (kind === 'item-tags' && key.startsWith('view:')) {
          const tags = (entries[key]?.tags || []).filter(id => !(value.remove || []).includes(id));
          for (const id of value.add || []) if (!tags.includes(id)) tags.push(id);
          entries[key] = {tags: value.tags || tags};
        } else entries[key] = {...value};
      }
      docs.set(kind, entries); revision++;
    } else if (u.searchParams.get('rev') === String(revision)) {
      return reply(200, {schemaVersion: 1, kind, revision: String(revision), unchanged: true});
    }
    return reply(200, {schemaVersion: 1, kind, revision: String(revision), entries: plain(entries)});
  }
  const ctx = {document, localStorage, fetch, URL, URLSearchParams, TextEncoder,
    opcAppMetadata: require('./_app_metadata_fixture.cjs').metadataApi(),
    crypto: webcrypto, console, ...timers, setTimeout: timers.setTimeout, clearTimeout: timers.clearTimeout,
    setInterval: timers.setInterval, clearInterval: timers.clearInterval,
    addEventListener() {}, removeEventListener() {}};
  ctx.globalThis = ctx;
  vm.createContext(ctx, {importModuleDynamically: (specifier) => import(specifier)});
  vm.runInContext(read('marks.js'), ctx);
  vm.runInContext(read('view-history.js'), ctx);
  const roots = {
    async read() { const response = await fetch('/api/marks/view-roots'); return {ok: response.ok, status: response.status, data: await response.json()}; },
    async write(body) { const response = await fetch('/api/marks/view-roots', {method: 'POST', body: JSON.stringify(body)});
      return {ok: response.ok, status: response.status, data: await response.json()}; },
    subscribe() {},
  };
  return {ctx, document, storage, requests, docs, timers, roots,
    setStatus(code) { status = code; }, bump() { revision++; }};
}

function history(peer, key = 'w5a-local-view') {
  return peer.ctx.opcViewHistory.create({doc: peer.document, storageKey: key,
    render: async () => true, roots: peer.roots, device: 'desktop',
    saved: peer.ctx.opcMarks.kind('view-saved')});
}

function containsTrail(value) {
  if (!value || typeof value !== 'object') return false;
  return Object.entries(value).some(([key, child]) =>
    key === 'entries' || key === 'cursor' || containsTrail(child));
}

test('view_history_uses_opaque_view_id_and_typed_local_trail_no_server_trail', async () => {
  const peer = browserPeer(), hist = history(peer);
  await settle(8);
  await hist.startOuter();
  await hist.reroot({handle: ROOT, how: 'node'});
  await hist.settled();
  await hist.push('[ap:W5AL02]');
  await hist.flushOuter();
  await hist.saved.save();
  const posts = peer.requests.filter(r => r.method === 'POST');
  assert.ok(posts.some(r => r.path === '/api/marks/view-roots'));
  assert.ok(posts.some(r => r.path === '/api/marks/view-saved'));
  assert.ok(posts.every(r => !containsTrail(r.body)),
    'Back/forward entries and cursor belong only to localStorage, never a server POST');
  const savedPost = posts.find(r => r.path === '/api/marks/view-saved');
  assert.deepEqual(Object.keys(savedPost.body.set), [VIEW],
    'Saved views use the server-issued opaque view_id, not view:node:ap:*');
  const wrappers = [...peer.storage.values()].flatMap(raw => {
    try { const v = JSON.parse(raw); return v?.record_kind === 'view_trail' ? [v] : []; }
    catch (_) { return []; }
  });
  assert.ok(wrappers.length, 'The actual View history must persist a typed view_trail record');
  const wrapper = wrappers.find(w => w.record_id === VID);
  assert.ok(wrapper);
  assert.equal(wrapper.schema_version, 1);
  assert.equal(wrapper.target_ref, VIEW);
  assert.ok(Number.isInteger(wrapper.revision) && wrapper.revision >= 1);
  assert.equal(wrapper.payload.cursor, 1);
  assert.deepEqual(wrapper.payload.entries.map(e => e.handle), [ROOT, '[ap:W5AL02]']);
  assert.equal(typeof wrapper.payload.updated_at, 'number');
  await hist.back();
  await hist.forward();
  assert.equal(hist.current().handle, '[ap:W5AL02]');
  // A second device has independent local storage; neither device overwrites the other's trail.
  const before = [...peer.storage.entries()], phone = browserPeer(), other = history(phone, 'w5a-phone-view');
  await settle(8); await other.startOuter(); await other.reroot({handle: ROOT});
  await other.settled(); await other.push('[ap:W5AL03]'); await other.flushOuter();
  assert.deepEqual([...peer.storage.entries()], before);
  // Upgrade an old bare local record on read, keeping its existing history.
  const legacy = {v: 1, n: 2, view_id: VID, cursor: 1, entries: [
    {id: 1, root: true, kind: 'node', handle: ROOT, how: 'node', from: 'outside'},
    {id: 2, handle: '[ap:W5AL02]', how: 'node'}]};
  peer.storage.set('w5a-local-view', JSON.stringify(legacy));
  const restored = history(peer);
  restored.restore();
  await restored.startOuter(); await restored.settled();
  assert.equal(restored.current().handle, '[ap:W5AL02]');
  assert.ok([...peer.storage.values()].some(raw => {
    try { return JSON.parse(raw).record_kind === 'view_trail'; } catch (_) { return false; }
  }));
});

test('marks_handles_503_transient_and_item_tags_uses_opaque_view_id', async () => {
  const peer = browserPeer(new Map([['pane_stars_tags_v1', '[]']]));
  // The browser imports tag-filter.js as an ES module; the isolated Node VM has no dynamic import callback, so the
  // same shipped tag-filter.js is loaded as a plain script (only its export keyword removed) and handed to item-tags.
  vm.runInContext(read('tag-filter.js').replace('export function createTagFilter', 'function createTagFilter') + '\nglobalThis.__opcTagFilter = {createTagFilter};', peer.ctx);
  vm.runInContext(read('item-tags.js').replace("const filterReady = import(new URL('tag-filter.js', document.currentScript?.src || new URL('/item-tags.js', document.baseURI)));", "const filterReady = Promise.resolve(globalThis.__opcTagFilter);"), peer.ctx);
  const saved = peer.ctx.opcMarks.kind('view-saved'), tags = peer.ctx.opcMarks.kind('item-tags');
  await settle(8);
  assert.equal(saved.get(VIEW).rootTitle, 'The actual root title');
  assert.match(peer.ctx.opcItemTags.appearance(VIEW), /Important/);
  const before = plain(saved.get(VIEW));
  peer.setStatus(503);
  await saved.refresh(); await tags.refresh();
  assert.deepEqual(plain(saved.get(VIEW)), before, '503 must preserve the last-good view');
  assert.equal(saved.gone(), false, 'Migration pending is never a permanent missing kind');
  assert.equal(tags.gone(), false);
  assert.match(peer.ctx.opcItemTags.appearance(VIEW), /Important/);
  peer.docs.get('view-saved')[VIEW].note = 'A note after migration.';
  peer.bump(); peer.setStatus(200);
  await peer.timers.advance(10_000); await settle(8);
  assert.equal(saved.get(VIEW).note, 'A note after migration.', 'The ordinary poll recovers without reload');
  assert.equal(await tags.set(VIEW, {add: ['tag001']}), true);
  assert.deepEqual(peer.requests.filter(r => r.path === '/api/marks/item-tags' && r.method === 'POST').at(-1).body.set,
    {[VIEW]: {add: ['tag001']}});
  // A typed opaque saved view must reach the actual card/tag presentation path:
  // old view-history rejects it because it still requires a server entries/cursor trail.
  const hist = history(peer);
  const cards = hist.saved.cards();
  assert.equal(cards.length, 1, 'A typed opaque saved-view descriptor must paint without a server trail');
  assert.match(JSON.stringify(cards), /The actual root title/);
});

test('note_editor_sends_structured_parts_without_divider_envelope', async () => {
  const f = page(), requests = [], parts = [
    {kind: 'dan', authorship_source: 'writer_structured', text: 'His exact original words.\n', source_refs: []},
    {kind: 'summary', authorship_source: 'writer_structured', text: 'The separate agent summary.\n', source_refs: []},
    {kind: 'overview', authorship_source: 'writer_structured', text: 'An opening overview.', source_refs: []},
  ];
  const text = parts.map(p => p.text).join(''), baseFetch = f.ctx.fetch;
  let revision = 1, entries = {};
  f.ctx.fetch = async (url, init = {}) => {
    if (String(url) === '/api/note-writer') return {ok: true, status: 200,
      json: async () => ({schemaVersion: 1, schema_version: 1, outcome: 'written',
        text, reply_blocks: [text], note_parts: plain(parts), feedback: [], omissions: [], diagnostics: []})};
    if (String(url).startsWith('/api/marks/')) {
      if (init.method === 'POST') {
        const body = JSON.parse(init.body); requests.push({url: String(url), body});
        for (const [key, value] of Object.entries(body.set)) entries[key] = {...value, note: value.text};
        revision++;
      }
      const reply = {schemaVersion: 1, kind: 'session-notes', revision: String(revision), entries: plain(entries)};
      return {ok: true, status: 200, json: async () => reply, text: async () => JSON.stringify(reply)};
    }
    return baseFetch(url, init);
  };
  vm.runInContext(read('marks.js'), f.ctx);
  const notes = f.ctx.opcMarks.kind('session-notes');
  await settle(8);
  const E = f.ctx.opcNoteEditor, composer = f.ctx.opcComposer.get();
  try {
    E.open({title: 'A structured session note', key: SESSION, text: '',
      context: {session: SESSION},
      save: (value, capture) => notes.set(SESSION, {
        text: value, base: capture.base, operationId: capture.operationId,
        retry: capture.retry, ...(capture.parts ? {parts: plain(capture.parts)} : {}),
      })});
    const id = composer.state().shown['note:' + SESSION];
    assert.equal(composer.write(id, {mode: 'full', through: true}).refused, null);
    await composer.settled(); await settle(8);
    assert.equal(requests.length, 1, 'The actual note writer and Save ports must reach the marks client');
    const submitted = requests[0].body.set[SESSION];
    assert.deepEqual(submitted.parts, parts,
      'Typed WriterResult parts must survive the real editor/composer Save boundary');
    assert.equal(submitted.text, text);
    assert.equal(submitted.text.includes('<!-- app-note-parts:'), false);
    assert.equal(submitted.text.includes('\n---\n'), false);
    assert.equal(submitted.text.includes("**Dan's words:**"), false);
  } finally {
    E.close();
    await composer.destroy();
  }
});
