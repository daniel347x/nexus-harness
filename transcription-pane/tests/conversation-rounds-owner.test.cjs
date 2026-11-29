'use strict';

// C6 is exercised over the actual C2 projection and the actual shared tracker.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {makeScaleFixture} = require('./conversation-harness.cjs');
const {projectEvent} = require('../static/conversation-row.js');
const staticPath = name => path.join(__dirname, '../static', name);
const modulePath = staticPath('conversation-rounds.js');
const modulePresent = fs.existsSync(modulePath);
const dependent = {skip: modulePresent ? false : 'unexecuted: the C6 module interface is absent'};

test('C6 owner module boundary', () => {
  assert.ok(modulePresent, 'interface absent: conversation-rounds.js; P4.38–P4.40 are unexecuted');
  const context = {};
  vm.runInNewContext(fs.readFileSync(modulePath, 'utf8'), context, {filename: modulePath});
  assert.deepEqual(Object.keys(context.opcConversationRounds || {}).sort(),
    ['createConversationRounds', 'toRoundItem'], 'the module exposes exactly the two C6 entry points');
  assert.ok(Object.isFrozen(context.opcConversationRounds));
});

function modelFixture(events, {epoch = 'owner-epoch', atEnd = true} = {}) {
  const listeners = new Set();
  const run = {order: [], rowsById: new Map(), epoch, coverage: {atEnd}, bindingRevision: 1};
  const idOf = event => event.rowId || event.recordRef || event.uuid;
  function replace(next) {
    run.order = next.map(idOf);
    run.rowsById = new Map(next.map(event => [idOf(event), {
      seq: event.seq, event, signature: JSON.stringify(event),
    }]));
  }
  replace(events);
  return {run, idOf, replace, subscriptions: 0, disposals: 0,
    snapshot: () => run,
    subscribe(listener) {
      this.subscriptions++;
      listeners.add(listener);
      return () => { this.disposals++; listeners.delete(listener); };
    },
    patch(detail = {}) {
      const patch = {phase: 'rows', prepend: [], append: [], upsert: [], remove: [], paint: [], ...detail};
      for (const listener of listeners) listener(patch);
    }};
}

function expectedItem(event, projection, {node = null, outline = false} = {}) {
  const row = {...projectEvent(event, projection), seq: event.seq}, r = row.round;
  return {seq: row.seq, rowId: row.rowId, uuid: r.uuid, kind: r.kind, time: r.time,
    semanticKind: row.semanticKind, hasProse: row.prose.hasProse === true, text: r.text,
    ...(r.end !== undefined ? {end: r.end} : outline && r.text.length >= 2000 ? {end: null} : {}),
    partial: r.partial, calls: r.calls, receipt: r.receipt, turnEnd: r.turnEnd, runId: r.runId,
    star: r.star, keys: r.keys,
    ...(r.isMeta === true ? {isMeta: true} : {}),
    ...(typeof r.originKind === 'string' ? {originKind: r.originKind} : {}),
    node: r.content && node || null, shown: r.content};
}

function runtime() {
  const context = {setTimeout, clearTimeout};
  vm.runInNewContext(fs.readFileSync(staticPath('conversation-row.js'), 'utf8'), context);
  const actualProjection = context.opcConversationRow.projectEvent;
  const projections = [];
  context.opcConversationRow = {...context.opcConversationRow, projectEvent(...args) {
    projections.push({event: args[0], descriptor: args[1]});
    return actualProjection(...args);
  }};
  vm.runInNewContext(fs.readFileSync(staticPath('seen-latest.js'), 'utf8'), context);
  vm.runInNewContext(fs.readFileSync(modulePath, 'utf8'), context);
  return {context, api: context.opcConversationRounds, projections};
}

function geometry(lib) {
  const labels = new WeakMap();
  const win = {frameElement: null, IntersectionObserver: class { observe() {} }};
  const doc = {hidden: false, defaultView: win};
  const viewport = {ownerDocument: doc, getClientRects: () => [{}],
    getBoundingClientRect: () => ({top: 0, bottom: 200, height: 200})};
  doc.createElement = () => ({ownerDocument: doc, parent: null, setAttribute() {},
    get isConnected() { return !!this.parent?.isConnected; },
    getClientRects() { return this.parent ? [{}] : []; },
    getBoundingClientRect() {
      const r = this.parent.getBoundingClientRect();
      return {top: r.bottom - 1, bottom: r.bottom, height: 1};
    }});
  const tracker = lib.create(viewport);
  const node = (id, top = 10) => {
    const value = {ownerDocument: doc, isConnected: true, lastChild: null, top,
      get offsetHeight() { return 40; },
      append(end) { this.lastChild = end; end.parent = this; },
      getClientRects: () => [{}],
      getBoundingClientRect() { return {top: this.top, bottom: this.top + 40, height: 40}; }};
    labels.set(value, id);
    tracker.track(value, {version: id});
    return value;
  };
  const normalize = value => {
    if (value === null || typeof value !== 'object') return value;
    if (labels.has(value)) return {fixtureNode: labels.get(value)};
    if (Array.isArray(value)) return Array.from(value, normalize);
    return Object.fromEntries(Object.keys(value).map(key => [key, normalize(value[key])]));
  };
  return {tracker, node, normalize};
}

function counter() {
  let active = false;
  const accesses = [], arrays = new WeakMap(), values = new WeakMap();
  const item = value => {
    if (!values.has(value)) values.set(value, new Proxy(value, {
      get(target, property, receiver) {
        if (active) accesses.push({operation: 'get', property: String(property)});
        return Reflect.get(target, property, receiver);
      },
      has(target, property) {
        if (active) accesses.push({operation: 'has', property: String(property)});
        return Reflect.has(target, property);
      },
      ownKeys(target) {
        if (active) accesses.push({operation: 'ownKeys'});
        return Reflect.ownKeys(target);
      },
    }));
    return values.get(value);
  };
  return {wrap(input) {
    if (!arrays.has(input)) arrays.set(input, Array.from(input, item));
    return arrays.get(input);
  }, start() { accesses.length = 0; active = true; },
  stop() { active = false; return accesses.slice(); }};
}

const plain = value => JSON.parse(JSON.stringify(value));
const withoutNode = value => Object.fromEntries(Object.entries(value).filter(([key]) => key !== 'node'));
const descriptorOf = (backend = 'claude', archive = null) => ({
  key: ['claude:cc-owner-fixture', archive ? 'history' : 'live', 'main'],
  projection: {backend, history: !!archive}, archive, manager: true,
});

test("P4.38 the owner's membership is the model's resident rows from facts", dependent, () => {
  const data = makeScaleFixture({source: 'host-stored', rows: 10, seed: 'u26-owner-membership'});
  const f = runtime(), model = modelFixture(data.events), mounted = new Map(), nodeLookups = [];
  let descriptor = descriptorOf();
  const owner = f.api.createConversationRounds({model, descriptor: () => descriptor,
    host: {nodeOf(id) { nodeLookups.push(id); return mounted.get(id) || null; }}});
  assert.ok(Object.isFrozen(owner));
  assert.equal(model.subscriptions, 1);
  assert.equal(f.api.createConversationRounds({descriptor: () => descriptor}).items(), null);
  const first = owner.items();
  assert.equal(f.projections.length, data.events.length, 'each resident signature is projected once');
  assert.deepEqual(Array.from(first, item => item.seq), data.events.map(event => event.seq));
  assert.deepEqual(nodeLookups, [], 'membership does not ask whether a row is mounted');
  for (const [index, event] of data.events.entries()) {
    assert.deepEqual(plain(withoutNode(first[index])), plain(withoutNode(expectedItem(event, descriptor.projection))));
  }
  const displayed = first.find(item => item.kind === 'assistant' && item.hasProse);
  const event = data.events.find(row => row.uuid === displayed.uuid), id = model.idOf(event);
  assert.equal(displayed.node, null, 'the node-less resident is already a member');
  const node = {fixtureArticle: id};
  mounted.set(id, node);
  assert.equal(displayed.node, node, 'the same item reads the host node after it mounts');
  assert.equal(owner.items(), first, 'mounting does not rebuild membership');
  model.patch({phase: 'follow'});
  assert.equal(owner.items(), first, 'a non-membership phase does not rebuild membership');
  const projectedAt = f.projections.length;
  model.patch();
  const afterRows = owner.items();
  assert.notEqual(afterRows, first);
  assert.equal(f.projections.length, projectedAt, 'unchanged signatures reuse projected facts');
  model.patch({phase: 'repaint', paint: [id]});
  const afterRepaint = owner.items();
  assert.notEqual(afterRepaint, afterRows);
  assert.equal(f.projections.length, projectedAt);
  const updated = data.events.map(row => row === event ? {...row, text: 'A changed native reply.', textBytes: 23} : row);
  model.replace(updated);
  model.patch({upsert: [updated[event.seq]]});
  owner.items();
  assert.equal(f.projections.length, projectedAt + 1, 'only the changed signature is projected again');
  descriptor = {...descriptor, projection: {backend: 'opencode', history: false}};
  model.patch();
  owner.items();
  assert.equal(f.projections.length, projectedAt + 1 + updated.length, 'changed projection facts are not reused');
  owner.reset();
  assert.equal(owner.items(), null);
  model.patch({phase: 'follow'});
  assert.equal(owner.items(), null, 'reset lasts until the next membership patch');
  model.patch();
  const resumed = owner.items();
  assert.equal(resumed.length, updated.length);
  model.replace([]);
  model.patch({phase: 'close', remove: updated.map(row => ({rowId: model.idOf(row), reason: 'close'}))});
  const closed = owner.items();
  assert.notEqual(closed, resumed);
  assert.deepEqual(Array.from(closed), []);
  descriptor = null;
  assert.equal(owner.items(), null);
  owner.dispose();
  assert.equal(model.disposals, 1);
});

test('P4.39 the owner watches round reads only in a Manager main path', dependent, () => {
  const f = runtime(), data = makeScaleFixture({source: 'host-stored', rows: 10});
  const model = modelFixture(data.events), watched = [];
  let descriptor = descriptorOf(), store;
  const marks = {available: true, watch: key => watched.push(key), gone: () => false, status: () => 'ready'};
  store = marks;
  const owner = f.api.createConversationRounds({model, descriptor: () => descriptor, marks: () => store});
  const firstKey = data.events.find(event => typeof event.star?.key === 'string').star.key;
  assert.equal(owner.reads(), marks);
  assert.equal(watched.at(-1), firstKey, 'the first stamped item key is watched, not just the last reply');
  marks.available = false;
  marks.status = () => 'unavailable';
  assert.equal(owner.reads(), marks, 'a warm failed read retains the last-good facade');
  marks.gone = () => true;
  assert.equal(owner.reads(), null, 'a confirmed 404 has no read controls');
  marks.gone = () => false;
  descriptor = {...descriptor, manager: false};
  assert.equal(owner.reads(), null);
  assert.equal(watched.at(-1), null, 'the shell supplies main-path Manager eligibility');
  descriptor = {...descriptor, manager: true};
  const noStamps = data.events.map(({star, ...event}) => event);
  model.replace(noStamps);
  model.patch({upsert: noStamps});
  assert.equal(owner.reads(), null);
  assert.equal(watched.at(-1), null);
  store = null;
  assert.equal(owner.reads(), null);
  descriptor = null;
  assert.equal(owner.reads(), null);
  owner.dispose();
});

test("P4.40 the owner's rounds are the shared ledger over its membership", dependent, async t => {
  for (const [backend, archive, atEnd] of [['claude', null, true], ['opencode', null, false],
    ['claude', 'claude', true], ['opencode', 'opencode', true]]) {
    await t.test((archive ? 'History ' : 'live ') + backend, () => {
      const f = runtime(), data = makeScaleFixture({source: backend === 'opencode' ? 'opencode' : 'host-stored', rows: 40});
      const model = modelFixture(data.events, {atEnd}), descriptor = descriptorOf(backend, archive);
      const g = geometry(f.context.opcSeenLatest), counted = counter(), mounted = new Map(), nodeLookups = [];
      for (const event of data.events) if (projectEvent(event, descriptor.projection).round.content) {
        mounted.set(model.idOf(event), g.node(event.uuid, event.seq * 45));
      }
      const reads = {available: true, gone: () => false, watch() {}, isRead: key => key.endsWith('_2')};
      const tasks = [{run_id: 'owner-task', description: 'The retained task label', task_type: 'local_agent'}];
      let lastArgs;
      const tracker = {rounds(key, items, options) {
        lastArgs = {key, items, options};
        return g.tracker.rounds(key, counted.wrap(items), options);
      }};
      const owner = f.api.createConversationRounds({model, descriptor: () => descriptor, marks: () => reads,
        host: {nodeOf(id) { nodeLookups.push(id); return mounted.get(id) || null; },
          tracker: () => tracker, tasks: () => tasks, epoch: () => null}});
      const first = owner.rounds(), firstFacts = g.normalize(first);
      assert.equal(lastArgs.key, descriptor.key.join('|'));
      assert.equal(lastArgs.items, owner.items());
      assert.equal(lastArgs.options.epoch, model.run.epoch);
      assert.equal(lastArgs.options.end, atEnd && !archive);
      assert.equal(lastArgs.options.history, archive);
      assert.equal(lastArgs.options.tasks, tasks);
      assert.equal(lastArgs.options.reads, reads);
      assert.equal(lastArgs.options.outline, null);
      const direct = g.tracker.rounds('control|' + descriptor.key.join('|'), owner.items(), lastArgs.options);
      assert.deepEqual(g.normalize(direct), firstFacts, 'the owner returns the actual shared ledger');
      const projectedAt = f.projections.length;
      nodeLookups.length = 0;
      counted.start();
      const repeated = owner.rounds();
      const accesses = counted.stop();
      assert.deepEqual(accesses, [], 'the real engine reads no item property on an exact repeat');
      assert.equal(f.projections.length, projectedAt, 'the owner projects no resident again');
      assert.deepEqual(nodeLookups, [], 'the owner does not resolve mounted nodes on an exact repeat');
      assert.deepEqual(g.normalize(repeated), firstFacts);
      owner.reset();
      assert.equal(owner.rounds(), null);
      owner.dispose();
    });
  }
});
