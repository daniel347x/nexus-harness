'use strict';

// U25 acceptance: actual sessions/model/tracker bytes, with a DOM operation journal.
// This journal proves ordering and alternation, not browser layout counts or pixels.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const H = require('./conversation-harness.cjs');
// The page's boot loader seam: the server's own semantic-kind vocabulary, never a mirror in this test.
const {inject, getMetadata} = require('./_app_metadata_fixture.cjs');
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
    querySelector: selector => doc.body.querySelector(selector),
    querySelectorAll: selector => doc.body.querySelectorAll(selector),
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
  inject(ctx);
  vm.createContext(ctx);
  if (fs.existsSync(path.join(root, 'conversation-presenter.js'))) ctx.document = dom.doc;
  for (const name of ['conversation-row.js', 'conversation.js', 'conversation-reader.js', 'conversation-selection.js', 'seen-latest.js', ...(fs.existsSync(path.join(root, 'conversation-rounds.js')) ? ['conversation-rounds.js'] : []), ...(fs.existsSync(path.join(root, 'conversation-presenter.js')) ? ['conversation-presenter.js'] : [])])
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
      const viewer = /model\.subscribe\((patch=>\{[\s\S]*?\n    })\);/.exec(viewerSource)?.[1];
      if (!viewer) throw new Error('The actual viewer subscription is absent from sessions.js.');
      const identity = Function.prototype.toString.call(listener);
      if (identity !== viewer) return model.subscribe(patch => {
        const start = dom.log.length, direct = /\b(presentRun|attach|track)\s*\(/.exec(identity);
        if (direct) throw new Error('Non-viewer model subscriber attempted ' + direct[1] + ': ' + identity);
        try { return listener(patch); }
        finally {
          const crossed = dom.log.slice(start).find(entry => ['publication', 'attach', 'track'].includes(entry.kind));
          if (crossed) throw new Error('Non-viewer model subscriber reached ' + crossed.kind + ': ' + identity);
        }
      });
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

test('T3-P2b: all four page modules load on the injected server metadata and accept its declared custom kind', () => {
  const payload = getMetadata();
  const meta = {...payload, semantic_kinds: [...payload.semantic_kinds, 'syntheticKind']};
  const sandbox = {console, setTimeout, clearTimeout, setInterval, clearInterval, URL, URLSearchParams, queueMicrotask};
  sandbox.globalThis = sandbox; sandbox.window = sandbox;
  sandbox.opcAppMetadata = {get: () => meta, ready: async () => meta, ...meta};
  const ctx = vm.createContext(sandbox);
  // Exactly the page's boot seam: each module loads before any page dependency exists, and reads the payload at call time.
  for (const file of ['conversation-row.js', 'conversation-presenter.js', 'seen-latest.js', 'note-editor.js'])
    vm.runInContext(fs.readFileSync(path.join(root, file), 'utf8'), ctx, {filename: file});
  assert.equal(ctx.opcConversationRow.projectEvent({uuid: 'ev-1', semanticKind: 'syntheticKind', prose: {text: 'hello'}}).semanticKind,
    'syntheticKind', 'the declared custom kind is accepted verbatim, with no descriptor supplied');
  assert.equal(typeof ctx.opcSeenLatest.noteSummary, 'function', 'the six-line fold preview survives');
  assert.ok(ctx.opcNoteEditor.engine.validNoteParts([{kind: 'dan', authorship_source: 'human_typed', text: 'x', source_refs: []}]).length,
    'typed note parts validate against the server declaration');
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
    ['show', 'e7bc8c9097344efb7c55dfcb920b11dbf16d945e:transcription-pane/static/sessions.css'],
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

// Pass 2b: the presenter is the real module, not the desktop factory. A missing
// module stops only this boundary. Its dependent body is never a behavior pass.
function presenterBoundary(id) {
  assert.ok(fs.existsSync(path.join(root, 'conversation-presenter.js')),
    id + ' interface absent: conversation-presenter.js; dependent body unexecuted');
}

async function inertPresenterFixture({direct = false} = {}) {
  const dom = journalDOM(), hostCalls = [], bindings = [], actionReads = [];
  const data = H.makeScaleFixture({source: 'host-stored', rows: 1, seed: 'u25-inert-host'});
  data.descriptor.realRole = 'manager';
  const original = data.events[0], text = 'Exact **row source** 🌱\n\n```text\nkept spaces  \n```\n';
  const call = {id: 'u25-call', block: 0, callRef: 'call-ref-initial', name: 'Bash',
    status: 'complete', time: original.time, resultTime: original.time + 1,
    inputBytes: 4, outputBytes: 5, previewData: {kind: 'text', text: 'echo fixture'},
    messageId: 'u25-message', partIndex: 0, childSessionId: null, childKey: null,
    star: {key: original.star.key + ':call', ref: 'call-item-ref-initial'}};
  data.events[0] = {...original, kind: 'assistant', semanticKind: 'assistant',
    originKind: 'assistant', prose: {availability: 'stored', hasProse: true},
    text, textBytes: H.bytes(text), calls: [call],
    thinking: [{blockIndex: 0, availability: 'stored', streaming: false, text: 'Kept thinking words.'}]};
  const reader = H.makeReader({fixtures: [data], origin: dom.win.location.origin});
  const transport = reader.actor('presenter', 'inert-host');
  // Extend only this journal instance with the native DOM surface used by the
  // real item facade. Existing T25 journal behavior and cases are untouched.
  const prototype = Object.getPrototypeOf(dom.doc.body);
  Object.defineProperty(prototype, 'parentElement', {get() { return this.parentNode; }});
  prototype.hasAttribute = function (name) { return this.attrs.has(name); };
  Object.defineProperty(prototype, 'tabIndex', {get() {
    return this.hasAttribute('tabindex') ? Number(this.getAttribute('tabindex')) : this.tagName === 'BUTTON' ? 0 : -1;
  }});
  const nativeMatches = prototype.matches;
  prototype.matches = function (selector) {
    if (selector === ':popover-open') return !!this._popoverOpen;
    return nativeMatches.call(this, selector);
  };
  prototype.showPopover = function () { this._popoverOpen = true; };
  prototype.hidePopover = function () { this._popoverOpen = false; };
  const create = dom.doc.createElement;
  dom.doc.createElement = tag => {
    const node = create(tag);
    for (const key of ['hidden', 'open', 'disabled', 'title', 'onclick', 'onkeydown']) {
      let value = node[key];
      Object.defineProperty(node, key, {configurable: true, get: () => value, set(next) {
        dom.record('write', node, 'property ' + key, next); value = next;
      }});
    }
    return node;
  };
  dom.doc.querySelectorAll = selector => dom.doc.body.querySelectorAll(selector);
  dom.doc.querySelector = selector => dom.doc.body.querySelector(selector);
  dom.win.removeEventListener = () => {};
  const ctx = {document: dom.doc, location: dom.win.location, navigator: {}, console,
    TextEncoder, TextDecoder, URL, URLSearchParams, AbortController, Response, Headers,
    Date, performance, queueMicrotask, fetch: transport.fetch,
    setTimeout: () => 0, clearTimeout() {}, setInterval: () => 0, clearInterval() {},
    addEventListener() {}, removeEventListener() {},
    requestAnimationFrame: fn => (queueMicrotask(() => fn(0)), 0), cancelAnimationFrame() {},
    getComputedStyle: dom.win.getComputedStyle, localStorage: H.makeStorage()};
  ctx.window = ctx; ctx.parent = ctx;
  inject(ctx);
  vm.createContext(ctx);
  for (const name of ['conversation-row.js', 'conversation.js', 'conversation-reader.js', 'conversation-selection.js', 'marks.js', 'item-stars.js'])
    vm.runInContext(source(name), ctx, {filename: name});
  for (const name of ['tool-record-text.js', 'tool-preview-core.js'])
    vm.runInContext(fs.readFileSync(path.join(__dirname,
      '../../chrome-extension/codenomad-session-watcher', name), 'utf8'), ctx, {filename: name});
  await ctx.opcItemStars.ready;
  const facade = ctx.opcItemStars, itemActions = {...facade};
  for (const name of ['button', 'noteButton', 'noteLine', 'itemMenu']) itemActions[name] = (...args) => {
    const getter = args[0], binding = {name, read: getter, node: null};
    args[0] = () => {
      const witness = getter();
      actionReads.push({binding, witness: witness && plain(witness)});
      return witness;
    };
    binding.node = facade[name](...args); bindings.push(binding); return binding.node;
  };
  const readState = new Map();
  let copied;
  const record = (member, ...args) => { hostCalls.push({member, args}); };
  // This is exactly PUU051 §2. No test-only member or callback is smuggled into host.
  const host = {
    context() { record('context'); return {descriptor: data.descriptor, backend: 'claude',
      archived: false, subagent: false, sessionRef: data.descriptor.sessionRef,
      scopeRef: data.descriptor.scopeRef, sessionId: null}; },
    tools: {bind(view, witness) { record('tools.bind', view, plain(witness)); },
      time(view) { record('tools.time', view); }},
    geometry: {touch: false},
    focus: null,
    clipboard: {copy(button, value) { record('clipboard.copy', button, value); copied?.(); return Promise.resolve(true); }, direct},
    disclosure: {thinkingOpen(block) { record('disclosure.thinkingOpen', block); return true; }},
    reader: {
      speak(row, part, value) { record('reader.speak', row, part, value); },
      speakWarn(button) { record('reader.speakWarn', button); },
      rowSource(row) { record('reader.rowSource', row); return Promise.resolve(row.event.text); },
    },
  };
  assert.deepEqual(Object.keys(host), ['context', 'tools', 'geometry', 'focus', 'clipboard', 'disclosure', 'reader']);
  const clock = H.makeClock();
  const model = ctx.opcConversation.createConversation({
    reader: ctx.opcConversationReader.createConversationReader({fetch: transport.fetch}),
    clock, schedule: async () => {},
  });
  const {backend, sessionRef, scopeRef} = data.descriptor;
  await model.open({at: 0, binding: {backend, sessionRef, scopeRef}, viewId: data.viewId});
  vm.runInContext(source('conversation-presenter.js'), ctx, {filename: 'conversation-presenter.js'});
  const lib = ctx.opcConversationPresenter;
  const presenter = lib.createConversationPresenter({host, itemActions,
    replyOpener(row) { record('replyOpener', row); },
    rounds: {readOf(row) { return readState.get(row.starData?.key) || null; },
      toggle(row) { record('rounds.toggle', row.starData && plain(row.starData)); }}});
  const current = () => model.lookupRow(original.recordRef);
  return {...dom, ctx, lib, host, hostCalls, bindings, actionReads, reader, model, presenter, data, current,
    project: event => ctx.opcConversationRow.projectEvent(event, data.descriptor),
    nextCopy: () => new Promise(resolve => { copied = resolve; }),
    update(extra) {
      const event = {...current().event, ...extra};
      if (typeof event.text === 'string') event.textBytes = H.bytes(event.text);
      model.reconcile([event], 'delta', current().renderedEpoch);
      return current();
    }};
}

test("U25 P5.2i an inert host's keyed mount and upsert keep one row and current facts", async () => {
  presenterBoundary('P5.2i');
  const f = await inertPresenterFixture(), record = f.current();
  const row = f.presenter.mountRow(record, record.renderedEpoch);
  assert.equal(row.node.parentNode, null, 'mount builds but does not attach or register');
  f.doc.body.append(row.node);
  assert.equal(f.presenter.mountRow(record, record.renderedEpoch), row, 'one view per logical key');
  assert.equal(f.doc.body.children.filter(node => node === row.node).length, 1);
  f.clear();
  assert.equal(f.presenter.upsertRow(row, record), false);
  assert.equal(f.log.filter(entry => entry.kind === 'write').length, 0);
  const changed = f.update({text: 'Current source, not the old paint.', effort: 'high'});
  f.clear(); const painted = row.prose.textContent;
  assert.equal(f.presenter.upsertRow(row, changed), true);
  assert.deepEqual(plain(row.facts), plain(f.project(changed.event)));
  assert.equal(row.event, changed.event);
  assert.equal(row.factsSignature, changed.signature);
  assert.equal(row.prose.textContent, painted);
  assert.equal(f.log.filter(entry => entry.kind === 'write').length, 0, 'upsert writes no DOM');
  assert.equal(f.presenter.upsertRow(row, changed), false, 'the same signature is not a second change');
});

test('U25 P5.2t a task flag reads its server-typed task object, never key: value prose', async () => {
  presenterBoundary('P5.2t');
  const task = {description: 'Typed description', summary: 'Typed summary', task_id: 'task-7', status: 'running'};
  const prose = 'description: prose description\nsummary: prose summary\ntask_id: prose-id\nstatus: prose status';
  const change = {kind: 'task', semanticKind: 'task', isMeta: false, originKind: 'task-notification',
    prose: {availability: 'stored', hasProse: true}, task, text: prose};
  const label = row => row.flag?.children?.[0]?.children?.[1]?.textContent || '';
  const facts = row => row.flag?.children?.[1]?.children?.map(node => node.textContent) || [];
  const claude = await inertPresenterFixture();
  const changed = claude.update(change);
  const flagged = claude.presenter.mountRow(changed, changed.renderedEpoch);
  assert.ok(flagged.flag, 'a task row has no readable prose and shows its flag');
  assert.ok(label(flagged).startsWith('task · Typed description · running'), 'the typed task names and states it');
  assert.doesNotMatch(label(flagged), /prose description|prose summary|prose status/);
  assert.ok(facts(flagged).includes('task-7') && facts(flagged).includes('running'), 'the typed id and status are its facts');
  assert.ok(!facts(flagged).includes('prose-id') && !facts(flagged).includes('prose status'), 'its words are never parsed as key: value lines');
  // The OpenCode shape is a task only because the server still declares that kind, and it is labelled from the task object too.
  const opencode = await inertPresenterFixture();
  const context = opencode.host.context;
  opencode.host.context = () => ({...context.call(opencode.host), backend: 'opencode'});
  const ocChanged = opencode.update(change);
  const ocRow = opencode.presenter.mountRow(ocChanged, ocChanged.renderedEpoch);
  assert.ok(label(ocRow).startsWith('Typed description'), 'the OpenCode task label is the typed description');
  assert.doesNotMatch(label(ocRow), /prose description|OpenCode · task-notification/);
});

test('U25 P5.3i paintRow reuses mounted content nodes', async () => {
  presenterBoundary('P5.3i');
  const f = await inertPresenterFixture(), record = f.current();
  const row = f.presenter.mountRow(record, record.renderedEpoch); f.doc.body.append(row.node);
  const before = {prose: row.prose, thinking: row.thinking[0], body: row.thinking[0].body,
    call: row.calls[0], bar: row.calls[0].node, line: row.calls[0].line};
  const changed = f.update({time: record.time + 1, effort: 'high'});
  f.presenter.upsertRow(row, changed); f.presenter.paintRow(row, changed.rendered, changed.renderedEpoch);
  assert.equal(row.prose, before.prose);
  assert.equal(row.thinking[0], before.thinking); assert.equal(row.thinking[0].body, before.body);
  assert.equal(row.calls[0], before.call); assert.equal(row.calls[0].node, before.bar);
  assert.equal(row.calls[0].line, before.line);
  assert.ok([before.prose, before.body, before.bar].every(node => node.isConnected));
});

test('U25 P5.4i disposeView makes later paint and upsert inert', async () => {
  presenterBoundary('P5.4i');
  const f = await inertPresenterFixture(), record = f.current();
  const row = f.presenter.mountRow(record, record.renderedEpoch); f.doc.body.append(row.node);
  f.presenter.disposeView(row);
  assert.equal(row.node.parentNode, null); assert.equal(row.node.isConnected, false);
  const changed = f.update({text: 'Late disposed delivery.'});
  const words = row.node.textContent, facts = row.facts;
  f.clear(); f.hostCalls.length = 0;
  f.presenter.paintRow(row, changed.rendered, changed.renderedEpoch);
  f.presenter.upsertRow(row, changed);
  assert.equal(row.node.textContent, words); assert.equal(row.facts, facts);
  assert.equal(row.node.parentNode, null);
  assert.equal(f.log.filter(entry => entry.kind === 'write').length, 0);
  assert.equal(f.hostCalls.length, 0, 'no host member is called after disposal');
});

test('U25 P5.7i rail controls bind once and read live row and call witnesses', async () => {
  presenterBoundary('P5.7i');
  const f = await inertPresenterFixture(), record = f.current();
  const row = f.presenter.mountRow(record, record.renderedEpoch); f.doc.body.append(row.node);
  const bindings = f.bindings.slice(), controls = slots.map(name => row.rail[name]).filter(Boolean);
  const listeners = controls.map(node => ({node, onclick: node.onclick, onkeydown: node.onkeydown,
    events: [...node.events].map(([key, functions]) => [key, functions.slice()])}));
  const event = record.event, nextStar = {...event.star, ref: 'row-item-ref-refreshed'};
  const nextCall = {...event.calls[0], callRef: 'call-ref-refreshed',
    star: {...event.calls[0].star, ref: 'call-item-ref-refreshed'}};
  const changed = f.update({star: nextStar, calls: [nextCall]});
  f.presenter.upsertRow(row, changed);
  for (let i = 0; i < 2; i++) f.presenter.paintRow(row, changed.rendered, changed.renderedEpoch);
  assert.deepEqual(f.bindings, bindings, 'repaint does not bind the facade again');
  for (const old of listeners) {
    assert.equal(old.node.onclick, old.onclick); assert.equal(old.node.onkeydown, old.onkeydown);
    assert.deepEqual([...old.node.events], old.events, 'each mounted rail handler is bound once');
  }
  assert.ok(bindings.some(binding => binding.read()?.key === nextStar.key));
  assert.ok(bindings.some(binding => binding.read()?.key === nextCall.star.key));
  for (const binding of bindings) {
    const witness = binding.read();
    assert.deepEqual(plain(witness), witness.key === nextStar.key ? nextStar : nextCall.star,
      binding.name + ' must resolve its own current key and ref');
  }
  for (const star of [nextStar, nextCall.star]) {
    const binding = bindings.find(item => item.name === 'button' && item.read()?.key === star.key);
    assert.ok(binding, 'a real facade button exists for ' + star.key);
    f.actionReads.length = 0; binding.node.click();
    assert.ok(f.actionReads.some(entry => entry.binding === binding &&
      entry.witness.key === star.key && entry.witness.ref === star.ref),
    'the actual facade action reads the refreshed witness at the tap');
  }
});

test('U25 P5.12i call rails have six slots and never a round dot', async () => {
  presenterBoundary('P5.12i');
  const f = await inertPresenterFixture(), record = f.current();
  const row = f.presenter.mountRow(record, record.renderedEpoch);
  assert.deepEqual(plain(f.lib.RAIL_SLOTS), slots);
  for (const call of row.calls) {
    const rail = call.line.querySelector('.opc-rail');
    assert.ok(rail); assert.equal(rail.children.length, 6);
    assert.ok(rail.children.every(node => node.classList.contains('opc-rail-slot')));
    for (const [index, field, className] of [[0, 'reply', 'tool-reply'], [4, 'starNode', 'tool-star'], [5, 'more', 'tool-more']]) {
      if (field === 'reply' && !call.reply) {
        assert.ok(rail.children[index].classList.contains('opc-rail-empty'));
      } else {
        assert.equal(rail.children[index], call[field], slots[index] + ' holds its own applicable call control');
        assert.ok(rail.children[index].classList.contains(className));
      }
    }
    assert.ok(rail.children[3].classList.contains('tool-note-add') ||
      rail.children[3].classList.contains('opc-rail-empty'), 'the note keeps its declared slot even when inapplicable');
    for (const index of [1, 2]) {
      const node = rail.children[index];
      assert.equal(node.tagName, 'SPAN'); assert.ok(node.classList.contains('opc-rail-empty'));
      assert.equal(node.getAttribute('aria-hidden'), 'true');
      assert.equal(node.hasAttribute('tabindex'), false); assert.ok(node.onclick == null);
    }
    assert.equal(call.line.querySelectorAll('.event-read').length, 0);
    assert.equal(rail.children[2].textContent, '', 'a call never gains a round dot');
  }
});

test('U25 P5.64 host disclosure and tool preferences are honoured, not reset', async () => {
  presenterBoundary('P5.64');
  const f = await inertPresenterFixture(), record = f.current();
  const row = f.presenter.mountRow(record, record.renderedEpoch); f.doc.body.append(row.node);
  assert.equal(f.hostCalls.filter(call => call.member === 'disclosure.thinkingOpen').length, 1);
  assert.equal(row.thinking[0].node.open, true, 'new blocks use the host preference');
  row.thinking[0].node.open = false;
  for (let i = 0; i < 2; i++) {
    f.hostCalls.length = 0;
    f.presenter.paintRow(row, record.rendered, record.renderedEpoch);
    assert.equal(row.thinking[0].node.open, false, 'a hand-closed mounted block is not reset');
    assert.equal(f.hostCalls.filter(call => call.member === 'disclosure.thinkingOpen').length, 0);
    const bound = f.hostCalls.filter(call => call.member === 'tools.bind');
    assert.equal(bound.length, record.event.calls.length, 'one activation per call per paint');
    const c = record.event.calls[0], witness = bound[0].args[1];
    assert.equal(bound[0].args[0], row.calls[0]);
    assert.deepEqual(Object.keys(witness).sort(), ['key', 'callRef', 'block', 'id', 'epoch', 'recordRef',
      'name', 'status', 'messageId', 'partIndex', 'childSessionId', 'childKey'].sort());
    for (const key of ['callRef', 'block', 'id', 'name', 'status', 'messageId', 'partIndex', 'childSessionId', 'childKey'])
      assert.equal(witness[key], c[key], 'current call witness field ' + key);
    assert.equal(witness.recordRef, record.event.recordRef); assert.equal(witness.epoch, record.renderedEpoch);
    assert.equal(witness.key, JSON.stringify([f.data.descriptor.sessionRef, f.data.descriptor.scopeRef,
      record.renderedEpoch, record.event.recordRef, c.block, c.id, c.callRef]));
  }
  const changed = f.update({thinking: [...record.event.thinking,
    {blockIndex: 1, availability: 'stored', streaming: false, text: 'A new disclosure.'}]});
  f.hostCalls.length = 0; f.presenter.upsertRow(row, changed);
  f.presenter.paintRow(row, changed.rendered, changed.renderedEpoch);
  assert.equal(f.hostCalls.filter(call => call.member === 'disclosure.thinkingOpen').length, 1);
  assert.equal(row.thinking[0].node.open, false); assert.equal(row.thinking[1].node.open, true);
});

test('U25 P5.32 a transitional direct Copy uses the common trailing slot', async () => {
  presenterBoundary('P5.32');
  const f = await inertPresenterFixture({direct: true}), record = f.current();
  const row = f.presenter.mountRow(record, record.renderedEpoch); f.doc.body.append(row.node);
  const rail = row.label.querySelector('.opc-rail'), direct = rail?.children[5];
  assert.ok(direct); assert.equal(rail.children.length, 6);
  assert.equal(direct.textContent, '⧉'); assert.ok(direct.classList.contains('opc-rail-slot'));
  assert.equal(row.label.children.length, 4, 'metadata and one rail, no additional copy slot');
  assert.ok(row.label.querySelectorAll('.event-copy').every(node => node === direct || direct.contains(node)));
  const changed = f.update({text: '  Current **source** 🌱\n\n```text\nnot rendered text\n```\n'});
  f.presenter.upsertRow(row, changed); f.presenter.paintRow(row, changed.rendered, changed.renderedEpoch);
  f.hostCalls.length = 0; const copied = f.nextCopy(); direct.click(); await copied;
  const copies = f.hostCalls.filter(call => call.member === 'clipboard.copy');
  assert.equal(copies.length, 1); assert.equal(copies[0].args[0], direct);
  assert.equal(copies[0].args[1], changed.event.text);
  assert.equal(rail.children[5], direct); assert.equal(rail.children.length, 6);
});

test('U25 P5.10L rebuilt fixture helpers append available presenter dependencies and are neutral when absent', async () => {
  const files = ['desktop-view.html', 'pane-toggles.html', 'rounds-map.html', 'rounds-pane.html',
    'rounds-pill.html', 'programs-bulk-select-fixture.js', 'message-markdown.html',
    'conversation-notes.html', 'desktop-item-stars.html', 'conversation-width.html'];
  const extract = text => {
    const match = /\bread\s*=\s*(async\s+\w+\s*=>)/.exec(text);
    assert.ok(match, 'the fixture retains its own read helper');
    const start = match.index + match[0].indexOf('async');
    const body = start + match[1].length;
    const end = text[body] === '{' ? text.indexOf('\n    };', body) + '\n    }'.length :
      text.indexOf(';\n', body);
    assert.ok(end > body, 'the exact helper source has a complete boundary');
    return text.slice(start, end);
  };
  const run = async (text, name, available) => {
    const requests = [], base = new URL('http://fixture/static/');
    const fetch = async url => {
      const file = new URL(url).pathname.split('/').at(-1); requests.push(file);
      const extra = /^conversation-presenter\.(?:js|css)$/.test(file);
      const absent = file === 'conversation-rounds.js' || extra && !available;
      return {ok: !absent, status: absent ? 404 : 200, text: async () => 'Exact fixture bytes: ' + file};
    };
    const read = vm.runInNewContext('(' + extract(text) + ')', {URL, base, fetch, window: {}, roundsModule: null});
    return {bytes: await read(name), requests};
  };
  for (const file of files) {
    const text = fs.readFileSync(path.join(__dirname, file), 'utf8');
    const baseline = require('node:child_process').execFileSync('git',
      ['show', '4695cbf83a73d05917f28122aca7c9ab3e628abb:transcription-pane/tests/' + file],
      {cwd: path.join(__dirname, '../..'), encoding: 'utf8'});
    for (const name of ['conversation.js', 'sessions.css', 'sessions.js']) {
      const old = await run(baseline, name, false), absent = await run(text, name, false);
      // U23's required shell bootstrap is separate from the optional presenter dependencies.
      // These three fixtures load selection explicitly outside their read helper.
      const selectionPrelude = name === 'sessions.js' &&
        !['rounds-pane.html', 'programs-bulk-select-fixture.js', 'desktop-item-stars.html'].includes(file) ?
        'Exact fixture bytes: conversation-selection.js\n' : '';
      const expected = selectionPrelude + old.bytes;
      assert.equal(absent.bytes, expected, file + ': absent presenter dependencies add no byte');
      const present = await run(text, name, true);
      const dependency = name === 'conversation.js' ? 'conversation-presenter.js' :
        name === 'sessions.css' ? 'conversation-presenter.css' : null;
      assert.equal(present.bytes, expected + (dependency ? '\nExact fixture bytes: ' + dependency : ''),
        file + ': its own helper appends only the declared dependency');
      assert.equal(present.requests.filter(request => request === dependency).length, dependency ? 1 : 0);
      assert.equal(present.requests.filter(request => request === 'conversation-selection.js').length, selectionPrelude ? 1 : 0);
    }
  }
});
