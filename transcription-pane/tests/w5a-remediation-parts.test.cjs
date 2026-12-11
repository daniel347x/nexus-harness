/* Non-T W5-A closure remediation: View wire contract on the real page modules.
 * Real view-history.js / note-editor.js / marks.js in isolated Node VMs; only DOM, localStorage,
 * timers and HTTP peers are local fixtures. No browser, provider, live App or source rewrite. */
'use strict';
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {page, element, settle, clock} = require('./dictation-scopes-fixture.cjs');

const read = name => fs.readFileSync(path.join(__dirname, '../static', name), 'utf8');
const plain = value => JSON.parse(JSON.stringify(value));
const SESSION = 'session:claude:cc-11111111-2222-4333-8444-555555555555';
const ITEM = 'item:claude:cc-11111111-2222-4333-8444-555555555555@msg_1';
const PARTS = [
  {kind: 'dan', authorship_source: 'writer_structured', text: 'His exact words.\n', source_refs: []},
  {kind: 'summary', authorship_source: 'writer_structured', text: 'The separate agent summary.\n', source_refs: []},
];

// The exact shipped body builder, extracted by brace matching (no rewrite): the function is pure.
function extractFunction(source, name) {
  const at = source.indexOf('function ' + name + '(');
  assert.ok(at >= 0, name + ' must exist in the shipped source');
  let depth = 0;
  for (let i = source.indexOf('{', at); i < source.length; i++) {
    if (source[i] === '{') depth++;
    else if (source[i] === '}' && !--depth) return source.slice(at, i + 1);
  }
  throw new Error('unterminated ' + name);
}
function loadFunction(source, name) {
  const context = {Array, String, Object};
  vm.createContext(context);
  vm.runInContext(extractFunction(source, name) + '\nglobalThis.fn = ' + name + ';', context);
  return context.fn;
}

function editorStub() {
  const opened = [];
  return {opened, open(options) { opened.push(options); return true; }, subscribe() { return () => {}; },
    registerVersions() {}, status() { return ''; }};
}

function browserPeer(storage = new Map()) {
  const timers = clock(), requests = [], docs = new Map(), elements = new Map(), rootsPosted = [];
  let revision = 1, visitSeq = 0;
  const views = new Map();
  const resolved = new Map();
  docs.set('view-saved', {});
  const localStorage = {getItem: key => storage.get(key) ?? null,
    setItem: (key, value) => storage.set(key, String(value)), removeItem: key => storage.delete(key),
    key: n => [...storage.keys()][n] ?? null, get length() { return storage.size; }};
  const document = {visibilityState: 'visible', hidden: false, addEventListener() {}};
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
  const card = view => ({key: view.view_id, view_id: view.view_id, viewId: view.view_id,
    root_kind: view.root_kind, rootKind: view.root_kind, root_ref: view.root_ref, rootRef: view.root_ref,
    renderSpec: view.renderSpec, rootTitle: view.rootTitle, rootDescription: view.rootDescription,
    root: {id: 1, root: true, kind: view.root_kind, how: ['node', 'subtree', 'dock'].includes(view.root_kind) ? view.root_kind : 'node',
      handle: view.root_ref, name: view.rootTitle, description: view.rootDescription},
    count: 1, cursor: 0, note: view.note || '', device: 'desktop', created: 1000, visited: view.visited || 1000,
    saved: view.saved || null});
  const mint = (kind, ref, extra = {}) => {
    for (const view of views.values()) if (view.root_kind === kind && view.root_ref === ref) {
      // mark_views.open_view COALESCEs: a repeat visit keeps stored words unless it brings new ones.
      if (extra.rootTitle != null) view.rootTitle = extra.rootTitle;
      if (extra.rootDescription != null) view.rootDescription = extra.rootDescription;
      if (extra.renderSpec) view.renderSpec = extra.renderSpec;
      return view;
    }
    const view = {view_id: 'vw_' + String(++visitSeq).padStart(16, '0'), root_kind: kind, root_ref: ref,
      renderSpec: extra.renderSpec || {[kind]: ref}, rootTitle: extra.rootTitle || null,
      rootDescription: extra.rootDescription || null, note: '', visited: 1000, saved: null};
    views.set(view.view_id, view);
    return view;
  };
  async function fetch(url, init = {}) {
    const u = new URL(url, 'http://fixture.invalid'), method = init.method || 'GET';
    const body = init.body ? JSON.parse(init.body) : null;
    requests.push({path: u.pathname, query: u.search, method, body});
    if (u.pathname === '/api/marks/view-roots') {
      let opened = null;
      if (method === 'POST') {
        if (body.op === 'visit') {
          const view = mint(body.root_kind, body.root_ref, {renderSpec: body.render_spec,
            rootTitle: body.root_title, rootDescription: body.root_description});
          view.visited += 1; opened = card(view);
        } else if (body.op === 'open') {
          const view = views.get(String(body.key).replace(/^view:/, ''));
          if (!view) return reply(404, {schemaVersion: 1, status: 'missing', error: 'no root', roots: []});
          view.visited += 1; opened = card(view);
        } else if (body.op === 'note') {
          const view = views.get(String(body.key).replace(/^view:/, ''));
          if (!view) return reply(404, {schemaVersion: 1, status: 'missing', error: 'no root', roots: []});
          view.note = body.text;
        } else if (body.op === 'remove') {
          views.delete(String(body.key).replace(/^view:/, ''));
        } else if (body.op === 'describe') {
          // The real route's describe answer after the Python fix: card.root carries the resolved words at
          // metadataVersion 1, so view-history.js mergeMetadata adopts them on an untitled listed card.
          const wanted = (Array.isArray(body.keys) ? body.keys : []).map(key => String(key).replace(/^view:/, ''));
          const roots = wanted.map(id => views.get(id)).filter(Boolean).map(view => {
            const meta = resolved.get(view.view_id) || {};
            const root = {...card(view).root, name: meta.name ?? view.rootTitle ?? null,
              description: meta.description ?? view.rootDescription ?? null};
            root.metadataVersion = 1;
            return {...card(view), root};
          });
          return reply(200, {schemaVersion: 1, kind: 'view-roots', revision: String(revision), roots});
        }
      } else if (u.searchParams.has('key')) {
        const view = views.get(String(u.searchParams.get('key')).replace(/^view:/, ''));
        if (!view) return reply(404, {schemaVersion: 1, status: 'missing', error: 'no root', roots: []});
        opened = card(view);
      }
      const data = {schemaVersion: 1, kind: 'view-roots', revision: String(revision), limit: 30,
        limits: [10, 20, 30, 50, 100], notedMax: null,
        roots: [...views.values()].sort((a, b) => b.visited - a.visited).map(card)};
      if (opened) data.opened = opened;
      return reply(200, data);
    }
    const kind = u.pathname.split('/').at(-1);
    const entries = docs.get(kind) || {};
    if (method === 'POST') {
      for (const [key, value] of Object.entries(body.set || {})) {
        if (value === null) delete entries[key]; else entries[key] = {...value};
      }
      docs.set(kind, entries); revision++;
    } else if (u.searchParams.get('rev') === String(revision)) {
      return reply(200, {schemaVersion: 1, kind, revision: String(revision), unchanged: true});
    }
    return reply(200, {schemaVersion: 1, kind, revision: String(revision), entries: plain(entries)});
  }
  const ctx = {document, localStorage, fetch, URL, URLSearchParams, TextEncoder, crypto: require('node:crypto').webcrypto,
    console, ...timers, addEventListener() {}, removeEventListener() {}};
  ctx.globalThis = ctx;
  vm.createContext(ctx);
  vm.runInContext(read('marks.js'), ctx);
  vm.runInContext(read('view-history.js'), ctx);
  const roots = {
    async read() { const response = await fetch('/api/marks/view-roots'); return {ok: response.ok, status: response.status, data: await response.json()}; },
    async get(key) { const response = await fetch('/api/marks/view-roots?key=' + encodeURIComponent(key)); return {ok: response.ok, status: response.status, data: await response.json()}; },
    async write(body) { rootsPosted.push(body); const response = await fetch('/api/marks/view-roots', {method: 'POST', body: JSON.stringify(body)});
      return {ok: response.ok, status: response.status, data: await response.json()}; },
    async describe(keys) { const response = await fetch('/api/marks/view-roots', {method: 'POST', body: JSON.stringify({schemaVersion: 1, op: 'describe', keys})});
      return {ok: response.ok, status: response.status, data: await response.json()}; },
    subscribe() {},
  };
  return {ctx, document, storage, requests, docs, views, timers, roots, rootsPosted, mint,
    resolve(viewId, meta) { const view = views.get(viewId); if (!view) return null; resolved.set(view.view_id, {...(resolved.get(view.view_id) || {}), ...meta}); return view; },
    bump() { revision++; },
    setStatus(code) { this.status = code; }};
}

function history(peer, key = 'w5a-local-view', extra = {}) {
  return peer.ctx.opcViewHistory.create({doc: peer.document, storageKey: key, render: async () => true,
    roots: peer.roots, device: extra.device || 'desktop', editor: extra.editor,
    saved: peer.ctx.opcMarks.kind('view-saved')});
}

test('view-saved and recent-roots body builders forward capture.parts exactly', () => {
  const sessionBody = loadFunction(read('sessions.js'), 'sessionBody');
  const noteBody = loadFunction(read('item-stars.js'), 'noteBody');
  for (const build of [sessionBody, noteBody]) {
    const forwarded = build({text: 'The exact words.', base: 'a base', operationId: 'op-1', retry: true, parts: PARTS});
    assert.deepEqual(plain(forwarded), {text: 'The exact words.', base: 'a base', operationId: 'op-1', retry: true, parts: PARTS});
    for (const absent of [undefined, [], 'not-a-list', null]) {
      const body = build({text: 'The exact words.', parts: absent});
      assert.equal(Object.hasOwn(body, 'parts'), false);
    }
  }
});

test('typed group and node cards restore from descriptors without server entries', async () => {
  const peer = browserPeer(), hist = history(peer);
  await settle(8); await hist.startOuter();
  const group = peer.mint('group', 'grp-7', {renderSpec: {group: 'grp-7'}, rootTitle: 'The picked group'});
  const node = peer.mint('node', '[ap:9VKC60]', {rootTitle: 'A node root'});
  await hist.readOuter();
  const ok = await hist.selectRoot(group.view_id);
  assert.equal(ok, true, 'select must not reject a card with no server entries');
  assert.equal(hist.root().pick, 'group');
  assert.deepEqual(plain(hist.root().selection.value), {group: 'grp-7'});
  assert.equal(hist.root().selection.kind, 'parcel');
  assert.equal(hist.root().name, 'The picked group');
  const nodeCard = hist.cards().find(card => card.key === node.view_id);
  assert.ok(nodeCard && nodeCard.root.how === 'node' && nodeCard.root.handle === '[ap:9VKC60]');
  // A saved group value paints as a pick card too.
  peer.docs.get('view-saved')['view:' + group.view_id] = {view_id: group.view_id, root_kind: 'group',
    root_ref: 'grp-7', renderSpec: {group: 'grp-7'}, rootTitle: 'The saved group', note: ''};
  peer.bump();
  await peer.ctx.opcMarks.kind('view-saved').refresh();
  const saved = hist.saved.cards().find(card => card.key === group.view_id);
  assert.ok(saved && saved.root.selection && saved.root.pick === 'group');
  assert.deepEqual(plain(saved.root.selection.value), {group: 'grp-7'});
});

test('per-view trails restore each root and stay LRU-bounded', async () => {
  const peer = browserPeer(), hist = history(peer);
  await settle(8);
  await hist.reroot({handle: '[ap:ROOTA]'}); await hist.settled();
  await hist.push('[ap:LINK01]'); await hist.flushOuter();
  const first = hist.state.viewId;
  assert.ok(first && first.startsWith('vw_'));
  assert.match(peer.storage.get('w5a-local-view:view:' + first), /view_trail/);
  await hist.reroot({handle: '[ap:ROOTB]'}); await hist.settled();
  await hist.push('[ap:LINK02]'); await hist.flushOuter();
  const second = hist.state.viewId;
  assert.ok(second && second !== first);
  assert.match(peer.storage.get('w5a-local-view:view:' + second), /view_trail/);
  // Returning to A through the real open route (which answers no server entries) restores A's digging.
  assert.equal(await hist.selectRoot(first), true);
  assert.equal(hist.current().handle, '[ap:LINK01]');
  assert.equal(hist.state.cursor, 1);
  // Bound: 35 roots visited, only the 30 most recently written per-view trails remain.
  for (let i = 0; i < 35; i++) { await hist.reroot({handle: '[ap:LRU' + i + ']'}); await hist.settled(); await hist.flushOuter(); }
  const perView = [...peer.storage.keys()].filter(key => key.startsWith('w5a-local-view:view:'));
  assert.equal(perView.length, 30);
  const index = JSON.parse(peer.storage.get('w5a-local-view:views'));
  assert.equal(index.length, 30);
});

test('View note saves forward capture.parts through the real writers', async () => {
  const peer = browserPeer(), editor = editorStub();
  // The first visit mints vw_0000000000000001; seed a saved copy for it before the saved kind reads.
  peer.docs.get('view-saved')['view:vw_0000000000000001'] = {view_id: 'vw_0000000000000001',
    root_kind: 'node', root_ref: '[ap:ROOTA]', renderSpec: {node: '[ap:ROOTA]'},
    rootTitle: 'A root', rootDescription: null, note: '', saved: 1000, visited: 1000, device: 'desktop'};
  const hist = history(peer, 'w5a-parts-view', {device: 'phone', editor: () => editor});
  await settle(8); await hist.reroot({handle: '[ap:ROOTA]'}); await hist.settled();
  const key = hist.state.viewId;
  assert.equal(key, 'vw_0000000000000001');
  hist.startNote(hist.cards()[0].key);
  const recent = editor.opened.at(-1);
  assert.ok(recent && typeof recent.save === 'function');
  await recent.save('The exact recent words.\n', {text: 'The exact recent words.\n', base: '', operationId: 'op-1', retry: false, parts: PARTS});
  const posted = peer.rootsPosted.at(-1);
  assert.equal(posted.op, 'note');
  assert.equal(posted.text, 'The exact recent words.\n');
  assert.deepEqual(plain(posted.parts), PARTS);
  // The saved view's own note forwards the same capture.parts to view-saved.
  hist.saved.note(key);
  const savedOpen = editor.opened.at(-1);
  await savedOpen.save('The saved words.\n', {text: 'The saved words.\n', base: '', operationId: 'op-2', retry: false, parts: PARTS});
  const savedPost = peer.requests.filter(request => request.path === '/api/marks/view-saved' && request.method === 'POST').at(-1);
  assert.equal(savedPost.body.set['view:' + key].text, 'The saved words.\n');
  assert.deepEqual(plain(savedPost.body.set['view:' + key].parts), PARTS);
});

test('an ordinary strictly-labelled writer reply emits typed parts over its sealed text', async () => {
  const f = page(), requests = [], baseFetch = f.ctx.fetch;
  const prose = "**Dan's words:**\nHis actual words.\n---\n**Topic summary:**\nAn agent summary.\n";
  f.ctx.fetch = async (url, init = {}) => {
    if (String(url) === '/api/note-writer') return {ok: true, status: 200,
      json: async () => ({schemaVersion: 1, schema_version: 1, outcome: 'written', text: prose,
        reply_blocks: [prose], note_parts: null, feedback: [], omissions: [], diagnostics: []})};
    if (String(url).startsWith('/api/marks/')) {
      if (init.method === 'POST') requests.push(JSON.parse(init.body));
      const data = {schemaVersion: 1, kind: 'session-notes', revision: '1', entries: {}};
      return {ok: true, status: 200, json: async () => data, text: async () => JSON.stringify(data)};
    }
    return baseFetch(url, init);
  };
  vm.runInContext(read('marks.js'), f.ctx);
  const notes = f.ctx.opcMarks.kind('session-notes');
  await settle(8);
  const E = f.ctx.opcNoteEditor, composer = f.ctx.opcComposer.get();
  try {
    E.open({title: 'A strict note', key: SESSION, text: '', context: {item: ITEM},
      save: (value, capture) => notes.set(SESSION, {text: value, ...(capture.parts ? {parts: plain(capture.parts)} : {})})});
    const id = composer.state().shown['note:' + SESSION];
    assert.equal(composer.write(id, {mode: 'full', through: true}).refused, null);
    await composer.settled(); await settle(8);
    const body = requests.find(request => request.set && request.set[SESSION]).set[SESSION];
    assert.match(body.text, /^<!-- app-note-parts:v1 sha256=[0-9a-f]{64} -->\n/,
      'an ordinary strict-label reply is sealed with its checksum envelope');
    assert.ok(Array.isArray(body.parts) && body.parts.length >= 3, 'typed parts reach the real Save');
    assert.equal(body.parts.map(part => part.text).join(''), body.text);
    assert.deepEqual([...new Set(body.parts.map(part => part.authorship_source))], ['writer_structured']);
    assert.ok(body.parts.some(part => part.kind === 'dan') && body.parts.some(part => part.kind === 'summary'));
  } finally {
    E.close();
    await composer.destroy();
  }
});

test('rendered persists a resolved handle title and description as one typed descriptor visit, never a trail', async () => {
  const peer = browserPeer(), hist = history(peer);
  await settle(8);
  await hist.reroot({handle: '[ap:TITLE1]', how: 'node'});
  const entry = hist.root();
  assert.ok(entry && entry.handle === '[ap:TITLE1]');
  hist.rendered(entry.id, {rows: [{name: 'Real Node Title'}], markdown: '# Real Node Title\nFirst useful line.',
    request: {options: {headings_only: false}}});
  await hist.settled();
  const visits = peer.rootsPosted.filter(body => body.op === 'visit');
  const resolved = visits.find(body => body.root_title === 'Real Node Title');
  assert.ok(resolved, 'the resolved title reaches mark_views through a typed visit');
  assert.deepEqual(plain(resolved), {schemaVersion: 1, op: 'visit', root_kind: 'node', root_ref: '[ap:TITLE1]',
    render_spec: {node: '[ap:TITLE1]'}, root_title: 'Real Node Title', root_description: 'First useful line.',
    device: 'desktop'}, 'the descriptor carries the resolved words and nothing else');
  const stored = [...peer.views.values()].find(view => view.root_ref === '[ap:TITLE1]');
  assert.equal(stored.rootTitle, 'Real Node Title', 'mark_views.root_title is persisted, not left null');
  assert.equal(stored.rootDescription, 'First useful line.');
  const posts = peer.requests.filter(request => request.method === 'POST');
  assert.ok(posts.length);
  assert.ok(posts.every(request => !Object.hasOwn(request.body || {}, 'entries')
      && !Object.hasOwn(request.body || {}, 'cursor')), 'no server POST carries entries or cursor');
  // The guard: re-opening the same root resolves the same words, but the listed card already carries them.
  const afterVisits = visits.length;
  await hist.reroot({handle: '[ap:TITLE1]', how: 'node'});
  const reopened = hist.root();
  hist.rendered(reopened.id, {rows: [{name: 'Real Node Title'}], markdown: '# Real Node Title\nFirst useful line.',
    request: {options: {headings_only: false}}});
  await hist.settled();
  assert.equal(peer.rootsPosted.filter(body => body.op === 'visit').length, afterVisits + 1,
    'the re-open posts its own visit; the words the list already carries are not posted again');
});

test('scheduleDescriptions asks with a view: key and adopts card.root metadata on an untitled listed root', async () => {
  const peer = browserPeer(), other = peer.mint('node', '[ap:OTHER1]');
  peer.resolve(other.view_id, {name: 'A real title', description: 'A real first line.'});
  const hist = history(peer);
  await settle(8);
  await hist.startOuter();
  await hist.metadataSettled();
  await settle(8);
  const asked = peer.requests.filter(request => request.method === 'POST'
    && request.path === '/api/marks/view-roots' && request.body?.op === 'describe');
  assert.ok(asked.length >= 1, 'an untitled listed root is described');
  assert.deepEqual(asked[0].body.keys, ['view:' + other.view_id], 'the describe keys carry the view: prefix');
  const listed = hist.outer.list.find(card => card.key === other.view_id);
  assert.ok(listed, 'the card stays listed');
  assert.equal(listed.root.name, 'A real title', 'mergeMetadata adopts card.root.name');
  assert.equal(listed.root.description, 'A real first line.');
  assert.equal(listed.root.metadataVersion, 1);
});
