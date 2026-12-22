'use strict';
// Targeted phone ↳ New sub-session tests (so-r20 item 3 C3, LOCK [ap:UUSVSN] A1).
// Mounts real static/m.html and real static/m.js in an offline Node VM with inert fetch.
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

const CC_1 = 'cc-11111111-2222-3333-4444-555555555555';
const CC_SUB_EXISTING = 'cc-22222222-2222-3333-4444-555555555555';
const LAUNCHED_SID = 'cc-sub-new-0001';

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
    id, ownerDocument: ownerDoc, children: [], parentNode: null, dataset: {},
    style: { _props: new Map(), setProperty(k, v) { this._props.set(k, String(v)); }, getPropertyValue(k) { return this._props.get(k) || ''; }, removeProperty(k) { this._props.delete(k); } },
    attributes: attrs, hidden: false, disabled: false, open: false, checked: true, value: '', textContent: '', innerHTML: '', title: '',
    scrollTop: 0, scrollHeight: 200, clientHeight: 100, clientWidth: 390, clientTop: 0, selectionStart: 0, selectionEnd: 0, contentWindow: null,
    get isConnected() { return true; },
    setAttribute(k, v) { attrs[k] = String(v); },
    getAttribute(k) { return Object.prototype.hasOwnProperty.call(attrs, k) ? attrs[k] : null; },
    hasAttribute(k) { return Object.prototype.hasOwnProperty.call(attrs, k); },
    removeAttribute(k) { delete attrs[k]; },
    toggleAttribute(k, force) { const on = force === undefined ? !Object.prototype.hasOwnProperty.call(attrs, k) : !!force; if (on) attrs[k] = ''; else delete attrs[k]; return on; },
    addEventListener(type, fn) { if (!listeners.has(type)) listeners.set(type, []); listeners.get(type).push(fn); },
    removeEventListener(type, fn) { const arr = listeners.get(type); if (arr) listeners.set(type, arr.filter(f => f !== fn)); },
    dispatchEvent(ev) { for (const fn of (listeners.get(ev.type) || [])) fn(ev); return true; },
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
    prepend(...items) { for (const it of [...items].reverse()) { if (!it) continue; if (it.parentNode) it.remove(); it.parentNode = node; node.children.unshift(it); } },
    after(...items) {
      if (!node.parentNode) return;
      const p = node.parentNode;
      let idx = p.children.indexOf(node) + 1;
      for (const it of items) { if (!it) continue; if (it.parentNode) it.remove(); it.parentNode = p; p.children.splice(idx++, 0, it); }
    },
    insertBefore(child, ref) {
      if (child.parentNode) child.remove();
      child.parentNode = node;
      const idx = ref ? node.children.indexOf(ref) : -1;
      if (idx >= 0) node.children.splice(idx, 0, child); else node.children.push(child);
      return child;
    },
    replaceChildren(...items) { for (const c of node.children) c.parentNode = null; node.children = []; node.append(...items); },
    remove() { if (!node.parentNode) return; node.parentNode.children = node.parentNode.children.filter(c => c !== node); node.parentNode = null; },
    focus() {}, blur() {}, setSelectionRange(a, b) { node.selectionStart = a; node.selectionEnd = b; }, scrollIntoView() {},
    matches(sel) { return matchSimple(node, sel); }, closest(sel) { let cur = node; while (cur) { if (matchSimple(cur, sel)) return cur; cur = cur.parentNode; } return null; },
    querySelector(sel) { return findAll(node, sel)[0] || null; }, querySelectorAll(sel) { return findAll(node, sel); },
    getBoundingClientRect() { return { top: 0, bottom: 100, left: 0, right: 390, width: 390, height: 100 }; },
    getClientRects() { return [node.getBoundingClientRect()]; },
  };
  Object.defineProperty(node, 'className', { get() { return [...classes].join(' '); }, set(v) { classes.clear(); for (const c of String(v || '').split(/\s+/)) if (c) classes.add(c); } });
  node.classList = { add(...ns) { for (const n of ns) classes.add(n); }, remove(...ns) { for (const n of ns) classes.delete(n); }, toggle(n, f) { const on = f === undefined ? !classes.has(n) : !!f; if (on) classes.add(n); else classes.delete(n); return on; }, contains(n) { return classes.has(n); } };
  Object.defineProperty(node, 'firstChild', { get() { return node.children[0] || null; } });
  Object.defineProperty(node, 'lastChild', { get() { return node.children.at(-1) || null; } });
  Object.defineProperty(node, 'childNodes', { get() { return node.children; } });
  return node;
}

function matchSimple(node, selector) {
  for (const part of String(selector || '').split(',')) {
    let s = part.trim().replace(/^:scope\s*>\s*/, '');
    if (!s) continue;
    let ok = true;
    const tagMatch = /^([a-z0-9-]+)/i.exec(s);
    if (tagMatch) { if (node.tagName !== tagMatch[1].toUpperCase()) ok = false; s = s.slice(tagMatch[0].length); }
    for (const m of s.matchAll(/\.([a-zA-Z0-9_-]+)/g)) if (!node.classList.contains(m[1])) ok = false;
    for (const m of s.matchAll(/#([a-zA-Z0-9_-]+)/g)) if (node.id !== m[1]) ok = false;
    for (const m of s.matchAll(/\[([^=\]]+)(?:="([^"]*)")?\]/g)) {
      const k = m[1], v = m[2];
      const actual = k.startsWith('data-') ? node.dataset?.[k.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase())] : node.getAttribute(k);
      if (v === undefined) { if (actual == null) ok = false; } else if (String(actual) !== v) ok = false;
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

function makeDoc() {
  const byId = new Map();
  const doc = {};
  const docEl = makeNode('html', '', doc), head = makeNode('head', '', doc), body = makeNode('body', '', doc);
  docEl.append(head, body);
  for (const m of M_HTML.matchAll(/<([a-z0-9-]+)[^>]*\bid="([^"]+)"/gi)) {
    const tag = m[1], id = m[2];
    if (!byId.has(id)) {
      const n = makeNode(tag, id, doc);
      if (['m-rounds', 'm-more-menu', 'm-chat-menu', 'm-refine-choices', 'm-tune', 'm-refine-sheet', 'm-new-form', 'm-sub-form'].includes(id)) n.hidden = true;
      byId.set(id, n);
      body.append(n);
    }
  }
  const struct = byId.get('m-structure');
  if (struct) { const s = makeNode('span', '', doc); s.className = 'm-structure-text'; struct.append(s); }
  const usageWrap = makeNode('div', '', doc);
  const usageStatus = byId.get('m-usage-status');
  if (usageStatus) { usageStatus.remove(); usageWrap.append(usageStatus); body.append(usageWrap); }
  Object.assign(doc, {
    documentElement: docEl, head, body, hidden: false, activeElement: null, currentScript: null,
    getElementById: id => byId.get(id) || null,
    createElement: tag => makeNode(tag, '', doc),
    createTextNode: t => { const n = makeNode('#text', '', doc); n.textContent = String(t); return n; },
    createDocumentFragment: () => makeNode('#frag', '', doc),
    querySelector: sel => findAll(docEl, sel)[0] || null, querySelectorAll: sel => findAll(docEl, sel),
    addEventListener() {}, removeEventListener() {}, getSelection: () => ({ isCollapsed: true }),
  });
  return { doc, byId };
}

function jsonResp(status, data) {
  const raw = JSON.stringify(data);
  return { ok: status >= 200 && status < 300, status, headers: {}, text: async () => raw, json: async () => JSON.parse(raw) };
}

function createPhoneEnv({primarySeatNumber = 318, primaryTitle = 'Manager-Session-318', closed = false, launchError = null, launchDefaults = null, firstMessageError = null} = {}) {
  const { doc, byId } = makeDoc();
  const storage = new Storage();
  const requests = [];
  const launches = [];
  const sends = [];
  let programsOptions = null;
  let currentLaunchError = launchError;

  const nowSec = Math.floor(Date.now() / 1000);
  const managersPayload = {
    ok: true, available: true, primary_seat_number:primarySeatNumber, sub_session_labels:closed ? [] : [primarySeatNumber+'-a'],
    managers: [
      { id: CC_1, runtime: 'claude', state: 'open', phase: 'idle', turn_live: false, generation: 2,
        manager_session: primaryTitle, display_name: primaryTitle, display: { actual_model: 'claude-opus-5-5', actual_effort: 'xhigh' },
        resumable: true, can_receive_now: { status: 'ready', ok: true }, started_at: nowSec - 1000, recency: nowSec - 10 },
      { id: CC_SUB_EXISTING, runtime: 'claude', state: 'open', phase: 'idle', turn_live: false, generation: 1,
        manager_session: 'Manager-Session-318-a', display_name: 'Manager-Session-318-a', display: {},
        resumable: true, can_receive_now: { status: 'ready', ok: true }, started_at: nowSec - 900, recency: nowSec - 20 },
    ],
  };
  if (closed) managersPayload.managers = [];

  const ctx = {
    console, URL, URLSearchParams, TextEncoder, TextDecoder, AbortController, DOMException, Response,
    crypto: webcrypto, localStorage: storage, document: doc, opcAppMetadata: metadataApi(),
    innerHeight: 844, innerWidth: 390, visualViewport: null, scrollY: 0, scrollTo() {},
    requestAnimationFrame: () => 0, cancelAnimationFrame() {}, performance: { now: () => Date.now() },
    navigator: { clipboard: { writeText: async () => {} }, sendBeacon: null },
    location: { protocol: 'http:', href: 'http://127.0.0.1:9911/m', search: '', origin: 'http://127.0.0.1:9911' },
    setTimeout: () => 0, clearTimeout() {}, setInterval: () => 1, clearInterval() {},
    addEventListener() {}, removeEventListener() {}, setImmediate, queueMicrotask,
    ResizeObserver: class { observe() {} disconnect() {} }, MutationObserver: class { observe() {} disconnect() {} },
    fetch: async (url, opts = {}) => {
      const u = String(url);
      const body = opts.body ? JSON.parse(opts.body) : null;
      requests.push({ url: u, method: opts.method || 'GET', body });
      if (u === '/api/v2/managers') return jsonResp(200, managersPayload);
      if (u === '/api/usage') return jsonResp(200, { schemaVersion: 1, backend: 'usage', now: nowSec });
      if (u === '/api/claude/launch-defaults') {
        const reply = typeof launchDefaults === 'function' ? await launchDefaults() : launchDefaults;
        if (reply && typeof reply === 'object' && 'status' in reply && 'body' in reply) return jsonResp(reply.status, reply.body);
        return jsonResp(200, { schemaVersion: 1, backend: 'claude', name: 'Manager-Session-319', managerSession: '319', model: 'claude-opus-5-5', effort: 'high', ...(reply || {}) });
      }
      if (u === '/api/claude/first-messages') {
        if (firstMessageError) return jsonResp(404,{ok:false,error:firstMessageError});
        return jsonResp(200, {
          schemaVersion: 1, backend: 'claude',
          manager: 'Greetings · Manager-Session-{N}.',
          subSession: 'Greetings · sub-session {N}-{letter} of Manager-Session-{N}.\n\nReason for this sub-session: ',
        });
      }
      if (u === '/api/launch-manager') {
        launches.push(body);
        if (currentLaunchError) return jsonResp(409, { ok: false, error: currentLaunchError, message: currentLaunchError });
        return jsonResp(200, { schemaVersion: 1, session: LAUNCHED_SID, sid: LAUNCHED_SID, session_id: LAUNCHED_SID, parent: body.subSessionOf ? CC_1 : null, role: body.subSessionOf ? 'manager_sub' : 'manager', engine: body.engine, message_id: 42, deduped: false });
      }
      if (u === '/api/send') {
        sends.push(body);
        return jsonResp(200, { schemaVersion: 1, message: { id: 99, key: body.messageUuid } });
      }
      if (u.startsWith('/api/v2/sessions/')) {
        const sid = decodeURIComponent(u.slice('/api/v2/sessions/'.length).split(/[?#]/)[0]);
        return jsonResp(200, { schemaVersion: 1, session: { id: sid, runtime: 'claude', role: 'manager_sub', state: 'open', display_name: 'Manager-Session-318-b', generation: 1 } });
      }
      return jsonResp(404, { ok: false, error: 'unexpected route: ' + u });
    },
  };
  vm.createContext(ctx);
  vm.runInContext('globalThis.window=globalThis; globalThis.matchMedia=()=>({matches:false,addEventListener(){}});', ctx);
  for (const name of [
    'refine-defaults.js', 'refine-settings.js', 'refine-core.js', 'quota-halt.js',
    'manager-order.js', 'older-manager.js', 'opencode-manager.js', 'message-markdown.js',
    'structure-pass.js', 'dictation.js', 'composer-core.js', 'composer.js', 'composer-view.js',
    'phone-composer.js', 'composer-delivery.js',
  ]) {
    vm.runInContext(load(STATIC_DIR, name), ctx);
  }
  vm.runInContext(load(V2_STATIC_DIR, 'markdown.js'), ctx);
  vm.runInContext(load(V2_STATIC_DIR, 'v2-marks-client.js'), ctx);
  ctx.opcV2Programs = {
    mountV2Programs(hostEl, options) {
      programsOptions = options;
      return { setActiveSession() {}, setVisible() {}, refresh() {}, getState: () => ({}), destroy() {} };
    },
  };
  ctx.opcV2Conversation = {
    mountV2Conversation() {
      return { viewport: makeNode('div'), setSession() {}, jumpToTurn() {}, jumpLatest() {}, setFollow() {}, setVisible() {}, refresh() {}, setRoundsOpenState() {}, getState: () => ({}) };
    },
  };
  ctx.opcV2Rounds = {
    mountV2Rounds() { return { setSession() {}, setScope() {}, setVisible() {}, refresh() {} }; },
  };
  const stripped = M_JS.replace(/\nphoneManager\.start\(\);\s*$/, '\n');
  vm.runInContext(stripped + '\nglobalThis.__phone = phoneManager;', ctx);
  return { api: ctx.__phone, byId, requests, launches, sends, managersPayload, getProgramsOptions: () => programsOptions, setLaunchError: err => { currentLaunchError = err; } };
}

test('a successful phone launch clears the line under the pills for both Manager and sub-session', async () => {
  for (const sub of [false,true]) {
    const env=createPhoneEnv();
    await env.api.start();
    await (sub ? env.api.openNewSub() : env.api.openNewManager());
    const result=await (sub ? env.api.launchNewSub() : env.api.launchManager());
    assert.equal(result.acknowledged,true);
    assert.equal(env.byId.get(sub ? 'm-sub-status' : 'm-new-status').textContent,'');
  }
});

test('an unavailable first message remains visible after a successful launch, with or without own paragraphs', async () => {
  for (const added of ['', 'My own opening.']) {
    const env=createPhoneEnv({firstMessageError:'first message fixture unavailable'});
    await env.api.start();
    await env.api.openNewManager();
    if (added) {
      env.byId.get('m-new-added').value=added;
      env.byId.get('m-new-added').dispatchEvent({type:'input'});
    }
    const result=await env.api.launchManager();
    assert.equal(result.acknowledged,true);
    const line=env.byId.get('m-new-status');
    assert.match(line.textContent,/First message unavailable.*first message fixture unavailable/);
    assert.equal(line.dataset.error,'true');
    assert.equal(env.launches[0].opening,added || undefined);
  }
});

test('phone m.html and m.js restore ↳ New sub-session and post subSessionOf + opening without duplicate /api/send', async () => {
  assert.ok(M_HTML.includes('id="m-new-sub"'), 'm-new-sub menu entry restored');
  assert.ok(M_HTML.includes('id="m-sub-form"'), 'm-sub-form restored');
  assert.ok(M_HTML.includes('id="m-sub-status"'), 'm-sub-status restored');
  assert.equal(M_JS.includes('not offered on the Destination 2 routes'), false, 'removal notice deleted');

  const env = createPhoneEnv();
  await env.api.start();

  // Trigger via Programs callback onNewSession('sub'), just like the phone UI.
  env.getProgramsOptions().callbacks.onNewSession('sub');
  await new Promise(r => setImmediate(r));
  await new Promise(r => setImmediate(r));

  assert.equal(env.byId.get('m-sub-form').hidden, false);
  assert.equal(env.byId.get('m-sub-title').textContent, 'Sub-session 318-b of Manager-Session-318');
  assert.equal(env.byId.get('m-sub-form').dataset.name, 'Manager-Session-318-b');
  assert.equal(env.byId.get('m-sub-form').dataset.managerSession, '318-b');
  assert.match(env.byId.get('m-sub-text').value, /sub-session 318-b of Manager-Session-318/);

  // Type a reason into the composer box and launch via Claude runtime.
  env.byId.get('m-sub-added').value = 'check the build';
  env.byId.get('m-sub-added').dispatchEvent({ type: 'input' });
  const res = await env.api.launchNewSub();
  assert.equal(res.acknowledged, true);
  assert.equal(env.launches.length, 1);
  assert.equal(env.launches[0].engine, 'claude');
  assert.strictEqual(env.launches[0].subSessionOf, 318);
  assert.equal(env.launches[0].name, 'Manager-Session-318-b');
  assert.equal(env.launches[0].opening, 'Greetings · sub-session 318-b of Manager-Session-318.\n\nReason for this sub-session: check the build');
  assert.equal(env.sends.length, 0, 'opening travels as M1 in POST /api/launch-manager, never sent twice');
  assert.equal(env.byId.get('m-sub-text').value, '');
  assert.equal(env.api.state.selected, LAUNCHED_SID);

  // OpenCode crisis runtime posts subSessionOf + opening and omits model/effort.
  env.byId.get('m-new-runtime').value = 'opencode';
  await env.api.openNewSub();
  const resOc = await env.api.launchNewSub();
  assert.equal(resOc.acknowledged, true);
  assert.equal(env.launches.length, 2);
  assert.equal(env.launches[1].engine, 'opencode');
  assert.strictEqual(env.launches[1].subSessionOf, 318);
  assert.equal('model' in env.launches[1], false);
  assert.equal('effort' in env.launches[1], false);
  assert.match(env.launches[1].opening, /sub-session 318-b of Manager-Session-318/);
  assert.equal(env.sends.length, 0);
});

test('phone ↳ captures Room seat 220 rather than title 219 or an unnumbered display name', async () => {
  for (const primaryTitle of ['Manager-Session-219', 'Custom primary for the crisis']) {
    const env = createPhoneEnv({primaryTitle, primarySeatNumber:220});
    await env.api.start();
    await env.api.openNewSub();
    assert.equal(env.byId.get('m-sub-form').dataset.subSessionOf, '220');
    assert.equal(env.byId.get('m-sub-form').dataset.name, 'Manager-Session-220-b');
    env.byId.get('m-sub-form').dataset.managerSession = '219-a';
    const result = await env.api.launchNewSub();
    assert.equal(result.acknowledged, true);
    assert.equal(env.launches[0].subSessionOf, 220, primaryTitle);
    assert.equal(env.launches[0].name, 'Manager-Session-220-b', primaryTitle);
    assert.match(env.launches[0].opening, /sub-session 220-b of Manager-Session-220/, primaryTitle);
    assert.equal(env.sends.length, 0);
  }
});

test('phone ↳ supports the closed latest primary when no Manager is open', async () => {
  const env = createPhoneEnv({primarySeatNumber:220, closed:true});
  await env.api.start();
  await env.api.openNewSub();
  assert.equal((await env.api.launchNewSub()).acknowledged, true);
  assert.equal(env.launches[0].subSessionOf, 220);
  assert.equal(env.launches[0].name, 'Manager-Session-220-a');
});

test('phone pills keep the Room population and order, without inserting an unlisted selection or touching its draft', async () => {
  const env = createPhoneEnv();
  env.managersPayload.managers = [
    {...env.managersPayload.managers[1], state:'closed', manager_session:'Manager-Session-100-a',
      title:'Manager-Session-100-a', display_name:'Manager-Session-100-a', recency:1, started_at:1},
    {...env.managersPayload.managers[0], manager_session:'Manager-Session-318', recency:2, started_at:1},
  ];
  env.api.state.selected = 'cc-unlisted-selected';
  env.byId.get('m-draft').value = 'Keep these unsent words.';
  await env.api.loadManagers();
  assert.deepEqual(Array.from(env.api.state.managers, row => row.id), [CC_SUB_EXISTING, CC_1]);
  assert.deepEqual(Array.from(env.byId.get('m-managers').children, el => el.dataset.executionId), [CC_SUB_EXISTING, CC_1]);
  assert.equal(env.api.state.selected, 'cc-unlisted-selected');
  assert.equal(env.byId.get('m-draft').value, 'Keep these unsent words.');
  assert.ok(env.requests.some(row => row.url.includes('/api/v2/sessions/cc-unlisted-selected')));
});

test('phone naming uses explicit sibling labels even when a closed sibling is not a pill', async () => {
  const env = createPhoneEnv({closed:true});
  env.managersPayload.sub_session_labels = ['318-d'];
  await env.api.openNewSub();
  assert.equal(env.byId.get('m-sub-form').dataset.name, 'Manager-Session-318-e');
  assert.equal(env.api.state.managers.length, 0);
});

test('phone ↳ visibly reports a missing Room number even with a numbered title', async () => {
  const env = createPhoneEnv({primarySeatNumber:null, primaryTitle:'Manager-Session-219'});
  await env.api.start();
  await env.api.openNewSub();
  assert.match(env.byId.get('m-sub-status').textContent, /Room reports no primary seat number/);
  assert.equal(env.byId.get('m-sub-form').dataset.subSessionOf, '');
  await env.api.launchNewSub();
  assert.equal(env.launches.length, 0);
});

test('WO-2: phone primary ＋ New Manager sends name and rendered opening once in POST /api/launch-manager across claude, antigravity, and opencode with zero POST /api/send', async () => {
  const env = createPhoneEnv();
  await env.api.start();

  // 1. Claude primary launch with default opening + added paragraphs.
  await env.api.openNewManager();
  env.byId.get('m-new-runtime').value = 'claude';
  env.byId.get('m-new-name').value = 'Manager-Session-319';
  env.byId.get('m-new-model').value = 'claude-opus-5-5';
  env.byId.get('m-new-effort').value = 'xhigh';
  env.byId.get('m-new-opening').checked = true;
  env.byId.get('m-new-added').value = 'Focus on the phone launch fix.';
  env.byId.get('m-new-added').dispatchEvent({ type: 'input' });
  const rClaude = await env.api.launchManager();
  assert.equal(rClaude.acknowledged, true);
  assert.equal(env.launches.length, 1);
  assert.deepEqual(Object.keys(env.launches[0]).sort(), ['effort', 'engine', 'model', 'name', 'opening', 'operationId', 'original', 'reply_segments']);
  assert.equal(env.launches[0].engine, 'claude');
  assert.equal(env.launches[0].model, 'claude-opus-5-5');
  assert.equal(env.launches[0].effort, 'xhigh');
  assert.equal(env.launches[0].name, 'Manager-Session-319');
  assert.equal(env.launches[0].opening, 'Greetings · Manager-Session-319.\n\nFocus on the phone launch fix.');
  assert.equal(env.launches[0].original, env.launches[0].opening);
  assert.deepEqual(env.launches[0].reply_segments, [
    { kind: 'quote', text: 'Greetings · Manager-Session-319.' },
    { kind: 'dan', text: 'Focus on the phone launch fix.' },
  ]);
  assert.doesNotMatch(env.launches[0].opening, /\{N\}/);
  assert.equal('subSessionOf' in env.launches[0], false);
  assert.equal(env.sends.length, 0, 'phone primary + New Manager must never fire a duplicate POST /api/send');

  // 2. Antigravity primary launch carries explicit engine/model/effort, name, and rendered opening with zero POST /api/send.
  await env.api.openNewManager();
  env.byId.get('m-new-runtime').value = 'antigravity';
  env.byId.get('m-new-name').value = 'Manager-Session-320';
  env.byId.get('m-new-model').value = 'gemini-4-neon';
  env.byId.get('m-new-effort').value = 'high';
  env.byId.get('m-new-opening').checked = true;
  env.byId.get('m-new-added').value = 'Neon primary check.';
  env.byId.get('m-new-added').dispatchEvent({ type: 'input' });
  const rAgy = await env.api.launchManager();
  assert.equal(rAgy.acknowledged, true);
  assert.equal(env.launches.length, 2);
  assert.deepEqual(Object.keys(env.launches[1]).sort(), ['effort', 'engine', 'model', 'name', 'opening', 'operationId', 'original', 'reply_segments']);
  assert.equal(env.launches[1].engine, 'antigravity');
  assert.equal(env.launches[1].model, 'gemini-4-neon');
  assert.equal(env.launches[1].effort, 'high');
  assert.equal(env.launches[1].name, 'Manager-Session-320');
  assert.equal(env.launches[1].opening, 'Greetings · Manager-Session-320.\n\nNeon primary check.');
  assert.equal(env.launches[1].original, env.launches[1].opening);
  assert.deepEqual(env.launches[1].reply_segments, [
    { kind: 'quote', text: 'Greetings · Manager-Session-320.' },
    { kind: 'dan', text: 'Neon primary check.' },
  ]);
  assert.equal(env.sends.length, 0);

  // 3. OpenCode primary launch omits model/effort and still carries name + rendered opening with zero POST /api/send.
  await env.api.openNewManager();
  env.byId.get('m-new-runtime').value = 'opencode';
  env.byId.get('m-new-name').value = 'Manager-Session-321';
  env.byId.get('m-new-opening').checked = true;
  env.byId.get('m-new-added').value = 'OpenCode primary check.';
  env.byId.get('m-new-added').dispatchEvent({ type: 'input' });
  const rOc = await env.api.launchManager();
  assert.equal(rOc.acknowledged, true);
  assert.equal(env.launches.length, 3);
  assert.deepEqual(Object.keys(env.launches[2]).sort(), ['engine', 'name', 'opening', 'operationId', 'original', 'reply_segments']);
  assert.equal(env.launches[2].engine, 'opencode');
  assert.equal(env.launches[2].name, 'Manager-Session-321');
  assert.equal(env.launches[2].opening, 'Greetings · Manager-Session-321.\n\nOpenCode primary check.');
  assert.equal(env.launches[2].original, env.launches[2].opening);
  assert.deepEqual(env.launches[2].reply_segments, [
    { kind: 'quote', text: 'Greetings · Manager-Session-321.' },
    { kind: 'dan', text: 'OpenCode primary check.' },
  ]);
  assert.equal(env.sends.length, 0);
});

test('WO-2: phone primary ＋ New Manager refusal reopens the form, preserves words, and calls POST /api/send 0 times', async () => {
  const env = createPhoneEnv({ launchError: 'primary_already_seated' });
  await env.api.start();
  await env.api.openNewManager();
  env.byId.get('m-new-runtime').value = 'claude';
  env.byId.get('m-new-name').value = 'Manager-Session-322';
  env.byId.get('m-new-model').value = 'claude-opus-5-5';
  env.byId.get('m-new-effort').value = 'high';
  env.byId.get('m-new-opening').checked = true;
  env.byId.get('m-new-added').value = 'Keep my paragraphs on refusal.';
  env.byId.get('m-new-added').dispatchEvent({ type: 'input' });
  const result = await env.api.launchManager();
  assert.ok(result.reason, 'refused launch reports its reason');
  assert.match(result.reason, /primary_already_seated/);
  assert.equal(env.byId.get('m-new-form').hidden, false);
  assert.equal(env.byId.get('m-new-added').value, 'Keep my paragraphs on refusal.');
  assert.equal(env.launches.length, 1);
  assert.equal(env.launches[0].name, 'Manager-Session-322');
  assert.equal(env.launches[0].opening, 'Greetings · Manager-Session-322.\n\nKeep my paragraphs on refusal.');
  assert.equal(env.sends.length, 0);
});

test('ECRB13 F1: phone sub-session stores no dataset.defaultOpening side copy; empty reason stays app_notice; primary checkbox stays boolean', async () => {
  const env = createPhoneEnv();
  await env.api.start();

  // 1. Sub-session openNewSub never writes form.dataset.defaultOpening; direct edit in sub-text with empty sub-added omits original/reply_segments.
  await env.api.openNewSub();
  assert.equal(env.byId.get('m-sub-form').dataset.defaultOpening, undefined, 'phone sub form must not stash defaultOpening');
  env.byId.get('m-sub-text').value = 'Greetings · sub-session 318-b of Manager-Session-318.\n\nReason for this sub-session: edited directly';
  env.byId.get('m-sub-added').value = '';
  env.byId.get('m-sub-added').dispatchEvent({ type: 'input' });
  const rDirect = await env.api.launchNewSub();
  assert.equal(rDirect.acknowledged, true);
  assert.equal(env.launches.length, 1);
  assert.equal(env.launches[0].opening, 'Greetings · sub-session 318-b of Manager-Session-318.\n\nReason for this sub-session: edited directly');
  assert.equal('original' in env.launches[0], false);
  assert.equal('reply_segments' in env.launches[0], false);

  // 2. Sub-session with dedicated reason box still sends quote/dan reply_segments.
  await env.api.openNewSub();
  env.byId.get('m-sub-added').value = 'Check backup timer';
  env.byId.get('m-sub-added').dispatchEvent({ type: 'input' });
  const rReason = await env.api.launchNewSub();
  assert.equal(rReason.acknowledged, true);
  assert.equal(env.launches.length, 2);
  assert.equal(env.launches[1].original, env.launches[1].opening);
  assert.deepEqual(env.launches[1].reply_segments, [
    { kind: 'quote', text: 'Greetings · sub-session 318-b of Manager-Session-318.\n\nReason for this sub-session:' },
    { kind: 'dan', text: 'Check backup timer' },
  ]);

  // 3. Primary + New Manager with #m-new-opening unchecked still sends Dan words alone (boolean defaultOpening === false).
  await env.api.openNewManager();
  env.byId.get('m-new-runtime').value = 'claude';
  env.byId.get('m-new-name').value = 'Manager-Session-323';
  env.byId.get('m-new-model').value = 'claude-opus-5-5';
  env.byId.get('m-new-effort').value = 'high';
  env.byId.get('m-new-opening').checked = false;
  env.byId.get('m-new-added').value = 'Only my own words without template.';
  env.byId.get('m-new-added').dispatchEvent({ type: 'input' });
  const rDanOnly = await env.api.launchManager();
  assert.equal(rDanOnly.acknowledged, true);
  assert.equal(env.launches.length, 3);
  assert.equal(env.launches[2].opening, 'Only my own words without template.');
  assert.equal(env.launches[2].original, 'Only my own words without template.');
  assert.equal('reply_segments' in env.launches[2], false);
});

test('phone New Manager refreshes the owner suggested name after launch and close/reopen while keeping a name typed in that open box', async () => {
  let nextNum = 441, holdDefaults = null, failDefaults = false;
  const env = createPhoneEnv({
    launchDefaults: async () => {
      if (holdDefaults) await holdDefaults;
      if (failDefaults) return { status: 503, body: { ok: false, error: 'Room unavailable' } };
      return { name: 'Manager-Session-' + nextNum, managerSession: String(nextNum) };
    },
  });
  await env.api.start();

  // 1. First open fills 441; accepted primary launch clears m-new-name so the next open shows 442.
  await env.api.openNewManager();
  assert.equal(env.byId.get('m-new-name').value, 'Manager-Session-441');
  const firstLaunch = await env.api.launchManager();
  assert.equal(firstLaunch.acknowledged, true);
  assert.equal(env.launches[0].name, 'Manager-Session-441');
  assert.equal(env.byId.get('m-new-name').value, '');
  assert.equal(env.byId.get('m-new-form').dataset.managerSession || '', '');

  nextNum = 442;
  await env.api.openNewManager();
  assert.equal(env.byId.get('m-new-name').value, 'Manager-Session-442');

  // 2. Closing without launching and reopening after another seat launches shows 443.
  env.byId.get('m-new-close').dispatchEvent({ type: 'click' });
  assert.equal(env.byId.get('m-new-form').hidden, true);
  nextNum = 443;
  await env.api.openNewManager();
  assert.equal(env.byId.get('m-new-name').value, 'Manager-Session-443');

  // 3. A name Dan typed in that same open box is preserved across an open-box reopen and across a refused launch.
  env.byId.get('m-new-name').value = 'My-Phone-443';
  nextNum = 444;
  await env.api.openNewManager();
  assert.equal(env.byId.get('m-new-name').value, 'My-Phone-443');
  env.setLaunchError('primary_busy');
  const refused = await env.api.launchManager();
  assert.match(refused.reason, /primary_busy/);
  assert.equal(env.byId.get('m-new-form').hidden, false);
  assert.equal(env.byId.get('m-new-name').value, 'My-Phone-443');
  env.setLaunchError(null);

  // 4. Reopening a closed box clears any stale value immediately; typing while launch-defaults is in flight wins.
  env.byId.get('m-new-close').dispatchEvent({ type: 'click' });
  let releaseDefaults;
  holdDefaults = new Promise(resolve => { releaseDefaults = resolve; });
  const pendingOpen = env.api.openNewManager();
  assert.equal(env.byId.get('m-new-name').value, '');
  env.byId.get('m-new-name').value = 'Phone-Typed-While-Reading';
  releaseDefaults();
  holdDefaults = null;
  await pendingOpen;
  assert.equal(env.byId.get('m-new-name').value, 'Phone-Typed-While-Reading');

  // 5. Reopening a closed box when launch-defaults fails clears the stale value and reports unavailability.
  env.byId.get('m-new-close').dispatchEvent({ type: 'click' });
  failDefaults = true;
  await env.api.openNewManager();
  assert.equal(env.byId.get('m-new-name').value, '');
  assert.match(env.byId.get('m-new-status').textContent, /Suggested name unavailable/);
});
