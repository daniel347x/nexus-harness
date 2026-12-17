'use strict';

// P31 exercises the actual ledger, not a cached replacement or the future coordinator.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const H = require('./conversation-harness.cjs');
const source = fs.readFileSync(path.join(__dirname, '../static/seen-latest.js'), 'utf8');
const plain = value => JSON.parse(JSON.stringify(value));

function passFixture() {
  let observer;
  const win = {frameElement: null, IntersectionObserver: class {
    constructor(callback) { observer = callback; }
    observe() {}
  }};
  const doc = {hidden: false, defaultView: win};
  const viewport = {ownerDocument: doc, getClientRects: () => [{}],
    getBoundingClientRect: () => ({top: 0, bottom: 200, height: 200})};
  function node(top = 20, rendered = true) {
    const row = {ownerDocument: doc, top, height: 40, rendered, isConnected: true, lastChild: null,
      get offsetHeight() { return this.rendered ? this.height : 0; },
      append(end) { this.lastChild = end; end.parent = this; },
      getClientRects() { return this.rendered ? [this.getBoundingClientRect()] : []; },
      getBoundingClientRect() { return {top: this.top, bottom: this.top + this.height, height: this.height}; }};
    return row;
  }
  doc.createElement = () => ({ownerDocument: doc, parent: null, setAttribute() {},
    get isConnected() { return !!this.parent?.isConnected; },
    getClientRects() { return this.parent?.rendered ? [this.getBoundingClientRect()] : []; },
    getBoundingClientRect() { const r = this.parent.getBoundingClientRect(); return {top: r.bottom - 1, bottom: r.bottom, height: 1}; }});
  const context = {setTimeout, clearTimeout};
  vm.runInNewContext(source, context, {filename: 'seen-latest.js'});
  const tracker = context.opcSeenLatest.create(viewport);
  const data = H.makeScaleFixture({source: 'host-stored', rows: 20, seed: 'u26-rounds-pass'});
  // This is the engine's existing input DTO: native fixture events, not fabricated rounds.
  const items = data.events.map(event => ({...event, calls: event.calls.length, shown: !event.isMeta,
    node: event.kind === 'result' ? null : node(event.seq * 45)}));
  for (const item of items) if (item.node) tracker.track(item.node, {version: item.uuid});
  const values = new Map(), reads = {available: true, gone: () => false,
    status: () => 'ready', isRead: key => values.get(key) ?? false};
  return {tracker, items, data, node, values, reads, doc, viewport,
    deliver: row => observer([{target: row.lastChild, isIntersecting: true}]),
    call: (window = items, extra = {}) => tracker.rounds('u26-pass', window,
      {epoch: data.epoch, end: true, reads, ...extra})};
}

function counted(items) {
  const accesses = [];
  let active = false;
  return {items: items.map((item, index) => new Proxy(item, {
    get(target, property, receiver) {
      if (active) accesses.push({index, operation: 'get', property: String(property)});
      return Reflect.get(target, property, receiver);
    },
    has(target, property) {
      if (active) accesses.push({index, operation: 'has', property: String(property)});
      return Reflect.has(target, property);
    },
    ownKeys(target) {
      if (active) accesses.push({index, operation: 'ownKeys'});
      return Reflect.ownKeys(target);
    },
  })), start() { accesses.length = 0; active = true; },
  stop() { active = false; return accesses.slice(); }};
}

const facts = result => plain({above: result.above, below: result.below, total: result.total,
  first: result.first, streaming: result.streaming, working: result.working, fresh: result.fresh,
  rounds: result.rounds.map(entry => ({id: entry.id, read: entry.read, info: entry.info})),
  live: result.live && {...result.live, node: undefined}});

test('P3.14 a repeated rounds() call with the same window reads no item', async t => {
  for (const mode of ['settled window', 'round under way', 'loaded unread row without layout']) {
    await t.test(mode, () => {
      const f = passFixture();
      let input = f.items;
      if (mode === 'round under way') {
        input = f.items.slice(0, 13);
        Object.assign(input.at(-1), {partial: true, star: null});
        f.tracker.track(input.at(-1).node, {live: true, version: 'grown live partial'});
      }
      if (mode === 'loaded unread row without layout') f.items[1].node.rendered = false;
      const proxy = counted(input), before = facts(f.call(proxy.items));
      assert.ok(before.rounds.length > 1, 'the real fixture has multiple completed rounds');
      if (mode === 'round under way') assert.equal(before.streaming, true);
      if (mode === 'loaded unread row without layout')
        assert.ok(f.call(proxy.items).rounds.some(entry => entry.node === f.items[1].node && entry.read === false));
      proxy.start();
      const after = f.call(proxy.items);
      const accesses = proxy.stop();
      assert.deepEqual(facts(after), before, 'all existing round meanings are preserved');
      assert.deepEqual(accesses, [], 'an exact repeat reads no item property: ' + JSON.stringify(accesses.slice(0, 12)));
    });
  }
});

test('P3.15 a read-state change re-judges rounds without regrouping the window', () => {
  const f = passFixture(), proxy = counted(f.items), before = f.call(proxy.items);
  const selected = before.rounds[1].info.readKey, ids = before.rounds.map(entry => entry.id);
  const previousVersion = before.version, priorTotal = before.total;
  f.values.set(selected, true);
  proxy.start();
  const after = f.call(proxy.items);
  const accesses = proxy.stop();
  assert.equal(after.rounds.find(entry => entry.info.readKey === selected).read, true);
  assert.equal(after.total, priorTotal - 1);
  assert.deepEqual(after.rounds.map(entry => entry.id), ids);
  assert.deepEqual(accesses, [], 'changing one explicit read does not regroup any item');
  assert.ok(Number.isSafeInteger(previousVersion), 'P3.15 interface absent: rounds().version; version body unexecuted');
  assert.equal(after.version, previousVersion + 1);
});

test('P3.16 a History recount with the same outline reads no outline item', async t => {
  for (const history of ['claude', 'opencode']) await t.test(history, () => {
    const f = passFixture(), earlier = counted(f.items.slice(0, 10).map(item => ({...item, node: null})));
    const resident = counted(f.items.slice(10));
    if (history === 'opencode') earlier.items[7].turnEnd = 'completed';
    const outline = {epoch: f.data.epoch, end: f.items.length, items: earlier.items};
    const options = {history, end: false, outline}, before = facts(f.call(resident.items, options));
    earlier.start(); resident.start();
    const after = f.call(resident.items, options), outlineReads = earlier.stop(), itemReads = resident.stop();
    assert.deepEqual(facts(after), before, 'the archive retains the same native membership and keys');
    assert.deepEqual(outlineReads, [], 'a repeated History recount reads no outline item');
    assert.deepEqual(itemReads, [], 'a repeated History recount reads no resident item');
  });
});

test('P3.17 the ledger version changes only when the listed rounds change', () => {
  const f = passFixture(), first = f.call();
  assert.ok(Number.isSafeInteger(first.version),
    'P3.17 interface absent: rounds().version; dependent version assertions are unexecuted');
  const selected = first.rounds[1].info.readKey;
  const originalVersion = first.version, originalAbove = first.above;
  for (const item of f.items) if (item.node) item.node.top -= 1000;
  const moved = f.call();
  assert.equal(moved.version, originalVersion, 'position alone does not change the list version');
  assert.ok(moved.above > originalAbove, 'the positions are still recounted');
  f.values.set(selected, true);
  const marked = f.call();
  assert.equal(marked.version, moved.version + 1);
  const newWindow = f.call(f.items.slice());
  assert.equal(newWindow.version, marked.version + 1, 'a new window is not an exact repeat');
  const lastGood = newWindow.rounds.map(entry => entry.read);
  f.reads.available = false; f.reads.status = () => 'error';
  const warmError = f.call(f.items.slice());
  assert.deepEqual(warmError.rounds.map(entry => entry.read), lastGood, 'a warm marks read error keeps last-good marks');
  f.reads.status = () => 'unavailable';
  const warmFailure = f.call(f.items.slice());
  assert.deepEqual(warmFailure.rounds.map(entry => entry.read), lastGood, 'a warm failed read keeps last-good marks');
  const sameWindow = f.items.slice(), usable = f.call(sameWindow);
  f.reads.gone = () => true;
  const gone = f.call(sameWindow);
  assert.ok(gone.rounds.every(entry => entry.read === null));
  assert.equal(gone.version, usable.version + 1);

  const taskFixture = passFixture(), taskId = 'u26-same-task';
  const task = {run_id: taskId, description: 'Original wake label', task_type: 'local_agent',
    tool_input: {description: 'Fallback label', command: 'fixture command'}};
  taskFixture.items[0] = {...taskFixture.items[0], kind: 'task', runId: taskId, text: '', star: null};
  taskFixture.items[9].receipt = {subtype: 'success', origin: {kind: 'task-notification', runId: taskId}};
  const old = taskFixture.call(taskFixture.items, {tasks: [task]});
  assert.ok(old.rounds.some(entry => entry.info.wake?.label === task.description));
  task.description = 'Updated wake label under the same id';
  const relabeled = taskFixture.call(taskFixture.items, {tasks: [task]});
  assert.equal(relabeled.version, old.version + 1);
  assert.ok(relabeled.rounds.some(entry => entry.info.wake?.label === task.description));
});
