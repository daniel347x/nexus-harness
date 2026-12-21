'use strict';
// Behavioral tests for Destination 2 phone /m direct-mount V2 adoption (zero iframes, zero V1
// conversation*.js/item-stars.js/seen-latest.js loaded, #m-managers on /api/v2/managers, the selected
// Manager read once from GET /api/v2/sessions/<sid>, inline <details> tool inspector, #m-rounds double
// duty as Starred, and calm degradation when missing V2 modules or :9912 answers 503 at page load).
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { webcrypto } = require('node:crypto');
const { metadataApi } = require('./_app_metadata_fixture.cjs');

const STATIC_DIR = path.join(__dirname, '../static');
const V2_STATIC_DIR = path.join(__dirname, '../../manager-v2/static');

const load = (dir, name) => fs.readFileSync(path.join(dir, name), 'utf8');
const M_HTML = load(STATIC_DIR, 'm.html');
const M_JS = load(STATIC_DIR, 'm.js');

const UUID_1 = '11111111-2222-3333-4444-555555555555';
const UUID_2 = 'aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee';
const CC_1 = 'cc-' + UUID_1;
const AGY_2 = 'agy-' + UUID_2;
const OC_3 = 'ses_1234567890abcdef';

class Storage {
  constructor() { this.map = new Map(); }
  get length() { return this.map.size; }
  key(i) { return [...this.map.keys()][i] ?? null; }
  getItem(k) { return this.map.has(k) ? this.map.get(k) : null; }
  setItem(k, v) { this.map.set(k, String(v)); }
  removeItem(k) { this.map.delete(k); }
}

function makeNode(tag, id = '', ownerDoc = null) {
  const classes = new Set();
  const attrs = {};
  const listeners = new Map();
  const node = {
    tagName: String(tag || 'DIV').toUpperCase(),
    id,
    ownerDocument: ownerDoc,
    children: [],
    parentNode: null,
    dataset: {},
    style: {
      _props: new Map(),
      setProperty(k, v) { this._props.set(k, String(v)); },
      getPropertyValue(k) { return this._props.get(k) || ''; },
      removeProperty(k) { this._props.delete(k); },
    },
    attributes: attrs,
    hidden: false,
    disabled: false,
    open: false,
    value: '',
    textContent: '',
    innerHTML: '',
    title: '',
    scrollTop: 0,
    scrollHeight: 200,
    clientHeight: 100,
    clientWidth: 390,
    clientTop: 0,
    selectionStart: 0,
    selectionEnd: 0,
    contentWindow: null,
    get isConnected() { return true; },
    setAttribute(k, v) { attrs[k] = String(v); },
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(attrs, k) ? attrs[k] : null; },
    hasAttribute(k) { return Object.prototype.hasOwnProperty.call(attrs, k); },
    removeAttribute(k) { delete attrs[k]; },
    toggleAttribute(k, force) {
      const on = force === undefined ? !Object.prototype.hasOwnProperty.call(attrs, k) : !!force;
      if (on) attrs[k] = ''; else delete attrs[k];
      return on;
    },
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    removeEventListener(type, fn) {
      const arr = listeners.get(type);
      if (arr) listeners.set(type, arr.filter(f => f !== fn));
    },
    dispatchEvent(ev) {
      for (const fn of (listeners.get(ev.type) || [])) fn(ev);
      return true;
    },
    append(...items) {
      for (const it of items) {
        if (!it) continue;
        const child = typeof it === 'string' ? makeNode('#text') : it;
        if (typeof it === 'string') child.textContent = it;
        if (child.parentNode) child.remove();
        child.parentNode = node;
        node.children.push(child);
      }
    },
    prepend(...items) {
      for (const it of [...items].reverse()) {
        if (!it) continue;
        if (it.parentNode) it.remove();
        it.parentNode = node;
        node.children.unshift(it);
      }
    },
    after(...items) {
      if (!node.parentNode) return;
      const p = node.parentNode;
      let idx = p.children.indexOf(node) + 1;
      for (const it of items) {
        if (!it) continue;
        if (it.parentNode) it.remove();
        it.parentNode = p;
        p.children.splice(idx++, 0, it);
      }
    },
    insertBefore(child, ref) {
      if (child.parentNode) child.remove();
      child.parentNode = node;
      const idx = ref ? node.children.indexOf(ref) : -1;
      if (idx >= 0) node.children.splice(idx, 0, child);
      else node.children.push(child);
      return child;
    },
    replaceChildren(...items) {
      for (const c of node.children) c.parentNode = null;
      node.children = [];
      node.append(...items);
    },
    remove() {
      if (!node.parentNode) return;
      node.parentNode.children = node.parentNode.children.filter(c => c !== node);
      node.parentNode = null;
    },
    focus() {},
    blur() {},
    setSelectionRange(a, b) { node.selectionStart = a; node.selectionEnd = b; },
    scrollIntoView() {},
    matches(sel) { return matchSimple(node, sel); },
    closest(sel) {
      let cur = node;
      while (cur) {
        if (matchSimple(cur, sel)) return cur;
        cur = cur.parentNode;
      }
      return null;
    },
    querySelector(sel) { return findAll(node, sel)[0] || null; },
    querySelectorAll(sel) { return findAll(node, sel); },
    getBoundingClientRect() { return { top: 0, bottom: 100, left: 0, right: 390, width: 390, height: 100 }; },
    getClientRects() { return [node.getBoundingClientRect()]; },
  };
  Object.defineProperty(node, 'className', {
    get() { return [...classes].join(' '); },
    set(v) { classes.clear(); for (const c of String(v || '').split(/\s+/)) if (c) classes.add(c); },
  });
  node.classList = {
    add(...ns) { for (const n of ns) classes.add(n); },
    remove(...ns) { for (const n of ns) classes.delete(n); },
    toggle(n, f) { const on = f === undefined ? !classes.has(n) : !!f; if (on) classes.add(n); else classes.delete(n); return on; },
    contains(n) { return classes.has(n); },
  };
  Object.defineProperty(node, 'firstChild', { get() { return node.children[0] || null; } });
  Object.defineProperty(node, 'lastChild', { get() { return node.children.at(-1) || null; } });
  Object.defineProperty(node, 'nextSibling', { get() { return node.parentNode ? node.parentNode.children[node.parentNode.children.indexOf(node) + 1] || null : null; } });
  Object.defineProperty(node, 'childElementCount', { get() { return node.children.length; } });
  Object.defineProperty(node, 'childNodes', { get() { return node.children; } });
  return node;
}

function matchSimple(node, selector) {
  for (const part of String(selector || '').split(',')) {
    let s = part.trim().replace(/^:scope\s*>\s*/, '');
    if (!s) continue;
    let ok = true;
    const tagMatch = /^([a-z0-9-]+)/i.exec(s);
    if (tagMatch) {
      if (node.tagName !== tagMatch[1].toUpperCase()) ok = false;
      s = s.slice(tagMatch[0].length);
    }
    for (const m of s.matchAll(/\.([a-zA-Z0-9_-]+)/g)) {
      if (!node.classList.contains(m[1])) ok = false;
    }
    for (const m of s.matchAll(/#([a-zA-Z0-9_-]+)/g)) {
      if (node.id !== m[1]) ok = false;
    }
    for (const m of s.matchAll(/\[([^=\]]+)(?:="([^"]*)")?\]/g)) {
      const k = m[1], v = m[2];
      const actual = k.startsWith('data-')
        ? node.dataset?.[k.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase())]
        : node.getAttribute(k);
      if (v === undefined) { if (actual == null) ok = false; }
      else if (String(actual) !== v) ok = false;
    }
    if (ok) return true;
  }
  return false;
}

function findAll(root, selector, out = []) {
  const directOnly = /^\s*:scope\s*>/.test(selector);
  for (const child of root.children || []) {
    if (matchSimple(child, selector)) out.push(child);
    if (!directOnly) findAll(child, selector, out);
  }
  return out;
}

function makeDocumentFromMHtml() {
  const byId = new Map();
  const doc = {};
  const docEl = makeNode('html', '', doc);
  const head = makeNode('head', '', doc);
  const body = makeNode('body', '', doc);
  docEl.append(head, body);

  // Register every id="m-..." present in real static/m.html so tests verify real DOM parity.
  for (const m of M_HTML.matchAll(/<([a-z0-9-]+)[^>]*\bid="([^"]+)"/gi)) {
    const tag = m[1], id = m[2];
    if (!byId.has(id)) {
      const n = makeNode(tag, id, doc);
      if (id === 'm-rounds' || id === 'm-more-menu' || id === 'm-chat-menu' || id === 'm-refine-choices' || id === 'm-tune' || id === 'm-refine-sheet' || id === 'm-new-form' || id === 'm-sub-form') {
        n.hidden = true;
      }
      byId.set(id, n);
      body.append(n);
    }
  }
  // Wire CSS links from m.html so stylesheet ordering / injection can be asserted.
  for (const m of M_HTML.matchAll(/<link[^>]*rel="stylesheet"[^>]*href="([^"]+)"/gi)) {
    const link = makeNode('link', '', doc);
    link.setAttribute('rel', 'stylesheet');
    link.setAttribute('href', m[1]);
    head.append(link);
  }
  // Structure text child expected by mountMainComposer.
  const struct = byId.get('m-structure');
  if (struct) struct.append(makeNode('span', '', doc));
  if (struct) struct.firstChild.className = 'm-structure-text';
  // Usage status parent expected by renderContext.
  const usageWrap = makeNode('div', '', doc);
  const usageStatus = byId.get('m-usage-status');
  if (usageStatus) { usageStatus.remove(); usageWrap.append(usageStatus); body.append(usageWrap); }

  const listeners = new Map();
  Object.assign(doc, {
    documentElement: docEl,
    head,
    body,
    hidden: false,
    activeElement: null,
    currentScript: null,
    getElementById: id => byId.get(id) || null,
    createElement: tag => makeNode(tag, '', doc),
    createTextNode: t => { const n = makeNode('#text', '', doc); n.textContent = String(t); return n; },
    createDocumentFragment: () => makeNode('#frag', '', doc),
    querySelector: sel => findAll(docEl, sel)[0] || null,
    querySelectorAll: sel => findAll(docEl, sel),
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    removeEventListener() {},
    getSelection: () => ({ isCollapsed: true }),
  });
  return { doc, byId };
}

function jsonResp(status, data) {
  const raw = JSON.stringify(data);
  return { ok: status >= 200 && status < 300, status, headers: {}, text: async () => raw, json: async () => JSON.parse(raw) };
}

function createPhoneEnv({ withV2Scripts = true, fetchHandler }) {
  const { doc, byId } = makeDocumentFromMHtml();
  const storage = new Storage();
  const requests = [];
  const intervals = [];
  const v2Mounts = { conv: null, rounds: null, marks: null };
  const noteEditorCalls = [];

  const ctx = {
    console, URL, URLSearchParams, TextEncoder, TextDecoder, AbortController, DOMException, Response,
    crypto: webcrypto,
    localStorage: storage,
    document: doc,
    opcAppMetadata: metadataApi(),
    opcNoteEditor: { configure() {}, open(opts) { noteEditorCalls.push(opts); return true; } },
    innerHeight: 844,
    innerWidth: 390,
    visualViewport: null,
    scrollY: 0,
    scrollTo() {},
    requestAnimationFrame: () => 0,
    cancelAnimationFrame() {},
    performance: { now: () => Date.now() },
    navigator: { clipboard: { writeText: async () => {} }, sendBeacon: null },
    location: { protocol: 'http:', href: 'http://127.0.0.1:9911/m', search: '', origin: 'http://127.0.0.1:9911' },
    setTimeout: () => 0,
    clearTimeout() {},
    setInterval: (fn, ms) => { intervals.push({ fn, ms }); return intervals.length; },
    clearInterval() {},
    addEventListener() {},
    removeEventListener() {},
    setImmediate,
    queueMicrotask,
    ResizeObserver: class { observe() {} disconnect() {} },
    MutationObserver: class { observe() {} disconnect() {} },
    fetch: async (url, opts = {}) => {
      const u = String(url);
      requests.push({ url: u, method: opts.method || 'GET', body: opts.body ? JSON.parse(opts.body) : null });
      return fetchHandler(u, opts);
    },
  };
  vm.createContext(ctx);
  vm.runInContext('globalThis.window=globalThis; globalThis.matchMedia=()=>({matches:false,addEventListener(){}});', ctx);

  // Load ONLY the non-conversation/non-item-stars scripts that Track 2 m.html still loads (proving ZERO dependency on deleted V1 files!).
  for (const name of [
    'refine-defaults.js', 'refine-settings.js', 'refine-core.js', 'quota-halt.js',
    'manager-order.js', 'older-manager.js', 'opencode-manager.js', 'message-markdown.js',
    'structure-pass.js', 'dictation.js', 'composer-core.js', 'composer.js', 'composer-view.js',
    'phone-composer.js', 'composer-delivery.js',
  ]) {
    vm.runInContext(load(STATIC_DIR, name), ctx);
  }

  if (withV2Scripts) {
    // Load real v2-marks-client.js + lightweight spies around mountV2Conversation/mountV2Rounds so we observe exact callback wiring!
    vm.runInContext(load(V2_STATIC_DIR, 'markdown.js'), ctx);
    vm.runInContext(load(V2_STATIC_DIR, 'v2-marks-client.js'), ctx);
    ctx.opcV2Programs = {
      mountV2Programs(hostEl, options) {
        const root = makeNode('div'); root.className = 'v2-programs-mount';
        hostEl.append(root);
        return {
          root, options,
          setActiveSession() {},
          setVisible() {},
          refresh() {},
          getState() { return {}; },
          destroy() {},
        };
      },
    };
    ctx.opcV2Conversation = {
      mountV2Conversation(hostEl, options) {
        const viewport = makeNode('div'); viewport.className = 'v2-turns-viewport';
        const turnsList = makeNode('div'); turnsList.className = 'v2-turns-list';
        viewport.append(turnsList);
        hostEl.append(viewport);
        const rec = {
          hostEl, options, viewport, turnsList,
          selectedId: options.sessionId || null,
          follow: true,
          visible: options.visible !== false,
          jumps: [],
          roundsOpen: false,
          setSession(sid) { rec.selectedId = sid; },
          jumpToTurn(arg) { rec.jumps.push(arg); },
          jumpLatest() { rec.follow = true; },
          setFollow(v) { rec.follow = !!v; },
          setVisible(v) { rec.visible = !!v; },
          refresh() {},
          setRoundsOpenState(on) { rec.roundsOpen = !!on; },
          getState: () => ({ selectedId: rec.selectedId, follow: rec.follow, turnCount: 0, rev: 1 }),
        };
        v2Mounts.conv = rec;
        return rec;
      },
    };
    ctx.opcV2Rounds = {
      mountV2Rounds(hostEl, options) {
        const root = makeNode('div'); root.className = 'v2-mount v2-rounds-mount';
        hostEl.append(root);
        const rec = {
          hostEl, options, root,
          sessionId: options.sessionId || null,
          scope: 'conversation',
          visible: !!options.visible,
          refreshes: 0,
          setSession(sid) { rec.sessionId = sid; },
          setScope(sc) { rec.scope = sc; },
          setVisible(v) { rec.visible = !!v; },
          refresh() { rec.refreshes++; },
        };
        v2Mounts.rounds = rec;
        return rec;
      },
    };
  }

  const stripped = M_JS.replace(/\nphoneManager\.start\(\);\s*$/, '\n');
  vm.runInContext(stripped + '\nglobalThis.__phone = phoneManager;', ctx);
  return { ctx, api: ctx.__phone, doc, byId, storage, requests, intervals, v2Mounts, noteEditorCalls };
}

test('Track 2 /m loads #m-managers exclusively from /api/v2/managers and reads the selected Manager Room session strictly on demand', async () => {
  const nowSec = Math.floor(Date.now() / 1000);
  const managersPayload = {
    ok: true,
    available: true,
    managers: [
      {
        id: CC_1,
        runtime: 'claude',
        state: 'open',
        phase: 'idle',
        turn_live: false,
        generation: 4,
        manager_session: 'Manager-Session-318',
        display_name: 'Manager-Session-318',
        display: {
          actual_model: 'claude-opus-5-5',
          actual_effort: 'xhigh',
          quota_halt: { generation: 4, rate_limit_type: 'seven_day', resets_at: nowSec + 3600 },
        },
        context: { state: 'measured', occupancy_tokens: 180000, window_tokens: 1000000, measured_at: nowSec - 10 },
        account: { label: 'max-a', identity: { email: 'dan@example.test' }, epoch: 1 },
        resumable: true,
        can_receive_now: { status: 'ready', ok: true, code: null, resume: false },
        started_at: nowSec - 1000,
        recency: nowSec - 10,
      },
      {
        id: AGY_2,
        runtime: 'antigravity',
        state: 'closed',
        phase: 'sleeping',
        turn_live: false,
        generation: 2,
        manager_session: 'Manager-Session-317',
        display_name: 'Manager-Session-317',
        display: { actual_model: 'gemini-4-neon', actual_effort: 'xhigh' },
        context: null,
        account: null,
        resumable: true,
        can_receive_now: { status: 'resume', ok: false, code: 'closed', resume: true },
        started_at: nowSec - 2000,
        recency: nowSec - 20,
      },
      {
        id: OC_3,
        runtime: 'opencode',
        state: 'open',
        phase: 'idle',
        turn_live: false,
        generation: null,
        manager_session: 'Manager-Session-316-a',
        display_name: 'Manager-Session-316-a',
        display: {},
        context: { occupancy_tokens: 45000, window_tokens: 200000, measured_at: nowSec - 30 },
        resumable: false,
        can_receive_now: { status: 'ready', ok: true, code: null, resume: false },
        started_at: nowSec - 3000,
        recency: nowSec - 30,
      },
    ],
  };

  let v2Down = false;
  let nextMarkResp = { ok: true, outcome: 'displaced', kept_version_id: 'kv-1', note_version: 5 };
  const env = createPhoneEnv({
    withV2Scripts: true,
    fetchHandler: async (url, opts) => {
      if (url === '/api/v2/managers') {
        if (v2Down) return jsonResp(503, { ok: false, error: 'Manager App v2 unavailable' });
        return jsonResp(200, managersPayload);
      }
      if (url === '/api/v2/marks' && (opts?.method || 'GET').toUpperCase() === 'POST') {
        return jsonResp(200, nextMarkResp);
      }
      if (url.startsWith('/api/v2/sessions/' + encodeURIComponent(CC_1) + '/tools/call_1')) {
        if (v2Down) return jsonResp(503, { ok: false, error: 'Manager App v2 unavailable' });
        return jsonResp(200, { ok: true, tool: { id: 'call_1', status: 'stored', input: { cmd: 'ls' }, output: 'ok\n' } });
      }
      if (url.startsWith('/api/v2/sessions/')) {
        const sid = decodeURIComponent(url.slice('/api/v2/sessions/'.length).split(/[?#]/)[0]);
        if (sid !== CC_1) return jsonResp(404, { ok: false, error: 'unknown session ' + sid });
        return jsonResp(200, {
          schemaVersion: 1,
          session: {
            id: CC_1, runtime: 'claude', role: 'manager', is_manager: true, state: 'open',
            display_name: 'Manager-Session-318', manager_session: 'Manager-Session-318',
            generation: 4, turn_live: false, resumable: true,
            context: { state: 'measured', occupancy_tokens: 180000, window_tokens: 1000000, measured_at: nowSec - 10 },
            model: 'claude-opus-5-5',
          },
        });
      }
      if (url === '/api/usage') return jsonResp(200, { schemaVersion: 1, backend: 'usage', now: 1790000000 });
      return jsonResp(404, { ok: false, error: 'unexpected route: ' + url });
    },
  });

  await env.api.start();

  // Direct mount happened with zero iframes, showManagersDropdown: false, and shared marksClient.
  assert.ok(env.v2Mounts.conv, 'mountV2Conversation mounted');
  assert.ok(env.v2Mounts.rounds, 'mountV2Rounds mounted');
  assert.equal(env.v2Mounts.conv.options.showManagersDropdown, false);
  assert.strictEqual(env.v2Mounts.conv.options.marksClient, env.v2Mounts.rounds.options.marksClient, 'shared opcV2Marks instance');

  // Zero V1 list polling (/api/claude/sessions or /api/opencode/programs) occurred!
  assert.equal(env.requests.some(r => r.url.includes('/api/claude/sessions')), false, 'must NOT poll /api/claude/sessions');
  assert.equal(env.requests.some(r => r.url.includes('/api/opencode/programs')), false, 'must NOT poll /api/opencode/programs');
  assert.equal(env.requests.some(r => r.url.includes('/api/cards')), false, 'must NOT open V1 /api/cards loop');
  assert.ok(env.requests.some(r => r.url === '/api/v2/managers'), 'must load #m-managers from /api/v2/managers');
  assert.equal(env.api.state.managers.length, 3);

  // Room fields consumed: display.quota_halt -> halt flag on chip, context -> radial gauge & Context tab state.
  const chips = env.byId.get('m-managers').children;
  assert.equal(chips.length, 3);
  const ccChip = chips.find(c => c.dataset.executionId === CC_1);
  assert.ok(ccChip, 'Claude Manager chip rendered');
  assert.equal(ccChip.dataset.halted, 'true', 'display.quota_halt surfaced on chip');
  assert.equal(env.api.state.managers.find(m => m.id === CC_1)?.context?.occupancy_tokens, 180000,
    'Room context measurement carried on the mapped Manager row');

  // Before selecting any Manager, zero session Room reads were made.
  assert.equal(env.requests.filter(r => r.url.startsWith('/api/v2/sessions/')).length, 0);

  // Tapping Manager chip binds selection, updates both V2 mounts, and reads its live Room session once.
  await env.api.selectManager(CC_1);
  await new Promise(r => setImmediate(r));
  await new Promise(r => setImmediate(r));

  assert.equal(env.api.state.selected, CC_1);
  assert.equal(env.v2Mounts.conv.selectedId, CC_1);
  assert.equal(env.v2Mounts.rounds.sessionId, CC_1);
  assert.equal(env.requests.filter(r => r.url === `/api/v2/sessions/${encodeURIComponent(CC_1)}`).length, 1);
  assert.equal(env.api.state.target.id, CC_1);
  assert.equal(env.api.state.target.engine, 'claude');
  assert.equal(env.api.state.target.generation, 4);
  assert.equal(env.api.state.target.turnLive, false);
  assert.equal(env.api.state.target.state, 'open');

  // Inline <details> tool-card inspection via onInspectTool calls /api/v2/sessions/<id>/tools/<call_id>.
  const card = makeNode('div');
  const handled = env.v2Mounts.conv.options.callbacks.onInspectTool({
    sessionId: CC_1,
    tool: { id: 'call_1', name: 'Bash', status: 'stored' },
    card,
  });
  assert.equal(handled, true);
  await new Promise(r => setImmediate(r));
  await new Promise(r => setImmediate(r));
  const det = card.querySelector('details.v2-phone-tool-details');
  assert.ok(det && det.open, 'inline expandable <details> created');
  assert.ok(env.requests.some(r => r.url.includes(`/api/v2/sessions/${CC_1}/tools/call_1`)));

  // #m-rounds double duty as Starred: phoneStarred('all') opens #m-rounds at scope 'all'; onAfterJump closes it.
  env.api.starred('all');
  assert.equal(env.byId.get('m-rounds').hidden, false);
  assert.equal(env.v2Mounts.rounds.scope, 'all');
  assert.equal(env.v2Mounts.rounds.visible, true);
  env.v2Mounts.rounds.options.callbacks.onAfterJump();
  assert.equal(env.byId.get('m-rounds').hidden, true);

  // C8 phoneV2EditNote alignment (mirrors Leg 11 desktopV2EditNote): no dead versions hook, omits expected_version
  // when base is supplied, sends action:'set' on empty clear with base, and surfaces 'displaced' & 'merged' via afterSave.
  assert.equal(M_JS.includes('registerVersions'), false, 'dead registerVersions no-op removed');
  assert.equal(M_JS.includes('noteAvailability'), false, 'dead noteAvailability no-op removed');
  assert.equal(M_JS.includes('loadVersions'), false, 'dead loadVersions no-op removed');
  assert.equal(M_JS.includes('keptBoth'), false, 'obsolete keptBoth outcome check removed');
  const editOpened = env.v2Mounts.conv.options.callbacks.onEditNote({
    subject: 'turn:' + CC_1 + '@m1',
    role: 'assistant',
    session_id: CC_1,
    session_name: 'Manager-Session-318',
    note: 'base text',
    note_version: 4,
    text: 'turn body',
    excerpt: 'turn body',
  });
  assert.equal(editOpened, true);
  assert.equal(env.noteEditorCalls.length, 1);
  const noteOpts = env.noteEditorCalls[0];
  assert.equal('versions' in noteOpts, false, 'hallucinated versions option must not be passed to opcNoteEditor.open');
  assert.equal(typeof noteOpts.afterSave, 'function', 'afterSave callback wired');

  const res1 = await noteOpts.save('new text', { text: 'new text', base: 'base text', operationId: 'op-1', retry: false });
  const markPosts1 = env.requests.filter(r => r.url === '/api/v2/marks' && r.method === 'POST');
  assert.equal(markPosts1.length, 1);
  assert.equal('expected_version' in markPosts1[0].body, false, 'expected_version must be omitted when base is supplied');
  assert.equal(markPosts1[0].body.action, 'set');
  assert.equal(markPosts1[0].body.value, 'new text');
  assert.equal(markPosts1[0].body.base, 'base text');
  assert.equal(markPosts1[0].body.operation_id, 'op-1');
  noteOpts.afterSave(res1);
  assert.ok(env.byId.get('m-status').textContent.includes('version'), 'displaced outcome surfaces version notice');

  // Empty clear with base sends action:'set' (never 'clear') so MarkStore.put_note enforces base.
  nextMarkResp = { ok: true, outcome: 'merged', note_version: 6 };
  const res2 = await noteOpts.save('', { text: '', base: 'new text', operationId: 'op-2', retry: true });
  const markPosts2 = env.requests.filter(r => r.url === '/api/v2/marks' && r.method === 'POST');
  assert.equal(markPosts2.length, 2);
  assert.equal(markPosts2[1].body.action, 'set');
  assert.equal(markPosts2[1].body.value, '');
  assert.equal(markPosts2[1].body.base, 'new text');
  assert.equal(markPosts2[1].body.retry, true);
  assert.equal('expected_version' in markPosts2[1].body, false, 'expected_version must stay omitted on repeat save');
  noteOpts.afterSave(res2);
  assert.ok(env.byId.get('m-status').textContent.includes('merged'), 'merged outcome surfaces merged notice');

  // Leg 11 afterPatch({ follow, followed }) alignment with wireThumbStrip shell: follow=true pins bottom; follow=false does not.
  const vp = env.v2Mounts.conv.viewport;
  vp.scrollHeight = 500;
  vp.scrollTop = 120;
  env.v2Mounts.conv.options.callbacks.beforePatch({ viewport: vp, turnsList: env.v2Mounts.conv.turnsList, sessionId: CC_1 });
  env.v2Mounts.conv.options.callbacks.afterPatch({ viewport: vp, turnsList: env.v2Mounts.conv.turnsList, sessionId: CC_1, follow: true, followed: true });
  assert.equal(vp.scrollTop, 500, 'afterPatch({follow:true}) pins viewport to bottom');
  assert.equal(env.api.state.stripConvAt, 500, 'afterPatch({follow:true}) updates stripConvAt');
  env.v2Mounts.conv.setFollow(false);
  vp.scrollTop = 80;
  env.v2Mounts.conv.options.callbacks.beforePatch({ viewport: vp, turnsList: env.v2Mounts.conv.turnsList, sessionId: CC_1 });
  env.v2Mounts.conv.options.callbacks.afterPatch({ viewport: vp, turnsList: env.v2Mounts.conv.turnsList, sessionId: CC_1, follow: false, followed: false });
  assert.equal(vp.scrollTop, 80, 'afterPatch({follow:false}) does not jump paused viewport to bottom');

  // Runtime :9912 HTTP 503 on /api/v2/managers retains already-loaded chips & active Send target!
  v2Down = true;
  env.api.state.nextList = 0;
  await env.api.loadManagers();
  assert.equal(env.api.state.managers.length, 3, 'loaded chips retained across :9912 503');
  assert.equal(env.api.state.selected, CC_1, 'selected Manager retained across :9912 503');
  assert.equal(env.api.state.target.id, CC_1, 'selected Manager target retained across :9912 503');
  assert.equal(env.api.state.target.generation, 4);
  assert.match(env.api.state.managersError, /Manager App v2 unavailable/);
});

test('Track 2 /m bootstrap degrades calmly when Manager App V2 modules are unavailable at page load (missing opcV2* globals)', async () => {
  const env = createPhoneEnv({
    withV2Scripts: false,
    fetchHandler: async (url) => {
      if (url === '/api/v2/managers' || url === '/api/v2/health') {
        return jsonResp(503, { ok: false, error: 'Manager App v2 unavailable' });
      }
      if (url === '/api/usage') return jsonResp(200, { schemaVersion: 1, backend: 'usage', now: 1790000000 });
      return jsonResp(404, { ok: false, error: 'unexpected: ' + url });
    },
  });

  // Zero uncaught init errors when /v2/*.js failed with 503 nosniff!
  await env.api.start();

  assert.equal(env.api.state.v2Unavailable, true);
  const convBox = env.byId.get('m-messages').querySelector('.v2-boot-unavail');
  const roundsBox = env.byId.get('m-rounds-host').querySelector('.v2-boot-unavail');
  assert.ok(convBox, '#m-messages shows calm boot unavailable notice');
  assert.ok(roundsBox, '#m-rounds-host shows calm boot unavailable notice');
  assert.equal(env.intervals.some(i => i.ms === 3000), false, 'no /api/v2/health bootstrap retry loop armed');
  assert.equal(env.requests.some(r => r.url.includes('/api/v2/health')), false, 'no health poll fetched');
});

test('phoneV2InspectTool refreshes summary from server tool.name, surfaces available:false, pretty-prints Neon timestamp+JSON, and copies raw text', async () => {
  const neonOutput = 'Created At: 2026-12-19T18:23:01Z\nCompleted At: 2026-12-19T18:23:02Z\n{"context_tokens":42000,"ok":true}';
  const neonInput = '{"params":{"node_handle":"adee3c89"},"verb":"read"}';
  const copied = [];
  let mode = 'neon';

  const env = createPhoneEnv({
    withV2Scripts: true,
    fetchHandler: async (url) => {
      if (url === '/api/v2/managers') return jsonResp(200, { ok: true, available: true, managers: [] });
      if (url === '/api/usage') return jsonResp(200, { schemaVersion: 1, backend: 'usage', now: 1790000000 });
      if (url.includes('/tools/agy-step-13')) {
        if (mode === 'unavailable') {
          return jsonResp(200, { ok: true, tool: { id: 'agy-step-13', name: 'mcp_workflowy_node', status: 'ok', available: false, reason: 'Archived copy holds preview only.' } });
        }
        return jsonResp(200, {
          ok: true,
          tool: {
            id: 'agy-step-13',
            name: 'mcp_workflowy_node',
            status: 'ok',
            available: true,
            input: neonInput,
            output: neonOutput,
          },
        });
      }
      return jsonResp(404, { ok: false, error: 'unexpected: ' + url });
    },
  });

  // Load real tool-record-text.js + tool-reading.js (matching real m.html) and spy clipboard.
  vm.runInContext(load(STATIC_DIR, 'tool-record-text.js'), env.ctx);
  vm.runInContext(load(STATIC_DIR, 'tool-reading.js'), env.ctx);
  env.ctx.navigator.clipboard.writeText = async text => { copied.push(text); };

  await env.api.start();

  // 1. Live Neon tool click: refreshes <summary>, pretty-prints input & timestamp+JSON output, copies exact raw text.
  const card = makeNode('div');
  const handled = env.v2Mounts.conv.options.callbacks.onInspectTool({
    sessionId: AGY_2,
    tool: { id: 'agy-step-13', name: 'unknown tool', status: 'ok' },
    card,
  });
  assert.equal(handled, true);
  await new Promise(r => setImmediate(r));
  await new Promise(r => setImmediate(r));

  const det = card.querySelector('details.v2-phone-tool-details');
  assert.ok(det && det.open);
  const sum = det.querySelector('summary');
  assert.equal(sum.textContent, 'mcp_workflowy_node · details');

  const pres = det.querySelectorAll('pre.v2-phone-tool-io');
  assert.equal(pres.length, 2);
  assert.equal(pres[0].textContent, '{\n  "params": {\n    "node_handle": "adee3c89"\n  },\n  "verb": "read"\n}');
  assert.equal(
    pres[1].textContent,
    'Created At: 2026-12-19T18:23:01Z\nCompleted At: 2026-12-19T18:23:02Z\n{\n  "context_tokens": 42000,\n  "ok": true\n}',
  );

  // Clicking Copy buttons writes the exact unmodified raw strings!
  const copyBtns = det.querySelectorAll('button.m-copy');
  assert.equal(copyBtns.length, 2);
  copyBtns[0].dispatchEvent({ type: 'click', preventDefault() {}, stopPropagation() {} });
  copyBtns[1].dispatchEvent({ type: 'click', preventDefault() {}, stopPropagation() {} });
  await new Promise(r => setImmediate(r));
  assert.deepEqual(copied, [neonInput, neonOutput]);

  // 2. available: false renders status bar + reason cleanly instead of empty Input/Output blocks.
  mode = 'unavailable';
  const card2 = makeNode('div');
  env.v2Mounts.conv.options.callbacks.onInspectTool({
    sessionId: AGY_2,
    tool: { id: 'agy-step-13', name: 'unknown tool', status: 'ok' },
    card: card2,
  });
  await new Promise(r => setImmediate(r));
  await new Promise(r => setImmediate(r));

  const det2 = card2.querySelector('details.v2-phone-tool-details');
  assert.equal(det2.querySelector('summary').textContent, 'mcp_workflowy_node · details');
  assert.equal(det2.querySelectorAll('pre.v2-phone-tool-io').length, 0, 'no empty Input/Output blocks when unavailable');
  const errEl = det2.querySelector('.v2-phone-tool-error');
  assert.ok(errEl && errEl.textContent.includes('Archived copy holds preview only.'));
});

test('phone opcReply.configure matches engine-prefixed session keys in managerPair and phoneHoldManager runs without ReferenceError', async () => {
  const replyConfigs = [];
  const env = createPhoneEnv({
    fetchHandler: async (url) => {
      if (url === '/api/v2/managers') {
        return jsonResp(200, {
          ok: true, available: true,
          managers: [
            { id: CC_1, engine: 'claude', title: 'Manager-Session-318', is_primary: true, holds_seat: true, live_state: 'idle', state: 'open' },
            { id: OC_3, engine: 'opencode', title: 'Manager-Session-317', is_primary: false, holds_seat: false, live_state: 'idle', state: 'open' },
          ],
        });
      }
      if (url.startsWith('/api/v2/sessions/')) {
        const id = decodeURIComponent(url.slice('/api/v2/sessions/'.length));
        const isOc = id === OC_3;
        return jsonResp(200, { ok: true, session: { id, engine: isOc ? 'opencode' : 'claude', title: isOc ? 'Manager-Session-317' : 'Manager-Session-318', is_primary: !isOc, holds_seat: !isOc, live_state: 'idle', state: 'open' } });
      }
      return jsonResp(200, { ok: true });
    },
  });
  env.ctx.opcReply = { configure(cfg) { replyConfigs.push(cfg); }, refreshDestination() {} };
  await env.api.start();
  await env.api.loadManagers();
  await env.api.selectManager(CC_1);

  assert.equal(replyConfigs.length, 1);
  const host = replyConfigs[0].host;
  assert.equal(host.target().session, 'claude:' + CC_1, 'target.session carries engine prefix to match reply.js turn.session');

  const pair = host.managerPair('opencode:' + OC_3);
  assert.ok(pair, 'managerPair resolves engine-prefixed older Manager session');
  assert.equal(pair.here.session, 'opencode:' + OC_3);
  assert.equal(pair.current.session, 'claude:' + CC_1);
  assert.equal(pair.here.row.id, OC_3);
  assert.equal(pair.current.row.id, CC_1);

  // Triggering pointerdown on a Manager chip must not throw ReferenceError: HOLD_MS is not defined.
  const chip = env.byId.get('m-managers').children[0];
  assert.ok(chip, 'manager chip rendered');
  assert.doesNotThrow(() => {
    chip.dispatchEvent({ type: 'pointerdown', isPrimary: true, button: 0, clientX: 10, clientY: 10 });
    chip.dispatchEvent({ type: 'pointermove', clientX: 25, clientY: 10 });
    chip.dispatchEvent({ type: 'pointerup' });
  });
});
