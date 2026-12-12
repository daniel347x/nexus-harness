/* U23 phone sandbox: the VM DOM, the actual phone shell (static/m.js), the real
 * conversation-reader and item-stars clients, and an inert route family. Extracted
 * from the phoneRules/fakePane pattern of phone-opencode-managers.test.cjs and the
 * plain-object DOM double of claude-damaged-rows.test.cjs, extended here with a real
 * classList, per-node geometry and child placement so the chip strip, viewer chip and
 * Show flash can be observed. This file registers no tests.
 *
 * Inert by construction: no live pane, OpenCode, Claude host, inference, credentials or
 * browser. Every route answers from the facts a test declared; an undeclared route is a
 * visible 404, never a made-up success. Nothing here contacts production 9911.
 */
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { createHash, webcrypto } = require('node:crypto');

// The T12 conditional bootstrap: the actual conversation-selection.js bytes when that asset
// exists, and the unchanged base m.js when it does not. No stub module and no skipped test.
const selectionAssetPath = path.join(__dirname, '../static/conversation-selection.js');
const selectionSource = fs.existsSync(selectionAssetPath) ? fs.readFileSync(selectionAssetPath, 'utf8') : '';

const PHONE = fs.readFileSync(path.join(__dirname, '../static/m.js'), 'utf8');
const READER = fs.readFileSync(path.join(__dirname, '../static/conversation-reader.js'), 'utf8');
const REFINE_DEFAULTS = fs.readFileSync(path.join(__dirname, '../static/refine-defaults.js'), 'utf8');
const REFINE_SETTINGS = fs.readFileSync(path.join(__dirname, '../static/refine-settings.js'), 'utf8');
const REFINE_CORE = fs.readFileSync(path.join(__dirname, '../static/refine-core.js'), 'utf8');
const MARKS = fs.readFileSync(path.join(__dirname, '../static/marks.js'), 'utf8');
const ORDER = fs.readFileSync(path.join(__dirname, '../static/manager-order.js'), 'utf8');
const OPENCODE_MANAGER = fs.readFileSync(path.join(__dirname, '../static/opencode-manager.js'), 'utf8');
const MESSAGE_MARKDOWN = fs.readFileSync(path.join(__dirname, '../static/message-markdown.js'), 'utf8');
const ITEM_STARS = fs.readFileSync(path.join(__dirname, '../static/item-stars.js'), 'utf8');
const STRUCTURE_PASS = fs.readFileSync(path.join(__dirname, '../static/structure-pass.js'), 'utf8');
const DICTATION = fs.readFileSync(path.join(__dirname, '../static/dictation.js'), 'utf8');
const COMPOSER_CORE = fs.readFileSync(path.join(__dirname, '../static/composer-core.js'), 'utf8');
const COMPOSER = fs.readFileSync(path.join(__dirname, '../static/composer.js'), 'utf8');
const COMPOSER_VIEW = fs.readFileSync(path.join(__dirname, '../static/composer-view.js'), 'utf8');
const PHONE_COMPOSER = fs.readFileSync(path.join(__dirname, '../static/phone-composer.js'), 'utf8');
const COMPOSER_DELIVERY = fs.readFileSync(path.join(__dirname, '../static/composer-delivery.js'), 'utf8');

const UUID = n => String(n).padStart(8, '0') + '-0000-4000-8000-000000000000';
const OC_ID = tag => 'ses_' + String(tag).padEnd(12, '0') + 'A'.repeat(14);
const WITNESS = parts => createHash('sha256').update(JSON.stringify(parts)).digest('hex');
const task = () => new Promise(resolve => setImmediate(resolve));

class Storage {
  constructor(seed = null) { this.map = new Map(seed ? seed.map : []); }
  get length() { return this.map.size; }
  key(i) { return [...this.map.keys()][i] ?? null; }
  getItem(k) { return this.map.has(k) ? this.map.get(k) : null; }
  setItem(k, v) { this.map.set(k, String(v)); }
  removeItem(k) { this.map.delete(k); }
}

// One JSON reply a real `fetch` could have produced: text() for the phone's request(), json() for the
// shared OpenCode journal client.
function reply(status, data) {
  const body = JSON.stringify(data);
  return { ok: status < 400, status, headers: {}, text: async () => body, json: async () => JSON.parse(body) };
}

// ---- a VM DOM whose elements are plain objects ------------------------------------------------
function matchesSelector(node, selector) {
  const sel = String(selector || '').trim();
  if (!sel) return false;
  if (sel.startsWith('.')) return node.classList.contains(sel.slice(1));
  if (sel.startsWith('#')) return node.id === sel.slice(1);
  const attr = /^\[([^=\]]+)(?:="([^"]*)")?\]$/.exec(sel);
  if (attr) {
    const name = attr[1];
    const value = name.startsWith('data-') ? node.dataset?.[name.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase())] : node.attributes?.[name];
    return attr[2] === undefined ? value !== undefined && value !== null : String(value) === attr[2];
  }
  return node.tagName === sel.toUpperCase() || node.tagName === sel;
}
function findFirst(node, selector) {
  for (const child of node.children || []) {
    if (matchesSelector(child, selector)) return child;
    const hit = findFirst(child, selector);
    if (hit) return hit;
  }
  return null;
}
function findAll(node, selector, out = []) {
  for (const child of node.children || []) {
    if (matchesSelector(child, selector)) out.push(child);
    findAll(child, selector, out);
  }
  return out;
}

function makeDocument() {
  const elements = new Map();
  const doc = {
    hidden: false, readyState: 'complete', baseURI: 'http://pane.test/m', currentScript: null,
    addEventListener() {}, removeEventListener() {},
    getElementById(id) { if (!elements.has(id)) elements.set(id, makeNode(doc, 'div', id)); return elements.get(id); },
    createElement(tag) { return makeNode(doc, tag); },
    createTextNode(text) { const node = makeNode(doc, '#text'); node.textContent = String(text); return node; },
    querySelector() { return null; }, querySelectorAll() { return []; },
  };
  doc.documentElement = makeNode(doc, 'html', 'documentElement');
  doc.body = makeNode(doc, 'body', 'body');
  doc.elements = elements;
  return doc;
}

function detach(x) {
  const parent = x?.parentNode;
  if (parent) { const at = parent.children.indexOf(x); if (at >= 0) parent.children.splice(at, 1); }
  if (x && typeof x === 'object') x.parentNode = null;
}

function makeNode(doc, tag = 'div', id = '') {
  const classes = new Set();
  const listeners = new Map();
  const node = {
    ownerDocument: doc, tagName: String(tag).toUpperCase(), nodeName: String(tag).toUpperCase(), nodeType: tag === '#text' ? 3 : 1,
    id, children: [], parentNode: null, dataset: {}, attributes: {}, style: {
      setProperty(key, value) { this[key] = String(value); }, getPropertyValue(key) { return String(this[key] ?? ''); },
      removeProperty(key) { delete this[key]; },
    },
    hidden: false, disabled: false, open: false, value: '', textContent: '', innerHTML: '', title: '', type: '', src: '',
    scrollTop: 0, scrollLeft: 0, scrollHeight: 100, clientHeight: 100, clientWidth: 100, clientTop: 0, offsetWidth: 60,
    _top: 0, _height: 0, isConnected: true,
    // One child placement, as a real DOM does it: a moved node leaves its old parent first.
    append(...items) { for (const x of items) { if (!x || typeof x !== 'object') continue; detach(x); x.parentNode = node; node.children.push(x); } },
    prepend(...items) { for (const x of items) { if (!x || typeof x !== 'object') continue; detach(x); x.parentNode = node; node.children.unshift(x); } },
    insertBefore(x, next) {
      if (!x || typeof x !== 'object') return;
      detach(x); x.parentNode = node;
      const at = next ? node.children.indexOf(next) : -1;
      if (at < 0) node.children.push(x); else node.children.splice(at, 0, x);
    },
    replaceChildren(...items) { node.children = []; node.append(...items); },
    remove() {
      const parent = node.parentNode;
      if (!parent) return;
      const at = parent.children.indexOf(node);
      if (at >= 0) parent.children.splice(at, 1);
      node.parentNode = null;
    },
    setAttribute(k, v) { node.attributes[k] = String(v); }, getAttribute(k) { return node.attributes[k] ?? null; },
    removeAttribute(k) { delete node.attributes[k]; }, hasAttribute(k) { return k in node.attributes; },
    toggleAttribute(name, force) {
      const on = force === undefined ? node.getAttribute(name) === null : !!force;
      if (on) node.setAttribute(name, ''); else node.removeAttribute(name);
      return on;
    },
    addEventListener(name, fn) { const list = listeners.get(name) || []; list.push(fn); listeners.set(name, list); node['on' + name] = fn; },
    removeEventListener(name, fn) { const list = listeners.get(name) || []; const at = list.indexOf(fn); if (at >= 0) list.splice(at, 1); },
    dispatchEvent(event) { for (const fn of listeners.get(event?.type) || []) fn(event); if (typeof node['on' + event?.type] === 'function' && !(listeners.get(event?.type) || []).length) node['on' + event.type](event); },
    fire(name, event = { type: name }) { node.dispatchEvent(event); },
    focus() {}, blur() {}, scrollIntoView() {}, setSelectionRange() {}, click() { node.fire('click'); },
    closest(selector) { for (let n = node; n; n = n.parentNode) if (matchesSelector(n, selector)) return n; return null; },
    contains(other) { for (let n = other; n; n = n.parentNode) if (n === node) return true; return false; },
    cloneNode() { return makeNode(doc, tag, id); },
    querySelector(selector) { return findFirst(node, selector); },
    querySelectorAll(selector) { return findAll(node, selector); },
    getClientRects() { return [node.getBoundingClientRect()]; },
    getBoundingClientRect() { const top = node._top || 0, height = node._height || 0; return { top, bottom: top + height, height, left: 0, right: 100, width: 100 }; },
  };
  Object.defineProperty(node, 'className', {
    get() { return [...classes].join(' '); },
    set(value) { classes.clear(); for (const name of String(value || '').split(/\s+/)) if (name) classes.add(name); },
  });
  node.classList = {
    add(...names) { for (const name of names) classes.add(name); },
    remove(...names) { for (const name of names) classes.delete(name); },
    toggle(name, force) { const on = force === undefined ? !classes.has(name) : !!force; if (on) classes.add(name); else classes.delete(name); return on; },
    contains(name) { return classes.has(name); },
    item(i) { return [...classes][i] ?? null; },
    get length() { return classes.size; },
    toString() { return [...classes].join(' '); },
  };
  Object.defineProperty(node, 'firstChild', { get() { return node.children[0] || null; } });
  Object.defineProperty(node, 'lastChild', { get() { return node.children.at(-1) || null; } });
  Object.defineProperty(node, 'nextSibling', {
    get() { const parent = node.parentNode; if (!parent) return null; return parent.children[parent.children.indexOf(node) + 1] || null; },
  });
  Object.defineProperty(node, 'previousSibling', {
    get() { const parent = node.parentNode; if (!parent) return null; return parent.children[parent.children.indexOf(node) - 1] || null; },
  });
  Object.defineProperty(node, 'data', { get() { return node.textContent; }, set(value) { node.textContent = String(value); } });
  Object.defineProperty(node, 'childElementCount', { get() { return node.children.length; } });
  Object.defineProperty(node, 'childNodes', { get() { return node.children; } });
  return node;
}

// ---- the inert route family ------------------------------------------------------------------
function phoneServer() {
  const st = {
    claude: new Map(), opencode: new Map(), history: new Map(), bindings: new Map(), stars: new Map(),
    failures: new Map(), gates: [], requests: [], bindingCalls: [],
  };
  const called = needle => st.requests.some(r => r.url.includes(needle));
  const count = needle => st.requests.filter(r => r.url.includes(needle)).length;

  function addClaude(spec = {}) {
    const uuid = spec.uuid || UUID(st.claude.size + 101);
    const executionId = 'executionId' in spec ? spec.executionId : ('cc-' + uuid);
    const source = spec.source || 'host';
    const sessionRef = spec.sessionRef || ('sess-' + uuid.slice(0, 8));
    const scopeRef = spec.scopeRef || ('scope-' + uuid.slice(0, 8));
    const title = spec.title || ('Manager-Session-' + (st.claude.size + 401));
    const role = 'role' in spec ? spec.role : 'Manager';
    const displayRole = 'displayRole' in spec ? spec.displayRole : (role ? String(role).toLowerCase() : null);
    const roleSource = 'roleSource' in spec ? spec.roleSource : (role ? (source === 'host' ? 'host' : source) : null);
    const generation = spec.generation || 1;
    const events = spec.events || [
      { seq: 0, kind: 'user', uuid: 'user-' + uuid.slice(0, 8), recordRef: 'rec-user-' + uuid.slice(0, 8), text: 'The question', time: 1, calls: [], partial: false, scope: 'main' },
      { seq: 1, kind: 'assistant', uuid: 'reply-' + uuid.slice(0, 8), recordRef: 'rec-reply-' + uuid.slice(0, 8), text: 'The answer', time: 2, calls: [], partial: false, scope: 'main' },
    ];
    const page = {
      schemaVersion: 1, backend: 'claude', source, role: spec.pageRole || 'Manager', executionId: source === 'host' ? executionId : (spec.executionId ?? null),
      generation, sessionRef, scopeRef, fileEpoch: spec.fileEpoch || ('epoch-' + uuid.slice(0, 8)), leafRef: null,
      targetRef: spec.targetRef || ('tref-' + uuid.slice(0, 8)), events,
      eventUpdates: [], summaryUpdates: [], hasMore: false, nextCursor: null,
      deltaCursor: spec.deltaCursor === undefined ? 'delta-' + uuid.slice(0, 8) : spec.deltaCursor,
      rowsAhead: false, status: 'complete', diagnostics: [],
      liveState: { native_session_state: 'idle', primary_turn_open: false },
    };
    const row = {
      backend: 'claude', source, role, displayRole, roleSource, uuid, executionId, generation, sessionRef,
      scopes: [{ label: 'main', scopeRef }], title, sessionLabel: spec.sessionLabel ?? title,
      createdAt: spec.createdAt || 1793000000, lifecycle: spec.lifecycle || 'live',
      targetRef: page.targetRef, capabilities: { nativeInput: true, controls: true, reconnect: true },
      ...(spec.program ? { program: spec.program } : {}),
    };
    const entry = { ...spec, uuid, executionId, source, sessionRef, scopeRef, generation, title, role, page, row, listed: spec.listed !== false };
    st.claude.set(sessionRef, entry);
    return row;
  }

  function addOpenCode(spec = {}) {
    const id = spec.id || OC_ID(st.opencode.size + 1);
    const title = spec.title || ('Manager-Session-' + (st.opencode.size + 501) + '-e');
    const events = spec.events || [
      { seq: 0, kind: 'user', uuid: 'oc-user-' + id.slice(4, 10), recordRef: 'oc-rec-user-' + id.slice(4, 10), text: 'OpenCode question', time: 1, calls: [], partial: false, scope: 'main' },
      { seq: 1, kind: 'assistant', uuid: 'oc-reply-' + id.slice(4, 10), recordRef: 'oc-rec-reply-' + id.slice(4, 10), text: 'OpenCode answer', time: 2, calls: [], partial: false, scope: 'main' },
    ];
    const createdAt = spec.createdAt || 1793019043;
    const witness = WITNESS([id, createdAt, '/w/manager-sessions']);
    const row = {
      backend: 'opencode', id, sessionId: id, kind: spec.kind || 'manager',
      manager:'manager' in spec ? spec.manager : (spec.kind || 'manager') === 'manager' &&
        (!('role' in spec) || String(spec.role).toLowerCase() === 'manager'),
      role: 'role' in spec ? spec.role : 'Manager', title, createdAt,
      ...(spec.program ? { program: spec.program } : {}),
    };
    const entry = { ...spec, id, title, createdAt, witness, row, events, listed: spec.listed !== false, visible: spec.listed !== false };
    st.opencode.set(id, entry);
    return row;
  }

  function addHistory(spec = {}) {
    const key = spec.key || ('claude:cc-' + UUID(st.history.size + 701));
    const sessionRef = spec.sessionRef || ('hist-' + key.slice(-8));
    const scopeRef = spec.scopeRef || 'hist-scope';
    const events = spec.events || [
      { seq: 0, kind: 'user', uuid: 'h-u-0', recordRef: 'h-r-0', text: 'Archived question', time: 1, calls: [], partial: false, scope: 'main' },
    ];
    const entry = { ...spec, key, sessionRef, scopeRef, events };
    st.history.set(key, entry);
    return entry;
  }

  function addStar(key, spec = {}) {
    st.stars.set(key, { session: spec.session || key.slice(5, key.indexOf('@')), live: spec.live || null, history: spec.history || null, seq: spec.seq ?? null });
  }
  function binding(projection, sessionKey, spec = {}) {
    st.bindings.set(projection + '|' + sessionKey, spec);
  }
  // The declared fact behind a row (its page, handles and epoch), for a route's held reply.
  function entryOf(kind, id) {
    return kind === 'opencode' ? st.opencode.get(id) || null : kind === 'history' ? st.history.get(id) || null : st.claude.get(id) || null;
  }
  function fail(pathname, status = 503, data = { schemaVersion: 1, status: 'unavailable', error: 'offline route failure' }) {
    st.failures.set(pathname, { status, data });
  }
  // The next request whose URL contains `needle` waits until release().
  function hold(needle) {
    const gate = { needle, used: false, resolve: null };
    gate.promise = new Promise(resolve => { gate.resolve = resolve; });
    st.gates.push(gate);
    return { release() { gate.resolve(); gate.used = true; }, get matched() { return gate.used; } };
  }

  function claudeForExecution(executionId) {
    for (const entry of st.claude.values()) if (entry.executionId === executionId) return entry;
    return null;
  }
  function starSeq(reader, key) {
    let events = null;
    if (reader.backend === 'claude') events = st.claude.get(reader.address?.[0])?.events || null;
    else if (reader.backend === 'opencode') events = st.opencode.get(reader.address?.[0])?.events || null;
    else if (reader.backend === 'history') events = st.history.get(reader.address?.[0])?.events || null;
    const row = (events || []).find(event => event?.star?.key === key || (event?.calls || []).some(call => call?.star?.key === key));
    return row ? row.seq : null;
  }

  async function handle(url, options = {}) {
    const full = String(url);
    const method = options.method || 'GET';
    st.requests.push({ url: full, method, body: options.body ? JSON.parse(options.body) : null });
    const gate = st.gates.find(g => !g.used && full.includes(g.needle));
    if (gate) { gate.used = true; await gate.promise; }
    const parsed = new URL(full, 'http://pane.test');
    const q = Object.fromEntries(parsed.searchParams);
    const pathname = parsed.pathname;

    const failure = st.failures.get(pathname);
    if (failure) { st.failures.delete(pathname); return reply(failure.status, failure.data); }

    if (pathname === '/api/claude/sessions') {
      const sessions = [...st.claude.values()].filter(entry => entry.listed).map(entry => entry.row);
      return reply(200, { schemaVersion: 1, backend: 'claude', status: 'complete', hasMore: false, nextCursor: null, sessions });
    }
    if (pathname === '/api/claude/subagents') return reply(200, { schemaVersion: 1, backend: 'claude', status: 'complete', hasMore: false, nextCursor: null, sessions: [] });
    if (pathname === '/api/claude/state') {
      const entry = claudeForExecution(q.executionId) || [...st.claude.values()].find(e => e.sessionRef === q.sessionRef);
      if (!entry) return reply(404, { schemaVersion: 1, backend: 'claude', status: 'missing', error: 'no such Manager' });
      return reply(200, {
        schemaVersion: 1, backend: 'claude', source: 'host', role: 'Manager', executionId: entry.executionId, generation: entry.generation,
        targetRef: q.targetRef && q.targetRef !== 'undefined' ? q.targetRef : entry.page.targetRef, uuid: entry.uuid,
        sessionRef: entry.sessionRef, scopeRef: entry.scopeRef, events: [], hasMore: false, status: 'complete',
        capabilities: { nativeInput: true, controls: true }, lifecycle: 'live',
        liveState: { native_session_state: 'idle', primary_turn_open: false },
      });
    }
    if (pathname === '/api/claude/events') {
      const entry = st.claude.get(q.sessionRef);
      if (!entry) return reply(404, { schemaVersion: 1, backend: 'claude', status: 'missing', error: 'no such conversation' });
      const page = { ...entry.page, events: [...entry.page.events] };
      if (q.fromSeq !== undefined) page.events = page.events.filter(event => event.seq >= Number(q.fromSeq));
      if (q.cursor !== undefined) page.events = [];
      return reply(200, page);
    }
    if (pathname === '/api/opencode/programs') {
      const sessions = [...st.opencode.values()].filter(entry => entry.visible).map(entry => entry.row);
      return reply(200, { schemaVersion: 1, backend: 'opencode', status: 'complete', sessions, observedAt: 1700000001 });
    }
    if (pathname === '/api/opencode/manager') {
      const entry = st.opencode.get(q.id);
      if (!entry || entry.row.manager !== true || entry.row.kind !== 'manager')
        return reply(409, { schemaVersion: 1, backend: 'opencode', error: 'not-manager' });
      entry.visible = true;  // a genuine Manager answer makes it inventory, as the real programs read would
      return reply(200, {
        schemaVersion: 1, backend: 'opencode',
        target: { backend: 'opencode', sessionId: entry.id, witness: entry.witness },
        sessionId: entry.id, title: entry.title, agent: 'manager',
        model: { providerID: 'openrouter', id: 'deepseek/flash', variant: 'medium' },
        directory: '/w/manager-sessions', createdAt: entry.createdAt, busy: false, observedAt: 1700000001,
        capabilities: { send: true, control: true, context: true },
        context: { status: 'measured', basis: 'input + cache read + cache write + output + reasoning', usedTokens: 1234, window: 872000, measuredAt: 1699999999 },
      });
    }
    if (pathname === '/api/opencode/events') {
      const entry = st.opencode.get(q.id);
      if (!entry) return reply(404, { schemaVersion: 1, backend: 'opencode', status: 'missing', error: 'no such conversation' });
      return reply(200, {
        schemaVersion: 1, backend: 'opencode', source: 'opencode', sessionRef: entry.id, scopeRef: 'main',
        fileEpoch: 'oc-epoch', events: entry.events, eventUpdates: [], summaryUpdates: [],
        hasMore: false, nextCursor: null, deltaCursor: 'oc-delta', status: 'complete', busy: false, runningCalls: [], observedAt: 1700000001,
      });
    }
    if (pathname === '/api/history/events') {
      const entry = st.history.get(q.key);
      if (!entry) return reply(404, { schemaVersion: 1, backend: 'history', status: 'missing', error: 'no such archived conversation' });
      return reply(200, {
        schemaVersion: 1, backend: 'history', source: 'history', key: entry.key, sessionRef: entry.sessionRef, scopeRef: entry.scopeRef,
        fileEpoch: 'hist-epoch', events: entry.events, hasMore: false, nextCursor: null, deltaCursor: null, status: 'complete',
      });
    }
    if (pathname === '/api/conversation/binding') {
      st.bindingCalls.push({ projection: q.projection, sessionKey: q.sessionKey, scope: q.scope ?? null, leaf: q.leaf ?? null });
      const spec = st.bindings.get(q.projection + '|' + q.sessionKey);
      if (!spec) return reply(404, { schemaVersion: 1, backend: 'conversation', outcome: 'missing', error: 'no such conversation' });
      if (spec.outcome && spec.outcome !== 'ok')
        return reply(spec.status || 200, { schemaVersion: 1, backend: 'conversation', outcome: spec.outcome, error: spec.error || spec.outcome, descriptor: null, binding: null });
      const roleFacts = spec.roleFacts || { role: spec.role ?? 'unknown', provenance: spec.provenance ?? null, isMain: true };
      return reply(200, {
        schemaVersion: 1, backend: 'conversation', outcome: 'ok',
        descriptor: {
          viewId: spec.viewId ?? (q.projection + ':' + q.sessionKey + ':' + (q.scope || '') + ':' + (q.leaf || '')),
          sessionKey: q.sessionKey, roleFacts,
          program: spec.program ?? null, title: spec.title ?? null, label: spec.label ?? null,
        },
        binding: spec.binding || {},
      });
    }
    if (pathname === '/api/item-stars/resolve') {
      if (q.reader) {
        const reader = JSON.parse(q.reader);
        return reply(200, { schemaVersion: 1, key: q.key, session: q.key.slice(5, q.key.indexOf('@')), reader, seq: starSeq(reader, q.key), available: true, complete: true, fileEpoch: 'located-epoch' });
      }
      const star = st.stars.get(q.key) || {};
      return reply(200, { schemaVersion: 1, key: q.key, session: star.session || q.key.slice(5, q.key.indexOf('@')), seq: star.seq ?? null, live: star.live || null, history: star.history || null, trimmed: false });
    }
    if (pathname === '/api/marks/item-favorites')
      return reply(200, {schemaVersion:1, kind:'item-favorites', revision:'1',
        entries:{}, retainedNotes:{}, retainedNoted:{}});
    return reply(404, { schemaVersion: 1, status: 'missing', error: 'the inert phone fixture has no route for ' + pathname });
  }

  return { handle, called, count, addClaude, addOpenCode, addHistory, addStar, binding, fail, hold, entryOf, st,
    requests: st.requests, bindingCalls: st.bindingCalls };
}

// ---- the real m.js in a VM -------------------------------------------------------------------
function phoneRules(server, { storage = new Storage(), itemStars = false, refine = false, drafts = false } = {}) {
  const doc = makeDocument();
  const timers = new Map();
  let timerId = 0;
  const ctx = {
    console, URL, URLSearchParams, TextEncoder, TextDecoder, AbortController, DOMException, Response, crypto: webcrypto,
    localStorage: storage, document: doc, innerHeight: 800, visualViewport: null, scrollY: 0, scrollTo() {},
    requestAnimationFrame: () => 0, cancelAnimationFrame() {},
    performance: { now: () => Date.now() },
    navigator: { clipboard: { writeText: async () => {} }, sendBeacon: null },
    location: { protocol: 'http:', href: 'http://pane.test/m', search: '', origin: 'http://pane.test' },
    // Timers are recorded, never fired: no read retry, abort deadline, follow-up page or flash timeout can
    // run behind a test's own awaits. The paths these tests drive all await fetch directly.
    setTimeout: (fn, ms) => { timers.set(++timerId, { fn, ms }); return timerId; },
    clearTimeout: id => timers.delete(id),
    setInterval: () => 0, clearInterval() {},
    setImmediate, queueMicrotask,
    fetch: async (url, options = {}) => server.handle(url, options),
  };
  vm.createContext(ctx);
  vm.runInContext('globalThis.window=globalThis; globalThis.matchMedia=()=>({matches:false,addEventListener(){},addListener(){}});', ctx);
  for (const source of [READER, REFINE_DEFAULTS, REFINE_SETTINGS, OPENCODE_MANAGER, ORDER, MESSAGE_MARKDOWN]) vm.runInContext(source, ctx);
  if (refine) vm.runInContext(REFINE_CORE, ctx);
  if (!refine) vm.runInContext(REFINE_CORE, ctx);
  vm.runInContext(STRUCTURE_PASS + '\n' + DICTATION + '\n' + COMPOSER_CORE + '\n' + COMPOSER + '\n' + COMPOSER_VIEW + '\n' + PHONE_COMPOSER + '\n' + COMPOSER_DELIVERY, ctx);
  if (drafts) {
    for (const name of ['edit-records.js', 'drafts.js'])
      vm.runInContext(fs.readFileSync(path.join(__dirname, '../static', name), 'utf8'), ctx);
  }
  if (itemStars) vm.runInContext(MARKS + '\n' + ITEM_STARS, ctx);
  if (selectionSource) vm.runInContext(selectionSource, ctx);
  let source = PHONE.replace(/\nphoneManager\.start\(\);\s*$/, '\n');
  vm.runInContext((fs.existsSync(path.join(__dirname, '../static/conversation.js')) ? fs.readFileSync(path.join(__dirname, '../static/conversation.js'), 'utf8') : ''), ctx);
  vm.runInContext(source + '\nglobalThis.__phone=phoneManager;', ctx);
  const api = ctx.__phone;
  assert.equal(typeof api?.selectManager, 'function', 'the real m.js still exposes the phone owner');
  // The page's background poll is not what U23 changes: the tests declare the inventory a chip
  // strip shows and the routes they exercise, so the reconciler stays parked here. Its own
  // cadence, list completion and receipt sweeps are covered by their existing suites.
  api.state.pollBusy = true;
  const el = id => doc.getElementById('m-' + id);
  const until = async (fn, label = 'the fixture event') => {
    for (let i = 0; i < 200; i++) { if (fn()) return; await task(); }
    throw Error('not reached: ' + label);
  };
  const settle = async (n = 6) => { for (let i = 0; i < n; i++) await task(); };
  return { ctx, api, doc, el, storage, server, timers, until, settle };
}

module.exports = {
  Storage, UUID, OC_ID, WITNESS, task, reply, makeDocument, makeNode, matchesSelector,
  phoneServer, phoneRules, selectionAssetPath, selectionSource,
};
