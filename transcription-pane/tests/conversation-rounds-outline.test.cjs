'use strict';

// Only the named model, marks and host boundaries are scripted. Projection and counting are production code.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {makeScaleFixture} = require('./conversation-harness.cjs');
const asset = name => path.join(__dirname, '../static', name);
const modulePath = asset('conversation-rounds.js');
const modulePresent = fs.existsSync(modulePath);
const dependent = {skip: modulePresent ? false : 'unexecuted: the C6 outline interface is absent'};
const plain = value => JSON.parse(JSON.stringify(value));
const recordFields = ['key', 'epoch', 'end', 'items', 'view', 'reading', 'ready', 'complete',
  'tried', 'failed', 'unsupported', 'state', 'completeThrough', 'error'];
const deferred = () => {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return {promise, resolve, reject};
};
const checkpoint = () => new Promise(resolve => setImmediate(resolve));

function runtime() {
  let now = 1000000;
  const context = {setTimeout, clearTimeout, Date: class extends Date { static now() { return now; } }};
  for (const name of ['conversation-row.js', 'seen-latest.js', 'conversation-rounds.js']) {
    vm.runInNewContext(fs.readFileSync(asset(name), 'utf8'), context, {filename: name});
  }
  const doc = {hidden: false, defaultView: {frameElement: null, IntersectionObserver: class { observe() {} }}};
  const viewport = {ownerDocument: doc, getClientRects: () => [{}],
    getBoundingClientRect: () => ({top: 0, bottom: 200, height: 200})};
  return {context, api: context.opcConversationRounds, tracker: context.opcSeenLatest.create(viewport),
    now: () => now, setNow: value => { now = value; }};
}

function modelFixture(events, epoch = 'outline-epoch') {
  const listeners = new Set();
  const run = {order: [], rowsById: new Map(), epoch, coverage: {atEnd: true}, bindingRevision: 1};
  const idOf = event => event.rowId || event.recordRef || event.uuid;
  const model = {run, snapshot: () => run,
    subscribe(fn) { listeners.add(fn); return () => listeners.delete(fn); },
    replace(next, detail = {}) {
      run.order = next.map(idOf);
      run.rowsById = new Map(next.map(event => [idOf(event), {seq: event.seq, event, signature: JSON.stringify(event)}]));
      for (const fn of listeners) fn({phase: 'rows', prepend: [], append: [], upsert: [], remove: [], ...detail});
    }};
  model.replace(events);
  return model;
}

function fixture({rows = 50, residentAt = 40, archive = null, manager = false, marks = null, target = residentAt} = {}) {
  const f = runtime(), data = makeScaleFixture({source: archive ? 'history' : 'host-stored', rows, seed: 'u26-outline'});
  const model = modelFixture(data.events.slice(residentAt));
  let descriptor = {key: [data.sessionKey, archive ? 'history' : 'live', 'main'],
    projection: {backend: 'claude', history: !!archive}, archive, manager};
  const script = [], requests = [], validations = [], changes = [];
  const state = {epoch: 'outline-epoch', target, shown: true, rejectPage: false};
  const host = {nodeOf: () => null, tracker: () => f.tracker, tasks: () => [],
    epoch: () => state.epoch, outlineEnd: () => state.target, keepReading: () => state.shown,
    validPage(page, epoch) {
      const valid = !state.rejectPage && Array.isArray(page?.events) && (!epoch || page.fileEpoch === epoch) &&
        page.sessionRef === data.descriptor.sessionRef && page.scopeRef === data.descriptor.scopeRef;
      validations.push({page, epoch, valid});
      return valid;
    },
    async readPage(request) {
      requests.push({...request});
      assert.ok(script.length, 'the owner asked for an unscripted outline page');
      const next = script.shift();
      if (next instanceof Error) throw next;
      return typeof next === 'function' ? next(request) : next;
    },
    changed(grew) { changes.push(grew); }};
  const page = (events, extra = {}) => ({schemaVersion: 1, backend: archive ? 'history' : 'claude',
    sessionRef: data.descriptor.sessionRef, scopeRef: data.descriptor.scopeRef, fileEpoch: state.epoch,
    events, hasMore: true, rowsAhead: true, ...extra});
  const owner = f.api.createConversationRounds({model, descriptor: () => descriptor, marks: () => marks, host});
  return {...f, data, model, state, script, requests, validations, changes, host, page, owner,
    descriptor: () => descriptor, setDescriptor: value => { descriptor = value; },
    projected(events) { return events.map(event => ownerItem(f, event, descriptor.projection)); }};
}

function ownerItem(f, event, projection) {
  return f.api.toRoundItem({...f.context.opcConversationRow.projectEvent(event, projection), seq: event.seq}, {outline: true});
}

function fields(record) {
  assert.ok(record, 'the current outline record exists');
  for (const key of recordFields) assert.ok(Object.hasOwn(record, key), 'binding outline field: ' + key);
}

test('C6 outline module boundary', () => {
  assert.ok(modulePresent, 'interface absent: conversation-rounds.js; P4.41–P4.43 are unexecuted');
  const f = runtime(), owner = f.api.createConversationRounds();
  for (const key of ['start', 'outline', 'outlineView', 'total', 'due', 'refresh']) {
    assert.equal(typeof owner[key], 'function', 'interface absent: the outline owner method ' + key);
  }
  assert.ok(owner.outlines && typeof owner.outlines.get === 'function');
});

test('P4.41 the outline reports reading, unsupported, failed and completeThrough truthfully', dependent, async t => {
  await t.test('lean coverage is contiguous through the target, with an unchanged no-row view', async () => {
    const f = fixture({residentAt: 30}), held = deferred();
    assert.equal(f.owner.outline(), null);
    assert.equal(f.owner.outlineView(), null);
    f.script.push(() => held.promise, f.page(f.data.events.slice(10, 20)), f.page(f.data.events.slice(20, 30)));
    const reading = f.owner.start();
    await checkpoint();
    const record = f.owner.outline();
    fields(record);
    assert.equal(record.key, f.descriptor().key.join('|'));
    assert.equal(record.state, 'reading');
    assert.equal(record.reading, true);
    assert.equal(record.end, 0);
    assert.equal(record.view, null);
    const requestCount = f.requests.length;
    await f.owner.start();
    assert.equal(f.requests.length, requestCount, 'an already-reading record starts no second walk');
    held.resolve(f.page(f.data.events.slice(0, 10)));
    await reading;
    assert.equal(record.state, 'completeThrough');
    assert.equal(record.completeThrough, 30);
    assert.equal(record.end, 30);
    assert.equal(record.ready, true);
    assert.equal(record.complete, false, 'reaching the resident head is not a terminal page');
    assert.equal(record.reading, false);
    assert.equal(record.tried, true);
    assert.equal(!!record.failed, false);
    assert.equal(record.error == null, true);
    assert.deepEqual(f.requests.map(row => [row.fromSeq, row.fileEpoch, row.lean]),
      [[0, f.state.epoch, true], [10, f.state.epoch, true], [20, f.state.epoch, true]]);
    assert.deepEqual(plain(record.items), plain(f.projected(f.data.events.slice(0, 30))));
    const view = record.view;
    assert.equal(f.owner.outlineView(), view);
    assert.deepEqual(plain(view), plain({epoch: f.state.epoch, end: 30, items: record.items}));
    f.state.target = Infinity;
    f.script.push(f.page([], {rowsAhead: false, hasMore: false}));
    await f.owner.start();
    assert.equal(record.complete, true);
    assert.equal(record.view, view, 'a terminal read that added no row keeps the same view');
    assert.equal(f.changes.at(-1), false);
    f.owner.dispose();
  });

  await t.test('lean 400 exposes unsupported and immediately resumes ordinary pages', async () => {
    const f = fixture({residentAt: 10}), ordinary = deferred();
    f.script.push(Object.assign(new Error('Fixture lean unsupported'), {code: 400}), () => ordinary.promise);
    const reading = f.owner.start();
    await checkpoint();
    const record = f.owner.outline();
    assert.equal(record.state, 'unsupported');
    assert.equal(record.unsupported, true);
    assert.equal(record.reading, true);
    assert.equal(record.end, 0);
    assert.deepEqual(f.requests.map(row => [row.fromSeq, row.lean]), [[0, true], [0, false]]);
    ordinary.resolve(f.page(f.data.events.slice(0, 10)));
    await reading;
    assert.equal(record.state, 'completeThrough');
    assert.equal(record.end, 10);
    assert.equal(!!record.failed, false);
    f.owner.dispose();
  });

  await t.test('failure retains progress, skips background retries and clears on a foreground resume', async () => {
    const f = fixture({residentAt: 20});
    f.script.push(f.page(f.data.events.slice(0, 10)), Object.assign(new Error('Fixture prefix read failed'), {code: 503}));
    await f.owner.start();
    const record = f.owner.outline(), view = record.view;
    assert.equal(record.state, 'failed');
    assert.equal(record.failed, true);
    assert.ok(record.error);
    assert.equal(record.reading, false);
    assert.equal(record.end, 10);
    assert.deepEqual(Array.from(record.items, row => row.seq), Array.from({length: 10}, (_, i) => i));
    const before = f.requests.length;
    await f.owner.start({background: true});
    assert.equal(f.requests.length, before, 'a failed background outline waits for a foreground opportunity');
    assert.equal(record.view, view);
    f.script.push(f.page(f.data.events.slice(10, 20)));
    await f.owner.start();
    assert.equal(f.owner.outline(), record);
    assert.equal(f.requests.at(-1).fromSeq, 10);
    assert.equal(record.state, 'completeThrough');
    assert.equal(!!record.failed, false);
    assert.equal(record.error == null, true);
    assert.equal(record.end, 20);
    assert.notEqual(record.view, view);
    f.owner.dispose();
  });

  await t.test('a gap stops at the missing position and a foreign page joins nothing', async () => {
    const gap = fixture({residentAt: 10});
    gap.script.push(gap.page([gap.data.events[0], gap.data.events[1], gap.data.events[3]]));
    await gap.owner.start();
    const record = gap.owner.outline();
    assert.equal(record.state, 'failed');
    assert.equal(record.end, 2);
    assert.deepEqual(Array.from(record.items, row => row.seq), [0, 1]);
    gap.owner.dispose();
    const foreign = fixture({residentAt: 10});
    foreign.script.push(foreign.page(foreign.data.events.slice(0, 10), {scopeRef: 'another-fixture-scope'}));
    await foreign.owner.start();
    assert.equal(foreign.validations.at(-1).valid, false);
    assert.equal(foreign.owner.outline().state, 'failed');
    assert.equal(foreign.owner.outline().end, 0);
    assert.equal(foreign.owner.outline().items.length, 0);
    foreign.owner.dispose();
  });

  await t.test('a held old-epoch reply cannot change the replacement record', async () => {
    const f = fixture({residentAt: 10}), old = deferred(), current = deferred();
    const oldPage = f.page(f.data.events.slice(0, 10));
    f.script.push(() => old.promise);
    const readingOld = f.owner.start();
    await checkpoint();
    const oldRecord = f.owner.outline();
    f.state.epoch = f.model.run.epoch = 'replacement-epoch';
    f.script.push(() => current.promise);
    const readingCurrent = f.owner.start();
    await checkpoint();
    const record = f.owner.outline(), before = plain(record), changes = f.changes.length;
    assert.notEqual(record, oldRecord);
    old.resolve(oldPage);
    await readingOld;
    assert.equal(f.owner.outline(), record);
    assert.deepEqual(plain(record), before);
    assert.equal(f.changes.length, changes, 'a stale reply does not repaint the current binding');
    current.resolve(f.page(f.data.events.slice(0, 10)));
    await readingCurrent;
    assert.equal(record.state, 'completeThrough');
    assert.equal(record.epoch, 'replacement-epoch');
    f.owner.dispose();
  });

  await t.test('40 short pages have no walk ceiling and History never asks for lean', async () => {
    for (const archive of [null, 'claude']) {
      const f = fixture({residentAt: 40, target: Infinity, archive});
      for (let i = 0; i < 40; i++) f.script.push(f.page([f.data.events[i]],
        {hasMore: i !== 39, rowsAhead: i !== 39}));
      await f.owner.start();
      assert.equal(f.requests.length, 40);
      assert.deepEqual(f.requests.map(row => row.fromSeq), Array.from({length: 40}, (_, i) => i));
      assert.ok(f.requests.every(row => row.lean === !archive));
      assert.equal(f.owner.outline().state, 'completeThrough');
      assert.equal(f.owner.outline().complete, true);
      assert.equal(f.owner.outline().end, 40);
      f.owner.dispose();
    }
  });

  await t.test('no-op starts and the eight-record least-recent outline Map keep their named rules', async () => {
    const f = fixture({residentAt: 0, target: 0});
    const original = f.descriptor();
    f.setDescriptor(null);
    await f.owner.start();
    assert.equal(f.owner.outline(), null);
    f.setDescriptor(original);
    f.state.epoch = null;
    await f.owner.start();
    assert.equal(f.owner.outline(), null);
    f.state.epoch = f.model.run.epoch;
    f.model.replace([]);
    await f.owner.start();
    assert.equal(f.owner.outline(), null);
    f.model.replace(f.data.events);
    const key = i => ['fixture-key-' + i, 'live', 'main'];
    for (let i = 0; i < 8; i++) { f.setDescriptor({...original, key: key(i)}); await f.owner.start(); }
    f.setDescriptor({...original, key: key(0)});
    await f.owner.start();
    f.setDescriptor({...original, key: key(8)});
    await f.owner.start();
    assert.equal(f.owner.outlines.size, 8);
    assert.equal(f.owner.outlines.has(key(0).join('|')), true);
    assert.equal(f.owner.outlines.has(key(1).join('|')), false);
    assert.equal(f.owner.outlines.has(key(8).join('|')), true);
    assert.equal(f.requests.length, 0, 'a reached zero target needs no page');
    f.owner.dispose();
  });
});

test('P4.42 a total is complete only when its outline is', dependent, async () => {
  const values = new Map(), reads = {available: true, gone: () => false, watch() {},
    isRead: key => values.get(key) ?? false};
  const f = fixture({rows: 20, residentAt: 0, target: Infinity, manager: true, marks: reads});
  f.model.replace(f.data.events.slice(0, 10));
  const first = deferred();
  f.script.push(() => first.promise);
  const firstRead = f.owner.start();
  f.owner.rounds();
  await checkpoint();
  assert.deepEqual(plain(f.owner.total()), {key: f.descriptor().key, complete: false, unread: null, reads: true});
  first.resolve(f.page(f.data.events.slice(0, 10), {hasMore: false, rowsAhead: false}));
  await firstRead;
  const initial = f.owner.rounds(), initialTotal = f.owner.total();
  assert.equal(initialTotal.complete, true);
  assert.equal(initialTotal.unread, initial.total);
  assert.ok(initialTotal.unread > 0);
  const key = plain(initialTotal.key);
  f.model.run.bindingRevision++;
  f.model.run.binding = {sessionRef: 'renewed-fixture-handle', title: 'The renamed same Manager'};
  assert.deepEqual(plain(f.owner.total().key), key, 'binding renewal and title are not the coverage key');

  const tail = deferred();
  f.script.push(() => tail.promise);
  f.model.replace(f.data.events, {append: f.data.events.slice(10)});
  const growing = f.owner.start();
  await checkpoint();
  f.owner.rounds();
  assert.equal(f.owner.total().complete, false);
  assert.equal(f.owner.total().unread, initialTotal.unread, 'a growing tail keeps the last complete count');
  tail.reject(Object.assign(new Error('Fixture growing outline failed'), {code: 503}));
  await growing;
  f.owner.rounds();
  assert.equal(f.owner.total().complete, false);
  assert.equal(f.owner.total().unread, initialTotal.unread);

  const marked = f.data.events.find(event => event.seq > 10 && event.kind === 'assistant' && event.star).star.key;
  values.set(marked, true);
  f.script.push(f.page(f.data.events.slice(10), {hasMore: false, rowsAhead: false}));
  await f.owner.start();
  const after = f.owner.rounds(), total = f.owner.total();
  const exact = f.context.opcSeenLatest.unread(f.projected(f.data.events), {reads});
  assert.equal(total.complete, true);
  assert.equal(total.unread, exact, 'activity and marks changed together: compare the full engine count');
  assert.equal(after.total, exact);
  assert.equal(!!f.owner.outline().failed, false);
  assert.equal(f.owner.outline().error == null, true);
  const liveKey = plain(total.key);
  f.setDescriptor({...f.descriptor(), key: [liveKey[0], 'history', liveKey[2]], archive: 'claude',
    projection: {backend: 'claude', history: true}});
  f.owner.rounds();
  assert.notDeepEqual(plain(f.owner.total().key), liveKey);
  assert.equal(f.owner.total().unread, null, 'another projection does not inherit the live retained count');
  assert.equal(f.owner.total().complete, false);
  f.owner.dispose();
});

test('P4.43 a Programs count reads the whole outline at the marks cadence', dependent, async t => {
  await t.test('peek cadence, zero shortcut, uncapped fallback, receipt resume and retained failure', async () => {
    const f = fixture({rows: 60}), peekScript = [], peeks = [];
    const descriptor = f.descriptor();
    const doc = (revision, {since = 0, marked = true, isRead = () => false} = {}) =>
      ({revision, since, marked, isRead});
    const marks = {async peek(key, rev) {
      peeks.push({key, rev});
      assert.ok(peekScript.length, 'the Programs owner asked for an unscripted peek');
      const next = peekScript.shift();
      return typeof next === 'function' ? next() : next;
    }};
    const owner = f.api.createConversationRounds({descriptor: () => descriptor, marks: () => marks,
      host: {readPage: f.host.readPage, validPage: f.host.validPage, changed: f.host.changed}});
    assert.equal(owner.due({sig: 'zero', now: f.now()}), true);
    peekScript.push(doc('1', {since: 100, marked: false}));
    await owner.refresh({sig: 'zero', activity: 50, epoch: f.state.epoch});
    assert.deepEqual(plain(owner.total()), {key: descriptor.key, complete: true, unread: 0, reads: true});
    assert.equal(f.requests.length, 0, 'no activity after since needs no outline');
    assert.deepEqual(peeks[0], {key: descriptor.key[0], rev: null});
    assert.equal(owner.due({sig: 'zero', now: f.now() + 9999}), false);
    assert.equal(owner.due({sig: 'zero', now: f.now() + 10000}), true);
    assert.equal(owner.due({sig: 'moved', now: f.now()}), true);
    const notifications = f.changes.length;
    peekScript.push({unchanged: true, revision: '1'});
    await owner.refresh({sig: 'zero', activity: 50, epoch: f.state.epoch});
    assert.equal(f.requests.length, 0);
    assert.equal(f.changes.length, notifications, 'an unchanged complete count is not republished');
    assert.deepEqual(peeks.at(-1), {key: descriptor.key[0], rev: '1'});

    const initialReads = doc('2'), held = deferred();
    peekScript.push(initialReads);
    f.script.push(Object.assign(new Error('Fixture Programs lean unsupported'), {code: 400}), () => held.promise);
    for (let i = 1; i < 40; i++) f.script.push(f.page([f.data.events[i]],
      {hasMore: i !== 39, rowsAhead: i !== 39}));
    const refreshing = owner.refresh({sig: 'forty', activity: 200, epoch: f.state.epoch});
    await checkpoint();
    assert.equal(owner.due({sig: 'changed during refresh', now: f.now() + 100000}), false);
    held.resolve(f.page([f.data.events[0]]));
    await refreshing;
    assert.equal(f.requests.length, 41, 'one refused lean read, then all 40 ordinary short pages');
    assert.deepEqual(f.requests.map(row => row.fromSeq), [0, ...Array.from({length: 40}, (_, i) => i)]);
    assert.equal(f.requests[0].lean, true);
    assert.ok(f.requests.slice(1).every(row => row.lean === false));
    assert.equal(owner.total().complete, true);
    assert.equal(owner.total().unread, f.context.opcSeenLatest.unread(f.projected(f.data.events.slice(0, 40)), {reads: initialReads}));
    fields(owner.outline());
    assert.equal(owner.outline().end, 40);

    const markedKey = f.data.events[41].star.key;
    const revisedReads = doc('3', {isRead: key => key === markedKey});
    peekScript.push(revisedReads);
    const beforeResume = f.requests.length;
    f.script.push(f.page(f.data.events.slice(40, 50), {hasMore: false, rowsAhead: false}));
    await owner.refresh({sig: 'activity and marks both moved', activity: 300, epoch: f.state.epoch});
    assert.equal(f.requests[beforeResume].fromSeq, 40, 'resume follows the last result receipt, not the newest row');
    const lastCount = f.context.opcSeenLatest.unread(f.projected(f.data.events.slice(0, 50)), {reads: revisedReads});
    assert.equal(owner.total().unread, lastCount, 'the simultaneous activity and revision change uses the real unread engine');

    peekScript.push(doc('4'));
    f.script.push(Object.assign(new Error('Fixture Programs transport failed'), {code: 503}));
    const failureAt = f.now();
    await owner.refresh({sig: 'failed activity', activity: 400, epoch: f.state.epoch});
    assert.equal(owner.total().unread, lastCount);
    assert.equal(owner.due({sig: 'another activity', now: failureAt + 29999}), false);
    assert.equal(owner.due({sig: 'another activity', now: failureAt + 30000}), true);
    f.setNow(failureAt + 30000);
    const retained = plain(owner.outline().items);
    f.state.rejectPage = true;
    peekScript.push(doc('5'));
    f.script.push(f.page(f.data.events.slice(50), {hasMore: false, rowsAhead: false}));
    await owner.refresh({sig: 'foreign page', activity: 500, epoch: f.state.epoch});
    assert.equal(f.validations.at(-1).valid, false);
    assert.equal(owner.outline().state, 'failed');
    assert.deepEqual(plain(owner.outline().items), retained, 'a page rejected by the Programs host joins nothing');
    assert.equal(owner.total().unread, lastCount, 'a rejected projection cannot replace the last complete count');
    owner.dispose();
    f.owner.dispose();
  });

  await t.test('an epoch change mid-read starts afresh on the next opportunity', async () => {
    const f = fixture(), marks = {peek: async () => ({revision: 'epoch-doc', marked: true, since: 0, isRead: () => false})};
    const owner = f.api.createConversationRounds({descriptor: f.descriptor, marks: () => marks,
      host: {readPage: f.host.readPage, validPage: f.host.validPage, changed: f.host.changed}});
    f.script.push(f.page(f.data.events.slice(0, 5)),
      f.page(f.data.events.slice(5, 10), {fileEpoch: 'next-outline-epoch'}));
    await owner.refresh({sig: 'old epoch', activity: 100, epoch: f.state.epoch});
    assert.equal(owner.outline().state, 'failed');
    assert.equal(owner.outline().end, 5);
    f.state.epoch = 'next-outline-epoch';
    f.setNow(f.now() + 30000);
    f.script.push(f.page(f.data.events.slice(0, 10), {hasMore: false, rowsAhead: false}));
    await owner.refresh({sig: 'new epoch', activity: 200, epoch: f.state.epoch});
    assert.equal(f.requests.at(-1).fromSeq, 0);
    assert.equal(owner.outline().epoch, f.state.epoch);
    assert.deepEqual(Array.from(owner.outline().items, row => row.seq), Array.from({length: 10}, (_, i) => i));
    owner.dispose();
    f.owner.dispose();
  });

  await t.test('unsupported and failed peek outcomes are not invented complete counts', async () => {
    for (const mode of ['missing peek', 'missing engine', 'unsupported peek', 'failed peek']) {
      const f = runtime(), descriptor = {key: ['fixture-permanent-key', 'live', 'main'],
        projection: {backend: 'claude', history: false}, archive: null, manager: true};
      const marks = mode === 'missing peek' ? {} : {peek: async () => mode === 'unsupported peek' ? {unsupported: true} : null};
      if (mode === 'missing engine') f.context.opcSeenLatest = {...f.context.opcSeenLatest, unread: undefined};
      const owner = f.api.createConversationRounds({descriptor: () => descriptor, marks: () => marks});
      await owner.refresh({sig: mode, activity: 100, epoch: null});
      assert.equal(owner.total().unread, null, mode);
      assert.equal(owner.total().complete, false, mode);
      assert.equal(owner.due({sig: 'changed', now: f.now() + 29999}), false, mode);
      if (mode === 'failed peek') assert.equal(owner.due({sig: 'changed', now: f.now() + 30000}), true);
      else assert.equal(owner.due({sig: 'changed', now: f.now() + 30000}), false);
      owner.dispose();
    }
  });
});

test('P4.50 a completed outline cannot certify a ledger counted before that outline', dependent, async t => {
  const {createConversationReader} = require('../static/conversation-reader.js');
  const {createConversation} = require('../static/conversation.js');
  const f = runtime(), data = makeScaleFixture({source: 'history', rows: 50, seed: 'P44-parser-boundary'});
  const descriptor = {key: [data.sessionKey, 'history', 'main'],
    projection: {backend: 'claude', history: true}, archive: 'claude', manager: true};
  const reads = {available: true, gone: () => false, watch() {}, isRead: () => false};
  const modelReplies = [], outlineReplies = [], requests = [], ledgerPasses = [];
  const binding = {backend: data.descriptor.backend, source: data.descriptor.source,
    sessionRef: data.descriptor.sessionRef, scopeRef: data.descriptor.scopeRef, fileEpoch: data.epoch};
  const page = (events, more = false) => ({schemaVersion: 1, ...binding, events,
    eventUpdates: [], summaryUpdates: [], hasMore: more, rowsAhead: more,
    nextCursor: more ? 'fixture_next' : null});
  const reader = createConversationReader({includeEnvelope: true, fetch: async url => {
    assert.ok(url === '/fixture/model' || url === '/fixture/outline', 'The parser reads a scripted fixture route.');
    const queue = url === '/fixture/model' ? modelReplies : outlineReplies;
    assert.ok(queue.length, 'The parser has a scripted response for ' + url);
    const response = queue.shift();
    return {status: 200, text: async () => JSON.stringify(response)};
  }});
  const model = createConversation({reader: {read: request => reader.read({...request, url: '/fixture/model'})},
    schedule: async () => {}});
  const owner = f.api.createConversationRounds({model, descriptor: () => descriptor, marks: () => reads,
    host: {nodeOf: () => null, tracker: () => f.tracker, tasks: () => [],
      epoch: () => data.epoch, outlineEnd: () => 40, keepReading: () => true,
      validPage: (value, epoch) => Array.isArray(value?.events) && value.fileEpoch === epoch &&
        value.sessionRef === binding.sessionRef && value.scopeRef === binding.scopeRef,
      async readPage(request) {
        requests.push({...request});
        const result = await reader.read({url: '/fixture/outline', range: {fromSeq: request.fromSeq},
          binding: {...binding, fileEpoch: request.fileEpoch}});
        return result.envelope;
      },
      changed() {}}});
  // Record caller ledger passes without constraining any recount the owner may perform itself.
  const ledger = () => {
    const resident = Array.from(owner.items(), item => item.seq), outline = owner.outlineView();
    const result = owner.rounds();
    ledgerPasses.push({resident, outline, total: result.total});
    return result;
  };
  const projected = events => events.map(event => ownerItem(f, event, descriptor.projection));
  try {
    modelReplies.push(page(data.events.slice(40)));
    await model.open({at: 40, binding, viewId: data.viewId});
    assert.equal(model.snapshot().lastError, null, 'The production C3 model accepted the JSON reader result.');
    const before = ledger().total;
    assert.deepEqual(ledgerPasses[0].resident, Array.from({length: 10}, (_, i) => i + 40),
      'The first caller ledger pass covers only resident positions 40 through 49.');
    assert.equal(ledgerPasses[0].outline, null, 'The resident ledger was counted before an outline existed.');
    assert.equal(before, f.context.opcSeenLatest.unread(projected(data.events.slice(40)), {history: 'claude', reads}));
    assert.equal(before, 6, 'The named resident window contains six unread replies.');

    outlineReplies.push(page(data.events.slice(0, 40), true));
    await owner.start();
    const outline = owner.outline();
    assert.equal(outline.state, 'completeThrough', 'The outline reached its resident-head target.');
    assert.equal(outline.end, 40);
    assert.equal(outline.completeThrough, 40);
    assert.deepEqual(Array.from(owner.outlineView().items, item => item.seq),
      Array.from({length: 40}, (_, i) => i), 'The completed outline covers every position before the resident window.');
    assert.deepEqual(requests.map(request => request.fromSeq), [0]);
    assert.equal(ledgerPasses.length, 1, 'No caller ledger pass occurred between the resident count and outline completion.');
    const exact = f.context.opcSeenLatest.unread(projected(data.events), {history: 'claude', reads});
    assert.equal(exact, 30, 'The real engine counts all 50 covered rows, not just the resident window.');
    const total = plain(owner.total());
    const afterLedger = ledger().total;
    t.diagnostic(JSON.stringify({before, exact, total, end: outline.end, afterLedger}));
    assert.equal(afterLedger, exact, 'The ordinary next ledger pass proves that the joined prefix changes the count.');
    assert.ok(!total.complete || total.unread === exact,
      'A count advertised as complete must include the newly joined prefix, or remain incomplete until the next ledger pass.');
  } finally { owner.dispose(); model.close(); }
});
