// U27 P1: the shared inline Undo offer (seen-latest.js) and the phone/desktop Mark all read row that keeps it.
// The actual seen-latest.js runs in a Node VM over a minimal document and a fake clock: no page, no network,
// no browser. The new offerUndo interface is absent at the series base, so the new rows fail there on an
// explicit interface assertion; the legacy Mark all read row is a preserved behaviour driven through its
// public caller, because armUndoRow itself is private.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '..', 'static', 'seen-latest.js'), 'utf8');
const UNDO_MS = 10000;

// A fake clock: the module's own setTimeout/clearTimeout resolve here, so a test decides when a close fires.
function fakeClock() {
  let now = 0, serial = 0;
  const timers = new Map();
  const clock = {
    now: () => now,
    pending: () => timers.size,
    setTimeout(fn, ms = 0) { const id = ++serial; timers.set(id, { at: now + (Number(ms) || 0), fn }); return id; },
    clearTimeout(id) { timers.delete(id); },
    advance(ms) {
      const target = now + ms;
      for (;;) {
        let next = null;
        for (const entry of timers) if (entry[1].at <= target && (!next || entry[1].at < next[1].at)) next = entry;
        if (!next) break;
        timers.delete(next[0]); now = next[1].at; next[1].fn();
      }
      now = target;
    },
  };
  return clock;
}

// The smallest document seen-latest.js's Undo row draws into: elements, append/after/remove, attributes,
// a class name, click listeners and the isConnected state of a node that is actually in the page.
function page() {
  class Node {
    constructor(tag) {
      this.tagName = String(tag).toUpperCase(); this.children = []; this.parent = null; this.attrs = {};
      this.className = ''; this.textContent = ''; this.type = ''; this.listeners = {}; this.connected = false;
    }
    get isConnected() { return this.connected; }
    setAttribute(name, value) { this.attrs[name] = String(value); }
    getAttribute(name) { return Object.hasOwn(this.attrs, name) ? this.attrs[name] : null; }
    append(...nodes) { for (const node of nodes) { node.parent = this; node.connected = true; this.children.push(node); } }
    after(node) {
      node.parent = this.parent; node.connected = !!this.parent;
      if (this.parent) this.parent.children.splice(this.parent.children.indexOf(this) + 1, 0, node);
    }
    remove() {
      if (this.parent) this.parent.children = this.parent.children.filter(node => node !== this);
      this.parent = null; this.connected = false;
    }
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
    removeEventListener(type, fn) { this.listeners[type] = (this.listeners[type] || []).filter(other => other !== fn); }
  }
  const doc = { createElement: tag => new Node(tag) };
  const holder = new Node('div'); holder.connected = true;
  const button = new Node('button'); holder.append(button);
  return { doc, holder, button, Node };
}

function boot() {
  const clock = fakeClock();
  const context = { setTimeout: clock.setTimeout, clearTimeout: clock.clearTimeout };
  vm.createContext(context);
  vm.runInContext(source, context, { filename: 'seen-latest.vm.js' });
  return { lib: context.opcSeenLatest, clock };
}

// One ordinary click on a connected control, recording what the row's handler must do to it.
function click(node) {
  const event = { defaultPrevented: false, stopped: false,
    preventDefault() { this.defaultPrevented = true; },
    stopPropagation() { this.stopped = true; } };
  for (const fn of node.listeners.click || []) fn(event);
  return event;
}

// The interface under test is new in P1: at the base it is absent, and every new row says so explicitly
// rather than dying on a TypeError from a missing function.
function offer(lib, doc, button, options) {
  assert.equal(typeof lib.offerUndo, 'function',
    'opcSeenLatest must export offerUndo(doc, button, {text, undo, settled}) beside markAllRead (U27 P1)');
  return lib.offerUndo(doc, button, options);
}

test('U27 P1 offerUndo inserts one inline row and replaces the prior offer', () => {
  const f = boot(), { doc, holder, button } = page();
  const calls = [];
  const first = offer(f.lib, doc, button, { text: 'Marked 2 read · finding older rounds…', undo: () => calls.push('first') });
  assert.ok(first && typeof first.say === 'function' && typeof first.close === 'function',
    'offerUndo returns {say, close}');
  assert.equal(holder.children.length, 2, 'the row is drawn right after its button');
  const row = holder.children[1];
  assert.equal(holder.children[0], button);
  assert.equal(holder.children.indexOf(row), holder.children.indexOf(button) + 1,
    'the row is the button’s immediate following sibling');
  assert.equal(row.tagName, 'SPAN');
  assert.equal(row.className, 'rounds-undo-row');
  assert.equal(row.getAttribute('role'), 'status');
  assert.equal(row.children.length, 2);
  assert.equal(row.children[0].tagName, 'SPAN');
  assert.equal(row.children[0].textContent, 'Marked 2 read · finding older rounds…');
  assert.equal(row.children[1].tagName, 'BUTTON');
  assert.equal(row.children[1].className, 'rounds-undo-act');
  assert.equal(row.children[1].textContent, 'Undo');

  const second = offer(f.lib, doc, button, { text: 'Marked 3 read', undo: () => calls.push('second') });
  assert.equal(holder.children.length, 2, 'a new offer replaces the old one rather than adding a second row');
  const replaced = holder.children[1];
  assert.notEqual(replaced, row, 'the previous row is the one removed');
  assert.equal(replaced.children[0].textContent, 'Marked 3 read');
  assert.equal(row.parent, null, 'the replaced offer is closed');
  assert.equal(f.clock.pending(), 1, 'exactly one close timer survives the replacement');
  second.close();
  assert.equal(holder.children.length, 1);
});

test('U27 P1 an unsettled offer has no expiry timer', () => {
  const f = boot(), { doc, holder, button } = page();
  const offerUnderTest = offer(f.lib, doc, button, {
    text: 'Marked 2 read · finding older rounds…', undo: () => {}, settled: false });
  assert.equal(holder.children.length, 2);
  assert.equal(f.clock.pending(), 0, 'an unsettled offer arms no close timer');
  f.clock.advance(UNDO_MS * 3);
  assert.equal(holder.children.length, 2, 'and it is still offered long after UNDO_MS');
  offerUnderTest.say('Marked 5 read · finding older rounds…', { settled: false });
  assert.equal(holder.children[1].children[0].textContent, 'Marked 5 read · finding older rounds…');
  assert.equal(f.clock.pending(), 0, 'a later unsettled change arms none either');
  f.clock.advance(UNDO_MS * 3);
  assert.equal(holder.children.length, 2);
  offerUnderTest.close();
  assert.equal(holder.children.length, 1);
});

test('U27 P1 settled say restarts exactly one Undo timer', () => {
  const f = boot(), { doc, holder, button } = page();
  const offerUnderTest = offer(f.lib, doc, button, { text: 'Marked 1 read', undo: () => {}, settled: false });
  assert.equal(f.clock.pending(), 0);
  offerUnderTest.say('Marked 2 read', { settled: true });
  assert.equal(holder.children[1].children[0].textContent, 'Marked 2 read', 'say replaces the label');
  assert.equal(f.clock.pending(), 1, 'a settled say starts one close timer');
  f.clock.advance(UNDO_MS - 1);
  assert.equal(holder.children.length, 2, 'the settled offer is still in reach just before UNDO_MS');
  offerUnderTest.say('Marked 3 read');
  assert.equal(holder.children[1].children[0].textContent, 'Marked 3 read');
  assert.equal(f.clock.pending(), 1, 'a later settled say replaces the timer, never adds a second');
  f.clock.advance(UNDO_MS - 1);
  assert.equal(holder.children.length, 2, 'the close is timed from the last settled change, not the arming');
  f.clock.advance(1);
  assert.equal(holder.children.length, 1, 'the row closes at the last settled call plus UNDO_MS');
  assert.equal(f.clock.pending(), 0);
});

test('U27 P1 Undo closes the offer and calls its action once', () => {
  const f = boot(), { doc, holder, button } = page();
  const calls = [];
  offer(f.lib, doc, button, { text: 'Marked 4 read · finding older rounds…', undo: () => calls.push('undo'), settled: false });
  const act = holder.children[1].children[1];
  assert.equal(act.isConnected, true, 'the Undo control is in the page');
  const event = click(act);
  assert.equal(event.defaultPrevented, true, 'the row’s Undo prevents the default action');
  assert.equal(event.stopped, true, 'and stops the press reaching the command behind it');
  assert.equal(holder.children.length, 1, 'the row is closed by its Undo');
  assert.deepEqual(calls, ['undo'], 'the action is called exactly once');
  f.clock.advance(UNDO_MS * 3);
  assert.deepEqual(calls, ['undo'], 'nothing calls it again on the clock');
  assert.equal(holder.children.length, 1);
});

test('U27 P1 close is idempotent and a disconnected button gives null', () => {
  const f = boot(), { doc, holder, button, Node } = page();
  const offerUnderTest = offer(f.lib, doc, button, { text: 'Marked 2 read', undo: () => {} });
  assert.equal(holder.children.length, 2);
  assert.equal(f.clock.pending(), 1);
  offerUnderTest.close();
  assert.equal(holder.children.length, 1, 'close removes the row');
  assert.equal(f.clock.pending(), 0, 'and clears its timer');
  offerUnderTest.close();
  assert.equal(holder.children.length, 1, 'a second close changes nothing and does not throw');
  f.clock.advance(UNDO_MS * 3);
  assert.equal(holder.children.length, 1);

  assert.equal(offer(f.lib, doc, null, { text: 'x', undo: () => {} }), null, 'no button draws no offer');
  assert.equal(offer(f.lib, doc, undefined, { text: 'x', undo: () => {} }), null, 'a missing button draws no offer');
  const detached = new Node('button');
  assert.equal(detached.isConnected, false, 'sanity: this control is not in the page');
  assert.equal(offer(f.lib, doc, detached, { text: 'x', undo: () => {} }), null, 'a disconnected button draws no offer');
  assert.equal(holder.children.length, 1, 'and nothing was inserted anywhere');
  assert.equal(f.clock.pending(), 0, 'and no timer was armed');
});

test('U27 P1 legacy Mark all read keeps its ten-second Undo', async () => {
  const f = boot(), { doc, holder, button } = page();
  const undone = [], quieted = [];
  const roundsOf = () => ({ rounds: [
    { read: false, info: { readKey: 'round-read:1' } },
    { read: false, info: { readKey: 'round-read:2' } },
    { read: true, info: { readKey: 'round-read:3' } },
  ] });
  const receipt = { ok: true, disposition: 'confirmed', chunks: [{ state: 'confirmed', keys: ['round-read:1', 'round-read:2'] }] };
  const reads = {
    available: true, gone: () => false,
    setMany: async keys => { assert.deepEqual(Object.keys(keys), ['round-read:1', 'round-read:2']); return receipt; },
    undo: value => undone.push(value),
  };
  const tracker = { quiet: () => quieted.push(1) };

  const marked = await f.lib.markAllRead(doc, roundsOf(), reads, tracker, button);
  assert.equal(marked, 2, 'the public command still marks the known unread keys');
  assert.deepEqual(quieted, [1]);
  assert.equal(holder.children.length, 2, 'the inline Undo row is still offered beside Mark all read');
  const row = holder.children[1];
  assert.equal(row.className, 'rounds-undo-row');
  assert.equal(row.getAttribute('role'), 'status');
  assert.equal(row.children[0].textContent, 'Marked 2 read');
  assert.equal(row.children[1].textContent, 'Undo');
  assert.equal(row.children[1].className, 'rounds-undo-act');
  f.clock.advance(UNDO_MS - 1);
  assert.equal(holder.children.length, 2, 'the row is still offered just before ten seconds');
  f.clock.advance(1);
  assert.equal(holder.children.length, 1, 'and closes at exactly UNDO_MS');

  // The same public command with its Undo pressed: one captured receipt, one row removal.
  const second = { ok: true, disposition: 'uncertain', chunks: [{ state: 'confirmed', keys: ['round-read:1'] }, { state: 'uncertain', keys: ['round-read:2'] }] };
  const reads2 = { available: true, gone: () => false, setMany: async () => second, undo: value => undone.push(value) };
  assert.equal(await f.lib.markAllRead(doc, roundsOf(), reads2, tracker, button), 1);
  assert.equal(holder.children.length, 2);
  click(holder.children[1].children[1]);
  assert.deepEqual(undone, [second], 'the row’s Undo restores through the captured receipt');
  assert.equal(holder.children.length, 1, 'and closes itself');
  f.clock.advance(UNDO_MS * 2);
  assert.deepEqual(undone, [second], 'the captured receipt is written back once');
});
