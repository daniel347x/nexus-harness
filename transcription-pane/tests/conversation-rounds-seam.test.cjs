'use strict';

// C3 patches drive the owner. Its tracker forwards to the real engine without interpreting the seam.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {createHash} = require('node:crypto');
const {makeScaleFixture} = require('./conversation-harness.cjs');
const asset = name => path.join(__dirname, '../static', name);
const modulePath = asset('conversation-rounds.js');
const modulePresent = fs.existsSync(modulePath);
const dependent = {skip: modulePresent ? false : 'unexecuted: the C6 seam owner interface is absent'};
const plain = value => {
  if (value === null || typeof value !== 'object') return value;
  if (Array.isArray(value)) return Array.from(value, plain);
  return Object.fromEntries(Object.keys(value).map(key => [key, plain(value[key])]));
};

test('C6 seam module boundary', () => {
  assert.ok(modulePresent, 'interface absent: conversation-rounds.js; P4.44–P4.47 are unexecuted');
  const context = {};
  vm.runInNewContext(fs.readFileSync(modulePath, 'utf8'), context);
  assert.equal(typeof context.opcConversationRounds?.createConversationRounds, 'function');
  assert.equal(typeof context.opcConversationRounds?.toRoundItem, 'function');
});

function engine() {
  const context = {setTimeout, clearTimeout};
  for (const name of ['conversation-row.js', 'seen-latest.js']) {
    vm.runInNewContext(fs.readFileSync(asset(name), 'utf8'), context, {filename: name});
  }
  const doc = {hidden: false, defaultView: {frameElement: null, IntersectionObserver: class { observe() {} }}};
  const viewport = {ownerDocument: doc, getClientRects: () => [{}],
    getBoundingClientRect: () => ({top: 0, bottom: 200, height: 200})};
  return {context, tracker: context.opcSeenLatest.create(viewport)};
}

function modelFixture(events, epoch) {
  const listeners = new Set(), run = {order: [], rowsById: new Map(), epoch, coverage: {atEnd: false}};
  const idOf = row => row.rowId || row.recordRef || row.uuid;
  const replace = events => {
    run.order = events.map(idOf);
    run.rowsById = new Map(events.map(event => [idOf(event), {seq: event.seq, event, signature: JSON.stringify(event)}]));
  };
  replace(events);
  return {run, idOf, snapshot: () => run, subscribe(fn) { listeners.add(fn); return () => listeners.delete(fn); },
    replace,
    commit(events, detail = {}) {
      replace(events);
      for (const fn of listeners) fn({phase: 'rows', prepend: [], append: [], upsert: [], remove: [], paint: [],
        head: [], tail: [], ...detail});
    }};
}

function countingItems() {
  const arrays = new WeakMap(), values = new WeakMap(), reads = [];
  let active = false;
  return {wrap(items) {
    if (!arrays.has(items)) arrays.set(items, Array.from(items, value => {
      if (!values.has(value)) {
        // Identity labels are read from the raw inputs before the real engine receives the proxies.
        const identity = {seq: value.seq, rowId: value.rowId, uuid: value.uuid};
        values.set(value, new Proxy(value, {
          get(target, property, receiver) {
            if (active) reads.push({...identity, operation: 'get', property: String(property)});
            return Reflect.get(target, property, receiver);
          },
          has(target, property) {
            if (active) reads.push({...identity, operation: 'has', property: String(property)});
            return Reflect.has(target, property);
          },
          ownKeys(target) {
            if (active) reads.push({...identity, operation: 'ownKeys'});
            return Reflect.ownKeys(target);
          },
        }));
      }
      return values.get(value);
    }));
    return arrays.get(items);
  }, start() { reads.length = 0; active = true; },
  stop() { active = false; return reads.slice(); }};
}

function scenario(data, initial, {backend = 'claude', history = false} = {}) {
  const f = engine(), full = engine();
  vm.runInNewContext(fs.readFileSync(modulePath, 'utf8'), f.context);
  const api = f.context.opcConversationRounds, model = modelFixture(initial, data.epoch), counter = countingItems();
  const values = new Map(), reads = {available: true, gone: () => false, watch() {},
    isRead: key => values.get(key) ?? false};
  let descriptor = {key: [data.sessionKey, history ? 'history' : 'live', 'main'],
    projection: {backend, history}, archive: history ? backend : null, manager: true};
  let lastCall, outlineEnabled = false, tasks = [];
  const tracker = {rounds(key, items, options) {
    lastCall = {key, items, options};
    return f.tracker.rounds(key, counter.wrap(items), options);
  }};
  const mounted = new Map();
  const nodeOf = id => {
    const row = model.run.rowsById.get(id);
    if (!row) return null;
    if (!mounted.has(id)) mounted.set(id, {fixtureNode: 'row ' + row.seq});
    return mounted.get(id);
  };
  const host = {nodeOf, tracker: () => tracker, tasks: () => tasks,
    epoch: () => outlineEnabled ? model.run.epoch : null,
    outlineEnd: () => model.run.rowsById.get(model.run.order[0])?.seq ?? 0, keepReading: () => true,
    readPage: async ({fromSeq}) => ({fileEpoch: model.run.epoch,
      sessionRef: data.descriptor.sessionRef, scopeRef: data.descriptor.scopeRef,
      events: data.events.filter(event => event.seq >= fromSeq &&
        event.seq < (model.run.rowsById.get(model.run.order[0])?.seq ?? 0)),
      hasMore: true, rowsAhead: true}),
    validPage: (page, epoch) => page.fileEpoch === epoch && page.sessionRef === data.descriptor.sessionRef &&
      page.scopeRef === data.descriptor.scopeRef && Array.isArray(page.events),
    changed() {}};
  const owner = api.createConversationRounds({model, descriptor: () => descriptor, marks: () => reads, host});
  function call({count = false} = {}) {
    if (count) counter.start();
    let result, accesses;
    try { result = owner.rounds(); } finally { accesses = counter.stop(); }
    assert.ok(lastCall, 'the owner feeds the actual tracker');
    // The control has the same preceding calls and retained ledger. It omits only the optional seam.
    const {seam, ...options} = lastCall.options;
    const expected = full.tracker.rounds(lastCall.key, lastCall.items, options);
    const actualFacts = plain(result), expectedFacts = plain(expected);
    assert.deepEqual(actualFacts, expectedFacts, 'the seam ledger equals a full regroup with the same history');
    return {result, facts: actualFacts, accesses, options: lastCall.options};
  }
  return {data, model, owner, host, call, values, counter,
    setTasks(value) { tasks = value; },
    setKey(value) { descriptor = {...descriptor, key: value}; },
    async outline() { outlineEnabled = true; await owner.start(); }};
}

function regionOnly(accesses, allowed, first, last) {
  assert.ok(accesses.length, 'the changed seam has an observed engine item-read witness');
  const outside = accesses.filter(read => !allowed.has(read.seq) &&
    !(read.operation === 'get' && read.property === 'seq' && (read.seq === first || read.seq === last)));
  assert.equal(outside.length, 0,
    'item reads outside the declared round region: ' + JSON.stringify(outside.slice(0, 16)));
}

// T23's live arms use the witness's real C3 reader and eviction patches, not a second paging model.
function reentryPages(data, {backend, maxResidentRows = 10}) {
  const {createConversation} = require(asset('conversation.js'));
  const {createConversationReader} = require(asset('conversation-reader.js'));
  const f = engine(), full = engine(), replies = [];
  vm.runInNewContext(fs.readFileSync(modulePath, 'utf8'), f.context);
  const binding = {backend, source: backend === 'opencode' ? 'opencode' : 'host',
    sessionRef: data.descriptor.sessionRef, scopeRef: data.descriptor.scopeRef, fileEpoch: data.epoch};
  const reader = createConversationReader({includeEnvelope: true, fetch: async () => {
    assert.ok(replies.length, 'the fixture supplies every requested page');
    return {status: 200, text: async () => JSON.stringify(replies.shift())};
  }});
  const model = createConversation({reader, limits: {maxResidentRows}, schedule: async () => {}});
  const mounted = new Map();
  let lastCall, opened = false;
  const owner = f.context.opcConversationRounds.createConversationRounds({model,
    descriptor: () => ({key: [data.sessionKey, 'live', 'main'], projection: {backend, history: false},
      archive: null, manager: false}),
    host: {nodeOf: id => {
      const row = model.snapshot().rowsById.get(id);
      if (!row) return null;
      if (!mounted.has(id)) mounted.set(id, {fixtureNode: 'row ' + row.seq});
      return mounted.get(id);
    }, tracker: () => ({rounds(key, items, options) {
      lastCall = {key, items, options};
      return f.tracker.rounds(key, items, options);
    }})}});
  function call() {
    const actual = owner.rounds(), {seam, ...options} = lastCall.options;
    const expected = full.tracker.rounds(lastCall.key, lastCall.items, options);
    const facts = plain(actual);
    assert.deepEqual(facts, plain(expected), 'the seam ledger equals a full regroup with the same history');
    return facts;
  }
  return {model, owner, call,
    async read(from, to, mode = 'forward', events = data.events) {
      replies.push({schemaVersion: 1, ...binding, events: events.slice(from, to),
        eventUpdates: [], summaryUpdates: [], hasMore: to < data.events.length,
        rowsAhead: to < data.events.length, nextCursor: to < data.events.length ? 'fixture_next' : null});
      if (!opened) {
        opened = true;
        await model.open({at: from, binding, viewId: data.viewId});
      } else await model.readPage({fromSeq: from}, mode);
      assert.equal(model.snapshot().lastError, null, 'the scripted page is accepted by the real C3 model');
      return call();
    },
    dispose() { owner.dispose(); model.close(); }};
}

function reentryRandom(seed) {
  return n => { seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0; return seed % n; };
}

// The two RECON fuzzers' mutations; each sequence owns its current rows and its fixed random stream.
function mutateReentry(data, current, seq, kind, random, history = false) {
  const row = current[seq];
  if (kind === 5 && row.kind === 'assistant' && row.star) {
    for (let at = seq - 1; at >= Math.max(0, seq - 6); at--) {
      if (current[at].kind === 'assistant' && current[at].star) {
        current[seq] = {...row, star: {...row.star, key: current[at].star.key}}; return;
      }
    }
    return;
  }
  if (kind === (history ? 4 : 6) && row.kind === 'system')
    current[seq] = {...row, kind: 'task', isMeta: false, runId: 't' + random(2), text: 'description: Task ' + seq};
  else if (kind === 0 && (row.kind === 'assistant' || row.kind === 'user') && row.text)
    current[seq] = {...row, isMeta: true, semanticKind: 'meta', prose: {availability: 'stored', hasProse: false}};
  else if (kind === 1 && row.star)
    current[seq] = {...row, star: {...row.star, key: row.star.key + '~' + random(3)}};
  else if (kind === 2 && row.kind === 'assistant') current[seq] = {...row, partial: !row.partial};
  else if (kind === 3 && row.kind === 'result')
    current[seq] = {...row, receipt: {...row.receipt, origin: {kind: 'task-notification', runId: 't' + random(2)}}};
  else if (history || kind === 4) current[seq] = {...data.events[seq]};
}

async function seededLiveReentry(data, backend) {
  // Fixed seeds and 24 operations each keep this a seconds-scale differential, not a timing assertion.
  for (const seed of [1, 7]) {
    const random = reentryRandom(seed * 7919 + 13), size = 40 + random(160), limit = 6 + random(55);
    const local = {...data, events: data.events.slice(0, size)}, current = local.events.map(row => ({...row}));
    const f = reentryPages(local, {backend, maxResidentRows: limit});
    try {
      const start = random(size), count = 1 + random(12);
      await f.read(start, Math.min(size, start + count), 'forward', current);
      for (let step = 0; step < 24; step++) {
        const {order, rowsById} = f.model.snapshot(), lo = rowsById.get(order[0]).seq, hi = rowsById.get(order.at(-1)).seq;
        const op = random(4), count = 1 + random(12);
        let from, to, mode = 'forward';
        if (op === 0 && lo > 0) { from = Math.max(0, lo - count); to = lo; mode = 'older'; }
        else if (op === 1 && hi < size - 1) { from = hi + 1; to = Math.min(size, from + count); }
        else { from = lo + random(hi - lo + 1); to = Math.min(size, from + count); }
        for (let seq = from; seq < to; seq++) if (!random(3)) mutateReentry(local, current, seq, random(8), random);
        await f.read(from, to, mode, current);
        if (!random(4)) f.call();
      }
    } finally { f.dispose(); }
  }
  // Sequence zero in the live fuzzer is Leg 6's exact three-page witness.
  const f = reentryPages(data, {backend});
  try {
    await f.read(100, 110);
    await f.read(90, 100, 'older');
    const changed = data.events.map(row => row.seq === 105 ? {...row, isMeta: true,
      semanticKind: 'meta', prose: {availability: 'stored', hasProse: false}} : row);
    await f.read(100, 110, 'forward', changed);
  } finally { f.dispose(); }
}

async function seededHistoryReentry(data, backend) {
  // Seed 14 is the first History divergence: 40 rows, initial 21–26, outline end 26.
  for (const [seed, steps] of [[14, 60], [1, 24]]) {
    const random = reentryRandom(seed * 104729 + 7), size = 40 + random(160);
    const local = {...data, events: data.events.slice(0, size)}, current = local.events.map(row => ({...row}));
    let lo = random(size - 6), hi = Math.min(size - 1, lo + 5 + random(30));
    const end = lo + random(hi - lo + 1);
    let resident = current.slice(lo, hi + 1);
    const f = scenario(local, resident, {backend, history: true});
    f.host.outlineEnd = () => end;
    f.host.readPage = async ({fromSeq}) => ({fileEpoch: local.epoch,
      sessionRef: local.descriptor.sessionRef, scopeRef: local.descriptor.scopeRef,
      events: local.events.slice(fromSeq, end), rowsAhead: true});
    const call = () => {
      for (const row of current) if (row.star) f.values.set(row.star.key, (row.star.key.length + row.time) % 3 !== 0);
      return f.call();
    };
    try {
      await f.outline();
      if (seed === 14) assert.deepEqual([size, lo, hi, f.owner.outlineView().end], [40, 21, 26, 26]);
      call();
      for (let step = 0; step < steps; step++) {
        const old = resident, op = random(5);
        let patch;
        if (op === 0 && hi < size - 1) {
          const count = 1 + random(Math.min(8, size - 1 - hi)), page = current.slice(hi + 1, hi + count + 1);
          resident = [...old, ...page]; hi += count; patch = {append: page, tail: page.map(f.model.idOf)};
        } else if (op === 1 && lo > 0) {
          const count = 1 + random(Math.min(8, lo)), page = current.slice(lo - count, lo);
          resident = [...page, ...old]; lo -= count; patch = {prepend: page, head: page.map(f.model.idOf)};
        } else if (op === 2 && old.length > 4) {
          const count = 1 + random(Math.min(5, old.length - 3));
          resident = old.slice(count); lo += count;
          patch = {remove: old.slice(0, count).map(row => ({rowId: f.model.idOf(row), side: 'head', reason: 'window'}))};
        } else if (op === 3 && old.length > 4) {
          const count = 1 + random(Math.min(5, old.length - 3));
          resident = old.slice(0, -count); hi -= count;
          patch = {remove: old.slice(-count).map(row => ({rowId: f.model.idOf(row), side: 'tail', reason: 'window'}))};
        } else {
          const at = random(old.length), seq = lo + at;
          mutateReentry(local, current, seq, random(7), random, true);
          resident = old.slice(); resident[at] = current[seq]; patch = {upsert: [current[seq]]};
        }
        f.model.commit(resident, patch);
        call();
      }
    } finally { f.owner.dispose(); }
  }
}

test("P4.44 an appended page regroups only from the seam's nearest round boundary", dependent, async t => {
  for (const base of [1290, 5700]) await t.test('retained prefix ' + base, () => {
    const data = makeScaleFixture({source: 'host-stored', rows: base + 20, seed: 'u26-seam-append'});
    // The native fixture's slot 3 is a closed genuine reply; slot 4 is a tool carrier.
    // Slot 5 stays partial until the appended receipt closes its run.
    data.events[base + 5] = {...data.events[base + 5], partial: true, star: null};
    data.events[base + 9] = {...data.events[base + 9], receipt: {...data.events[base + 9].receipt, origin: {kind: 'task-notification', runId: 'u26-seam-task'}}};
    const initial = data.events.slice(0, base + 6), appended = data.events.slice(base + 6);
    const f = scenario(data, initial);
    f.call();
    f.model.run.coverage.atEnd = true;
    f.model.commit(data.events, {append: appended, tail: appended.map(f.model.idOf)});
    const changed = f.call({count: true});
    const allowed = new Set(data.events.filter(row => row.seq >= base + 3).map(row => row.seq));
    regionOnly(changed.accesses, allowed, 0, data.events.at(-1).seq);
    assert.ok(changed.accesses.some(read => read.seq >= base + 6), 'the added page was actually read');
    f.owner.dispose();
  });
});

test('P4.45 a prepended page regroups only through the first round end after the old head', dependent, async t => {
  for (const size of [1290, 5700]) await t.test('retained window ' + size, () => {
    const data = makeScaleFixture({source: 'host-stored', rows: size, seed: 'u26-seam-prepend'});
    // Slot 102 becomes a native-shaped textless call carrier, not a new reply boundary.
    data.events[102] = {...data.events[102], text: '', textBytes: 0, star: null,
      calls: data.events[104].calls, thinking: []};
    const initial = data.events.slice(103), prepended = data.events.slice(100, 103);
    const f = scenario(data, initial);
    f.call();
    f.model.commit(data.events.slice(100), {prepend: prepended, head: prepended.map(f.model.idOf)});
    const changed = f.call({count: true});
    regionOnly(changed.accesses, new Set([100, 101, 102, 103]), 100, size - 1);
    assert.ok(changed.accesses.some(read => read.seq === 103), 'the first group end after the old head is reached');
    f.owner.dispose();
  });
});

test("P4.46 a replaced row regroups only from the round before it through its own round's end", dependent, async t => {
  for (const size of [1290, 5700]) await t.test('retained window ' + size, () => {
    const data = makeScaleFixture({source: 'host-stored', rows: size, seed: 'u26-seam-replace'});
    const f = scenario(data, data.events);
    f.call();
    const replacement = {...data.events[605], text: 'The same reply boundary, with changed exact words.', textBytes: 49};
    const next = data.events.map(event => event.seq === replacement.seq ? replacement : event);
    f.model.commit(next, {upsert: [replacement]});
    const changed = f.call({count: true});
    // Reply 603 is the preceding group. Its successor contains carrier 604 and reply 605.
    regionOnly(changed.accesses, new Set([603, 604, 605]), 0, size - 1);
    assert.ok(changed.accesses.some(read => read.seq === 605));
    f.owner.dispose();
  });
});

test('P4.47 seam regrouping equals a full regroup at 1,290 and 5,700 rows', dependent, async t => {
  for (const size of [1290, 5700]) for (const backend of ['claude', 'opencode']) for (const history of [false, true]) {
    await t.test(size + ' rows · ' + backend + (history ? ' History' : ' live'), async t => {
      const data = makeScaleFixture({source: backend === 'opencode' ? 'opencode' : history ? 'history' : 'host-stored',
        rows: size, seed: 'u26-seam-golden-v1'});
      if (history && backend === 'opencode') {
        for (const event of data.events) if (event.seq % 10 === 7) event.turnEnd = 'completed';
      }
      t.diagnostic('Fixture SHA-256: ' + createHash('sha256').update(JSON.stringify(data)).digest('hex'));

      // Every child also checks the live join-once transition, including the History fixture variants.
      // A tool-only row at the head belongs to the outline's earlier reply until the next full regroup detaches it.
      {
        const initial = data.events.slice(8, 20).map(row => row.seq === 8 ? {...row,
          kind: 'assistant', originKind: 'assistant', isMeta: false, text: '', textBytes: 0,
          calls: data.events[4].calls.map(call => ({...call, id: 'golden-outline-tool-8', callRef: 'golden-outline-call-8'}))} : row);
        const live = scenario(data, initial, {backend});
        await live.outline();
        const outline = live.owner.outlineView();
        assert.equal(outline.end, 8);
        const id = data.events[7].star.key;
        const joined = live.call().facts.rounds.find(entry => entry.id === id);
        assert.equal(joined.node, null);
        assert.deepEqual(joined.nodes, [{fixtureNode: 'row 8'}]);
        const appended = data.events.slice(20, 30);
        live.model.commit([...initial, ...appended], {append: appended, tail: appended.map(live.model.idOf)});
        const detached = live.call().facts.rounds.find(entry => entry.id === id);
        assert.equal(live.owner.outlineView(), outline, 'the live append keeps the joined outline object');
        assert.deepEqual(detached.info, joined.info, 'detachment keeps the earlier reply facts');
        assert.equal(detached.node, null);
        assert.deepEqual(detached.nodes, []);
        live.owner.dispose();
      }

      // The same failed outline object is first too short to join, then reaches a prepended page.
      {
        const initial = data.events.slice(8, 20), short = scenario(data, initial, {backend, history});
        let pages = 0;
        short.host.readPage = async ({fromSeq}) => {
          if (++pages === 1) return {fileEpoch: short.model.run.epoch,
            sessionRef: data.descriptor.sessionRef, scopeRef: data.descriptor.scopeRef,
            events: data.events.slice(fromSeq, 4), rowsAhead: true};
          throw Object.assign(new Error('Fixture outline read failed on its second page.'), {code: 503});
        };
        await short.outline();
        const outline = short.owner.outlineView();
        assert.equal(outline.end, 4);
        assert.equal(short.owner.outline().state, 'failed');
        const before = short.call().facts, prepended = data.events.slice(4, 8);
        short.model.commit([...prepended, ...initial], {prepend: prepended, head: prepended.map(short.model.idOf)});
        const after = short.call().facts;
        assert.equal(short.owner.outlineView(), outline, 'the prepend first joins the same failed outline object');
        for (const seq of [1, 2, 3]) {
          const id = data.events[seq].star.key;
          assert.ok(!before.rounds.some(entry => entry.id === id));
          assert.ok(after.rounds.some(entry => entry.id === id), 'the first join adds the earlier reply at ' + seq);
        }
        short.owner.dispose();
      }

      const middle = Math.floor(size / 20) * 10;
      let resident = data.events.slice(middle, middle + 40);
      const f = scenario(data, resident, {backend, history});
      const commit = (next, patch) => { resident = next; f.model.commit(resident, patch); return f.call(); };
      f.call();
      let page = data.events.slice(middle + 40, middle + 60);
      commit([...resident, ...page], {append: page, tail: page.map(f.model.idOf)});
      page = data.events.slice(middle - 20, middle);
      commit([...page, ...resident], {prepend: page, head: page.map(f.model.idOf)});

      const ordinary = {...resident.find(row => row.seq % 10 === 5), text: 'One changed native reply.', textBytes: 25};
      commit(resident.map(row => row.seq === ordinary.seq ? ordinary : row), {upsert: [ordinary]});
      const boundary = {...resident.find(row => row.seq % 10 === 3), isMeta: true, semanticKind: 'meta',
        prose: {availability: 'stored', hasProse: false}, originKind: 'replay'};
      commit(resident.map(row => row.seq === boundary.seq ? boundary : row), {upsert: [boundary]});
      const two = resident.filter(row => row.kind === 'assistant' && row.star && !row.isMeta).slice(4, 6)
        .map((row, i) => ({...row, text: 'Simultaneous replacement ' + i + '.', textBytes: 27}));
      const replacements = new Map(two.map(row => [row.seq, row]));
      commit(resident.map(row => replacements.get(row.seq) || row), {upsert: two});

      // History refills either removed edge from its ordinary, node-less outline.
      if (history) {
        const current = new Map(resident.map(row => [row.seq, row]));
        f.host.outlineEnd = () => Infinity;
        f.host.readPage = async ({fromSeq}) => ({fileEpoch: f.model.run.epoch,
          sessionRef: data.descriptor.sessionRef, scopeRef: data.descriptor.scopeRef,
          events: data.events.filter(row => row.seq >= fromSeq).map(row => current.get(row.seq) || row), rowsAhead: false});
        await f.outline();
        assert.equal(f.owner.outlineView().end, size);
        f.call();
      }

      let removed = resident.slice(0, 10);
      commit(resident.slice(10), {remove: removed.map(row => ({rowId: f.model.idOf(row), side: 'head', reason: 'window'}))});
      removed = resident.slice(-10);
      commit(resident.slice(0, -10), {remove: removed.map(row => ({rowId: f.model.idOf(row), side: 'tail', reason: 'window'}))});
      const last = resident.at(-1).seq;
      page = data.events.slice(last + 1, last + 21);
      removed = resident.slice(0, 10);
      commit([...resident.slice(10), ...page], {append: page, tail: page.map(f.model.idOf),
        remove: removed.map(row => ({rowId: f.model.idOf(row), side: 'head', reason: 'window'}))});

      const marked = resident.find(row => row.kind === 'assistant' && row.star);
      f.values.set(marked.star.key, true);
      f.call();
      f.setTasks([{run_id: 'golden-task', description: 'The same task with a changed label', task_type: 'local_agent'}]);
      f.call();
      f.model.commit(resident, {phase: 'repaint', paint: [f.model.idOf(marked)]});
      f.call();

      // A shared entry still takes the last carrying group's facts when only its first carrier changes.
      const shared = resident.filter(row => row.kind === 'assistant' && row.star && !row.isMeta).slice(0, 2);
      const sharedPair = [shared[0], {...shared[1], star: shared[0].star}];
      const sharedRows = new Map(sharedPair.map(row => [row.seq, row]));
      commit(resident.map(row => sharedRows.get(row.seq) || row), {upsert: sharedPair});
      const sharedText = 'Only the first shared-entry reply changes.';
      const sharedChange = {...sharedPair[0], text: sharedText, textBytes: Buffer.byteLength(sharedText)};
      commit(resident.map(row => row.seq === sharedChange.seq ? sharedChange : row), {upsert: [sharedChange]});

      // Replies beside calls, with no stored end marker, keep these runs open in both History modes too.
      // This local page helper is used only by the task-map and partial-before-region arms.
      const nativeRunPage = (start, end) => data.events.slice(start, end).map(row =>
        row.kind === 'assistant' && row.text.trim() ? {...row, turnEnd: undefined,
          calls: [{id: 'golden-call-' + row.seq, block: 0, name: 'Read', status: 'stored'}]} : row);

      // A resident receipt first takes the fallback wake, then a new task row labels its earlier groups.
      const taskRunStart = resident.at(-1).seq + 1;
      page = nativeRunPage(taskRunStart, taskRunStart + 10);
      commit([...resident, ...page], {append: page, tail: page.map(f.model.idOf)});
      const oldReceipt = resident.findLast(row => row.kind === 'result');
      const taskReceipt = {...oldReceipt, receipt: {...oldReceipt.receipt,
        origin: {kind: 'task-notification', runId: 'golden-wake'}}};
      commit(resident.map(row => row.seq === taskReceipt.seq ? taskReceipt : row), {upsert: [taskReceipt]});
      page = data.events.slice(resident[0].seq - 10, resident[0].seq);
      const taskText = 'description: Golden wake from a prepended task row.';
      page[0] = {...page[0], kind: 'task', runId: 'golden-wake', originKind: 'task-notification',
        star: null, text: taskText, textBytes: Buffer.byteLength(taskText)};
      commit([...page, ...resident], {prepend: page, head: page.map(f.model.idOf)});

      // The partial reply precedes several settled groups, not just the append's last closed group.
      const openRunStart = resident.at(-1).seq + 1;
      page = nativeRunPage(openRunStart, openRunStart + 9);
      commit([...resident, ...page], {append: page, tail: page.map(f.model.idOf)});
      const partial = {...resident.find(row => row.seq === openRunStart + 2), partial: true, star: null};
      commit(resident.map(row => row.seq === partial.seq ? partial : row), {upsert: [partial]});
      page = data.events.slice(openRunStart + 9, openRunStart + 20);
      commit([...resident, ...page], {append: page, tail: page.map(f.model.idOf)});

      // The lower prepended position is second and is a genuine reply, so the first row is not the lower bound.
      const head = resident[0].seq;
      page = [data.events[head - 2], data.events[head - 3]];
      commit([...page, ...resident], {prepend: page, head: page.map(f.model.idOf)});
      page = data.events.slice(resident.at(-1).seq + 1, resident.at(-1).seq + 11);
      commit([...resident, ...page], {append: page, tail: page.map(f.model.idOf)});

      // End coverage and a partial native row exercise the actual round-under-way return fields.
      resident = data.events.slice(-20).map(row => row.seq === size - 2 ? {...row, kind: 'assistant',
        isMeta: false, originKind: 'assistant', partial: true, star: null, text: 'An unfinished tail.', textBytes: 19,
        semanticKind: 'assistant', prose: {availability: 'stored', hasProse: true}} : row);
      resident = resident.slice(0, -1);
      f.model.run.coverage.atEnd = true;
      commit(resident, {remove: f.model.run.order.map(rowId => ({rowId, reason: 'window'})),
        append: resident, tail: resident.map(f.model.idOf)});
      f.model.run.epoch = 'golden-replacement-epoch';
      f.model.commit(resident);
      f.call();
      if (history) {
        await f.outline();
        f.call(); // A new History outline takes the specified full-regroup fallback.
      }
      f.setKey([data.sessionKey, history ? 'history' : 'live', 'another scope']);
      f.call();
      f.owner.dispose();

      // Each arm is reported separately so a red equality cannot hide the other re-entry populations.
      const arm = (name, run) => t.test(name, async t => {
        try { await run(); } catch (error) {
          if (error.operator === 'deepStrictEqual' && error.actual?.rounds && error.expected?.rounds) {
            const actual = new Map(error.actual.rounds.map(entry => [entry.id, entry]));
            const expected = new Map(error.expected.rounds.map(entry => [entry.id, entry]));
            t.diagnostic('Retained re-entry difference: ' + JSON.stringify({
              extra: [...actual.values()].filter(entry => !expected.has(entry.id)).map(entry => ({id: entry.id, seq: entry.info.seq})),
              missing: [...expected.keys()].filter(id => !actual.has(id))}));
          }
          throw error;
        }
      });
      for (const change of ['metadata', 'item key']) await arm('live retained re-entry with changed ' + change, async () => {
        // History's join on every call cannot witness this live population, so all eight children use a live scenario.
        const live = reentryPages(data, {backend}), id = data.events[105].star.key;
        try {
          assert.ok((await live.read(100, 110)).rounds.some(entry => entry.id === id));
          const retained = (await live.read(90, 100, 'older')).rounds.find(entry => entry.id === id);
          assert.equal(retained.node, null);
          assert.deepEqual(retained.nodes, []);
          assert.deepEqual(Array.from(live.model.snapshot().rowsById.values(), row => row.seq), [90, 91, 92, 93, 94, 95, 96, 97, 98, 99]);
          const changed = data.events.map(row => row.seq !== 105 ? row : change === 'metadata'
            ? {...row, isMeta: true, semanticKind: 'meta', prose: {availability: 'stored', hasProse: false}}
            : {...row, star: {...row.star, key: row.star.key + '~reentered'}});
          const after = await live.read(100, 110, 'forward', changed);
          assert.ok(!after.rounds.some(entry => entry.id === id), 'the re-entering position no longer produces the retained entry');
        } finally { live.dispose(); }
      });
      if (history) await arm('History retained tail beyond the outline re-enters changed', async () => {
        // Seed 14's shape, reduced to its retained population: R 40 and an outline ending at 26.
        const initial = data.events.slice(21, 40), h = scenario(data, initial, {backend, history});
        h.host.outlineEnd = () => 26;
        h.host.readPage = async ({fromSeq}) => ({fileEpoch: data.epoch,
          sessionRef: data.descriptor.sessionRef, scopeRef: data.descriptor.scopeRef,
          events: data.events.slice(fromSeq, 26), rowsAhead: true});
        try {
          await h.outline();
          const outline = h.owner.outlineView(), id = data.events[35].star.key;
          assert.equal(outline.end, 26);
          assert.ok(h.call().facts.rounds.some(entry => entry.id === id));
          h.model.commit(initial.slice(0, -5), {remove: initial.slice(-5).map(row =>
            ({rowId: h.model.idOf(row), side: 'tail', reason: 'window'}))});
          const retained = h.call().facts.rounds.find(entry => entry.id === id);
          assert.equal(retained.node, null);
          assert.deepEqual(retained.nodes, []);
          const page = data.events.slice(35, 40).map(row => row.seq === 35 ? {...row, isMeta: true,
            semanticKind: 'meta', prose: {availability: 'stored', hasProse: false}} : row);
          h.model.commit([...initial.slice(0, -5), ...page], {append: page, tail: page.map(h.model.idOf)});
          const after = h.call().facts;
          assert.equal(h.owner.outlineView(), outline, 'the History outline is unchanged and cannot refill the retained tail');
          assert.ok(!after.rounds.some(entry => entry.id === id));
        } finally { h.owner.dispose(); }
      });
      await arm('seeded ' + (history ? 'History' : 'live') + ' seam versus full differential', () =>
        history ? seededHistoryReentry(data, backend) : seededLiveReentry(data, backend));
    });
  }
});
