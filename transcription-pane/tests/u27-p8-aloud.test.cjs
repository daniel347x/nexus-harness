// U27 P8 (B1): the shared Rounds painter's aloud callback and its one paint-key slot.
// The actual transcription-pane/static/seen-latest.js paintRounds runs in a Node VM over a minimal document and
// scripted store callbacks; paintRounds is the boundary under test, so no row-building code is copied here.
// At the series base the painter has no aloud option: the icon and slot arms fail on explicit interface
// assertions, while the unchanged-key arm is a preserved behaviour and passes at the base too.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '..', 'static', 'seen-latest.js'), 'utf8');
const WIDTH = 600;

// The smallest element surface paintRounds and its host callbacks touch: a tree, attributes, text, listeners and
// an isConnected state that follows a node actually placed in the connected list. Every mutating method counts, so
// a pass that reuses its rows can be proven to make no DOM call at all.
function matchPart(node, part, root) {
  let text = String(part).trim();
  const direct = /^:scope\s*>\s*/.exec(text);
  if (direct) {
    if (node.parentNode !== root) return false;
    text = text.slice(direct[0].length);
  } else if (/^:scope$/.test(text)) return node === root;
  const match = /^([A-Za-z][\w-]*)?(?:\.([\w-]+))?$/.exec(text);
  if (!match) return false;
  if (match[1] && node.tagName !== match[1].toUpperCase()) return false;
  if (match[2] && !node.className.split(/\s+/).includes(match[2])) return false;
  return true;
}

class Element {
  constructor(tag, doc) {
    this.tagName = String(tag).toUpperCase();
    this.nodeType = 1;
    this.ownerDocument = doc;
    this.parentNode = null;
    this.childNodes = [];
    this.attributes = Object.create(null);
    this.dataset = {};
    this.listeners = Object.create(null);
    this._text = '';
    this._className = '';
    this._connected = false;
    this.ops = 0;
    this.scrollTop = 0;
    this.scrollHeight = 0;
    this.clientHeight = 0;
    this.clientWidth = 0;
    this.style = {setProperty() {}};
  }
  bump() { this.ops += 1; this.ownerDocument.ops += 1; }
  get children() { return this.childNodes; }
  get isConnected() { return this._connected || !!(this.parentNode && this.parentNode.isConnected); }
  get parentElement() { return this.parentNode; }
  get firstChild() { return this.childNodes[0] || null; }
  get lastChild() { return this.childNodes[this.childNodes.length - 1] || null; }
  get nextSibling() {
    const at = this.parentNode ? this.parentNode.childNodes.indexOf(this) : -1;
    return at < 0 ? null : this.parentNode.childNodes[at + 1] || null;
  }
  get previousSibling() {
    const at = this.parentNode ? this.parentNode.childNodes.indexOf(this) : -1;
    return at <= 0 ? null : this.parentNode.childNodes[at - 1];
  }
  get className() { return this._className; }
  set className(value) { this._className = String(value); }
  get textContent() {
    return this.childNodes.length ? this.childNodes.map(child => child.textContent).join('') : this._text;
  }
  set textContent(value) {
    this.bump();
    this._text = String(value);
    for (const child of this.childNodes) child.parentNode = null;
    this.childNodes = [];
  }
  get title() { return this.getAttribute('title') || ''; }
  set title(value) { this.setAttribute('title', value); }
  append(...nodes) {
    this.bump();
    for (const node of nodes) {
      if (node.parentNode) node.parentNode.childNodes = node.parentNode.childNodes.filter(child => child !== node);
      node.parentNode = this;
      this.childNodes.push(node);
    }
  }
  appendChild(node) { this.append(node); return node; }
  insertBefore(node, reference) {
    this.bump();
    if (node.parentNode) node.parentNode.childNodes = node.parentNode.childNodes.filter(child => child !== node);
    node.parentNode = this;
    const at = reference == null ? -1 : this.childNodes.indexOf(reference);
    if (at < 0) this.childNodes.push(node); else this.childNodes.splice(at, 0, node);
    return node;
  }
  remove() {
    this.bump();
    if (this.parentNode) this.parentNode.childNodes = this.parentNode.childNodes.filter(child => child !== this);
    this.parentNode = null;
  }
  setAttribute(name, value) { this.bump(); this.attributes[name] = String(value); }
  getAttribute(name) { return Object.hasOwn(this.attributes, name) ? this.attributes[name] : null; }
  hasAttribute(name) { return Object.hasOwn(this.attributes, name); }
  removeAttribute(name) { this.bump(); delete this.attributes[name]; }
  toggleAttribute(name, force) {
    this.bump();
    const on = force === undefined ? !Object.hasOwn(this.attributes, name) : !!force;
    if (on) this.attributes[name] = ''; else delete this.attributes[name];
    return on;
  }
  addEventListener(type, fn) { this.bump(); (this.listeners[type] ||= []).push(fn); }
  removeEventListener(type, fn) {
    this.bump();
    this.listeners[type] = (this.listeners[type] || []).filter(other => other !== fn);
  }
  contains(node) { for (let at = node; at; at = at.parentNode) if (at === this) return true; return false; }
  matches(selector) { return String(selector).split(',').some(part => matchPart(this, part, this)); }
  closest(selector) { for (let at = this; at; at = at.parentNode) if (at.matches?.(selector)) return at; return null; }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  querySelectorAll(selector) {
    const found = [], parts = String(selector).split(',').map(part => part.trim());
    const walk = parent => {
      for (const child of parent.childNodes) {
        if (parts.some(part => matchPart(child, part, this))) found.push(child);
        walk(child);
      }
    };
    walk(this);
    return found;
  }
  dispatch(event) {
    let at = this;
    while (at) {
      for (const fn of (at.listeners[event.type] || []).slice()) fn.call(at, event);
      if (event.cancelBubble || !event.bubbles) break;
      at = at.parentNode;
    }
    return !event.defaultPrevented;
  }
  // One ordinary click, recorded so its default and its propagation can be read back after the handler ran.
  click() {
    const event = {
      type: 'click', bubbles: true, cancelable: true, defaultPrevented: false, cancelBubble: false,
      prevented: 0, stopped: 0,
      preventDefault() { this.defaultPrevented = true; this.prevented += 1; },
      stopPropagation() { this.cancelBubble = true; this.stopped += 1; },
    };
    this.dispatch(event);
    return event;
  }
}

function makeDoc() {
  const doc = {
    ops: 0, hidden: false,
    defaultView: {addEventListener() {}, navigator: {}},
    getSelection: () => ({isCollapsed: true}),
    createElement(tag) { return new Element(tag, doc); },
  };
  return doc;
}

// The painter's own input DTO, built here rather than by any shipped row builder: four rounds, two of them with
// readable user and reply whole-message items, one without a whole target or uuid, and one with a non-string uuid.
function message({seq, uuid, time, text, star = null}) {
  return {seq, uuid, time, star, head: text, tail: text};
}

function roundOf({id, read, seq, readKey, you, reply, wake}) {
  return {id, read, info: {
    seq, epoch: 'epoch-1', readKey, you, reply, star: null, wake,
    tools: 0, start: 100, end: 110, whole: true, final: true, outcome: null,
  }};
}

function rounds() {
  return {
    first: 'B',
    rounds: [
      roundOf({id: 'A', read: true, seq: 1, readKey: 'read-a',
        you: [message({seq: 1, uuid: 'u-a', time: 100, text: 'First question', star: {key: 'msg-a'}})],
        reply: message({seq: 2, uuid: 'r-a', time: 110, text: 'First answer'}),
        wake: {icon: '💬', kind: 'you', label: 'First question'}}),
      roundOf({id: 'B', read: false, seq: 3, readKey: 'read-b',
        you: [message({seq: 3, uuid: 'u-b', time: 120, text: 'Second question'})],
        reply: message({seq: 4, uuid: 'r-b', time: 130, text: 'Second answer'}),
        wake: {icon: '💬', kind: 'you', label: 'Second question'}}),
      roundOf({id: 'C', read: true, seq: 5, readKey: 'read-c',
        you: [message({uuid: 'u-c', time: 140, text: 'No whole target'})],
        reply: message({seq: 6, time: 150, text: 'No uuid'}),
        wake: {icon: '💬', kind: 'you', label: 'Third question'}}),
      roundOf({id: 'D', read: true, seq: 7, readKey: 'read-d',
        you: [message({seq: 7, uuid: 7, time: 160, text: 'Numeric uuid'})],
        reply: message({seq: 8, uuid: 'r-d', time: 170, text: 'Fourth answer'}),
        wake: {icon: '💬', kind: 'you', label: 'Fourth question'}}),
    ],
    live: null,
  };
}

function menuStore(doc, journal = {star: 0}) {
  const store = {
    available: true, gone: () => false,
    isStarred: () => false,
    set() { journal.star += 1; return Promise.resolve(); },
    noteOf: () => '',
  };
  store.itemMenu = () => {
    const node = doc.createElement('button');
    node.type = 'button';
    node.className = 'round-more';
    node.textContent = '⋯';
    return node;
  };
  return store;
}

// A store with notes but no menu: the note text keeps its place in the paint key after the aloud slot.
function noteStore(doc) {
  return {
    available: true, gone: () => false,
    isStarred: () => false,
    noteOf: key => key === 'msg-a' ? 'the note text' : '',
    noteLine(getItem, getHint, className) {
      const node = doc.createElement('div');
      node.className = className;
      return node;
    },
    noteButton(getItem, getHint, className) {
      const node = doc.createElement('button');
      node.className = className;
      return node;
    },
  };
}

function subtreeOps(node) {
  return node.ops + node.childNodes.reduce((sum, child) => sum + subtreeOps(child), 0);
}

function fixture(storeFactory = null) {
  const doc = makeDoc();
  const list = new Element('ul', doc);
  list.id = 'd-rounds-list';
  list.clientWidth = WIDTH;
  list._connected = true;
  const context = {setTimeout, clearTimeout, performance: {now: () => 0}, queueMicrotask: fn => fn()};
  vm.createContext(context);
  vm.runInContext(source, context, {filename: 'seen-latest.js'});
  const data = rounds(), store = storeFactory ? storeFactory(doc) : null;
  const paint = ({aloud = null, jump = () => {}, hold = null, stars, reads = null} = {}) => {
    context.opcSeenLatest.paintRounds(list, data, {
      shown: new Set(), jump, hold, opened: null, you: 'You', onNoteLayout: null, rowSource: null, aloud,
      stars: stars === undefined ? (store ? {store, only: false} : null) : stars, reads,
    });
  };
  const row = key => [...list.children].find(li => li.dataset.key === key) || null;
  const resetOps = () => {
    doc.ops = 0;
    const walk = node => { node.ops = 0; node.childNodes.forEach(walk); };
    walk(list);
  };
  const rowOps = () => list.children.reduce((sum, li) => sum + subtreeOps(li), 0);
  return {doc, list, paint, row, resetOps, rowOps};
}

// Rows whose whole-message item carries a string uuid: A's question and answer, B's question and answer, D's
// answer. C's question has no whole target, C's reply has no uuid, and D's question has a number, not a string.
const ICON_ROWS = ['you:u-a', 'A', 'you:u-b', 'B', 'D'];
const BARE_ROWS = ['you:u-c', 'C', 'you:7'];

test('U27 P8 the painter adds aloud only to rows with a whole-message uuid', async t => {
  await t.test('one button.round-aloud on each readable user and reply row', () => {
    const f = fixture(doc => menuStore(doc)), aloud = () => {};
    f.paint({aloud});
    f.paint({aloud});
    for (const key of ICON_ROWS) {
      const row = f.row(key);
      assert.ok(row, 'the fixture lists row ' + key);
      const icons = row.querySelectorAll('.round-aloud');
      assert.equal(icons.length, 1, 'U27 P8 interface absent: row ' + key + ' carries one .round-aloud button');
      const [button] = icons;
      assert.equal(button.tagName, 'BUTTON', 'the icon is a button');
      assert.equal(button.type, 'button', 'the icon is an ordinary button');
      assert.equal(button.textContent, '🔊', 'the icon reads 🔊');
      assert.equal(button.title, 'Read this message aloud', 'the icon has its title');
      assert.equal(button.getAttribute('aria-label'), 'Read this message aloud', 'the icon has its accessible name');
    }
    for (const key of BARE_ROWS) {
      const row = f.row(key);
      assert.ok(row, 'the fixture lists row ' + key);
      assert.equal(row.querySelectorAll('.round-aloud').length, 0, 'row ' + key + ' gets no icon');
    }
    assert.equal(f.list.querySelectorAll('.round-aloud').length, ICON_ROWS.length,
      'only the rows with a string whole-message uuid are marked');
  });

  await t.test('the icon sits immediately before the ⋯ when the row has one, else last', () => {
    const f = fixture(doc => menuStore(doc));
    f.paint({aloud: () => {}});
    const withMenu = f.row('you:u-a'), more = withMenu.querySelector('.round-more');
    assert.ok(more, 'the fixture row carries its ⋯');
    const before = withMenu.querySelector('.round-aloud');
    assert.ok(before, 'U27 P8 interface absent: the row with a menu has no .round-aloud');
    assert.equal(before.nextSibling, more, 'the icon is the ⋯’s immediate previous sibling');
    assert.equal(more.previousSibling, before);
    const withoutMenu = f.row('A');
    assert.equal(withoutMenu.querySelector('.round-more'), null, 'the reply row has no ⋯');
    const last = withoutMenu.querySelector('.round-aloud');
    assert.ok(last, 'U27 P8 interface absent: the row without a menu has no .round-aloud');
    assert.equal(withoutMenu.lastChild, last, 'without ⋯ the icon is appended as the row’s last child');
  });

  await t.test('a missing whole target or uuid gets no icon', () => {
    const f = fixture(doc => menuStore(doc));
    f.paint({aloud: () => {}});
    const noTarget = f.row('you:u-c');
    assert.equal(noTarget.whole, null, 'the fixture row has no whole-message item');
    assert.equal(noTarget.querySelectorAll('.round-aloud').length, 0, 'no whole target: no icon');
    const noUuid = f.row('C');
    assert.ok(noUuid.whole && noUuid.whole.uuid == null, 'the fixture row’s whole item has no uuid');
    assert.equal(noUuid.querySelectorAll('.round-aloud').length, 0, 'no uuid: no icon');
    const numeric = f.row('you:7');
    assert.equal(typeof numeric.whole?.uuid, 'number', 'the fixture uuid is not a string');
    assert.equal(numeric.querySelectorAll('.round-aloud').length, 0, 'a non-string uuid is not a whole-message uuid');
  });

  await t.test('eligibility needs neither a star nor a menu', () => {
    const f = fixture();
    f.paint({aloud: () => {}});
    assert.equal(f.list.querySelectorAll('.round-more').length, 0, 'no store: no ⋯ anywhere');
    assert.equal(f.list.querySelectorAll('.round-star').length, 0, 'no store: no ☆ anywhere');
    assert.equal(f.list.querySelectorAll('.round-aloud').length, ICON_ROWS.length,
      'the icon still follows the whole-message uuid alone');
  });
});

test('U27 P8 aloud dispatches the exact item without jump hold or mark', async t => {
  await t.test('an ordinary click on the icon passes the row’s own whole item and nothing else', () => {
    const journal = {aloud: [], jump: 0, hold: 0, read: 0, star: 0};
    const f = fixture(doc => menuStore(doc, journal));
    const reads = {available: true, gone: () => false,
      set() { journal.read += 1; return Promise.resolve(); },
      setMany() { journal.read += 1; return Promise.resolve(); }};
    f.paint({
      aloud: item => journal.aloud.push(item),
      jump: () => { journal.jump += 1; },
      hold: () => { journal.hold += 1; },
      reads,
    });
    const row = f.row('A'), button = row.querySelector('.round-aloud');
    assert.ok(button, 'U27 P8 interface absent: the readable row carries no .round-aloud');
    assert.equal(button.isConnected, true, 'the icon is connected in the list');
    let bubbled = 0;
    row.addEventListener('click', () => { bubbled += 1; });
    f.list.addEventListener('click', () => { bubbled += 1; });
    const event = button.click();
    assert.equal(event.prevented, 1, 'the click prevents its default action');
    assert.equal(event.stopped, 1, 'the click stops propagation');
    assert.equal(bubbled, 0, 'the press reaches neither the row nor the list behind it');
    assert.equal(journal.aloud.length, 1, 'the callback is called once');
    assert.equal(journal.aloud[0], row.whole, 'the exact row item object is supplied');
    assert.equal(journal.aloud[0].uuid, 'r-a', 'the supplied item is this row’s message');
    assert.equal(journal.aloud[0].seq, 2);
    assert.equal(journal.jump, 0, 'no jump is invoked');
    assert.equal(journal.hold, 0, 'no hold is invoked');
    assert.equal(journal.read, 0, 'no read setter is invoked');
    assert.equal(journal.star, 0, 'no star setter is invoked');
  });
});

test('U27 P8 aloud changes its key slot and an unchanged key touches no row', async t => {
  await t.test('aloud is one slot right after width, and the note text and later slots keep their places', () => {
    const f = fixture(doc => noteStore(doc));
    f.paint({aloud: () => {}});
    const row = f.row('you:u-a');
    assert.ok(row, 'the fixture lists the noted user row');
    assert.ok(Array.isArray(row.paintKey), 'the painter records each row’s paint key');
    assert.equal(row.paintKey.length, 45,
      'the paint key carries the aloud slot plus the later tag and Desk decision slots');
    assert.equal(row.paintKey[38], 'You', 'the you slot still precedes width');
    assert.equal(row.paintKey[39], WIDTH, 'width stays at its old index');
    assert.equal(row.paintKey[40], true, 'the new slot sits immediately after width');
    assert.equal(row.paintKey[42], 'the note text', 'the note text keeps its fixed slot');
    assert.equal(row.paintKey.at(-1), false, 'the tag offered slot stays last');
    f.resetOps();
    f.paint({aloud: null});
    const off = f.row('you:u-a');
    assert.equal(off, row, 'the key change rewrites the same row element');
    assert.ok(subtreeOps(row) > 0, 'the changed slot repaints the row');
    assert.equal(off.paintKey[39], WIDTH, 'width keeps its index after the toggle');
    assert.equal(off.paintKey[40], false, 'the slot follows the callback');
    assert.equal(off.paintKey[42], 'the note text', 'the note text keeps its place after the toggle');
    assert.equal(off.querySelector('.round-aloud'), null, 'no callback: no icon');
  });

  await t.test('an unchanged key touches no row', () => {
    const f = fixture(doc => noteStore(doc));
    f.paint({aloud: () => {}});
    f.paint({aloud: null});
    const before = [...f.list.children], keys = before.map(li => li.paintKey.slice());
    f.resetOps();
    f.paint({aloud: null});
    const after = [...f.list.children];
    assert.equal(after.length, before.length, 'the same rows stay listed');
    for (let i = 0; i < after.length; i++) {
      assert.equal(after[i], before[i], 'row ' + i + ' is reused in place');
      assert.deepEqual(after[i].paintKey, keys[i], 'row ' + i + ' keeps its unchanged key');
    }
    assert.equal(f.rowOps(), 0, 'no DOM method runs on any row for an unchanged key');
    assert.equal(f.list.ops, 0, 'the list itself is untouched');
  });

  await t.test('noteChanged compares the note-text slot (index 42), not the trailing tags.offered slot', () => {
    const doc = makeDoc();
    const list = new Element('ul', doc);
    list.id = 'd-rounds-list';
    list.clientWidth = WIDTH;
    list._connected = true;
    let noteText = 'initial note', offered = false;
    const context = {
      setTimeout, clearTimeout, performance: {now: () => 0}, queueMicrotask: fn => fn(),
      opcItemTags: {attach() {}, appearance: () => '', chips: () => null, offered: () => offered},
    };
    context.globalThis = context;
    vm.createContext(context);
    vm.runInContext(source, context, {filename: 'seen-latest.js'});
    const data = rounds();
    const store = {
      available: true, gone: () => false, isStarred: () => false,
      noteOf: key => key === 'msg-a' ? noteText : '',
      noteLine(g, h, cls) { const n = doc.createElement('div'); n.className = cls; return n; },
      noteButton(g, h, cls) { const n = doc.createElement('button'); n.className = cls; return n; },
    };
    const paint = () => context.opcSeenLatest.paintRounds(list, data, {
      shown: new Set(), jump: () => {}, hold: null, opened: null, you: 'You',
      stars: {store, only: false}, reads: null,
    });
    paint();
    list._roundSpansStale = false;
    offered = true;
    paint();
    assert.equal(list._roundSpansStale, false, 'toggling tags.offered alone must not flip noteChanged');
    noteText = 'updated note text';
    paint();
    assert.equal(list._roundSpansStale, true, 'changing a row note must mark round spans stale');
  });

  await t.test('rebuilt marks status error keeps stars store usable until gone', () => {
    const f = fixture(doc => {
      const s = noteStore(doc);
      s.available = false;
      s.status = () => 'error';
      return s;
    });
    f.paint();
    const row = f.row('you:u-a');
    assert.ok(row.querySelector('.round-star'), 'stars stay usable on cold read error when not gone');
  });
});
