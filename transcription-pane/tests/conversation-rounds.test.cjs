'use strict';

// P1 uses the real tracker. This trace records operation order, not browser layouts.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
// conversation-selection.js: not executed here (source-text assertions only)
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(
  process.env.SEEN_LATEST_TEST_SOURCE || path.join(__dirname, '../static/seen-latest.js'), 'utf8');

const write = (target, action) => ['write', target, action];
const read = (target, action) => ['read', target, action];
const shownReads = [read('viewport', 'getClientRects'), read('frame', 'getClientRects')];
const endReads = [read('end-1', 'getClientRects'), read('end-1', 'getBoundingClientRect'),
  read('viewport', 'getBoundingClientRect')];
const sampleHeight = read('row', 'offsetHeight');
const appendEnd = (row, n = 1) => write(row, `append end-${n}`);

function attachmentWrites(row, n = 1) {
  const end = `end-${n}`;
  return [write('document', `createElement i ${end}`), write(end, 'className seen-end'),
    write(end, 'setAttribute aria-hidden true'), appendEnd(row, n), write(end, 'observe')];
}

function trackerFixture({hidden = false, intersectionObserver = true} = {}) {
  const log = [], observations = [], elements = new WeakMap(), stores = new Set();
  let endCount = 0, notifyCount = 0, deliver;

  // Forward real WeakMap operations. Look up the known row and sentinel, not map allocation order.
  class ObservedWeakMap extends WeakMap {
    set(key, value) {
      stores.add(this);
      return super.set(key, value);
    }
  }
  const valuesFor = key => [...stores].filter(map => map.has(key)).map(map => map.get(key));
  const recordFor = node => valuesFor(node).find(value => value && Object.hasOwn(value, 'end'));
  const win = {};
  const doc = {
    defaultView: win, hidden,
    createElement(tag) {
      const name = `end-${++endCount}`;
      log.push(write('document', `createElement ${tag} ${name}`));
      return element(name, {tag, connected: false});
    },
  };
  function detach(node) {
    const data = elements.get(node);
    if (data.parent) {
      const siblings = elements.get(data.parent).children;
      siblings.splice(siblings.indexOf(node), 1);
    }
    data.parent = null;
    data.connected = false;
  }
  function adopt(parent, child) {
    detach(child);
    elements.get(child).parent = parent;
    elements.get(parent).children.push(child);
  }
  function element(name, {tag = 'div', top = 20, height = 120, connected = true} = {}) {
    const data = {name, top, height, connected, rendered: true, parent: null, children: []};
    const attrs = new Map();
    let className = '';
    const rendered = () => node.isConnected && data.rendered && (!data.parent || elements.get(data.parent).rendered);
    const rect = () => {
      const parent = tag === 'i' && data.parent ? elements.get(data.parent) : null;
      const top = parent ? parent.top + parent.height - 1 : data.top;
      const height = parent ? 1 : data.height;
      return {top, bottom: top + height, left: 0, right: 300, height, width: 300};
    };
    const node = {
      ownerDocument: doc, tagName: tag.toUpperCase(),
      get lastChild() { return data.children.at(-1) ?? null; },
      get isConnected() { return data.parent ? data.parent.isConnected : data.connected; },
      get className() { return className; },
      set className(value) { log.push(write(name, `className ${value}`)); className = value; },
      setAttribute(key, value) { log.push(write(name, `setAttribute ${key} ${value}`)); attrs.set(key, String(value)); },
      getAttribute(key) { return attrs.get(key) ?? null; },
      append(child) { log.push(write(name, `append ${elements.get(child).name}`)); adopt(node, child); },
      replaceChildren(...children) {
        log.push(write(name, 'replaceChildren'));
        for (const child of [...data.children]) detach(child);
        for (const child of children) adopt(node, child);
      },
      remove() { log.push(write(name, 'remove')); detach(node); },
      getClientRects() { log.push(read(name, 'getClientRects')); return rendered() ? [rect()] : []; },
      getBoundingClientRect() { log.push(read(name, 'getBoundingClientRect')); return rect(); },
    };
    for (const [prop, field] of Object.entries({
      offsetHeight: 'height', offsetWidth: 'width', offsetTop: 'top', offsetLeft: 'left',
      clientHeight: 'height', clientWidth: 'width', clientTop: 'left', clientLeft: 'left',
      scrollHeight: 'height', scrollWidth: 'width', scrollTop: 'left', scrollLeft: 'left',
    })) {
      Object.defineProperty(node, prop, {get() {
        log.push(read(name, prop));
        return rendered() ? rect()[field] : 0;
      }});
    }
    elements.set(node, data);
    return node;
  }

  win.frameElement = element('frame');
  if (intersectionObserver) win.IntersectionObserver = class {
    constructor(callback) { deliver = (target, isIntersecting) => callback([{target, isIntersecting}]); }
    observe(end) {
      log.push(write(elements.get(end).name, 'observe'));
      const owner = elements.get(end).parent;
      observations.push({end, owner, owned: !!owner && valuesFor(end).includes(owner) && recordFor(owner)?.end === end});
    }
  };
  const viewport = element('viewport', {top: 0, height: 200});
  const ctx = {setTimeout, clearTimeout, WeakMap: ObservedWeakMap};
  vm.runInNewContext(source, ctx);
  const lib = ctx.opcSeenLatest;
  const tracker = lib.create(viewport, {onChange: () => { notifyCount++; log.push(['notify', 'tracker', 'onChange']); }});

  return {
    tracker, lib, doc, frame: win.frameElement, observations, recordFor,
    get notifications() { return notifyCount; },
    row: (name = 'row', opts) => element(name, opts),
    extra: () => element('extra', {connected: false}),
    place: (node, bounds) => Object.assign(elements.get(node), bounds),
    takeLog: () => log.splice(0),
    deliver: (end, intersects = true) => deliver(end, intersects),
  };
}

function assertRecord(f, row, expected) {
  const record = f.recordFor(row);
  assert.ok(record, 'the tracked node owns a sentinel record');
  assert.equal(record.end, row.lastChild, 'the same sentinel is last');
  for (const [field, value] of Object.entries(expected)) assert.equal(record[field], value, field);
}

function assertNoUnseen(f, row) {
  assert.equal(f.tracker.isSeen(row), false, 'attachment alone does not mark the node seen');
  const {count, final} = f.tracker.tally();
  assert.deepEqual({count, final}, {count: 0, final: 0}, 'no unsampled arrival cue');
  assert.deepEqual(f.takeLog(), [], 'querying an unsampled tracker needs no geometry');
}

function assertOnlyDisplayReads(f) {
  const log = f.takeLog();
  assert.ok(log.every(([kind, target, operation]) =>
    kind === 'read' && (target === 'viewport' || target === 'frame') && operation === 'getClientRects'),
    `only viewport/frame display checks may run: ${JSON.stringify(log)}`);
}

const firstPaths = [
  {name: 'historical', live: false, top: 240, hidden: false, seen: true, height: 120, viewed: false, reads: [sampleHeight]},
  {name: 'live in view', live: true, top: 20, hidden: false, seen: true, height: 120, viewed: true,
    reads: [...shownReads, ...endReads, sampleHeight]},
  {name: 'live offscreen', live: true, top: 240, hidden: false, seen: false, height: 0, viewed: false,
    reads: [...shownReads, ...endReads]},
  {name: 'live when the page is hidden', live: true, top: 20, hidden: true, seen: false, height: 0, viewed: false, reads: []},
];

function checkFirstSamples(preattach) {
  for (const {name, live, top, hidden, seen, height, viewed, reads} of firstPaths) {
    const f = trackerFixture({hidden}), row = f.row('row', {top});
    if (preattach) {
      f.tracker.attach(row);
      assert.deepEqual(f.takeLog(), attachmentWrites('row'), name);
    }
    assert.equal(f.tracker.track(row, {live, version: 's1'}), !seen, name);
    assert.deepEqual(f.takeLog(), preattach ? reads : [...attachmentWrites('row'), ...reads], name);
    assert.equal(f.tracker.isSeen(row), seen, name);
    assertRecord(f, row, {version: 's1', height, viewed, ...(preattach ? {sampled: true} : {})});
    assert.equal(f.observations.length, 1, name);
  }
}

test('P1.1 attach writes one sentinel without sampling', () => {
  const f = trackerFixture(), row = f.row();
  row.append(f.extra());
  f.takeLog();
  assert.equal(f.tracker.attach(row), undefined);
  assert.deepEqual(f.takeLog(), attachmentWrites('row'));
  const end = row.lastChild;
  assert.equal(end.tagName, 'I');
  assert.equal(end.className, 'seen-end');
  assert.equal(end.getAttribute('aria-hidden'), 'true');
  assert.deepEqual(f.observations, [{end, owner: row, owned: true}]);
  assertRecord(f, row, {version: null, height: 0, viewed: false, sampled: false});
  assertNoUnseen(f, row);
  assert.equal(f.notifications, 0);
});

test('P1.2 attach repairs only the same displaced or detached sentinel', () => {
  for (const state of ['unsampled', 'seen', 'unseen']) {
    const f = trackerFixture(), row = f.row('row', {top: state === 'unseen' ? 240 : 20});
    f.tracker.attach(row);
    if (state !== 'unsampled') f.tracker.track(row, {live: true, version: 's1'});
    const end = row.lastChild;
    const before = {...f.recordFor(row)};
    f.takeLog();
    for (const [setup, expected] of [
      [() => {}, []],
      [() => row.append(f.extra()), [appendEnd('row')]],
      [() => row.replaceChildren(f.extra()), [appendEnd('row')]],
    ]) {
      setup();
      f.takeLog();
      assert.equal(f.tracker.attach(row), undefined);
      assert.deepEqual(f.takeLog(), expected);
      assert.equal(row.lastChild, end);
      assert.deepEqual({...f.recordFor(row)}, before);
      assert.equal(f.tracker.isSeen(row), state === 'seen');
      assert.equal(f.tracker.below(), state === 'unseen' ? 1 : 0);
      assert.deepEqual(f.observations, [{end, owner: row, owned: true}]);
    }
    assert.equal(f.notifications, 0);
  }
});

test('P1.3 first track samples an attached node in all three paths', () => checkFirstSamples(true));

test('P1.4 single-call track preserves first and repaint operation order', () => {
  checkFirstSamples(false);
  const f = trackerFixture(), row = f.row();
  f.tracker.track(row, {live: true, version: 's1'});
  const end = row.lastChild;
  row.append(f.extra());
  f.takeLog();
  assert.equal(f.tracker.track(row, {live: true, version: 's1'}), false);
  assert.deepEqual(f.takeLog(), [appendEnd('row')], 'reattach even on an equal version');
  assert.equal(row.lastChild, end);
  assertRecord(f, row, {version: 's1', height: 120, viewed: true});
  row.replaceChildren(f.extra());
  f.place(row, {height: 160});
  f.takeLog();
  assert.equal(f.tracker.track(row, {version: 's2'}), false);
  assert.deepEqual(f.takeLog(), [appendEnd('row'), sampleHeight], 'reattach before a changed version samples');
  assert.equal(row.lastChild, end);
  assertRecord(f, row, {version: 's2', height: 160, viewed: true});
  assert.equal(f.tracker.isSeen(row), true);
  assert.deepEqual(f.observations, [{end, owner: row, owned: true}]);
  assert.equal(f.notifications, 0);
});

test('P1.5 control: single-call repaint compares versions by equality', () => {
  const f = trackerFixture(), row = f.row();
  f.tracker.track(row, {version: 's1'});
  f.takeLog();
  f.place(row, {height: 160});
  assert.equal(f.tracker.track(row, {live: true, version: 's1'}), false);
  assert.deepEqual(f.takeLog(), []);
  assertRecord(f, row, {version: 's1', height: 120, viewed: false});
  for (const [version, height] of [['s2', 160], ['s0', 90]]) {
    f.place(row, {height});
    assert.equal(f.tracker.track(row, {version}), false);
    assert.deepEqual(f.takeLog(), [sampleHeight]);
    assertRecord(f, row, {version, height, viewed: false});
    assert.equal(f.tracker.isSeen(row), true);
  }
});

test('P1.5 sampled state is independent of version equality', () => {
  const f = trackerFixture(), row = f.row();
  f.tracker.attach(row);
  assertNoUnseenAfterAttach(f, row);
  assert.equal(f.tracker.track(row), false);
  assert.deepEqual(f.takeLog(), [sampleHeight], 'the default empty version still samples once');
  assertRecord(f, row, {version: '', height: 120, viewed: false, sampled: true});
  assert.equal(f.tracker.isSeen(row), true);
  assert.equal(f.tracker.track(row), false);
  assert.deepEqual(f.takeLog(), [], 'now the empty version is already sampled');
});

function assertNoUnseenAfterAttach(f, row) {
  assert.deepEqual(f.takeLog(), attachmentWrites('row'));
  assertNoUnseen(f, row);
}

function checkGrowth(preattach) {
  const f = trackerFixture(), row = f.row();
  if (preattach) f.tracker.attach(row);
  assert.equal(f.tracker.track(row, {live: true, version: 's1'}), false);
  f.takeLog();
  const track = (version, live = true) => f.tracker.track(row, {live, version});
  f.place(row, {height: 130});
  assert.equal(track('s2'), false, 'growing live prose is already in view');
  assert.deepEqual(f.takeLog(), [sampleHeight, ...shownReads, ...endReads, sampleHeight]);
  assertRecord(f, row, {version: 's2', height: 130, viewed: true});
  f.place(row, {top: 240, height: 131});
  assert.equal(track('s3'), false, 'the existing one-pixel growth guard');
  assert.deepEqual(f.takeLog(), [sampleHeight, sampleHeight]);
  assert.equal(f.tracker.isSeen(row), true);
  assertRecord(f, row, {version: 's3', height: 131, viewed: true});
  f.place(row, {height: 150});
  assert.equal(track('s4', false), false, 'a non-live repaint is not an arrival');
  assert.deepEqual(f.takeLog(), [sampleHeight]);
  assert.equal(f.tracker.isSeen(row), true);
  assertRecord(f, row, {version: 's4', height: 150, viewed: true});
  f.place(row, {height: 152});
  assert.equal(track('s5'), true, 'live growth below the displayed viewport becomes unseen');
  assert.deepEqual(f.takeLog(), [sampleHeight, ...shownReads, ...endReads]);
  assert.equal(f.tracker.isSeen(row), false);
  assertRecord(f, row, {version: 's5', height: 150, viewed: false});
  assert.equal(f.tracker.below(), 1);
  f.takeLog();
  f.place(row, {height: 200});
  assert.equal(track('s6'), false, 'a new version of an unseen row is not a new arrival');
  assert.deepEqual(f.takeLog(), []);
  assert.equal(f.tracker.isSeen(row), false);
  assertRecord(f, row, {version: 's6', height: 150, viewed: false});
  assert.equal(f.notifications, 0);
}

test('P1.6 control: single-call growth preserves seen and unseen repaint decisions', () => checkGrowth(false));

test('P1.6 offscreen live growth can become unseen but a historical repaint cannot', () => checkGrowth(true));

function checkUnseenObserver(f, row) {
  f.place(row, {top: 240});
  assert.equal(f.tracker.track(row, {live: true, version: 's1'}), true);
  const end = row.lastChild;
  assert.equal(f.tracker.below(), 1);
  f.takeLog();

  f.deliver(end);
  assert.deepEqual(f.takeLog(), [...shownReads, ...endReads], 'an old intersecting entry is checked against current geometry');
  assert.equal(f.tracker.isSeen(row), false);
  assert.equal(f.notifications, 0);

  f.place(row, {top: 20, height: 130});
  f.place(f.frame, {rendered: false});
  f.deliver(end);
  assertOnlyDisplayReads(f);
  assert.equal(f.tracker.isSeen(row), false, 'the hidden frame cannot mark this row seen');
  assertRecord(f, row, {version: 's1', height: 0, viewed: false});
  assert.equal(f.notifications, 0);

  f.place(f.frame, {rendered: true});
  f.deliver(end, false);
  assertOnlyDisplayReads(f);
  assert.equal(f.tracker.isSeen(row), false);
  f.deliver(end);
  assert.deepEqual(f.takeLog(), [...shownReads, ...endReads, sampleHeight, ['notify', 'tracker', 'onChange']]);
  assert.equal(f.tracker.isSeen(row), true);
  assertRecord(f, row, {version: 's1', height: 130, viewed: true});
  f.deliver(end);
  assertOnlyDisplayReads(f);
  assert.equal(f.notifications, 1, 'a subsequent entry does not notify again');
}

test('P1.7 control: single-call observer waits for the actual displayed row end', () => {
  const f = trackerFixture(), row = f.row();
  checkUnseenObserver(f, row);
});

test('P1.7 observer distinguishes attachment from the first sample', () => {
  const f = trackerFixture(), row = f.row();
  f.tracker.attach(row);
  assertNoUnseenAfterAttach(f, row);
  const end = row.lastChild;
  f.deliver(end);
  assertOnlyDisplayReads(f);
  assertNoUnseen(f, row);
  assert.equal(f.notifications, 0);
  checkUnseenObserver(f, row);
  row.replaceChildren(f.extra());
  f.takeLog();
  f.tracker.attach(row);
  assert.deepEqual(f.takeLog(), [appendEnd('row')]);
  assert.deepEqual(f.observations, [{end, owner: row, owned: true}]);
});

function roundPosition(f, node) {
  // Drive the existing ledger with real fixture wire data and C2 facts, solely to observe the row's position.
  const {makeScaleFixture} = require('./conversation-harness.cjs');
  const {projectEvent} = require('../static/conversation-row.js');
  const event = makeScaleFixture({source: 'host-stored', rows: 2}).events[1];
  const {rowId, semanticKind, prose, round} = projectEvent(event, {backend: 'claude', history: false});
  const {rounds, above, below, total} = f.tracker.rounds('tracker-fixture', [
    {...round, seq: event.seq, rowId, semanticKind, hasProse: prose.hasProse, node, shown: round.content},
  ], {epoch: 'fixture-epoch', reads: {available: true, isRead: key => {
    assert.equal(key, event.star.key);
    return false;
  }}});
  assert.equal(rounds.length, 1, 'reach the position query for an unread entry');
  assert.equal(rounds[0].node, node, 'the ledger has the same rendered node');
  assert.equal(rounds[0].info.readKey, event.star.key);
  return {above, below, total};
}

test('P1.8 control: the ledger distinguishes untracked and sampled node positions', () => {
  const f = trackerFixture(), row = f.row();
  assert.deepEqual(roundPosition(f, row), {above: 0, below: 1, total: 1});
  f.tracker.track(row);
  f.takeLog();
  assert.deepEqual(roundPosition(f, row), {above: 0, below: 0, total: 1});
  assert.ok(f.takeLog().some(([kind, name]) => kind === 'read' && name === 'end-1'), 'sampled position reads the sentinel');
});

test('P1.8 detach and quiet leave unsampled nodes untracked', () => {
  const f = trackerFixture(), row = f.row();
  const untracked = roundPosition(f, row);
  f.takeLog();
  f.tracker.attach(row);
  const end = row.lastChild;
  assertNoUnseenAfterAttach(f, row);
  assert.deepEqual(roundPosition(f, row), untracked, 'an unsampled sentinel does not decide round position');
  assert.ok(f.takeLog().every(([kind, name]) => kind !== 'read' || name !== 'end-1'),
    'rounds does not read geometry from the unsampled sentinel');
  f.tracker.quiet();
  assertNoUnseen(f, row);
  row.remove();
  f.takeLog();
  f.deliver(end);
  assertOnlyDisplayReads(f);
  f.tracker.quiet();
  assertNoUnseen(f, row);
  assert.equal(f.notifications, 0);

  const replacement = f.row(); // Same logical fixture row, a different node lifetime.
  f.tracker.attach(replacement);
  assert.deepEqual(f.takeLog(), attachmentWrites('row', 2));
  assert.notEqual(replacement.lastChild, end);
  assertNoUnseen(f, replacement);
  assert.equal(f.tracker.track(replacement, {version: 's1'}), false);
  assert.deepEqual(f.takeLog(), [sampleHeight]);
  assertRecord(f, replacement, {version: 's1', height: 120, viewed: false, sampled: true});
  assert.equal(f.tracker.isSeen(replacement), true);
  assert.equal(f.tracker.isSeen(row), false);
  assert.equal(f.observations.length, 2);
});

test('P1.9 control: without IntersectionObserver the single-call tracker is inert', () => {
  const f = trackerFixture({intersectionObserver: false}), row = f.row();
  assert.equal(f.tracker.enabled, false);
  assert.equal(f.tracker, f.lib.create(null));
  assert.equal(f.tracker.track(row, {live: true}), false);
  assert.deepEqual(f.takeLog(), []);
});

test('P1.9 inert tracker exposes a no-op attach', () => {
  const f = trackerFixture({intersectionObserver: false}), row = f.row();
  assert.equal(f.tracker.attach(row), undefined);
  assert.deepEqual(f.takeLog(), []);
  const {tracker} = trackerFixture();
  assert.equal(tracker.enabled, true);
  assert.ok(Object.isFrozen(tracker));
  for (const name of ['attach', 'track', 'quiet', 'isSeen', 'below', 'tally', 'rounds', 'noted']) {
    assert.equal(typeof tracker[name], 'function', name);
  }
});

const batchNames = ['row A', 'row B', 'row C'];

test('P1.10 control: direct track interleaves each sentinel write group and sample', () => {
  const f = trackerFixture(), rows = batchNames.map(name => f.row(name));
  for (const row of rows) assert.equal(f.tracker.track(row), false);
  assert.deepEqual(f.takeLog(), batchNames.flatMap((name, i) => [
    ...attachmentWrites(name, i + 1), read(name, 'offsetHeight'),
  ]));
});

test('P1.10 attach all then sample all removes per-row write-read alternation', () => {
  const f = trackerFixture(), rows = batchNames.map(name => f.row(name));
  for (const row of rows) f.tracker.attach(row);
  for (const row of rows) assert.equal(f.tracker.track(row), false);
  assert.deepEqual(f.takeLog(), [
    ...batchNames.flatMap((name, i) => attachmentWrites(name, i + 1)),
    ...batchNames.map(name => read(name, 'offsetHeight')),
  ]);
});

test('P3.6 tally examines unseen ends without visiting the seen population', () => {
  const f = trackerFixture();
  for (let i = 0; i < 12; i++) f.tracker.track(f.row(`seen-${i}`));
  const rows = ['below', 'hidden', 'removed', 'now in view'].map(name => f.row(name, {top: 240}));
  for (const row of rows) assert.equal(f.tracker.track(row, {live: true}), true);
  f.place(rows[1], {rendered: false});
  rows[2].remove();
  f.place(rows[3], {top: 10});
  f.takeLog();
  const {count, final} = f.tracker.tally();
  assert.deepEqual({count, final}, {count: 1, final: 0});
  const ops = f.takeLog();
  assert.ok(ops.some(([, target, method]) => target === 'end-13' && method === 'getBoundingClientRect'));
  assert.ok(ops.some(([, target, method]) => target === 'now in view' && method === 'offsetHeight'));
  const seen = new Set(Array.from({length: 12}, (_, i) => [`seen-${i}`, `end-${i + 1}`]).flat());
  assert.deepEqual(ops.filter(([, target]) => seen.has(target)), []);
  assert.equal(f.tracker.isSeen(rows[3]), true);
  assert.equal(f.notifications, 0);
});

const staticPath = name => path.join(__dirname, '../static', name);
const staticSource = name => fs.readFileSync(staticPath(name), 'utf8');

function roundsModule() {
  const file = staticPath('conversation-rounds.js');
  assert.ok(fs.existsSync(file), 'module absent: conversation-rounds.js');
  return require(file);
}

test('P4.1 the rounds module exports the two C6 entry points', () => {
  const {createConversationRounds, toRoundItem} = roundsModule();
  assert.equal(typeof createConversationRounds, 'function');
  assert.equal(typeof toRoundItem, 'function');
});

// Pin the moved decision bodies, not all occurrences of their names. Legacy controls,
// styling and the unmigrated phone do not become a second Rounds feeder.
function namedBody(text, name) {
  const definition = new RegExp(`^([ \\t]*)(?:async )?function ${name}\\(`, 'm');
  const arrow = new RegExp(`^([ \\t]*)const ${name}[ \\t]*=`, 'm');
  const at = definition.exec(text) || arrow.exec(text);
  if (!at) return '';
  const start = at.index + at[0].length;
  const lineEnd = text.indexOf('\n', start);
  const sameLine = text.slice(start, lineEnd);
  if (/}\s*;?\s*$/.test(sameLine) && /\{/.test(sameLine)) return sameLine;
  const end = new RegExp(`^${at[1]}};?[ \\t]*$`, 'm').exec(text.slice(lineEnd + 1));
  return end ? text.slice(start, lineEnd + 1 + end.index) : sameLine;
}

function noOldDecision(text, names) {
  for (const name of names) assert.doesNotMatch(namedBody(text, name),
    /\b(?:while|for)\s*\(|\bset(?:Interval|Timeout)\s*\(|\bstate\.outlines\b|\bstate\.unread\b|\bseen\(\)\.rounds\b|\.watch\(|\.items\.push\(/,
    `${name} may adapt an owner call, not keep the old decision body`);
}

test('P4.2 desktop Rounds delegates without an independent feeder', () => {
  const text = staticSource('sessions.js');
  noOldDecision(text, ['historyRounds', 'historyOutline', 'outlineSettled', 'roundItem', 'roundReads']);
  assert.doesNotMatch(namedBody(text, 'classify'), /\bstate\.roundItems\s*=\s*order\.map/, 'classification is not a membership feeder');
  assert.doesNotMatch(namedBody(text, 'latestBadge'), /outlineSettled\(\)\s*\?\s*conversationKey\(\)/, 'a settled outline is not a complete total');
  assert.match(namedBody(text, 'latestBadge'), /\.complete\b[^;\n]*\?\s*conversationKey\(\)/, 'the pill reaches Programs only from a complete total');
});

test('P4.3 both Programs shells use the same membership owner', () => {
  noOldDecision(staticSource('sessions.js'), ['unreadOf', 'unreadRead', 'unreadOutline']);
});

test('P4.4 membership and controls do not depend on node visibility or final styling', () => {
  const viewer = staticSource('sessions.js'), engine = staticSource('seen-latest.js');
  // The existing tracker's cosmetic tally is not a read eligibility decision.
  for (const caller of ['roundReads', 'paintRead', 'latestBadge']) {
    assert.doesNotMatch(namedBody(viewer, caller), /turn-final/, `${caller} does not decide eligibility by CSS`);
  }
  assert.doesNotMatch(namedBody(engine, 'judge'), /row\s*=>\s*row\.node\s*\|\|\s*row\.shown/);
  assert.ok(!/\bstar:\s*facts\.final\?\.star/.test(engine), 'controls follow the represented item');
});

test('P4.5 both production viewer loaders load Rounds before the consumer', () => {
  for (const page of ['sessions.html', 'm-programs.html']) {
    const tags = [...staticSource(page).matchAll(/<script\b[^>]*\bsrc="([^"]+)"/g)].map(m => path.basename(m[1]));
    const rounds = tags.indexOf('conversation-rounds.js');
    assert.equal(tags.filter(name => name === 'conversation-rounds.js').length, 1, `${page}: exact new loader`);
    assert.ok(rounds > tags.indexOf('conversation.js') && rounds < tags.indexOf('sessions.js'), page);
    for (const input of ['conversation-row.js', 'seen-latest.js', 'marks.js']) {
      assert.ok(tags.indexOf(input) >= 0 && tags.indexOf(input) < rounds, `${page}: ${input} is ready first`);
    }
  }
});

const {projectEvent} = require('../static/conversation-row.js');
const {makeScaleFixture} = require('./conversation-harness.cjs');
const host = {backend: 'claude', history: false};
const projected = (event, descriptor = host) => ({...projectEvent(event, descriptor), seq: event.seq});
const roundFacts = ({round, seq, rowId, semanticKind, prose}) => ({...round, seq, rowId, semanticKind, hasProse: prose.hasProse, shown: round.content});
const vmLedger = (f, rows, extra = {}) =>
  f.tracker.rounds('c2-rounds-fixture', rows, {epoch: 'c2-epoch', reads: {available: true, isRead: () => false}, ...extra});

// Wire witnesses paired with the real stamp_row, stamp_refs, make_row_record and
// lean_page case in test_lean_rows.py. The lean input below states the granted
// two-field addition; it is not a claim that the pinned producer supplies it.
function producerPairs() {
  const text = ' '.repeat(2000) + 'Genuine reply in the middle.' + ' '.repeat(600);
  const ref = 'r1.WyJjbGF1ZGUiLFsic2Vzcy0xIiwic2NvcGUtMSJdLDQxXQ';
  const star = {key: 'item:claude:cc-11111111-1111-4111-8111-111111111111@msg_01', ref};
  const call = {id: 'toolu_01', block: 1, name: 'Bash', star: {key: 'item:claude:cc-11111111-1111-4111-8111-111111111111@msg_01/toolu_01', ref}};
  const kept = {seq: 41, uuid: 'u41', recordRef: 'r41', kind: 'assistant', scope: 'main', status: 'stored',
    time: 1760000041, partial: false, textBytes: Buffer.byteLength(text), star, semanticKind: 'assistant',
    prose: {availability: 'stored', hasProse: true}};
  const full = {...kept, rowId: kept.uuid, aliases: ['fixture-native-alias'], originKind: 'assistant',
    text, calls: [{...call, status: 'stored', callRef: 'cr41'}]};
  const lean = {...kept, text: ' '.repeat(2000), textEnd: ' '.repeat(600), calls: [call]};
  const unavailable = {status: 'response-limit', prose: {availability: 'unavailable', hasProse: true}, text: null};
  // limit_row removes bodies, not the native stamp. lean_event keeps text:null,
  // bytes, and the admitted calls; no fabricated textEnd on an unavailable body.
  const limited = {...full, ...unavailable};
  const limitedLean = {...kept, ...unavailable, calls: [call]};
  return {full, lean, limited, limitedLean, star, call};
}

function proseOnlyPages(kinds) {
  const inputs = makeScaleFixture({source: 'host-stored', rows: 10}).events;
  const events = [inputs[0], inputs[1], inputs[9]].map((event, seq) => {
    const text = kinds.includes(event.kind)
      ? ' '.repeat(2000) + (event.kind === 'user' ? 'Dan asks the actual question here.' : 'The genuine answer is in the middle.') + ' '.repeat(600)
      : event.text;
    return {...event, seq, text, textBytes: Buffer.byteLength(text), calls: [], thinking: []};
  });
  const script = [
    'import json, sys',
    'from conversation_rows import make_row_record',
    'from lean_rows import lean_page',
    'page = json.load(sys.stdin)',
    'for row in page["events"]: row.update(make_row_record(row))',
    'print(json.dumps({"full": page, "lean": lean_page(page)}))',
  ].join('\n');
  const run = require('node:child_process').spawnSync('python3', ['-B', '-c', script], {
    cwd: path.resolve(__dirname, '..'), input: JSON.stringify({events}), encoding: 'utf8', timeout: 10000,
    env: {...process.env, PYTHONDONTWRITEBYTECODE: '1'},
  });
  assert.equal(run.status, 0, run.stderr || String(run.error || 'The producer process failed.'));
  return JSON.parse(run.stdout);
}

test('P4.7 resident outline and Programs inputs yield the same stamped round facts', () => {
  const {toRoundItem} = roundsModule(), {full, lean, star, call} = producerPairs();
  const f = trackerFixture(), node = f.row();
  f.tracker.track(node);
  const mounted = toRoundItem(projected(full), {node, outline: false});
  const nodeLess = toRoundItem(projected(full), {outline: false});
  const outline = toRoundItem(projected(lean), {outline: true});
  assert.equal(mounted.node, node);
  assert.equal(nodeLess.node ?? null, null);
  assert.equal(outline.node ?? null, null);
  const facts = item => Object.fromEntries(['seq', 'rowId', 'time', 'semanticKind', 'hasProse', 'text', 'end',
    'partial', 'calls', 'receipt', 'runId', 'turnEnd', 'star', 'keys', 'shown'].map(field => [field, item[field]]));
  assert.deepEqual(facts(mounted), facts(nodeLess));
  assert.deepEqual(facts(outline), facts(nodeLess));
  f.place(node, {rendered: false});
  assert.deepEqual(facts(toRoundItem(projected(full), {node, outline: false})), facts(mounted));
  assert.deepEqual(outline.keys, [star.key, call.star.key]);
  assert.deepEqual(outline.star, star);
  assert.equal(outline.hasProse, true);
  for (const item of [mounted, nodeLess, outline]) {
    const result = vmLedger(f, [item]);
    assert.equal(result.total, 1);
    assert.deepEqual([...f.lib.readReplies(result).keys()], [star.key]);
  }
});

test('P4.13 C2 role and prose facts decide split you and wake without preview blanking', () => {
  const {full} = producerPairs(), f = trackerFixture();
  const inputs = makeScaleFixture({source: 'host-stored', rows: 5}).events;
  const prompt = roundFacts(projected({...inputs[0], seq: 0, kind: 'user', isMeta: true, star: undefined}));
  const details = roundFacts(projected({...inputs[1], seq: 1, kind: 'assistant', isMeta: true, star: undefined}));
  const carrier = roundFacts(projected({...inputs[4], seq: 2}));
  const genuine = roundFacts(projected({...full, seq: 3, text: 'Genuine reply beside a call.'}));
  const check = items => {
    const result = vmLedger(f, items);
    assert.equal(result.rounds.length, 1);
    assert.equal(result.rounds[0].info.readKey, full.star.key);
    assert.equal(result.rounds[0].info.you.length, 0);
    assert.notEqual(result.rounds[0].info.wake?.kind, 'you');
  };
  check([prompt, details, carrier, genuine]);
  check([{...prompt, text: 'Recorded user detail'}, {...details, text: 'Recorded assistant detail'},
    {...carrier, text: 'Recorded tool detail'}, genuine]);
});

test('P4.13 a typed outline does not mistake a blank preview for no prose', () => {
  const {toRoundItem} = roundsModule(), {full, lean} = producerPairs();
  const f = trackerFixture();
  const proseOnly = proseOnlyPages(['user', 'assistant']);
  for (const [row, outline] of [[full, false], [lean, true]]) {
    const item = toRoundItem(projected(row), {outline});
    assert.equal(item.hasProse, true);
    assert.equal(vmLedger(f, [item]).rounds[0].info.readKey, full.star.key);
    const page = outline ? proseOnly.lean : proseOnly.full;
    const items = page.events.map(event => toRoundItem(projected(event), {outline}));
    const info = vmLedger(trackerFixture(), items).rounds[0].info;
    assert.equal(info.readKey, proseOnly.full.events[1].star.key);
    assert.equal(info.you.length, 1);
    assert.deepEqual(info.you[0].star, proseOnly.full.events[0].star);
  }
});

test('P4.16 MN9 limit rows retain boundary identity and represented key', () => {
  const {toRoundItem} = roundsModule(), {limited, limitedLean, star, call} = producerPairs();
  const f = trackerFixture();
  for (const [row, outline] of [[limited, false], [limitedLean, true]]) {
    const facts = projected(row);
    assert.deepEqual(facts.prose, {availability: 'unavailable', hasProse: true, source: null, bytes: row.textBytes});
    const item = toRoundItem(facts, {outline});
    assert.equal(item.rowId, limited.rowId);
    assert.equal(item.seq, limited.seq);
    assert.equal(item.hasProse, true);
    assert.equal(item.text || '', '', 'no made-up body text');
    assert.deepEqual(item.keys, [star.key, call.star.key]);
    assert.deepEqual([...f.lib.readReplies(vmLedger(f, [item])).keys()], [star.key]);
  }
});

test('P4.22 short pages beyond the old Programs walk ceiling retain every round', () => {
  // Behavioural reach is recorded separately in the actual Programs fixture.
  assert.ok(!/\bUNREAD_PAGES\b/.test(staticSource('sessions.js')), 'the old Programs feeder ceiling is reachable at the base');
});

test('P4.48 a stamped prose-only reply keeps its read key and star after a blank lean preview', t => {
  const pair = proseOnlyPages(['assistant']);
  const [fullRows, leanRows] = [pair.full, pair.lean].map(page => page.events.map(event => roundFacts(projected(event))));
  assert.equal(leanRows[1].hasProse, true);
  assert.equal(leanRows[1].shown, false);
  assert.equal(leanRows[1].text.trim(), '');
  const runs = [fullRows, leanRows].map(rows => {
    const f = trackerFixture(), result = vmLedger(f, rows);
    return {result, readKeys: [...f.lib.readReplies(result).keys()],
      unread: f.lib.unread(rows, {reads: {available: true, isRead: () => false}})};
  });
  t.diagnostic(JSON.stringify(runs.map(({result, readKeys, unread}) => ({
    total: result.total, readKey: result.rounds[0]?.info.readKey, star: result.rounds[0]?.info.star, readKeys, unread,
  }))));
  for (const [form, run] of [['full', runs[0]], ['lean', runs[1]]]) {
    assert.equal(run.result.total, 1, `${form}: the stamped reply remains unread`);
    assert.equal(run.result.rounds[0].info.readKey, pair.full.events[1].star.key, `${form}: the reply keeps its read key`);
    assert.deepEqual(run.result.rounds[0].info.star, pair.full.events[1].star, `${form}: the reply keeps its star`);
    assert.deepEqual(run.readKeys, [pair.full.events[1].star.key], `${form}: readReplies keeps the same key`);
    assert.equal(run.unread, 1, `${form}: Programs counts the same unread reply`);
  }
});

test('P4.49 a stamped prose-only prompt keeps its own controls after a blank lean preview', t => {
  const pair = proseOnlyPages(['user']);
  const [fullRows, leanRows] = [pair.full, pair.lean].map(page => page.events.map(event => roundFacts(projected(event))));
  assert.equal(leanRows[0].hasProse, true);
  assert.equal(leanRows[0].shown, false);
  assert.equal(leanRows[0].text.trim(), '');
  const results = [fullRows, leanRows].map(rows => vmLedger(trackerFixture(), rows));
  t.diagnostic(JSON.stringify(results.map(result => ({you: result.rounds[0]?.info.you}))));
  for (const [form, result] of [['full', results[0]], ['lean', results[1]]]) {
    const info = result.rounds[0].info;
    assert.equal(info.you.length, 1, `${form}: the stamped prompt keeps its own item`);
    assert.equal(info.you[0].uuid, pair.full.events[0].uuid, `${form}: it is the same prompt`);
    assert.deepEqual(info.you[0].star, pair.full.events[0].star, `${form}: the prompt keeps its star and note target`);
  }
});

// Read the shipped adapters verbatim: this row must go red before P45 supplies its host interface.
function p451Function(text, name) {
  const at = new RegExp(`^([ \\t]*)function ${name}\\(`, 'm').exec(text);
  assert.ok(at, `interface absent: sessions.js must provide ${name}() for the outline completion notification (P45).`);
  const tail = text.slice(at.index + at[0].length);
  const end = new RegExp(`^${at[1]}}[ \\t]*$`, 'm').exec(tail);
  assert.ok(end, `The shipped ${name} function has a complete body.`);
  return text.slice(at.index, at.index + at[0].length + end.index + end[0].length);
}

function p451Deferred() {
  let resolve;
  const promise = new Promise(yes => { resolve = yes; });
  return {promise, resolve};
}

// U27 replaces the old opening gate with a repaint signature. These fixtures
// evaluate the declaration shipped on the tested tree, never a copied rule.
function shippedOutlineRepaintDeclaration(text) {
  const declarations = text.split('\n').filter(line => /^\s*const outline(?:Settled|Key)\s*=/.test(line));
  assert.equal(declarations.length, 1, 'The shipped outline repaint declaration is present exactly once.');
  return declarations[0];
}

async function p451Fixture(hostSource, badgeSource) {
  const {createConversationReader} = require('../static/conversation-reader.js');
  const {createConversation} = require('../static/conversation.js');
  const plain = value => JSON.parse(JSON.stringify(value));
  const context = vm.createContext({});
  for (const name of ['conversation-row.js', 'seen-latest.js', 'conversation-rounds.js']) {
    vm.runInContext(staticSource(name), context, {filename: name});
  }
  const data = makeScaleFixture({source: 'host-stored', rows: 50, seed: 'P44-parser-boundary'});
  const descriptor = {key: [data.sessionKey, 'live', 'main'],
    projection: {backend: 'claude', history: false}, archive: null, manager: true};
  const binding = {backend: data.descriptor.backend, source: data.descriptor.source,
    sessionRef: data.descriptor.sessionRef, scopeRef: data.descriptor.scopeRef, fileEpoch: data.epoch};
  const page = (events, more = false) => ({schemaVersion: 1, ...binding, events,
    eventUpdates: [], summaryUpdates: [], hasMore: more, rowsAhead: more,
    nextCursor: more ? 'fixture_next' : null});
  const modelReplies = [], script = [], requests = [], notices = [], ledgerCalls = [], publications = [], trace = [];
  const reader = createConversationReader({includeEnvelope: true, fetch: async url => {
    const queue = url === '/fixture/model' ? modelReplies : script;
    assert.ok(queue.length, 'The JSON reader has a scripted response for ' + url);
    let response = queue.shift();
    if (typeof response === 'function') response = await response();
    return {status: response?.httpStatus ?? 200, text: async () => JSON.stringify(response)};
  }});
  const model = createConversation({reader: {read: request => reader.read({...request, url: '/fixture/model'})},
    schedule: async () => {}});
  const doc = {hidden: false, defaultView: {frameElement: null, IntersectionObserver: class { observe() {} }}};
  const viewport = {ownerDocument: doc, scrollTop: 0, scrollHeight: 1000, clientHeight: 200, clientWidth: 600,
    getClientRects: () => [{}], getBoundingClientRect: () => ({top: 0, bottom: 200, height: 200})};
  const realTracker = context.opcSeenLatest.create(viewport);
  const tracker = {rounds(key, items, options) {
    trace.push('ledger');
    ledgerCalls.push({items, view: options.outline, epoch: options.epoch});
    return realTracker.rounds(key, items, options);
  }};
  const reads = {available: true, gone: () => false, watch() {}, isRead: () => false};
  const state = {session: {key: data.sessionKey, sessionRef: binding.sessionRef},
    scope: {label: 'main', scopeRef: binding.scopeRef}, epoch: data.epoch, liveState: {},
    readsRev: 0, cueRev: 0, next: 'fixture_next', roundsShown: null, pillUnread: null, order: [], rows: new Map()};
  let aims = 0, paints = 0;
  Object.assign(context, {state, doc, view: {frameElement: null}, views: new Map(), seen: () => tracker,
    snapshot: () => model.snapshot(), historyRounds: () => context.roundsOwner.rounds(),
    samePass: (a, b) => Array.isArray(a) && Array.isArray(b) && a.length === b.length && a.every((value, i) => value === b[i]),
    archived: () => false, isOpenCode: () => false, conversationKey: () => data.sessionKey,
    $: id => id === 'history-viewport' ? viewport : null, paintReads() {}, roundsHost() {},
    inventory() { trace.push('inventory'); publications.push(plain(state.pillUnread)); },
    aimRounds() { aims++; }, paintRoundsPanel() { paints++; }});
  vm.runInContext(shippedOutlineRepaintDeclaration(staticSource('sessions.js')) + '\n' + hostSource + '\n' + badgeSource +
    '\nglobalThis.p451Host = roundsHostFacts(); globalThis.p451Badge = latestBadge;', context,
    {filename: 'sessions.js shipped Rounds adapters'});
  const firstNotice = p451Deferred(), shippedHost = context.p451Host;
  const owner = context.opcConversationRounds.createConversationRounds({model, descriptor: () => descriptor,
    marks: () => reads, host: {...shippedHost,
      async readPage(request) {
        requests.push({...request});
        const result = await reader.read({url: '/fixture/outline', range: {fromSeq: request.fromSeq},
          binding: {...binding, fileEpoch: request.fileEpoch}});
        return result.envelope;
      },
      changed(grew) {
        trace.push('notification'); notices.push(grew);
        shippedHost.changed(grew);
        firstNotice.resolve();
      }}});
  context.roundsOwner = owner;
  Object.defineProperty(state, 'roundItems', {get: () => owner.items()});
  state.outlines = owner.outlines;
  modelReplies.push(page(data.events.slice(0, 10), true));
  await model.open({at: 0, binding, viewId: data.viewId});
  assert.equal(model.snapshot().lastError, null, 'The real model accepted resident positions 0 through 9.');
  const fullCount = context.opcSeenLatest.unread(data.events.map(event => context.opcConversationRounds.toRoundItem({
    ...context.opcConversationRow.projectEvent(event, descriptor.projection), seq: event.seq}, {outline: true})), {reads});
  return {owner, state, data, descriptor, page, script, requests, notices, ledgerCalls, publications, trace, fullCount,
    firstNotice: firstNotice.promise, badge: context.p451Badge, notify: context.p451Host.changed,
    geometry: () => ({aims, paints}),
    close() { owner.dispose(); model.close(); }};
}

test('P4.51 an outline that completes without new rows publishes its complete total from its own notification', async t => {
  const text = staticSource('sessions.js');
  const hostSource = p451Function(text, 'roundsHostFacts');
  const badgeSource = p451Function(text, 'latestBadge');
  const plain = value => JSON.parse(JSON.stringify(value)), failures = [];
  // Keep one acceptance row, but reach both independent orderings even if one publication assertion fails.
  const check = (label, assertions) => {
    try { assertions(); t.diagnostic(label + ' passed.'); }
    catch (error) { failures.push(label + ': ' + error.message); t.diagnostic(label + ' failed: ' + error.message); }
  };
  for (const ordinaryBadge of [true, false]) {
    const arm = ordinaryBadge ? 'Arm (a)' : 'Arm (b)', f = await p451Fixture(hostSource, badgeSource);
    try {
      assert.equal(f.fullCount, 30, 'The shared engine counts every unread reply in the 50-row fixture.');
      f.script.push(f.page(f.data.events, true),
        {httpStatus: 503, schemaVersion: 1, backend: 'claude', error: 'Fixture terminal outline probe failed'});
      f.badge();
      await f.firstNotice;
      const record = f.owner.outline(), view = record.view;
      assert.equal(record.state, 'failed');
      assert.equal(record.end, 50);
      assert.equal(record.ready, false);
      assert.equal(f.state.rounds.total, f.fullCount);
      assert.equal(f.owner.total().complete, false);
      assert.equal(f.state.pillUnread, null);
      assert.deepEqual(f.requests.map(request => request.fromSeq), [0, 50]);
      f.state.roundsShown = new Set();
      const terminal = p451Deferred();
      f.script.push(() => terminal.promise);
      const reading = f.owner.start();
      assert.equal(record.state, 'reading');
      if (ordinaryBadge) f.badge(); // The list-opening badge pass, while its foreground retry is held.
      const before = {ledger: f.ledgerCalls.length, inventory: f.publications.length, trace: f.trace.length};
      terminal.resolve(f.page([]));
      await reading;
      // Inspect the consumer immediately: no badge pass or other product call repairs the notification.
      const total = plain(f.owner.total()), pill = plain(f.state.pillUnread), completionTrace = f.trace.slice(before.trace);
      t.diagnostic(JSON.stringify({arm, total, pill, ledgerPasses: f.ledgerCalls.length - before.ledger,
        inventoryCalls: f.publications.length - before.inventory, completionTrace, geometry: f.geometry()}));
      check(arm, () => {
        assert.deepEqual(total, {key: f.descriptor.key, complete: true, unread: f.fullCount, reads: true});
        assert.deepEqual(pill, {key: f.data.sessionKey, total: f.fullCount},
          'The outline completion notification itself publishes the complete total, without another badge pass.');
        assert.equal(f.ledgerCalls.length, before.ledger + 1, 'Exactly one ledger pass follows the completion notification.');
        assert.ok(f.publications.length > before.inventory, 'The notification publishes through inventory().');
        assert.equal(completionTrace[0], 'notification');
        assert.ok(completionTrace.indexOf('ledger') > 0);
        assert.ok(completionTrace.indexOf('inventory') > completionTrace.indexOf('ledger'));
        assert.equal(record.view, view, 'The empty terminal page adds no rows and keeps the same outline view.');
        assert.equal(record.state, 'completeThrough');
        assert.deepEqual(f.notices, [true, false]);
        assert.deepEqual(f.requests.map(request => request.fromSeq), [0, 50, 50]);
      });
      const control = {ledger: f.ledgerCalls.length, requests: f.requests.length};
      f.notify(false); // Arm (c): the same shipped callback once more, with nothing moved.
      check('Arm (c) after ' + arm, () => {
        assert.equal(f.ledgerCalls.length, control.ledger, 'An equal-input notification makes no ledger pass.');
        assert.equal(f.requests.length, control.requests, 'An equal-input notification makes no request.');
      });
    } finally { f.close(); }
  }
  assert.equal(failures.length, 0, failures.join('\n'));
});

// This repaint case also uses the shipped constructor and state accessor, with no source substitution.
function p452Function(text, name) {
  const lines = text.split('\n');
  const start = lines.findIndex(line => new RegExp(`^    (?:async )?function ${name}\\(`).test(line));
  assert.ok(start >= 0, 'The shipped shell defines ' + name + '.');
  if (/}\s*$/.test(lines[start])) return lines[start];
  const end = lines.findIndex((line, index) => index > start && line === '    }');
  assert.ok(end > start, 'The shipped function has a complete body: ' + name + '.');
  return lines.slice(start, end + 1).join('\n');
}

async function p452Fixture(text) {
  const plain = value => JSON.parse(JSON.stringify(value));
  const context = vm.createContext({TextEncoder, AbortController, URL, URLSearchParams, setTimeout, clearTimeout});
  for (const name of ['conversation-reader.js', 'conversation.js', 'conversation-row.js',
    'seen-latest.js', 'conversation-rounds.js']) {
    vm.runInContext(staticSource(name), context, {filename: name});
  }
  const data = makeScaleFixture({source: 'host-stored', rows: 50, seed: 'P4.52-repaint-notification'});
  const binding = {backend: data.descriptor.backend, source: data.descriptor.source,
    sessionRef: data.descriptor.sessionRef, scopeRef: data.descriptor.scopeRef, fileEpoch: data.epoch};
  const page = (events, more = false, eventUpdates = []) => ({schemaVersion: 1, ...binding,
    events, eventUpdates, summaryUpdates: [], hasMore: more, rowsAhead: more,
    nextCursor: more ? 'fixture_next' : null});
  const residentReplies = [], outlineReplies = [], requests = [], patches = [], notices = [];
  const publications = [], ledgerCalls = [], noticeWaiters = [], trace = [];
  let held = false, hostCalls = 0, notify;
  const reader = context.opcConversationReader.createConversationReader({includeEnvelope: true,
    async fetch(url) {
      const resident = url === '/fixture/resident', queue = resident ? residentReplies : outlineReplies;
      requests.push({resident, url});
      assert.ok(queue.length, 'The real JSON reader has a scripted reply for ' + url + '.');
      let reply = queue.shift();
      if (typeof reply === 'function') reply = await reply();
      return {status: 200, text: async () => JSON.stringify(reply)};
    }});
  const model = context.opcConversation.createConversation({
    reader: {read: request => reader.read({...request, url: '/fixture/resident'})},
    anchorHost: {defer: () => held}, schedule: async () => {},
  });
  const reads = {available: true, gone: () => false, watch() {}, isRead: () => false};
  const doc = {hidden: false, defaultView: {frameElement: null, IntersectionObserver: class { observe() {} }}};
  const viewport = {ownerDocument: doc, scrollTop: 0, scrollHeight: 1000, clientHeight: 200, clientWidth: 600,
    getClientRects: () => [{}], getBoundingClientRect: () => ({top: 0, bottom: 200, height: 200})};
  const badge = {dataset: {}, hidden: false, textContent: '', offsetWidth: 1,
    getClientRects: () => [{}], setAttribute() {}};
  const tracker = context.opcSeenLatest.create(viewport);
  const state = {session: {...data.descriptor, key: data.sessionKey, realRole: 'manager'},
    scope: {label: 'main', scopeRef: binding.scopeRef}, liveState: {}, readsRev: 0, cueRev: 0,
    roundsShown: null, pillUnread: null, rows: new Map()};
  for (const key of ['epoch', 'next', 'order']) {
    Object.defineProperty(state, key, {get: () => model.snapshot()[key]});
  }
  Object.assign(context, {model, state, doc, views: state.rows, view: {frameElement: null},
    snapshot: model.snapshot, archived: () => false, isOpenCode: () => false,
    descriptorOf: () => ({backend: 'claude', history: false}),
    managerConversation: row => row.realRole === 'manager', conversationKey: () => data.sessionKey,
    viewBinding: () => binding, conversationReader: () => context.opcConversationReader,
    async json(url) {
      const fromSeq = Number(new URL(url, 'http://fixture.invalid').searchParams.get('fromSeq'));
      return (await reader.read({url, binding, range: {fromSeq}})).envelope;
    },
    seen: () => ({rounds(...args) {
      trace.push('ledger'); ledgerCalls.push(args);
      return tracker.rounds(...args);
    }}),
    opcMarks: {kind: () => reads},
    $: id => id === 'history-viewport' ? viewport : id === 'history-latest-badge' ? badge : null,
    paintReads() {}, aimRounds() {}, paintRoundsPanel() {},
    roundsHost() { hostCalls++; },
    inventory() { trace.push('inventory'); publications.push(plain(state.pillUnread)); },
  });
  const api = context.opcConversationRounds;
  context.opcConversationRounds = {...api, createConversationRounds(options) {
    notify = grew => {
      trace.push('notification'); notices.push(grew);
      options.host.changed(grew);
      noticeWaiters.shift()?.resolve();
    };
    return api.createConversationRounds({...options, host: {...options.host, changed: notify}});
  }};
  const setupStart = text.indexOf('    const roundsOwner=globalThis.opcConversationRounds');
  const setupEnd = text.indexOf('\n', text.indexOf('    state.outlines=roundsOwner?.outlines', setupStart));
  assert.ok(setupStart >= 0 && setupEnd > setupStart, 'The shipped owner constructor and state accessor are present.');
  const outlineRepaint = shippedOutlineRepaintDeclaration(text);
  vm.runInContext([
    ...['roundsDescriptor', 'roundsHostFacts', 'address', 'envelope', 'roundReads',
      'historyRounds', 'samePass', 'latestBadge'].map(name => p452Function(text, name)),
    outlineRepaint, text.slice(setupStart, setupEnd),
    'globalThis.p452 = {owner: roundsOwner, badge: latestBadge};',
  ].join('\n'), context, {filename: 'sessions.js shipped repaint adapters'});
  const {owner} = context.p452;
  // The real shell offers loading, rows and idle passes for an ordinary page, but no idle after flushRepaints().
  const off = model.subscribe(patch => {
    patches.push({phase: patch.phase, paint: patch.paint, upsert: patch.upsert?.length});
    if (['loading', 'idle', 'rows', 'repaint'].includes(patch.phase)) context.p452.badge();
  });
  const nextNotice = () => {
    const waiting = p451Deferred();
    noticeWaiters.push(waiting);
    return waiting.promise;
  };
  const initialNotice = nextNotice();
  outlineReplies.push(page(data.events));
  residentReplies.push(page(data.events.slice(0, 10), true));
  await model.open({at: 0, binding, viewId: data.viewId});
  await initialNotice;
  assert.equal(model.snapshot().lastError, null, 'The real parser and model accepted the resident page.');
  assert.equal(model.snapshot().order.length, 10, 'Only ten of the fifty conversation rows are resident.');
  assert.equal(owner.total().complete, true);
  assert.equal(owner.total().unread, 30, 'The real shared engine counts all fifty fixture rows.');
  assert.deepEqual(plain(state.pillUnread), {key: data.sessionKey, total: 30});
  assert.ok(hostCalls > 0, 'The badge has layout methods, so latestBadge reaches its final host call.');
  return {owner, model, state, data, page, requests, patches, notices, publications, ledgerCalls, trace,
    badge: context.p452.badge, notify: grew => notify(grew),
    counts: () => ({ledger: ledgerCalls.length, inventory: publications.length, requests: requests.length, trace: trace.length}),
    async holdReplacement() {
      held = true;
      const terminal = p451Deferred(), done = nextNotice();
      outlineReplies.push(() => terminal.promise);
      const original = data.events[1];
      const changed = {...original, text: original.text + '\nThe settled text changed.'};
      changed.textBytes = Buffer.byteLength(changed.text);
      residentReplies.push(page([], true, [changed]));
      await model.readPage('fixture_delta', 'delta');
      assert.equal(model.snapshot().lastError, null, 'The real reader accepted the parsed replacement.');
      assert.ok(model.lookupRow(original.recordRef).deferred, 'The selected row keeps its old paint until release.');
      assert.equal(patches.at(-1).phase, 'idle', 'The ordinary page offers its own idle badge pass.');
      assert.equal(owner.outline().state, 'reading');
      assert.equal(state.pillUnread, null, 'The ordinary revalidation withholds its incomplete total.');
      return {terminal, done};
    },
    holdRepaint() {
      const before = {view: owner.outline().view, items: owner.items(), patches: patches.length};
      const terminal = p451Deferred(), done = nextNotice();
      outlineReplies.push(() => terminal.promise);
      held = false;
      model.flushRepaints();
      assert.deepEqual(patches.slice(before.patches).map(patch => patch.phase), ['repaint'],
        'The real flush publishes a repaint with no synthetic idle patch.');
      assert.ok(patches.at(-1).paint.length > 0, 'The released row is in the real repaint patch.');
      assert.notEqual(owner.items(), before.items, 'The owner rebuilt membership for the repaint seam.');
      assert.equal(owner.outline().state, 'reading');
      assert.equal(state.pillUnread, null, 'The repaint revalidation withholds its incomplete total.');
      return {terminal, done, view: before.view};
    },
    close() {
      off(); owner.dispose(); model.close();
      context.opcSeenLatest.paintBadge(badge, null, 'Rounds');
    }};
}

test('P4.52 a revalidation after a repaint publishes its complete total from its own notification', async t => {
  const text = staticSource('sessions.js'), plain = value => JSON.parse(JSON.stringify(value)), failures = [];
  const check = (label, assertions) => {
    try { assertions(); t.diagnostic(label + ' passed.'); }
    catch (error) { failures.push(error); t.diagnostic(label + ' failed: ' + error.message); }
  };
  const f = await p452Fixture(text);
  try {
    const ordinaryView = f.owner.outline().view, ordinary = await f.holdReplacement();
    const idle = f.counts();
    f.badge();
    const idleRepeat = {ledger: f.ledgerCalls.length - idle.ledger, requests: f.requests.length - idle.requests};
    ordinary.terminal.resolve(f.page([]));
    await ordinary.done;
    t.diagnostic(JSON.stringify({arm: 'Arm (d)', total: f.owner.total(), pill: f.state.pillUnread, idleRepeat}));
    check('Arm (d)', () => {
      assert.equal(idleRepeat.ledger, 0, 'An equal-input call after the ordinary idle pass makes no ledger pass.');
      assert.equal(idleRepeat.requests, 0, 'An equal-input call after the ordinary idle pass makes no request.');
      assert.equal(f.owner.outline().view, ordinaryView, 'The ordinary empty terminal page keeps the same outline view.');
      assert.equal(f.owner.total().complete, true);
      assert.deepEqual(plain(f.state.pillUnread), {key: f.data.sessionKey, total: 30});
      const equal = f.counts();
      f.badge();
      assert.equal(f.ledgerCalls.length, equal.ledger, 'The ordinary completion also keeps the equal-input ledger skip.');
      assert.equal(f.requests.length, equal.requests, 'The ordinary completion also keeps the equal-input request skip.');
    });

    const repaint = f.holdRepaint(), reading = f.counts();
    repaint.terminal.resolve(f.page([]));
    await repaint.done;
    // Inspect after the owner's own changed(false), before any further badge call or notification.
    const total = plain(f.owner.total()), pill = plain(f.state.pillUnread), completionTrace = f.trace.slice(reading.trace);
    t.diagnostic(JSON.stringify({arm: 'Arm (a)', total, pill, notices: f.notices,
      completionLedgerPasses: f.ledgerCalls.length - reading.ledger,
      completionPublications: f.publications.length - reading.inventory, completionTrace}));
    check('Arm (a)', () => {
      assert.deepEqual(total, {key: [f.data.sessionKey, 'live', 'main'], complete: true, unread: 30, reads: true});
      assert.deepEqual(pill, {key: f.data.sessionKey, total: 30},
        'The owner completion notification must restore the complete Programs payload itself.');
      assert.ok(f.publications.length > reading.inventory, 'The completion publishes through inventory().');
      assert.equal(f.ledgerCalls.length, reading.ledger + 1, 'Exactly one ledger pass follows the completion notification.');
      assert.equal(completionTrace[0], 'notification');
      assert.ok(completionTrace.indexOf('ledger') > 0);
      assert.ok(completionTrace.indexOf('inventory') > completionTrace.indexOf('ledger'));
      assert.equal(f.owner.outline().view, repaint.view, 'The empty repaint completion keeps the same outline view.');
      assert.deepEqual(f.notices, [true, false, false], 'The owner itself notifies without growth at both revalidations.');
    });
    const equal = f.counts();
    f.notify(false);
    t.diagnostic(JSON.stringify({arm: 'Arm (c)', ledgerPasses: f.ledgerCalls.length - equal.ledger,
      requests: f.requests.length - equal.requests}));
    check('Arm (c)', () => {
      assert.equal(f.ledgerCalls.length, equal.ledger, 'An equal-input notification after the repaint completion makes no ledger pass.');
      assert.equal(f.requests.length, equal.requests, 'An equal-input notification after the repaint completion makes no request.');
    });
  } finally { f.close(); }

  // Arm (b) has its own repaint sequence: its badge call must not hide arm (a)'s missed completion.
  const b = await p452Fixture(text);
  try {
    const ordinary = await b.holdReplacement();
    ordinary.terminal.resolve(b.page([]));
    await ordinary.done;
    const repaint = b.holdRepaint(), reading = b.counts();
    b.badge();
    t.diagnostic(JSON.stringify({arm: 'Arm (b)', state: b.owner.outline().state,
      ledgerPasses: b.ledgerCalls.length - reading.ledger, requests: b.requests.length - reading.requests}));
    check('Arm (b)', () => {
      assert.equal(b.ledgerCalls.length, reading.ledger,
        'An equal-input badge call during the repaint read must not make an extra ledger pass.');
      assert.equal(b.requests.length, reading.requests, 'An equal-input badge call during the repaint read makes no request.');
    });
    repaint.terminal.resolve(b.page([]));
    await repaint.done;
  } finally { b.close(); }
  if (failures.length) throw failures[0];
});

// P4.53 counts the actual desktop target and engine together, not a cheaper host stand-in.
async function p453Fixture(text, {newer = false} = {}) {
  const context = vm.createContext({TextEncoder, AbortController, URL, URLSearchParams, setTimeout, clearTimeout});
  for (const name of ['conversation-selection.js', 'conversation-reader.js', 'conversation.js', 'conversation-row.js',
    'seen-latest.js', 'conversation-rounds.js']) {
    vm.runInContext(staticSource(name), context, {filename: name});
  }
  vm.runInContext('const {describe}=globalThis.opcConversationSelection;', context);
  const data = makeScaleFixture({source: 'host-stored', rows: 50, seed: 'P4.53-shipped-host-repeat'});
  const binding = {backend: data.descriptor.backend, source: data.descriptor.source,
    sessionRef: data.descriptor.sessionRef, scopeRef: data.descriptor.scopeRef, fileEpoch: data.epoch};
  const page = (events, more = false) => ({schemaVersion: 1, ...binding, events,
    eventUpdates: [], summaryUpdates: [], hasMore: more, rowsAhead: more,
    nextCursor: more ? 'fixture_next' : null});
  const residentReplies = [], outlineReplies = [], requests = [], itemReads = [];
  let projections = 0, ledgerPasses = 0, hostCalls = 0, shippedHost;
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
    seen: () => ({rounds(...args) { ledgerPasses++; return tracker.rounds(...args); }}),
    opcMarks: {kind: () => reads},
    $: id => id === 'history-viewport' ? viewport : id === 'history-latest-badge' ? badge : null,
    paintReads() {}, aimRounds() {}, paintRoundsPanel() {}, inventory() {},
    roundsHost() { hostCalls++; },
  });
  const api = context.opcConversationRounds;
  context.opcConversationRounds = {...api, createConversationRounds(options) {
    shippedHost = options.host;
    return api.createConversationRounds(options);
  }};
  const setupStart = text.indexOf('    const roundsOwner=globalThis.opcConversationRounds');
  const setupEnd = text.indexOf('\n', text.indexOf('    state.outlines=roundsOwner?.outlines', setupStart));
  assert.ok(setupStart >= 0 && setupEnd > setupStart, 'The shipped owner constructor and state accessor are present.');
  const outlineRepaint = shippedOutlineRepaintDeclaration(text);
  vm.runInContext([
    ...['archived', 'bindingIdentity', 'descriptorOf', 'roundsDescriptor', 'roundsHostFacts', 'address', 'envelope',
      'roundReads', 'historyRounds', 'samePass', 'latestBadge'].map(name => p452Function(text, name)),
    outlineRepaint, text.slice(setupStart, setupEnd),
    'globalThis.p453 = {owner: roundsOwner, pass: historyRounds};',
  ].join('\n'), context, {filename: 'sessions.js shipped counted adapters'});
  const {owner, pass} = context.p453, resident = data.events.slice(20);
  residentReplies.push(page(resident, newer));
  await model.open({at: 20, binding, viewId: data.viewId});
  assert.equal(model.snapshot().lastError, null, 'The real reader and C3 model accepted the resident tail.');
  const membership = owner.items();
  for (const [index, item] of membership.entries()) {
    membership[index] = new Proxy(item, {get(target, property, receiver) {
      itemReads.push({index, property: String(property)});
      return Reflect.get(target, property, receiver);
    }});
  }
  const asItems = events => events.map(event => api.toRoundItem({
    ...projection.projectEvent(event, {backend: 'claude', history: false}), seq: event.seq}, {outline: true}));
  return {owner, pass, state, data, page, outlineReplies, requests, itemReads, membership, host: shippedHost,
    fullCount: context.opcSeenLatest.unread(asItems(data.events), {reads}),
    residentCount: context.opcSeenLatest.unread(asItems(resident), {reads}),
    expectedTarget: Math.min(...resident.map(event => event.seq).filter(Number.isSafeInteger)),
    counts: () => ({projections, ledgerPasses, requests: requests.length, hostCalls}),
    close() {
      owner.dispose(); model.close();
      context.opcSeenLatest.paintBadge(badge, null, 'Rounds');
    }};
}

test("P4.53 an exact owner repeat through the shipped desktop host reads no membership item beyond the window's first seq", async t => {
  const text = staticSource('sessions.js'), failures = [];
  const check = (label, assertions) => {
    try { assertions(); t.diagnostic(label + ' passed.'); }
    catch (error) { failures.push(error); t.diagnostic(label + ' failed: ' + error.message); }
  };
  const f = await p453Fixture(text);
  try {
    // A wrong Infinity target can finish harmlessly, so arm (b), not a transport error, rejects that shortcut.
    f.outlineReplies.push(f.page(f.data.events.slice(0, 20), true), f.page([]));
    await f.owner.start({background: true});
    const outline = f.owner.outline();
    assert.equal(outline.state, 'completeThrough');
    assert.ok(f.counts().hostCalls > 0, 'The shipped notification ran latestBadge through its final host call.');
    f.pass(); // Warm the real owner and engine with these same counting proxies and the completed prefix.
    const before = f.counts();
    f.itemReads.length = 0;
    const ledger = f.pass(); // Do not let latestBadge's separate key skip the owner pass being measured.
    const observed = f.counts(), itemReads = f.itemReads.slice();
    const forbidden = itemReads.filter(({index, property}) => index !== 0 || property !== 'seq');
    t.diagnostic(JSON.stringify({arm: 'Arm (a)', itemReads, forbiddenReads: forbidden.length,
      projections: observed.projections - before.projections, requests: observed.requests - before.requests,
      ledgerPasses: observed.ledgerPasses - before.ledgerPasses}));
    check('Arm (a)', () => {
      assert.equal(forbidden.length, 0,
        "An exact owner repeat through the shipped host may read only the window's first item's seq.");
      assert.equal(observed.projections, before.projections, 'The exact repeat projects no row.');
      assert.equal(observed.requests, before.requests, 'The exact repeat makes no request.');
      assert.equal(observed.ledgerPasses, before.ledgerPasses + 1, 'The measured call actually reaches the shared engine.');
      assert.equal(f.owner.items(), f.membership, 'The repeat keeps the same membership array.');
    });
    const target = f.host.outlineEnd();
    t.diagnostic(JSON.stringify({arm: 'Arm (b)', target: Number.isFinite(target) ? target : String(target), expectedTarget: f.expectedTarget,
      total: ledger.total, fullCount: f.fullCount, residentCount: f.residentCount,
      outlineState: outline.state, outlineComplete: outline.complete}));
    check('Arm (b)', () => {
      assert.equal(target, f.expectedTarget, 'The shipped target is the lowest safe-integer seq in the window.');
      assert.equal(outline.complete, false, 'The live outline reached the window, not a terminal page.');
      assert.equal(outline.end, f.expectedTarget);
      assert.ok(f.fullCount > f.residentCount, 'The full count includes replies outside the resident window.');
      assert.equal(ledger.total, f.fullCount, 'The completed prefix joins the resident window in the shared ledger.');
    });
    f.state.session = {...f.state.session, storeRef: 'history'};
    const historyTarget = f.host.outlineEnd();
    const newer = await p453Fixture(text, {newer: true});
    try {
      const newerTarget = newer.host.outlineEnd();
      t.diagnostic(JSON.stringify({arm: 'Arm (c)', historyTarget: String(historyTarget),
        newerTarget: String(newerTarget), next: newer.state.next}));
      check('Arm (c)', () => {
        assert.equal(historyTarget, Infinity, 'History still reads through the end.');
        assert.ok(newer.state.next, 'The real C3 model has a newer-page cursor.');
        assert.equal(newerTarget, Infinity, 'A window with newer pages still reads through the end.');
      });
    } finally { newer.close(); }
  } finally { f.close(); }

  // Arm (d): the model fills a resident null position in place, leaving a fully positioned window out of order.
  const {createConversation} = require('../static/conversation.js');
  const row = (id, seq) => ({rowId: id, recordRef: id, uuid: id, seq,
    kind: 'assistant', text: 'Stored reply ' + id, calls: [], time: 1});
  const initial = [row('first', 10), row('middle', null), row('last', 5)], requests = [];
  const model = createConversation({reader: {async read(request) {
    requests.push(request.purpose);
    return {outcome: 'ok', epoch: 'witness-epoch', rows: requests.length === 1 ? initial : [],
      residentReplacements: requests.length === 2 ? [{...initial[1], seq: 11}] : [],
      coverage: {atStart: false, atEnd: true, newerKnown: false}, forwardCursor: null};
  }}});
  const descriptor = {key: ['P4.53-order-witness', 'live', 'main'],
    projection: {backend: 'claude', history: false}, archive: null, manager: true};
  const state = {session: {}, get next() { return model.snapshot().next; }};
  const context = vm.createContext({state, views: new Map(), seen: () => null});
  vm.runInContext(['archived', 'roundsHostFacts'].map(name => p452Function(text, name)).join('\n') +
    '\nglobalThis.p453OrderHost = roundsHostFacts();', context, {filename: 'sessions.js shipped order target'});
  const host = context.p453OrderHost;
  const owner = roundsModule().createConversationRounds({model, descriptor: () => descriptor, host});
  context.roundsOwner = owner;
  Object.defineProperty(state, 'roundItems', {get: () => owner.items()});
  try {
    await model.open({binding: {backend: 'claude', fileEpoch: 'witness-epoch'}, at: 'latest'});
    assert.equal(model.snapshot().lastError, null, 'The real model accepts the fallback placement.');
    assert.deepEqual(owner.items().map(item => item.seq), [10, null, 5]);
    await model.readPage(null, 'delta');
    assert.equal(model.snapshot().lastError, null, 'The real model accepts the resident replacement.');
    const membership = owner.items().map(item => item.seq), target = host.outlineEnd();
    assert.deepEqual(membership, [10, 11, 5]);
    assert.equal(model.snapshot().coverage.atEnd, true);
    assert.equal(state.next, null, 'The real window has no newer-page cursor.');
    t.diagnostic(JSON.stringify({arm: 'Arm (d)', requests, membership, target, expectedTarget: 5}));
    check('Arm (d)', () => {
      assert.equal(target, 5, 'The shipped target remains the lowest seq after an in-place position fill.');
    });
  } finally { owner.dispose(); model.close(); }
  if (failures.length) throw failures[0];
});
