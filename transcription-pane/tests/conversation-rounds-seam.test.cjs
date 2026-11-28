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
    });
  }
});
