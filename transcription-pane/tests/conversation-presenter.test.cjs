'use strict';

// U25 acceptance: actual sessions/model/tracker bytes, with a DOM operation journal.
// This journal proves ordering and alternation, not browser layout counts or pixels.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const H = require('./conversation-harness.cjs');
const root = path.join(__dirname, '../static');
const source = name => fs.readFileSync(path.join(root, name), 'utf8');
const viewerSource = source('sessions.js');
const publicNames = ['RAIL_SLOTS', 'createConversationPresenter', 'placeReadEnd', 'readEndHost'];
const slots = ['reply', 'speak', 'read', 'note', 'star', 'more'];

function journalDOM() {
  const log = [], ids = new Map(), observers = [], callbacks = new Map();
  let sequence = 0, dirty = false, selected = null, doc;
  const record = (kind, node, action, detail) => {
    const entry = {kind, node, action, detail};
    if (kind === 'write' && node?.id !== 'history-viewport') dirty = true;
    if (kind === 'read') { entry.flush = dirty; dirty = false; }
    log.push(entry);
    return entry;
  };
  const inside = (parent, node) => {
    for (let at = node; at; at = at.parentNode) if (at === parent) return true;
    return false;
  };
  class Element {
    constructor(tag = 'div') {
      this.nodeType = 1; this.tagName = tag.toUpperCase(); this.uid = ++sequence;
      this.children = []; this.parentNode = null; this.attrs = new Map(); this.events = new Map();
      this._content = ''; this._classes = new Set(); this._top = 0; this._height = 100;
      this._scroll = 0; this.hidden = false; this.value = ''; this.open = false;
      this.dataset = new Proxy({}, {set: (object, key, value) => {
        if (object[key] !== value) record('write', this, 'dataset ' + key, value);
        object[key] = value; return true;
      }, deleteProperty: (object, key) => {
        if (Object.hasOwn(object, key)) record('write', this, 'delete dataset ' + key);
        delete object[key]; return true;
      }});
      this.style = new Proxy({setProperty: (key, value) => this.setAttribute('style:' + key, value),
        removeProperty: key => this.removeAttribute('style:' + key)}, {set: (object, key, value) => {
        if (object[key] !== value) record('write', this, 'style ' + key, value);
        object[key] = value; return true;
      }});
      this.classList = {
        contains: key => this._classes.has(key),
        add: (...keys) => { for (const key of keys) this.classList.toggle(key, true); },
        remove: (...keys) => { for (const key of keys) this.classList.toggle(key, false); },
        toggle: (key, force = !this._classes.has(key)) => {
          if (this._classes.has(key) !== !!force) record('write', this, 'class ' + key, !!force);
          if (force) this._classes.add(key); else this._classes.delete(key);
          return !!force;
        },
      };
    }
    get ownerDocument() { return doc; }
    get childNodes() { return this.children; }
    get firstChild() { return this.children[0] || null; }
    get lastChild() { return this.children.at(-1) || null; }
    get firstElementChild() { return this.firstChild; }
    get lastElementChild() { return this.lastChild; }
    get previousSibling() {
      return this.parentNode?.children[this.parentNode.children.indexOf(this) - 1] || null;
    }
    get nextSibling() {
      return this.parentNode?.children[this.parentNode.children.indexOf(this) + 1] || null;
    }
    get previousElementSibling() { return this.previousSibling; }
    get nextElementSibling() { return this.nextSibling; }
    get isConnected() { return this === doc.body || !!this.parentNode?.isConnected; }
    get className() { return [...this._classes].join(' '); }
    set className(value) {
      if (this.className !== value) record('write', this, 'className', value);
      this._classes = new Set(String(value).split(/\s+/).filter(Boolean));
    }
    get textContent() { return this._content + this.children.map(child => child.textContent).join(''); }
    set textContent(value) {
      value = String(value ?? '');
      if (this.textContent === value && !this.children.length) return;
      record('write', this, 'textContent', value);
      for (const child of this.children) child.parentNode = null;
      this.children = []; this._content = value;
    }
    append(...nodes) {
      for (const node of nodes) {
        if (node.tagName === 'FRAGMENT') { this.append(...node.children.slice()); continue; }
        node.remove(); node.parentNode = this; this.children.push(node);
        record('write', this, 'append', node);
      }
    }
    prepend(node) {
      node.remove(); node.parentNode = this; this.children.unshift(node);
      record('write', this, 'prepend', node);
    }
    insertBefore(node, next) {
      if (!next) { this.append(node); return node; }
      node.remove(); node.parentNode = this; this.children.splice(this.children.indexOf(next), 0, node);
      record('write', this, 'insertBefore', node); return node;
    }
    replaceChildren(...nodes) {
      record('write', this, 'replaceChildren');
      for (const child of this.children) child.parentNode = null;
      this.children = []; this._content = ''; this.append(...nodes);
    }
    replaceWith(node) {
      const parent = this.parentNode; if (!parent) return;
      parent.insertBefore(node, this); this.remove();
    }
    remove() {
      if (!this.parentNode) return;
      const parent = this.parentNode;
      parent.children.splice(parent.children.indexOf(this), 1); this.parentNode = null;
      record('write', parent, 'remove', this);
    }
    setAttribute(key, value) {
      value = String(value);
      if (this.attrs.get(key) !== value) record('write', this, 'attribute ' + key, value);
      this.attrs.set(key, value);
    }
    getAttribute(key) { return this.attrs.get(key) ?? null; }
    removeAttribute(key) {
      if (this.attrs.has(key)) record('write', this, 'remove attribute ' + key);
      this.attrs.delete(key);
    }
    toggleAttribute(key, force = !this.attrs.has(key)) {
      if (force) this.setAttribute(key, ''); else this.removeAttribute(key);
      return !!force;
    }
    addEventListener(name, callback) {
      if (!this.events.has(name)) this.events.set(name, []);
      this.events.get(name).push(callback);
    }
    dispatchEvent(event) {
      event.target ||= this;
      this['on' + event.type]?.(event);
      for (const callback of this.events.get(event.type) || []) callback(event);
      return true;
    }
    click() { this.dispatchEvent({type: 'click', preventDefault() {}, stopPropagation() {}}); }
    focus() { doc.activeElement = this; }
    contains(node) { return inside(this, node); }
    closest(selector) {
      for (let at = this; at; at = at.parentNode) if (at.matches(selector)) return at;
      return null;
    }
    matches(selector) {
      if (selector === ':popover-open') return false;
      return selector.split(',').some(part => {
        const value = part.trim();
        if (value === '[hidden]') return this.hidden;
        if (value.startsWith('#')) return this.id === value.slice(1);
        if (value.startsWith('.')) return this.classList.contains(value.slice(1));
        return value.toUpperCase() === this.tagName;
      });
    }
    querySelectorAll(selector) {
      const found = [];
      for (const child of this.children) {
        if (child.matches(selector)) found.push(child);
        found.push(...child.querySelectorAll(selector));
      }
      return found;
    }
    querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
    hidePopover() {}
    _rect() {
      if (this.classList.contains('seen-end') && this.parentNode) {
        const row = this.parentNode._rect();
        return {top: row.bottom - 1, bottom: row.bottom, left: 0, right: 300, width: 300, height: 1};
      }
      let top = this._top, height = this._height;
      if (this.parentNode?.id === 'history-events')
        top = this.parentNode.children.indexOf(this) * height - el('history-viewport')._scroll;
      if (this.id === 'history-viewport') { top = 0; height = 200; }
      return {top, bottom: top + height, left: 0, right: 300, width: 300, height};
    }
    getBoundingClientRect() { record('read', this, 'getBoundingClientRect'); return this._rect(); }
    getClientRects() {
      record('read', this, 'getClientRects');
      return this.isConnected && !this.hidden ? [this._rect()] : [];
    }
    get offsetHeight() { record('read', this, 'offsetHeight'); return this._height; }
    get offsetWidth() { record('read', this, 'offsetWidth'); return 300; }
    get offsetParent() { return this.hidden ? null : this.parentNode; }
    get clientHeight() { record('read', this, 'clientHeight'); return this.id === 'history-viewport' ? 200 : this._height; }
    get clientWidth() { record('read', this, 'clientWidth'); return 300; }
    get clientTop() { return 0; }
    get scrollHeight() {
      record('read', this, 'scrollHeight');
      return this.id === 'history-viewport' ? el('history-events').children.length * 100 : this._height;
    }
    get scrollTop() { record('read', this, 'scrollTop'); return this._scroll; }
    set scrollTop(value) {
      // Use the fake dimensions directly: clamping must not add a journalled geometry read.
      const maximum = this.id === 'history-viewport' ? el('history-events').children.length * 100 - 200 : 0;
      this._scroll = Math.max(0, Math.min(value, maximum)); record('scroll', this, 'scrollTop', value);
    }
  }
  const el = name => {
    if (!ids.has(name)) {
      const node = new Element(); node.id = name; ids.set(name, node);
      if (doc?.body) doc.body.append(node);
    }
    return ids.get(name);
  };
  const win = {location: {origin: 'http://127.0.0.1:18001'}, addEventListener() {},
    getComputedStyle: () => ({lineHeight: '20px', getPropertyValue: () => ''})};
  doc = {hidden: false, defaultView: win, getElementById: el,
    createElement: tag => new Element(tag), createDocumentFragment: () => new Element('fragment'),
    addEventListener: (name, callback) => callbacks.set(name, callback),
    getSelection: () => ({isCollapsed: !selected, rangeCount: selected ? 1 : 0,
      anchorNode: selected, focusNode: selected,
      getRangeAt: () => ({intersectsNode: node => inside(node, selected) || inside(selected, node)})}),
    hasFocus: () => true};
  doc.body = new Element('body'); doc.documentElement = new Element('html'); doc.activeElement = doc.body;
  const frame = new Element('iframe'); doc.body.append(frame); win.frameElement = frame;
  win.parent = win; win.IntersectionObserver = class {
    constructor(callback) { this.callback = callback; this.ends = []; observers.push(this); }
    observe(end) { this.ends.push(end); record('observe', end, 'observe'); }
  };
  el('history-viewport').append(el('history-events'));
  return {doc, win, el, log, record, observers, select: node => { selected = node; },
    clear() { log.length = 0; dirty = false; }};
}

function actualFactory({tracker = 'current', rows = 0, limits = {}} = {}) {
  const dom = journalDOM(), data = H.makeScaleFixture({source: 'host-replay', rows: Math.max(1, rows)});
  data.descriptor.realRole = 'manager';
  if (!rows) data.events = [];
  const reader = H.makeReader({fixtures: [data], origin: 'http://127.0.0.1:18001'});
  const clock = {Date, performance, now: () => Date.now(), setInterval() {}, clearInterval() {},
    setTimeout: (fn, ms) => ms === 0 ? (queueMicrotask(fn), 0) : 0, clearTimeout() {},
    requestAnimationFrame: fn => (queueMicrotask(() => fn(0)), 0), cancelAnimationFrame() {}};
  const ctx = {TextEncoder, TextDecoder, URL, URLSearchParams, AbortController, Response,
    Date, performance, queueMicrotask, setTimeout: clock.setTimeout, clearTimeout() {}, setInterval() {}};
  vm.createContext(ctx);
  for (const name of ['conversation-row.js', 'conversation.js', 'conversation-reader.js', 'seen-latest.js'])
    vm.runInContext(source(name), ctx, {filename: name});
  const modelAPI = ctx.opcConversation, projection = ctx.opcConversationRow, seenAPI = ctx.opcSeenLatest;
  let model, realTracker, pulses = 0;
  ctx.opcConversationRow = Object.freeze({...projection, projectEvent(record, descriptor) {
    dom.record('facts', null, record.recordRef, record);
    return projection.projectEvent(record, descriptor);
  }});
  ctx.opcConversation = Object.freeze({...modelAPI, createConversation(options) {
    model = modelAPI.createConversation(options);
    return {...model, subscribe(listener) {
      return model.subscribe(patch => {
        dom.record('publication', null, 'begin', patch);
        try { return listener(patch); }
        finally { dom.record('publication', null, 'end', patch); }
      });
    }};
  }});
  if (tracker === 'fallback') delete ctx.opcSeenLatest;
  else ctx.opcSeenLatest = Object.freeze({...seenAPI, create(viewport, options) {
    realTracker = seenAPI.create(viewport, options);
    const forwarded = {...realTracker, track(node, options) {
      const entry = dom.record('track', node, 'begin', {...options});
      entry.arrived = realTracker.track(node, options);
      dom.record('track', node, 'end', entry.arrived);
      return entry.arrived;
    }};
    if (tracker === 'legacy') delete forwarded.attach;
    else if (typeof realTracker.attach === 'function') forwarded.attach = node => {
      dom.record('attach', node, 'caller');
      return realTracker.attach(node);
    };
    return Object.freeze(forwarded);
  }, pulseBadge(badge) { pulses++; dom.record('pulse', badge, 'pulse', {...badge.dataset}); }});
  for (const file of ['../../chrome-extension/codenomad-session-watcher/tool-record-text.js',
    '../../chrome-extension/codenomad-session-watcher/tool-preview-core.js'])
    vm.runInContext(fs.readFileSync(path.join(__dirname, file), 'utf8'), ctx, {filename: file});
  vm.runInContext(viewerSource, ctx, {filename: 'sessions.js'});
  const api = ctx.opcClaudeHistory.create(dom.doc, {reader: reader.actor('desktop', 'u25-node'), clock, limits});
  const event = (seq, fields = {}) => ({seq, recordRef: 'u25-' + seq, uuid: 'native-u25-' + seq,
    rowId: 'u25-' + seq, kind: 'assistant', status: 'stored', scope: 'main', partial: false,
    semanticKind: 'assistant', prose: {availability: 'stored', hasProse: true},
    text: 'Exact fixture words ' + seq, textBytes: 30, calls: [], thinking: [], ...fields});
  return {...dom, api, ctx, data, reader, event, get model() { return model; },
    get tracker() { return realTracker; }, get pulses() { return pulses; },
    async open() { await api.browse(data.descriptor, null, null, {readOnly: true}); dom.clear(); },
    patch(events, mode = 'delta', epoch = data.epoch) {
      api.reconcile(events, mode, epoch);
      for (const row of api.state.rows.values()) row.node.testKey = row.key;
      return publication(dom.log);
    }};
}

function publication(log) {
  const begin = log.findIndex(entry => entry.kind === 'publication' && entry.action === 'begin' &&
    ['rows', 'repaint', 'close'].includes(entry.detail.phase));
  assert.notEqual(begin, -1, 'actual model must publish a row/repaint/close patch');
  const end = log.findIndex((entry, index) => index > begin && entry.kind === 'publication' && entry.action === 'end');
  assert.notEqual(end, -1, 'actual subscriber must return');
  return log.slice(begin, end + 1);
}
const begins = (log, kind) => log.filter(entry => entry.kind === kind && entry.action !== 'end');
const names = entries => entries.map(entry => entry.node.testKey);
const plain = value => JSON.parse(JSON.stringify(value));
const rowWrites = entries => entries.filter(entry => entry.kind === 'write' &&
  (entry.node.tagName === 'ARTICLE' || entry.node.closest?.('article')));

test('U25 P2.1 actual presentRun writes, attaches, anchors, then samples', async () => {
  for (const following of [false, true]) {
    const f = actualFactory(); await f.open();
    f.patch([f.event(10), f.event(11)]);
    f.api.setFollow(following, {byScroll: true}); f.clear();
    const log = f.patch([f.event(9), f.event(10, {text: 'Repainted words'}), f.event(12)]);
    const attached = begins(log, 'attach'), sampled = begins(log, 'track');
    assert.equal(attached.length, 3, 'P2.1 missing explicit caller attach phase');
    assert.equal(sampled.length, 3);
    const firstAttach = log.indexOf(attached[0]), lastAttach = log.indexOf(attached.at(-1));
    const firstTrack = log.indexOf(sampled[0]);
    const lastTrack = log.findLastIndex(entry => entry.kind === 'track' && entry.action === 'end');
    const geometry = log.findIndex((entry, index) => index > lastAttach && index < firstTrack && entry.kind === 'read');
    assert.ok(geometry > lastAttach, 'anchor or Following must run between attach and sample');
    assert.ok(rowWrites(log.slice(0, firstTrack)).filter(entry =>
      !entry.node.classList.contains('seen-end') && !(entry.detail?.classList?.contains('seen-end')))
      .every(entry => log.indexOf(entry) < firstAttach), 'paint/classify/activity writes must finish before attach');
    assert.equal(rowWrites(log.slice(firstTrack, lastTrack + 1)).length, 0,
      'no sentinel or other row write may occur between samples');
  }
});

test('U25 P2.2 registration census excludes held, removed, foreign and untouched rows', async () => {
  const f = actualFactory({limits: {maxResidentRows: 4}}); await f.open();
  f.patch([f.event(10), f.event(11), f.event(12)]);
  const held = f.api.state.rows.get('u25-11'), untouched = f.api.state.rows.get('u25-12');
  f.select(held.prose); f.api.setFollow(false, {byScroll: true}); f.clear();
  const log = f.patch([f.event(9), f.event(10, {text: 'Changed unheld prose'}),
    f.event(11, {text: 'Current held facts'}), f.event(13)]);
  const patch = log[0].detail, eligible = [...patch.head, ...patch.paint, ...patch.tail];
  assert.deepEqual(names(begins(log, 'track')), plain(eligible));
  assert.ok(!begins(log, 'track').some(entry => entry.node === held.node || entry.node === untouched.node));
  const old = new Set([...f.api.state.rows.values()].map(row => row.node));
  f.select(null); await f.api.browse(f.data.descriptor, null, null, {readOnly: true}); f.clear();
  f.patch([f.event(20)]);
  assert.ok(begins(f.log, 'track').every(entry => !old.has(entry.node)), 'retired-view nodes are not registered');
  assert.deepEqual(names(begins(log, 'attach')), plain(eligible), 'P2.2 explicit attach census is missing');
});

test('U25 P2.3 live and version arguments remain those of the actual patch', async () => {
  const f = actualFactory(); await f.open(); f.patch([f.event(10)]); f.clear();
  for (const mode of ['older', 'delta', 'summary']) {
    const event = f.event(10, {text: 'Argument witness ' + mode});
    const log = f.patch([event], mode);
    for (const entry of begins(log, 'track')) {
      const row = [...f.api.state.rows.values()].find(row => row.node === entry.node);
      assert.equal(entry.detail.version, row.signature);
      assert.equal(entry.detail.live, mode === 'delta' || mode === 'summary' && f.api.state.loadingMode === 'delta');
    }
    f.clear();
  }
  const head = f.patch([f.event(9)], 'older');
  assert.ok(begins(head, 'track').every(entry => entry.detail.live === false));
});

test('U25 P2.4 fallback and pre-attach trackers keep single-call behaviour; current tracker gets attach', async () => {
  for (const tracker of ['fallback', 'legacy', 'current']) {
    const f = actualFactory({tracker}); await f.open();
    const log = f.patch([f.event(1), f.event(2)]);
    if (tracker === 'fallback') assert.equal(begins(log, 'attach').length, 0);
    else {
      assert.equal(begins(log, 'track').length, 2);
      assert.equal(begins(log, 'attach').length, tracker === 'current' ? 2 : 0,
        'P2.4 the attach-capable caller arm must explicitly attach');
    }
  }
});

test('U25 P2.5 facts precede actual paint and held-only rebound does not register', async () => {
  const f = actualFactory(); await f.open(); f.patch([f.event(10), f.event(11)]);
  const row = f.api.state.rows.get('u25-10'), words = row.prose.textContent;
  f.select(row.prose); f.clear();
  const log = f.patch([f.event(10, {text: 'Current selected-row facts', effort: 'high'}),
    f.event(11, {text: 'Changed unselected row'})]);
  assert.equal(row.facts.prose.source, 'Current selected-row facts');
  assert.equal(row.prose.textContent, words);
  const factAt = log.findIndex(entry => entry.kind === 'facts' && entry.action === 'u25-10');
  const paintAt = log.findIndex(entry => entry.kind === 'write');
  assert.ok(factAt >= 0 && factAt < paintAt, 'held facts must be adopted before the actual painter writes');
  assert.ok(!begins(log, 'track').some(entry => entry.node === row.node));
  assert.ok(!begins(log, 'attach').some(entry => entry.node === row.node));
});

test('U25 P2.6 arrival, pulse, newCount and the private call tail keep their decisions', async () => {
  const f = actualFactory(); await f.open(); f.patch([f.event(10)]);
  f.api.setFollow(false, {byScroll: true}); const before = f.api.state.newCount; f.clear();
  const log = f.patch([f.event(11, {partial: true}), f.event(12, {partial: true})]);
  assert.equal(f.api.state.newCount, before + 2);
  const arrived = begins(log, 'track').some(entry => entry.arrived);
  const pulses = log.filter(entry => entry.kind === 'pulse');
  assert.ok(pulses.every(entry => arrived && !!entry.detail.unseen));
  if (arrived && f.el('history-latest-badge').dataset.unseen) assert.equal(pulses.length, 1);
  const start = viewerSource.indexOf('function presentRun('), end = viewerSource.indexOf('function pageStatus(', start);
  const body = viewerSource.slice(start, end);
  assert.match(body, /trackRows\(above,false\)/);
  assert.match(body, /mark\(\);controls\(\);[\s\S]*if\(arrived && badge\?\.dataset\.unseen\)/);
});

test('U25 P2.7 one and one hundred new rows have equal bounded registration alternations', async () => {
  for (const following of [false, true]) {
    const counts = [], traces = [];
    for (const count of [1, 100]) {
      const f = actualFactory(); await f.open(); f.patch([f.event(100)]);
      f.api.setFollow(following, {byScroll: true}); f.clear();
      const log = f.patch(Array.from({length: count}, (_, index) => f.event(101 + index)), 'forward');
      const flushes = log.filter(entry => entry.kind === 'read' && entry.flush);
      counts.push(flushes.length);
      traces.push({count, log});
    }
    assert.equal(counts[0], counts[1],
      'a counted initial flush must not become a per-row loop: ' + JSON.stringify({following, counts}));
    for (const {count, log} of traces) {
      assert.equal(begins(log, 'attach').length, count, 'P2.7 caller attach phase is absent');
      const samples = begins(log, 'track'), first = log.indexOf(samples[0]);
      const last = log.findLastIndex(entry => entry.kind === 'track' && entry.action === 'end');
      assert.equal(rowWrites(log.slice(first, last + 1)).length, 0);
    }
  }
});

test('U25 P2.9 first sampling preserves historical, displayed-live and offscreen-live outcomes', async () => {
  for (const mode of ['historical', 'displayed', 'offscreen', 'hidden']) {
    const f = actualFactory(); await f.open();
    f.api.setFollow(false, {byScroll: true}); f.doc.hidden = mode === 'hidden'; f.clear();
    const log = f.patch([0, 1, 2].map(seq => f.event(seq, {partial: mode !== 'historical'})),
      mode === 'historical' ? 'forward' : 'delta');
    const row = f.api.state.rows.get(mode === 'displayed' ? 'u25-0' : 'u25-2');
    const sample = begins(log, 'track').find(entry => entry.node === row.node);
    const unseen = mode === 'offscreen' || mode === 'hidden';
    assert.equal(sample.arrived, unseen, JSON.stringify({mode, row: row.key,
      rowRect: row.node._rect(), viewport: f.el('history-viewport')._rect(),
      visible: f.el('history-viewport').isConnected, hidden: f.doc.hidden}));
    assert.equal(f.tracker.isSeen(row.node), !unseen, 'first-sample cue after controls: ' + mode);
    assert.equal(f.reader.requests.filter(request => request.method === 'POST').length, 0);
  }
});

test('U25 P2.12 close returns after removals without attach, anchor, sample or pulse', async () => {
  const f = actualFactory(); await f.open(); f.patch([f.event(1)]); f.clear(); f.model.close();
  const log = publication(f.log);
  assert.equal(f.api.state.rows.size, 0);
  assert.equal(begins(log, 'attach').length, 0);
  assert.equal(begins(log, 'track').length, 0);
  assert.equal(log.filter(entry => entry.kind === 'pulse' || entry.kind === 'read').length, 0);
});

test('U25 P2.13 release registers only the latest repaint, not held intermediate updates', async () => {
  const f = actualFactory(); await f.open(); f.patch([f.event(10)]);
  const row = f.api.state.rows.get('u25-10'); f.select(row.prose);
  for (const text of ['Intermediate selected update', 'Latest selected update']) {
    f.clear(); const log = f.patch([f.event(10, {text})]);
    assert.equal(begins(log, 'track').length, 0); assert.equal(begins(log, 'attach').length, 0);
  }
  f.select(null); f.clear(); f.api.flushRepaints();
  const log = publication(f.log), tracked = begins(log, 'track'), attached = begins(log, 'attach');
  assert.equal(tracked.length, 1); assert.equal(tracked[0].node, row.node);
  assert.equal(tracked[0].detail.version, row.signature);
  assert.equal(tracked[0].detail.live, false);
  assert.equal(row.prose.textContent, 'Latest selected update');
  assert.equal(attached.length, 1, 'P2.13 release still needs the explicit attach phase');
});

test('U25 P5.1 prescribed public UMD surface and frozen rail vocabulary', t => {
  const file = path.join(root, 'conversation-presenter.js');
  assert.ok(fs.existsSync(file), 'P5.1 interface absent: conversation-presenter.js has not been implemented');
  const text = fs.readFileSync(file, 'utf8'), common = {module: {exports: {}}, exports: {}};
  vm.runInNewContext(text, common, {filename: file});
  const browser = {}; vm.runInNewContext(text, browser, {filename: file});
  for (const api of [common.module.exports, browser.opcConversationPresenter]) {
    assert.deepEqual(Object.keys(api).sort(), publicNames);
    assert.ok(Object.isFrozen(api)); assert.ok(Object.isFrozen(api.RAIL_SLOTS));
    assert.deepEqual(plain(api.RAIL_SLOTS), slots);
    for (const name of publicNames.filter(name => name !== 'RAIL_SLOTS')) assert.equal(typeof api[name], 'function');
  }
});

function bodyOf(text, name) {
  const marker = new RegExp('\\bfunction\\s+' + name + '\\s*\\(').exec(text);
  if (!marker) return null;
  const start = text.indexOf('{', marker.index); let depth = 0, quote = null, comment = null, escape = false;
  for (let index = start; index < text.length; index++) {
    const char = text[index], next = text[index + 1];
    if (comment === 'line') { if (char === '\n') comment = null; continue; }
    if (comment === 'block') { if (char === '*' && next === '/') { comment = null; index++; } continue; }
    if (quote) {
      if (escape) escape = false; else if (char === '\\') escape = true; else if (char === quote) quote = null;
      continue;
    }
    if (char === '/' && next === '/') { comment = 'line'; index++; continue; }
    if (char === '/' && next === '*') { comment = 'block'; index++; continue; }
    if (['"', "'", '`'].includes(char)) { quote = char; continue; }
    if (char === '{') depth++;
    if (char === '}' && --depth === 0) return text.slice(start + 1, index);
  }
  throw Error('source census could not find the end of ' + name);
}

test('U25 P5.5 old desktop painter bodies are absent or mechanically thin delegates', () => {
  for (const name of ['makeRow', 'updateRow', 'flag', 'paintRead', 'placeReadEnd', 'readEndHost']) {
    const body = bodyOf(viewerSource, name);
    if (body === null) continue;
    assert.match(body, /(?:presenter|Presenter|paintRow|mountRow|placeReadEnd|readEndHost)\s*[.(]/,
      name + ' must forward to the common painter');
    assert.doesNotMatch(body, /\b(?:for|while|do)\b|\bset(?:Timeout|Interval)\s*\(|\b(?:row|state|run|cursor|mark|draft)\.\w+\s*=/,
      name + ' is not a thin delegate');
    assert.doesNotMatch(body, /createElement|element\(|classList|\.append\(|\.textContent\s*=/,
      name + ' retains independent painting');
  }
});

test('U25 P5.6 no independent desktop head, end room or per-device action table remains reachable', () => {
  assert.doesNotMatch(bodyOf(viewerSource, 'makeRow') || '',
    /element\([^;\n]*(?:event-label|event-read-room|event-copy)|const readDot=/);
  assert.doesNotMatch(bodyOf(viewerSource, 'updateRow') || '', /codeCopies|resultMarker|event-thinking|tool-bar/);
  const common = path.join(root, 'conversation-presenter.js');
  assert.ok(fs.existsSync(common), 'P5.6 interface absent: the named common painter is missing');
  assert.match(viewerSource, /opcConversationPresenter/);
});

test('U25 P5.8 both production viewer loaders load the common presenter exactly once in order', () => {
  for (const file of ['sessions.html', 'm-programs.html']) {
    const html = source(file);
    assert.equal((html.match(/<script\b[^>]*src="\/conversation-presenter\.js"/g) || []).length, 1,
      file + ' is missing the presenter dependency');
    assert.ok(html.indexOf('/conversation.js') < html.indexOf('/conversation-presenter.js'));
    assert.ok(html.indexOf('/conversation-presenter.js') < html.indexOf('/sessions.js'));
  }
});

test('U25 P5.9 the dedicated stylesheet is linked by both production viewer documents', () => {
  assert.ok(fs.existsSync(path.join(root, 'conversation-presenter.css')), 'P5.9 common stylesheet is absent');
  for (const file of ['sessions.html', 'm-programs.html'])
    assert.equal((source(file).match(/<link\b[^>]*href="\/conversation-presenter\.css"/g) || []).length, 1, file);
});

test('U25 P5.10 rebuilt-loader census is explicit without adding missing-file tags to base fixtures', () => {
  const files = ['desktop-view.html', 'pane-toggles.html', 'rounds-map.html', 'rounds-pane.html',
    'rounds-pill.html', 'programs-bulk-select-fixture.js', 'message-markdown.html',
    'conversation-notes.html', 'desktop-item-stars.html', 'conversation-width.html'];
  for (const file of files) {
    const text = fs.readFileSync(path.join(__dirname, file), 'utf8');
    assert.match(text, /sessions\.js|historyJS|viewer|app/, file + ' must retain its actual viewer loader');
  }
  assert.match(fs.readFileSync(path.join(__dirname, 'conversation-harness-browser.js'), 'utf8'),
    /querySelectorAll\('script'\)/, 'C13 follows actual page script tags');
});

test('U25 P5.40 role painting no longer treats legacy text as the role authority', () => {
  const rolePaint = bodyOf(viewerSource, 'classify') || '';
  assert.doesNotMatch(rolePaint, /\bf\.text\b/, 'P5.40 legacy text still decides desktop turn roles');
});

test('U25 P5.65 expanded-reader CSS retains its inherited vertical wheel chain', () => {
  const css = source('sessions.css');
  assert.match(css, /#item-stars \.opc-stars-expanded \.opc-stars-regions\s*\{[^}]*overflow-y:auto/);
  assert.match(css, /#item-stars \.opc-stars-expanded \.opc-stars-reader\s*\{[^}]*overscroll-behavior:auto/);
});

test('U25 P5.67 the inherited family-menu host keeps its scoped styles', () => {
  const css = source('sessions.css');
  const baseline = require('node:child_process').execFileSync('git',
    ['show', '1b1d2dc3b1a0b973f69fb9189098fea468cbc0cf:transcription-pane/static/sessions.css'],
    {cwd: path.join(__dirname, '../..'), encoding: 'utf8'});
  const rules = text => [...text.matchAll(/([^{}]+)\{([^{}]*)\}/g)]
    .filter(match => /history-manager-family|manager-family-menu/.test(match[1]))
    .map(match => match[0]);
  assert.ok(rules(baseline).length > 0, 'the actual family host rules must be found');
  assert.deepEqual(rules(css), rules(baseline), 'U47 family-host styling is not painter scope');
});

test('U25 P5.68 existing viewer globals and stamped-key facade entry points remain', () => {
  assert.match(viewerSource, /globalThis\.opcClaudeHistory=Object\.freeze/);
  for (const name of ['opcSidebar', 'opcShowTurn', 'opcCurrentManager', 'opcDesktopView'])
    assert.match(viewerSource, new RegExp('globalThis\\.' + name + '='));
  const facade = source('item-stars.js');
  assert.match(facade, /function itemMenu\(star/);
  assert.match(facade, /function menuControls\(/);
  assert.doesNotMatch(facade, /localStorage\.setItem\([^)]*item-favorites/);
});

test('U25 P5.69 U25 role painting does not walk the whole resident order', () => {
  const body = bodyOf(viewerSource, 'classify') || '';
  // The membership assignment is U26's seam. Only the preceding role painter is judged here.
  const roles = body.split('// The window in conversation order for the rounds')[0];
  assert.doesNotMatch(roles, /for\s*\([^)]*(?:of order|order\.length)/,
    'P5.69 desktop role paint still traverses the whole resident order');
});

test('U25 P5.70 no registration scheduler, cap, safe mode or probe API buys a pass', t => {
  const file = path.join(root, 'conversation-presenter.js');
  if (!fs.existsSync(file)) { t.skip('P5.70 interface absent: candidate common module is not implemented'); return; }
  const text = fs.readFileSync(file, 'utf8');
  assert.doesNotMatch(text, /\b(?:maxResidentRows|safeMode|featureFlag|probeAPI)\b/);
  const present = bodyOf(viewerSource, 'presentRun');
  assert.doesNotMatch(present, /\b(?:setTimeout|setInterval|requestAnimationFrame|queueMicrotask)\s*\(/);
});
