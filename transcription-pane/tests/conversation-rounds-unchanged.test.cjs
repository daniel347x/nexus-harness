'use strict';

// P4.54 counts an unchanged rebuilt membership through the shipped desktop host: a page that changes nothing must reuse
// the engine's memo beyond the owner's watch-key scan. At feaedc08 only the read bounds of arms (a) and (d) fail.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {makeScaleFixture} = require('./conversation-harness.cjs');

const staticPath = name => path.join(__dirname, '../static', name);
const staticSource = name => fs.readFileSync(staticPath(name), 'utf8');

function p452Function(text, name) {
  const lines = text.split('\n');
  const start = lines.findIndex(line => new RegExp(`^    (?:async )?function ${name}\\(`).test(line));
  assert.ok(start >= 0, 'The shipped shell defines ' + name + '.');
  if (/}\s*$/.test(lines[start])) return lines[start];
  const end = lines.findIndex((line, index) => index > start && line === '    }');
  assert.ok(end > start, 'The shipped function has a complete body: ' + name + '.');
  return lines.slice(start, end + 1).join('\n');
}

const plain = value => {
  if (value === null || typeof value !== 'object') return value;
  if (Array.isArray(value)) return Array.from(value, plain);
  return Object.fromEntries(Object.keys(value).map(key => [key, plain(value[key])]));
};

// The shipped desktop host at its own bytes: the real C3 reader and model, the real owner, sessions.js's
// roundsHostFacts/historyRounds/latestBadge, and counting proxies on the membership. Every engine call is mirrored,
// without seam and membership, by a second tracker in a context of its own (the engine's ledgers are per module).
async function p454Fixture(text) {
  const context = vm.createContext({TextEncoder, AbortController, URL, URLSearchParams, setTimeout, clearTimeout});
  for (const name of ['conversation-selection.js', 'conversation-reader.js', 'conversation.js', 'conversation-row.js',
    'seen-latest.js', 'conversation-rounds.js']) {
    vm.runInContext(staticSource(name), context, {filename: name});
  }
  vm.runInContext('const {describe}=globalThis.opcConversationSelection;', context);
  const data = makeScaleFixture({source: 'host-stored', rows: 51, seed: 'P4.54-unchanged-page'});
  const binding = {backend: data.descriptor.backend, source: data.descriptor.source,
    sessionRef: data.descriptor.sessionRef, scopeRef: data.descriptor.scopeRef, fileEpoch: data.epoch};
  const page = (events, more = false) => ({schemaVersion: 1, ...binding, events,
    eventUpdates: [], summaryUpdates: [], hasMore: more, rowsAhead: more,
    nextCursor: more ? 'fixture_next' : null});
  const residentReplies = [], outlineReplies = [], requests = [], itemReads = [], patches = [];
  let projections = 0, ledgerPasses = 0, hostCalls = 0, shippedHost, mirroring = false, lastSeam = null, lastFull = null;
  const projection = context.opcConversationRow;
  context.opcConversationRow = {...projection, projectEvent(...args) {
    projections++;
    return projection.projectEvent(...args);
  }};
  const reader = context.opcConversationReader.createConversationReader({includeEnvelope: true,
    async fetch(url) {
      const queue = url === '/fixture/resident' ? residentReplies : outlineReplies;
      requests.push(url);
      assert.ok(queue.length, 'The real JSON reader has a scripted reply for ' + url + '.');
      return {status: 200, text: async () => JSON.stringify(queue.shift())};
    }});
  const model = context.opcConversation.createConversation({
    reader: {read: request => reader.read({...request, url: '/fixture/resident'})}, schedule: async () => {},
  });
  const reads = {available: true, gone: () => false, watch() {}, isRead: () => false};
  const doc = {hidden: false, defaultView: {frameElement: null, IntersectionObserver: class { observe() {} }}};
  const viewport = {ownerDocument: doc, scrollTop: 0, scrollHeight: 1000, clientHeight: 200, clientWidth: 600,
    getClientRects: () => [{}], getBoundingClientRect: () => ({top: 0, bottom: 200, height: 200})};
  const badge = {dataset: {}, hidden: false, textContent: '', offsetWidth: 1,
    getClientRects: () => [{}], setAttribute() {}};
  const tracker = context.opcSeenLatest.create(viewport);
  const fullContext = vm.createContext({TextEncoder, AbortController, URL, URLSearchParams, setTimeout, clearTimeout});
  vm.runInContext(staticSource('seen-latest.js'), fullContext, {filename: 'seen-latest.js full regroup'});
  const full = fullContext.opcSeenLatest.create(viewport);
  const state = {session: {...data.descriptor, key: data.sessionKey, realRole: 'manager'},
    scope: {label: 'main', scopeRef: binding.scopeRef}, liveState: {}, readsRev: 0, cueRev: 0,
    roundsShown: null, pillUnread: null, rows: new Map()};
  for (const key of ['epoch', 'next', 'order']) {
    Object.defineProperty(state, key, {get: () => model.snapshot()[key]});
  }
  Object.assign(context, {model, state, doc, views: state.rows, view: {frameElement: null},
    snapshot: model.snapshot, isOpenCode: () => false,
    managerConversation: row => row.realRole === 'manager', conversationKey: () => data.sessionKey,
    viewBinding: () => binding, conversationReader: () => context.opcConversationReader,
    async json(url) {
      const fromSeq = Number(new URL(url, 'http://fixture.invalid').searchParams.get('fromSeq'));
      return (await reader.read({url, binding, range: {fromSeq}})).envelope;
    },
    seen: () => ({rounds(key, items, options) {
      ledgerPasses++; lastSeam = options.seam;
      const result = tracker.rounds(key, items, options), {seam, membership, ...rest} = options;
      mirroring = true;
      try { lastFull = full.rounds(key, items, rest); } finally { mirroring = false; }
      return result;
    }}),
    opcMarks: {kind: () => reads},
    $: id => id === 'history-viewport' ? viewport : id === 'history-latest-badge' ? badge : null,
    paintReads() {}, aimRounds() {}, paintRoundsPanel() {}, inventory() {},
    roundsHost() { hostCalls++; },
  });
  model.subscribe(patch => patches.push(patch.phase));
  const api = context.opcConversationRounds;
  context.opcConversationRounds = {...api, createConversationRounds(options) {
    shippedHost = options.host;
    return api.createConversationRounds(options);
  }};
  const setupStart = text.indexOf('    const roundsOwner=globalThis.opcConversationRounds');
  const setupEnd = text.indexOf('\n', text.indexOf('    state.outlines=roundsOwner?.outlines', setupStart));
  assert.ok(setupStart >= 0 && setupEnd > setupStart, 'The shipped owner constructor and state accessor are present.');
  const declarations = text.split('\n').filter(line => /^\s*const outline(?:Settled|Key)\s*=/.test(line));
  assert.equal(declarations.length, 1, 'Exactly one shipped outline repaint declaration (outlineSettled before U27 P5, outlineKey after).');
  const settled = declarations[0];
  vm.runInContext([
    ...['archived', 'bindingIdentity', 'descriptorOf', 'roundsDescriptor', 'roundsHostFacts', 'address', 'envelope',
      'roundReads', 'historyRounds', 'samePass', 'latestBadge'].map(name => p452Function(text, name)),
    settled, text.slice(setupStart, setupEnd),
    'globalThis.p453 = {owner: roundsOwner, pass: historyRounds};',
  ].join('\n'), context, {filename: 'sessions.js shipped counted adapters'});
  const {owner, pass} = context.p453, resident = data.events.slice(20, 50);
  residentReplies.push(page(resident));
  await model.open({at: 20, binding, viewId: data.viewId});
  assert.equal(model.snapshot().lastError, null, 'The real reader and C3 model accepted the resident tail.');
  const membership = owner.items();
  // The owner's own items(), replaced in place by counting proxies, so a pass that reads any item property is seen.
  function wrap(list) {
    for (const [index, item] of list.entries()) {
      list[index] = new Proxy(item, {get(target, property, receiver) {
        if (!mirroring) itemReads.push({index, property: String(property)});
        return Reflect.get(target, property, receiver);
      }});
    }
  }
  wrap(membership);
  return {owner, pass, state, data, page, outlineReplies, residentReplies, patches, itemReads, membership, host: shippedHost,
    model, wrap, lastSeam: () => lastSeam, lastFull: () => lastFull,
    counts: () => ({projections, ledgerPasses, requests: requests.length, hostCalls}),
    close() {
      owner.dispose(); model.close();
      context.opcSeenLatest.paintBadge(badge, null, 'Rounds');
    }};
}

test('P4.54 an unchanged page through the shipped desktop host reuses the memo and reads no membership item beyond the watch-key scan', async t => {
  const text = staticSource('sessions.js'), failures = [];
  const check = (label, assertions) => {
    try { assertions(); t.diagnostic(label + ' passed.'); }
    catch (error) { failures.push(error); t.diagnostic(label + ' failed: ' + error.message); }
  };
  const f = await p454Fixture(text);
  try {
    // Warm as P4.53 does: the start's outline notification runs the shipped latestBadge, which joins the live outline,
    // and the warm pass is an exact repeat of that call, so the memo still holds the join.
    f.outlineReplies.push(f.page(f.data.events.slice(0, 20), true), f.page([]));
    await f.owner.start({background: true});
    assert.equal(f.owner.outline().state, 'completeThrough');
    const warm = f.pass();
    assert.deepEqual(plain(warm), plain(f.lastFull()));
    async function emptyPage() {
      const before = f.owner.items(), counts = f.counts(), seen = f.patches.length;
      f.residentReplies.push(f.page([]));
      await f.model.readPage({fromSeq: 50}, 'forward');
      assert.equal(f.model.snapshot().lastError, null);
      assert.ok(f.patches.slice(seen).includes('rows'));
      const after = f.owner.items();
      assert.notEqual(after, before);
      // The owner's unchanged watch-key scan reads the star of the items up to the first stamped one, once per new
      // array. Found before the proxies go on, so the bound allows exactly those reads and nothing else.
      const watchAt = after.findIndex(item => typeof item.star?.key === 'string');
      f.wrap(after); f.itemReads.length = 0;
      const ledger = f.pass(), reads = f.itemReads.slice();
      const forbidden = reads.filter(({index, property}) => property !== 'star' || index > watchAt);
      return {counts, ledger, reads, forbidden, watchAt, size: after.length};
    }
    // Arm (a0): the first empty page after the live join. The join rule sends this call to the full path, before and
    // after the edit, so it shows the zero-stretch seam, the version move and equality, not which path ran.
    const first = await emptyPage();
    t.diagnostic(JSON.stringify({arm: 'Arm (a0)', itemReads: first.reads.length,
      forbiddenReads: first.forbidden.length, version: first.ledger.version}));
    check('Arm (a0)', () => {
      assert.equal(f.lastSeam()?.stretches.length, 0);
      assert.equal(first.ledger.version, warm.version + 1);
      assert.equal(f.counts().projections, first.counts.projections);
      assert.deepEqual(plain(first.ledger), plain(f.lastFull()));
      assert.equal(new Set(first.reads.map(({index}) => index)).size, first.size,
        'The join rule sends the first empty page after a live join to the full path: it reads every resident position.');
    });
    // Arm (a): the next empty page reuses the memo. The read bound is last.
    const idle = await emptyPage();
    t.diagnostic(JSON.stringify({arm: 'Arm (a)', itemReads: idle.reads.length,
      forbiddenReads: idle.forbidden.length, version: idle.ledger.version}));
    check('Arm (a)', () => {
      assert.equal(f.lastSeam()?.stretches.length, 0, 'The owner handed a usable seam with no stretch.');
      assert.equal(idle.ledger.version, first.ledger.version + 1);
      assert.equal(f.counts().projections, idle.counts.projections);
      assert.deepEqual(plain(idle.ledger), plain(f.lastFull()));
      assert.equal(idle.forbidden.length, 0, "An unchanged page may read only the owner's watch-key scan.");
    });
    // Arm (b): the pass after it is an exact repeat.
    f.itemReads.length = 0;
    const again = f.pass(), repeatReads = f.itemReads.slice();
    const repeatForbidden = repeatReads.filter(({index, property}) => index !== 0 || property !== 'seq');
    t.diagnostic(JSON.stringify({arm: 'Arm (b)', itemReads: repeatReads.length, version: again.version}));
    check('Arm (b)', () => {
      assert.equal(repeatForbidden.length, 0, "An exact repeat may read only the window's first item's seq.");
      assert.equal(again.version, idle.ledger.version);
      assert.deepEqual(plain(again), plain(f.lastFull()));
    });
    // Arm (c): a changed page still takes the seam.
    f.residentReplies.push(f.page(f.data.events.slice(50, 51)));
    await f.model.readPage({fromSeq: 50}, 'forward');
    assert.equal(f.model.snapshot().lastError, null);
    f.itemReads.length = 0;
    const appended = f.pass(), appendReads = f.itemReads.slice();
    t.diagnostic(JSON.stringify({arm: 'Arm (c)', itemReads: appendReads.length, version: appended.version}));
    check('Arm (c)', () => {
      assert.ok(f.lastSeam()?.stretches.length > 0);
      assert.equal(appended.version, again.version + 1);
      assert.deepEqual(plain(appended), plain(f.lastFull()));
    });
    // Arm (d): an empty page after the append reuses again. The read bound is last.
    const settled = await emptyPage();
    t.diagnostic(JSON.stringify({arm: 'Arm (d)', itemReads: settled.reads.length,
      forbiddenReads: settled.forbidden.length, version: settled.ledger.version}));
    check('Arm (d)', () => {
      assert.equal(f.lastSeam()?.stretches.length, 0);
      assert.equal(settled.ledger.version, appended.version + 1);
      assert.equal(f.counts().projections, settled.counts.projections);
      assert.deepEqual(plain(settled.ledger), plain(f.lastFull()));
      assert.equal(settled.forbidden.length, 0, "An unchanged page may read only the owner's watch-key scan.");
    });
  } finally { f.close(); }
  if (failures.length) throw failures[0];
});
