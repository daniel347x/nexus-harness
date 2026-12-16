// 🧬 The runtime-compatibility title-bar item (static/native-warning.js), offline: what it shows, what it hides,
// and that it acts on nothing. No fetch, no real timer, no browser: injected readings and a small DOM double.
const assert = require('node:assert/strict');
const path = require('node:path');
const test = require('node:test');

const STATIC = path.join(__dirname, '../static');
require(path.join(STATIC, 'titlebar-item.js'));   // the shared mount, before its users
const native = require(path.join(STATIC, 'native-warning.js'));

const MIN = 60 * 1000;
const T0 = Date.UTC(2026, 11, 8, 12, 0);
const item = (key, say) => ({ key, kind: 'service', say });
const reading = items => ({ schemaVersion: 1, ok: true, readAt: T0,
  reading: { schema: 1, at: T0 / 1000, inventory: 'abc123', items, unread: [], runtimes: {} } });
const EMPTY = reading([]);
const TWO = reading([item('service:manager-app', 'The Manager App holds 8 name(s) its declaration does not account for.'),
  item('inventory', 'The inventory this reading judges by does not load.')]);
const FIVE = reading([1, 2, 3, 4, 5].map(n => item('k' + n, 'problem ' + n)));
const SIX = reading([1, 2, 3, 4, 5, 6].map(n => item('k' + n, 'problem ' + n)));
const KEY_ONLY = reading([{ key: 'service:payload-proxy', kind: 'service' }]);

function matches(node, selector) {
  if (selector.startsWith('[')) return selector.slice(1, -1) in node.attributes;
  if (selector.startsWith('.')) return String(node.className).split(' ').includes(selector.slice(1));
  return node.tagName === selector.toUpperCase();
}

function element(tag) {
  const listeners = new Map();
  const node = {
    tagName: tag.toUpperCase(), id: '', attributes: {}, children: [], hidden: false, textContent: '',
    className: '', title: '', style: {}, parent: null, focused: false,
    setAttribute(k, v) { const s = String(v); this.attributes[k] = s; if (k === 'id') this.id = s; },
    getAttribute(k) { return k === 'id' ? (this.id || this.attributes[k] || null) : (this.attributes[k] ?? null); },
    append(...kids) { for (const k of kids) { k.parent = this; this.children.push(k); } },
    replaceChildren(...kids) { this.children = []; this.append(...kids); },
    after(other) { const list = this.parent.children; other.parent = this.parent; list.splice(list.indexOf(this) + 1, 0, other); },
    contains(target) { if (target === this) return true; return this.children.some(c => c.contains(target)); },
    querySelector(selector) {
      for (const child of this.children) {
        if (matches(child, selector)) return child;
        const found = child.querySelector(selector);
        if (found) return found;
      }
      return null;
    },
    addEventListener(type, fn) { if (!listeners.has(type)) listeners.set(type, []); listeners.get(type).push(fn); },
    dispatchEvent(event) { for (const fn of listeners.get(event.type) || []) fn(event); },
    focus() { this.focused = true; },
    getBoundingClientRect() { return { left: 120, right: 300, top: 6, bottom: 38, width: 180, height: 26 }; },
    get text() { return [this.textContent, ...this.children.map(c => c.text)].join(' ').trim(); },
  };
  return node;
}

function makeDoc(shape = 'desktop') {
  const docListeners = new Map();
  const header = element('header');
  header.setAttribute('id', shape === 'phone' ? 'm-top' : 'top');
  if (shape === 'desktop') {
    const toggles = element('span');
    toggles.setAttribute('id', 'pane-toggles');
    header.append(toggles);
  }
  const claude = element('div');
  claude.setAttribute('data-claude-login-header', '');
  header.append(claude);
  const all = () => { const out = []; const walk = n => { out.push(n); n.children.forEach(walk); }; walk(header); return out; };
  const doc = {
    createElement: element,
    defaultView: null,
    activeElement: null,
    documentElement: { clientWidth: 1400, clientHeight: 900 },
    addEventListener(type, fn) { if (!docListeners.has(type)) docListeners.set(type, []); docListeners.get(type).push(fn); },
    dispatchEvent(event) { for (const fn of docListeners.get(event.type) || []) fn(event); },
    querySelector(selector) {
      if (selector.startsWith('#')) { const id = selector.slice(1); return all().find(n => n.id === id) || null; }
      return all().find(n => matches(n, selector)) || null;
    },
  };
  return { doc, header, claude };
}

// One mounted item with an inert interval and a settable answer: the mount's own first poll settles on EMPTY,
// then each test sets state.answer and drives mounted.poll() for the reading it wants (a throw is a failed poll).
async function mount(shape = 'desktop') {
  const { doc, header } = makeDoc(shape);
  const state = { answer: EMPTY };
  const intervals = [];
  const mounted = native.mountNativeWarning(doc, {
    fetchJson: async () => { const next = state.answer; if (next instanceof Error) throw next; return next; },
    every: (fn, ms) => { intervals.push({ fn, ms }); return 0; },
  });
  await new Promise(resolve => setImmediate(resolve));
  return { mounted, header, intervals, state };
}

const lines = panel => panel.children[0].children[0].children.filter(node => node.className === 'claude-login-dates');

test('shows at its first good reading with items: one line per item, at most four, then "and N more" and the one command', async () => {
  const { mounted, intervals, state } = await mount();
  assert.equal(intervals.length, 1);
  assert.equal(intervals[0].ms, MIN, 'it polls once a minute');
  assert.equal(intervals[0].ms, native.POLL_MS);
  assert.equal(mounted.box.hidden, true, 'nothing open, nothing shown');
  state.answer = SIX;
  await mounted.poll();
  assert.equal(mounted.box.hidden, false, 'shown at the first good reading, with no grace at all');
  assert.equal(mounted.trigger.textContent, '🧬 Runtime compatibility needs review ▾');
  assert.equal(mounted.trigger.title, 'Show what needs review and oc.sh native status');
  assert.equal(mounted.panel.hidden, true, 'the compact item starts collapsed');
  const row = mounted.panel.children[0];
  assert.equal(row.className, 'claude-login-warning');
  assert.equal(row.getAttribute('data-login-mode'), 'native-surface');
  assert.equal(row.getAttribute('data-flashing'), 'false');
  assert.equal(row.children[0].children[0].tagName, 'STRONG');
  assert.equal(row.children[0].children[0].textContent, '🧬 Runtime compatibility needs review');
  const dates = lines(mounted.panel);
  assert.equal(dates.length, 5, 'four item lines and the "and 2 more" line');
  assert.deepEqual(dates.slice(0, 4).map(node => node.textContent), ['problem 1', 'problem 2', 'problem 3', 'problem 4']);
  assert.equal(dates[4].textContent, 'and 2 more');
  assert.equal(mounted.panel.querySelector('code').textContent, 'oc.sh native status');
  assert.equal(row.children[1].className, 'claude-login-actions');
  // The trigger toggles only its own overlay.
  mounted.trigger.dispatchEvent({ type: 'click', target: mounted.trigger, stopPropagation() {} });
  assert.equal(mounted.panel.hidden, false);
  assert.equal(mounted.trigger.textContent, '🧬 Runtime compatibility needs review ▴');
  assert.equal(mounted.trigger.title, 'Hide runtime compatibility details');
  mounted.trigger.dispatchEvent({ type: 'click', target: mounted.trigger, stopPropagation() {} });
  assert.equal(mounted.panel.hidden, true);
});

test('the line is item.say, or item.key when it has no say; unread alone is not a problem and shows nothing', async () => {
  const { mounted, state } = await mount();
  state.answer = KEY_ONLY;
  await mounted.poll();
  assert.equal(mounted.box.hidden, false);
  assert.deepEqual(lines(mounted.panel).map(node => node.textContent), ['service:payload-proxy'], 'say || key, exactly');
  state.answer = { schemaVersion: 1, ok: true, readAt: T0,
    reading: { schema: 1, at: T0 / 1000, inventory: null, items: [], unread: ['host', 'manager'], runtimes: {} } };
  await mounted.poll();
  assert.equal(mounted.box.hidden, true, 'only unread names: nothing to review here');
  assert.equal(mounted.panel.children.length, 0);
});

test('a failed poll shows its own visible status read error at once, never a silent miss; a good reading hides or restores', async () => {
  const { mounted, state } = await mount();
  state.answer = TWO;
  await mounted.poll();
  assert.equal(mounted.box.hidden, false);
  state.answer = new Error('network down');
  await mounted.poll();
  assert.equal(mounted.box.hidden, false, 'a failed read keeps a visible item, now its own read error');
  let row = mounted.panel.children[0];
  assert.equal(row.getAttribute('data-login-mode'), 'native-read-error');
  assert.equal(row.getAttribute('data-read-error'), 'true');
  assert.match(row.text, /Runtime compatibility could not be read[\s\S]*network down/);
  state.answer = { ok: false, error: 'oc.sh native status --json gave no output (exit 1)' };
  await mounted.poll();
  row = mounted.panel.children[0];
  assert.equal(row.getAttribute('data-login-mode'), 'native-read-error');
  assert.match(row.text, /could not be read[\s\S]*oc\.sh native status --json gave no output \(exit 1\)/);
  state.answer = null;
  await mounted.poll();
  row = mounted.panel.children[0];
  assert.equal(row.getAttribute('data-login-mode'), 'native-read-error');
  assert.match(row.text, /the pane answered no JSON/);
  // A good reading with items restores the review item at once.
  state.answer = TWO;
  await mounted.poll();
  row = mounted.panel.children[0];
  assert.equal(row.getAttribute('data-login-mode'), 'native-surface');
  assert.equal(row.getAttribute('data-read-error'), null);
  assert.equal(mounted.box.hidden, false);
  // A good empty reading hides the item and clears the rows.
  state.answer = EMPTY;
  await mounted.poll();
  assert.equal(mounted.box.hidden, true);
  assert.equal(mounted.panel.children.length, 0);
});

test('a good reading empties it at once, and one more good reading with items brings it back', async () => {
  const { mounted, state } = await mount();
  state.answer = TWO;
  await mounted.poll();
  assert.equal(mounted.box.hidden, false);
  state.answer = EMPTY;
  await mounted.poll();
  assert.equal(mounted.box.hidden, true, 'a good empty reading hides and clears it immediately');
  assert.equal(mounted.panel.children.length, 0);
  state.answer = FIVE;
  await mounted.poll();
  assert.equal(mounted.box.hidden, false);
  assert.equal(lines(mounted.panel).length, 5, 'four lines and "and 1 more"');
  assert.equal(lines(mounted.panel)[4].textContent, 'and 1 more');
});

test('nothing in the item acts: no button, link, form or field anywhere outside its own trigger', async () => {
  const { mounted, state } = await mount();
  state.answer = TWO;
  await mounted.poll();
  const forbidden = ['BUTTON', 'A', 'FORM', 'INPUT', 'SELECT', 'TEXTAREA', 'LINK'];
  const walk = node => [node, ...node.children.flatMap(walk)];
  const inside = walk(mounted.box).filter(node => node !== mounted.trigger);
  assert.deepEqual(inside.filter(node => forbidden.includes(node.tagName)).map(node => node.tagName), []);
  assert.equal(inside.filter(node => node.attributes.href || node.attributes.action || node.attributes.onclick).length, 0);
  assert.equal(inside.filter(node => node.getAttribute('contenteditable') !== null).length, 0);
  assert.equal(mounted.panel.querySelector('code').textContent, 'oc.sh native status', 'the one command, as text');
});

test('the phone mount puts the same row in its box, with no trigger and no panel', async () => {
  const { mounted, state } = await mount('phone');
  state.answer = TWO;
  await mounted.poll();
  assert.equal(mounted.trigger, undefined);
  assert.equal(mounted.panel, undefined);
  assert.equal(mounted.box.className, 'claude-login-header backup-warning');
  assert.equal(mounted.box.children.length, 1);
  assert.equal(mounted.box.children[0].getAttribute('data-login-mode'), 'native-surface');
  assert.match(mounted.box.text, /Runtime compatibility needs review.*holds 8 name.*oc\.sh native status/);
});
