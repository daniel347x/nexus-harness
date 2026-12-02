'use strict';

// The boundary under test is the shipped coordinator. Model patches, outline
// transport and the in-memory Library are fixture inputs, not a second owner.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {makeReader} = require('./conversation-harness.cjs');
const A = 'claude:cc-11111111-2222-4333-8444-555555555555';
const B = 'opencode:ses_u27_other0001';
const asset = name => path.join(__dirname, '../static', name);
const plain = value => JSON.parse(JSON.stringify(value));
const key = (name, session = A) => 'item:' + session + '@' + name;
const deferred = () => {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return {promise, resolve, reject};
};
const checkpoint = () => new Promise(resolve => setImmediate(resolve));
async function settle(n = 8) { for (let i = 0; i < n; i++) await checkpoint(); }

function clockAndDocument() {
  let now = 0, sequence = 0;
  const timers = new Map(), timerCalls = [];
  const clock = {
    setTimeout(fn, ms) { const id = ++sequence; timers.set(id, {fn, at: now + ms}); timerCalls.push(ms); return id; },
    clearTimeout(id) { timers.delete(id); },
    setInterval() { return ++sequence; }, clearInterval() {},
    tick(ms) {
      const end = now + ms;
      for (;;) {
        const next = [...timers].filter(([, value]) => value.at <= end).sort((a, b) => a[1].at - b[1].at)[0];
        if (!next) break;
        now = next[1].at; timers.delete(next[0]); next[1].fn();
      }
      now = end;
    },
    timers, timerCalls, now: () => now,
  };
  class Node {
    constructor(tag) { this.tagName = tag.toUpperCase(); this.children = []; this.events = {}; this.attributes = {}; this.parentNode = null; this.textContent = ''; }
    get isConnected() { return this === doc.body || !!this.parentNode?.isConnected; }
    setAttribute(name, value) { this.attributes[name] = String(value); }
    append(...nodes) { for (const node of nodes) { node.remove(); node.parentNode = this; this.children.push(node); } }
    after(node) { const parent = this.parentNode; node.remove(); node.parentNode = parent; parent.children.splice(parent.children.indexOf(this) + 1, 0, node); }
    remove() { if (this.parentNode) { this.parentNode.children.splice(this.parentNode.children.indexOf(this), 1); this.parentNode = null; } }
    addEventListener(type, fn) { (this.events[type] ||= []).push(fn); }
    click() { for (const fn of this.events.click || []) fn({preventDefault() {}, stopPropagation() {}}); }
  }
  const doc = {hidden: false, visibilityState: 'visible', addEventListener() {}, createElement: tag => new Node(tag)};
  doc.body = new Node('body');
  doc.button = new Node('button'); doc.body.append(doc.button);
  doc.row = () => doc.body.children.find(node => node.className === 'rounds-undo-row') || null;
  return {clock, doc};
}

function rows(names, {start = 0, session = A, times = {}} = {}) {
  const result = [];
  for (let index = 0; index < names.length; index++) {
    const name = names[index], time = Object.hasOwn(times, name) ? times[name] : 100 + index;
    const add = (kind, id, text, extra = {}) => result.push({seq: start + result.length, uuid: id, recordRef: id,
      kind, text, time, calls: [], partial: false, status: 'stored', scope: 'main', ...extra});
    add('user', 'you-' + name, 'Question about ' + name, {star: {key: key('you-' + name, session), ref: 'ref-you-' + name}});
    add('assistant', name, 'Reply for ' + name, {star: {key: key(name, session), ref: 'ref-' + name}});
    add('result', 'end-' + name, '', {receipt: {subtype: 'success', is_error: false}});
  }
  return result;
}

function modelFor(initial, epoch) {
  const listeners = new Set(), run = {order: [], rowsById: new Map(), epoch, coverage: {atEnd: true}, bindingRevision: 1};
  const model = {snapshot: () => run, subscribe(fn) { listeners.add(fn); return () => listeners.delete(fn); },
    replace(events, nextEpoch = run.epoch) {
      run.epoch = nextEpoch; run.order = events.map(event => event.recordRef);
      run.rowsById = new Map(events.map(event => [event.recordRef, {seq: event.seq, event, signature: JSON.stringify(event)}]));
      for (const fn of listeners) fn({phase: 'rows', upsert: events, append: [], prepend: [], remove: []});
    }};
  model.replace(initial);
  return model;
}

async function fixture({known = ['latest'], older = [], times = {}, explicit = {}, context = {}, realOffer = false} = {}) {
  const platform = clockAndDocument(), reader = makeReader({fixtures: [], origin: 'http://u27.fixture'});
  reader.marks.set('round-reads:' + A, {revision: 1,
    entries: Object.fromEntries(Object.entries(explicit).map(([name, read]) => [key(name), {read, at: 1}]))});
  const ctx = {URLSearchParams, AbortController, console, document: platform.doc,
    fetch: reader.actor('desktop', 'u27').fetch, ...platform.clock,
    Date: class extends Date { static now() { return platform.clock.now(); } }, ...context};
  for (const name of ['marks.js', 'conversation-row.js', 'seen-latest.js', 'conversation-rounds.js'])
    vm.runInNewContext(fs.readFileSync(asset(name), 'utf8'), ctx, {filename: name});
  const doc = {hidden: false, defaultView: {IntersectionObserver: class { observe() {} }}};
  const tracker = ctx.opcSeenLatest.create({ownerDocument: doc, getClientRects: () => [{}],
    getBoundingClientRect: () => ({top: 0, bottom: 200, height: 200})});
  const prefix = [{seq: 0, uuid: 'opening', recordRef: 'opening', kind: 'system', text: '', time: 1, calls: []},
    ...rows(older, {start: 1, times})];
  const resident = rows(known, {start: prefix.length, times});
  const state = {epoch: 'u27-epoch', prefix, target: prefix.length, descriptor: {key: [A, 'live', 'main'],
    projection: {backend: 'claude', history: false}, archive: null, manager: true}};
  const model = modelFor(resident, state.epoch), actualReads = ctx.opcMarks.kind('round-reads');
  const calls = [], undos = [], outlineReads = [], offers = [], messages = [], notices = [];
  const reads = new Proxy(actualReads, {get(target, name) {
    if (name === 'setMany') return changes => {
      const record = {session: target.session(), changes: {...changes}, keys: Object.keys(changes)};
      calls.push(record); record.promise = target.setMany(changes);
      record.promise.then(receipt => { record.receipt = receipt; });
      return record.promise;
    };
    if (name === 'undo') return receipt => {
      const record = {receipt}; undos.push(record); record.promise = target.undo(receipt); return record.promise;
    };
    return target[name];
  }});
  let owner;
  const host = {tracker: () => tracker, nodeOf: () => null, tasks: () => [], epoch: () => state.epoch,
    outlineEnd: () => state.target, keepReading: () => true,
    validPage: (page, epoch) => page?.fileEpoch === epoch && Array.isArray(page.events),
    readPage(request) { const gate = deferred(); outlineReads.push({request: {...request}, gate}); return gate.promise; },
    changed(grew) { notices.push(grew); owner?.rounds(); },
    offerUndo(button, options) {
      offers.push({button, options}); messages.push({text: options.text, settled: options.settled});
      if (realOffer) return ctx.opcSeenLatest.offerUndo(platform.doc, button, options);
      return {say(text, options = {}) { messages.push({text, settled: options.settled}); }, close() {}};
    }};
  owner = ctx.opcConversationRounds.createConversationRounds({model, descriptor: () => state.descriptor, marks: () => reads, host});
  owner.rounds(); await settle(); owner.rounds();
  const page = (events, request = outlineReads.at(-1)?.request) => ({schemaVersion: 1, backend: 'claude',
    sessionRef: 'fixture-session', scopeRef: 'fixture-main', fileEpoch: request?.fileEpoch ?? state.epoch,
    events, hasMore: true, rowsAhead: true});
  const f = {ctx, reader, model, reads, actualReads, owner, host, state, calls, undos, outlineReads, offers, messages, notices,
    ...platform, key, rows, resident, page, pump: () => owner.rounds(),
    command() {
      assert.equal(typeof owner.markAllRead, 'function', 'interface absent: coordinator markAllRead (P3)');
      return owner.markAllRead({button: platform.doc.button});
    },
    holdAck(id) { reader.plan({id, lane: 'ack', path: '/api/marks/round-reads', hold: true}); },
    release(id, override) { reader.release(id, override); },
    async outline(events = state.prefix, index = outlineReads.length - 1) {
      assert.ok(outlineReads[index], 'The real coordinator started its outline read.');
      outlineReads[index].gate.resolve(page(events, outlineReads[index].request)); await settle(); owner.rounds();
    },
    async failOutline() { outlineReads.at(-1).gate.reject(Object.assign(new Error('Fixture outline failed'), {code: 503})); await settle(); owner.rounds(); },
    values(session = A) { return reader.marks.get('round-reads:' + session)?.entries || {}; },
    async switchToB() {
      state.descriptor = {key: [B, 'live', 'main'], projection: {backend: 'opencode', history: false}, archive: null, manager: true};
      model.replace(rows(['B-reply'], {start: 1, session: B}), state.epoch);
      owner.rounds(); await settle(); owner.rounds();
    },
    async close() {
      state.descriptor = null; owner.dispose();
      for (const {gate, request} of outlineReads) gate.resolve(page([], request));
      for (const id of [...reader.pending.keys()]) reader.release(id);
      await settle();
    }};
  return f;
}

module.exports = {fixture, rows, modelFor, clockAndDocument, deferred, settle, checkpoint, plain, key, A, B};

// The same named file supplies the fixture to P4/P6/P7 without registering its
// own tests a second time when imported. A direct Node test run executes all.
if (require.main === module) {
  const check = (name, body) => test(name, {timeout: 10000}, async () => {
    const f = await fixture(body.options); try { await body(f); } finally { await f.close(); }
  });

  check('U27 P3 fixture uses the actual ledger and a held outline', async f => {
    assert.equal(f.owner.rounds().rounds.length, 1);
    assert.equal(f.owner.rounds().rounds[0].info.readKey, key('latest'));
    assert.equal(f.owner.rounds().rounds[0].read, false);
    assert.equal(f.owner.outline().state, 'reading');
    await f.outline(); assert.equal(f.owner.outline().state, 'completeThrough');
  });
  check('U27 P3 absent command prerequisites write nothing', async f => {
    assert.equal(typeof f.owner.markAllRead, 'function', 'interface absent: coordinator markAllRead (P3)');
    const empty = f.ctx.opcConversationRounds.createConversationRounds();
    assert.equal(empty.markAllRead(), null); assert.equal(f.calls.length, 0);
    const noLedger = f.ctx.opcConversationRounds.createConversationRounds({model: f.model,
      descriptor: () => f.state.descriptor, marks: () => f.reads, host: {tracker: () => null}});
    assert.equal(noLedger.markAllRead(), null); noLedger.dispose();
  });
  test('U27 P3 the witness contains only the tap session key and boundary key and time', {timeout: 10000}, async () => {
    const f = await fixture({known: ['older-unread', 'latest-read'], explicit: {'latest-read': true},
      times: {'older-unread': 199, 'latest-read': 200}});
    try {
      const op = f.command();
      assert.deepEqual(plain(op.witness), {sessionKey: A, boundaryReadKey: key('latest-read'), boundaryReadTime: 200});
      assert.deepEqual(Object.keys(op.witness).sort(), ['boundaryReadKey', 'boundaryReadTime', 'sessionKey']);
      assert.deepEqual(f.calls[0].keys, [key('older-unread')], 'The read boundary is not submitted again.');
      await f.outline(); await op.done;
    } finally { await f.close(); }
  });
  test('U27 P3 all 4001 known keys enter three setter calls in the tap turn', {timeout: 10000}, async () => {
    const f = await fixture({known: Array.from({length: 4001}, (_, i) => 'known-' + i)});
    try {
      f.holdAck('known-first'); const op = f.command();
      assert.deepEqual(f.calls.map(call => call.keys.length), [2000, 2000, 1]);
      assert.equal(new Set(f.calls.flatMap(call => call.keys)).size, 4001);
      assert.equal(op.sent.size, 4001); assert.equal(f.owner.outline().state, 'reading');
      await settle(); f.release('known-first'); await f.outline(); await op.done;
      assert.equal(op.marked, 4001);
    } finally { await f.close(); }
  });
  test('U27 P3 older discoveries join the same operation in serial batches', {timeout: 10000}, async () => {
    const older = Array.from({length: 2001}, (_, i) => 'older-' + i), f = await fixture({older});
    try {
      const op = f.command(), id = op.id; await settle();
      f.holdAck('discovery-first'); await f.outline();
      assert.equal(f.calls.length, 2); assert.equal(f.calls[1].keys.length, 2000);
      assert.equal(op.id, id); f.release('discovery-first'); await settle(); f.pump(); await settle();
      await op.done;
      assert.deepEqual(f.calls.map(call => call.keys.length), [1, 2000, 1]);
      assert.equal(new Set(f.calls.flatMap(call => call.keys)).size, 2002);
    } finally { await f.close(); }
  });
  check('U27 P3 a later completed round stays unread', async f => {
    const op = f.command();
    const later = rows(['after-tap'], {start: f.resident.at(-1).seq + 1, times: {'after-tap': 100}});
    f.model.replace([...f.resident, ...later]); f.pump();
    await f.outline(); await op.done;
    assert.ok(f.calls.every(call => !call.keys.includes(key('after-tap'))));
    assert.equal(f.reads.isRead(key('after-tap'), 100), false);
  });
  test('U27 P3 a removed boundary uses reply time including equality', {timeout: 10000}, async () => {
    const f = await fixture({times: {latest: 200}});
    try {
      const op = f.command(); await settle();
      const replacement = rows(['earlier', 'equal', 'later', 'unknown'], {start: 1,
        times: {earlier: 199, equal: 200, later: 201, unknown: null}});
      f.model.replace(replacement);
      // This closes the same real outline without reintroducing its removed boundary.
      await f.outline();
      await op.done;
      const sent = new Set(f.calls.flatMap(call => call.keys));
      assert.ok(sent.has(key('earlier')) && sent.has(key('equal')));
      assert.ok(!sent.has(key('later')) && !sent.has(key('unknown')));
    } finally { await f.close(); }
  });
  test('U27 P3 a removed null-time boundary ends without more discovery', {timeout: 10000}, async () => {
    const f = await fixture({times: {latest: null}, explicit: {latest: false}});
    try {
      const op = f.command(); await settle();
      f.model.replace(rows(['unknown-neighbour'], {start: 1}));
      f.pump(); await f.outline(); const result = await op.done;
      assert.equal(result.status, 'stopped'); assert.equal(result.reason, 'boundary');
      assert.equal(f.calls.length, 1);
    } finally { await f.close(); }
  });
  check('U27 P3 epoch renewal preserves read-key discovery identity', async f => {
    const op = f.command(), witness = plain(op.witness);
    f.state.epoch = 'u27-renewed';
    f.state.prefix = [{seq: 0, uuid: 'new-opening', recordRef: 'new-opening', kind: 'system', text: '', calls: []},
      ...rows(['renewed-older'], {start: 1})];
    f.state.target = f.state.prefix.length;
    f.model.replace(rows(['latest'], {start: f.state.target}), f.state.epoch); f.pump();
    await f.outline(); await op.done;
    assert.deepEqual(plain(op.witness), witness);
    assert.ok(f.calls.some(call => call.keys.includes(key('renewed-older'))));
    assert.equal(op.reason, null);
  });
  check('U27 P3 leaving stops discovery but issued chunks finish for A', async f => {
    f.holdAck('known-before-leaving'); const op = f.command(); await settle();
    await f.switchToB();
    assert.equal(op.status, 'stopped'); assert.equal(op.reason, 'left');
    let resolved = false; op.done.then(() => { resolved = true; }); await settle(); assert.equal(resolved, false);
    f.release('known-before-leaving'); const result = await op.done;
    assert.equal(result.marked, 1); assert.equal(f.calls.length, 1);
    assert.equal(f.calls[0].session, A);
    assert.equal(f.values(B)[key('B-reply', B)], undefined);
  });
  check('U27 P3 outline failure ends with the confirmed count', async f => {
    const op = f.command(); await settle(); await f.failOutline();
    assert.deepEqual(plain(await op.done), {marked: 1, status: 'stopped', reason: 'outline'});
    assert.equal(op.uncertain, false);
  });
  check('U27 P3 rejected keys are not retried and give a truthful ending', async f => {
    f.reader.plan({lane: 'ack', path: '/api/marks/round-reads', status: 400,
      reply: {schemaVersion: 1, status: 'not-saved', error: 'Fixture rejected this setter'}});
    const op = f.command(); await settle(); await f.outline();
    const result = await op.done;
    assert.equal(op.marked, 0); assert.equal(op.rejected, 1);
    assert.equal(result.status, 'stopped'); assert.equal(result.reason, 'rejected');
    assert.equal(f.calls.length, 1); assert.equal(f.values()[key('latest')], undefined);
  });
  test('U27 P3 discovery continues after a rejected known chunk', {timeout: 10000}, async () => {
    const f = await fixture({older: ['eligible-older']});
    try {
      f.reader.plan({lane: 'ack', path: '/api/marks/round-reads', status: 400,
        reply: {schemaVersion: 1, status: 'not-saved', error: 'Fixture rejected the known setter'}});
      const op = f.command(); await settle(); await f.outline(); const result = await op.done;
      assert.equal(op.marked, 1); assert.equal(op.rejected, 1);
      assert.equal(result.status, 'stopped'); assert.equal(result.reason, 'rejected');
      assert.deepEqual(f.calls.map(call => call.keys), [[key('latest')], [key('eligible-older')]]);
      assert.equal(f.values()[key('eligible-older')]?.read, true);
      assert.equal(Object.hasOwn(f.values(), key('latest')), false);
    } finally { await f.close(); }
  });
  check('U27 P3 a repeated tap returns the running operation without another setter', async f => {
    f.holdAck('repeat'); const op = f.command();
    assert.equal(f.command(), op); assert.equal(f.calls.length, 1);
    await settle(); f.release('repeat'); await f.outline(); await op.done;
  });
  check('U27 P3 the command has no confirmation timer or outline wait', async f => {
    f.ctx.confirm = () => assert.fail('The coordinator must not ask a confirmation.');
    const before = f.clock.timerCalls.length, op = f.command();
    assert.equal(f.calls.length, 1); assert.equal(f.owner.outline().state, 'reading');
    f.clock.tick(1000000); assert.equal(op.status, 'running');
    assert.equal(f.clock.timerCalls.length, before, 'No coordinator expiry timer was installed.');
    await f.outline(); await op.done;
  });
}
