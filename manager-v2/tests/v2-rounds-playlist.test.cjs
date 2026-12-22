'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const REPO = path.resolve(__dirname, '../..');
const V2_STATIC = path.join(REPO, 'manager-v2/static');
const PANE_STATIC = path.join(REPO, 'transcription-pane/static');

const MARKS_SRC = fs.readFileSync(path.join(V2_STATIC, 'v2-marks-client.js'), 'utf8');
const ROUNDS_SRC = fs.readFileSync(path.join(V2_STATIC, 'v2-rounds-pane.js'), 'utf8');
const CORE_SRC = fs.readFileSync(path.join(V2_STATIC, 'v2-conversation-core.js'), 'utf8');
const READ_ALOUD_SRC = fs.readFileSync(path.join(PANE_STATIC, 'read-aloud.js'), 'utf8');
const TAG_FILTER_SRC = fs.readFileSync(path.join(PANE_STATIC, 'tag-filter.js'), 'utf8');

class ClassList {
  constructor(el) { this.el = el; this.set = new Set(); }
  add(...names) { names.filter(Boolean).forEach(n => this.set.add(n)); this._sync(); }
  remove(...names) { names.forEach(n => this.set.delete(n)); this._sync(); }
  toggle(name, force) {
    const on = force === undefined ? !this.set.has(name) : Boolean(force);
    if (on) this.set.add(name); else this.set.delete(name);
    this._sync();
    return on;
  }
  contains(name) { return this.set.has(name); }
  _sync() { this.el._className = [...this.set].join(' '); }
}

class FakeNode {
  constructor(tag, doc) {
    this.tagName = String(tag || 'DIV').toUpperCase();
    this.ownerDocument = doc;
    this.parentNode = null;
    this.children = [];
    this.attributes = new Map();
    this.dataset = {};
    this.style = {};
    this.listeners = new Map();
    this.hidden = false;
    this.disabled = false;
    this.open = false;
    this.value = '';
    this.textContent = '';
    this.innerHTML = '';
    this._className = '';
    this.classList = new ClassList(this);
  }
  get className() { return this._className; }
  set className(val) {
    this.classList.set = new Set(String(val || '').split(/\s+/).filter(Boolean));
    this._className = [...this.classList.set].join(' ');
  }
  get firstChild() { return this.children[0] || null; }
  get nextSibling() {
    if (!this.parentNode) return null;
    const idx = this.parentNode.children.indexOf(this);
    return idx >= 0 && idx + 1 < this.parentNode.children.length ? this.parentNode.children[idx + 1] : null;
  }
  append(...items) { for (const item of items) this.insertBefore(item, null); }
  appendChild(item) { return this.insertBefore(item, null); }
  insertBefore(item, ref) {
    if (item == null) return item;
    if (typeof item === 'string') { this.textContent += item; return item; }
    if (item.tagName === '#FRAGMENT') {
      for (const ch of [...item.children]) this.insertBefore(ch, ref);
      return item;
    }
    if (item.parentNode) item.remove();
    item.parentNode = this;
    if (ref == null) this.children.push(item);
    else {
      const idx = this.children.indexOf(ref);
      if (idx === -1) this.children.push(item);
      else this.children.splice(idx, 0, item);
    }
    return item;
  }
  replaceChildren(...items) {
    for (const ch of [...this.children]) ch.parentNode = null;
    this.children = [];
    this.append(...items);
  }
  remove() {
    if (!this.parentNode) return;
    const idx = this.parentNode.children.indexOf(this);
    if (idx >= 0) this.parentNode.children.splice(idx, 1);
    this.parentNode = null;
  }
  setAttribute(k, v) { this.attributes.set(k, String(v)); }
  getAttribute(k) { return this.attributes.has(k) ? this.attributes.get(k) : null; }
  removeAttribute(k) { this.attributes.delete(k); }
  addEventListener(type, fn) {
    if (!this.listeners.has(type)) this.listeners.set(type, new Set());
    this.listeners.get(type).add(fn);
  }
  removeEventListener(type, fn) { this.listeners.get(type)?.delete(fn); }
  click() {
    let defaultPrevented = false;
    let stopped = false;
    const ev = {
      target: this,
      currentTarget: this,
      preventDefault() { defaultPrevented = true; },
      stopPropagation() { stopped = true; },
      get defaultPrevented() { return defaultPrevented; },
      get stopped() { return stopped; },
    };
    if (typeof this.onclick === 'function') this.onclick(ev);
    for (const fn of [...(this.listeners.get('click') || [])]) fn(ev);
    return ev;
  }
  contains(node) {
    if (node === this) return true;
    return this.children.some(c => c.contains(node));
  }
  matchesSelector(sel) {
    if (sel.startsWith('.')) return this.classList.contains(sel.slice(1));
    if (sel.startsWith('[')) {
      const m = /^\[([^=\]]+)(?:="([^"]*)")?\]$/.exec(sel);
      if (!m) return false;
      const val = this.getAttribute(m[1]);
      return m[2] === undefined ? val !== null : val === m[2];
    }
    return this.tagName === sel.toUpperCase();
  }
  querySelectorAll(sel) {
    const out = [];
    const walk = node => {
      for (const ch of node.children) {
        if (ch.matchesSelector(sel)) out.push(ch);
        walk(ch);
      }
    };
    walk(this);
    return out;
  }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
}

function makeFakeDoc() {
  const docListeners = new Map();
  const doc = {
    hidden: false,
    baseURI: 'http://127.0.0.1:9911/',
    currentScript: null,
    readyState: 'complete',
    createElement(tag) { return new FakeNode(tag, doc); },
    createDocumentFragment() { return new FakeNode('#FRAGMENT', doc); },
    addEventListener(t, fn) {
      if (!docListeners.has(t)) docListeners.set(t, new Set());
      docListeners.get(t).add(fn);
    },
    removeEventListener(t, fn) { docListeners.get(t)?.delete(fn); },
    querySelectorAll() { return []; },
    getSelection() { return { isCollapsed: true }; },
  };
  doc.body = new FakeNode('BODY', doc);
  doc.documentElement = new FakeNode('HTML', doc);
  return doc;
}

function bootV2Env() {
  const doc = makeFakeDoc();
  const storage = new Map();
  const timers = new Set();
  const fakeTagFilterMod = {
    createTagFilter(initial = [], opts = {}) {
      const sel = new Set(initial);
      return {
        selection: sel,
        modeOf: () => '',
        prune: () => false,
        wire: () => {},
        matches: () => true,
        dispose: () => {},
        opts,
      };
    },
  };
  // Rewrite the dynamic ESM import in v2-rounds-pane.js to resolve immediately in vm.
  const patchedRounds = ROUNDS_SRC.replace(
    /const filterReady = import\([^;]+\);/,
    'const filterReady = Promise.resolve(globalThis.__fakeTagFilterMod);'
  );

  const ctx = {
    document: doc,
    URL,
    URLSearchParams,
    console,
    Math,
    Date,
    JSON,
    Map,
    Set,
    Promise,
    Error,
    Number,
    String,
    Array,
    Object,
    RegExp,
    AbortController,
    TextEncoder,
    Uint8Array,
    btoa: s => Buffer.from(String(s), 'binary').toString('base64'),
    encodeURIComponent,
    decodeURIComponent,
    __fakeTagFilterMod: fakeTagFilterMod,
    localStorage: {
      getItem: k => (storage.has(k) ? storage.get(k) : null),
      setItem: (k, v) => { storage.set(k, String(v)); },
      removeItem: k => { storage.delete(k); },
    },
    setInterval(fn, ms) { const id = { fn, ms }; timers.add(id); return id; },
    clearInterval(id) { timers.delete(id); },
    setTimeout(fn, ms) { const id = { fn, ms }; timers.add(id); return id; },
    clearTimeout(id) { timers.delete(id); },
    fetch: async () => { throw new Error('unexpected global fetch'); },
  };
  ctx.globalThis = ctx;
  ctx.window = ctx;
  doc.defaultView = ctx;

  vm.createContext(ctx);
  vm.runInContext(MARKS_SRC, ctx, { filename: 'v2-marks-client.js' });
  vm.runInContext(READ_ALOUD_SRC, ctx, { filename: 'read-aloud.js' });
  vm.runInContext(patchedRounds, ctx, { filename: 'v2-rounds-pane.js' });
  vm.runInContext(CORE_SRC, ctx, { filename: 'v2-conversation-core.js' });
  return { ctx, doc, storage, timers };
}

function flush() {
  return new Promise(resolve => setImmediate(resolve));
}

function makeRoundItem(sid, msgId, { read = false, ts = 1794050000000, seq = 1, runtime = 'claude', sessionName = 'Manager-Session-500', role = 'assistant' } = {}) {
  return {
    subject: `turn:${sid}@${msgId}`,
    session_id: sid,
    session_name: sessionName,
    runtime,
    role,
    seq,
    ts,
    excerpt: `Excerpt of ${msgId}`,
    read,
    starred: false,
    note: '',
    tags: [],
  };
}

function makeStarItem(sid, msgId, { ts = 1794050000000, seq = 1, runtime = 'claude', sessionName = 'Manager-Session-500', role = 'assistant', kind = 'message' } = {}) {
  return {
    subject: kind === 'call' ? `call:${sid}@${msgId}` : `turn:${sid}@${msgId}`,
    session_id: sid,
    session_name: sessionName,
    runtime,
    role,
    kind,
    seq,
    ts,
    excerpt: `Starred excerpt ${msgId}`,
    read: null,
    starred: true,
    note: '',
    tags: [],
  };
}

test('Piece (a2): buildRoundsPlaylist walks A -> B -> C with fresh per-reading closures, prepare without open, accurate below counts, and All read', async () => {
  const { ctx, doc } = bootV2Env();
  assert.equal(typeof ctx.opcV2Rounds.buildRoundsPlaylist, 'function', 'buildRoundsPlaylist exported on opcV2Rounds');

  const sid = 'cc-11111111-2222-4333-8444-555555555555';
  const serverItems = [
    makeRoundItem(sid, 'msg-A', { read: false, ts: 1794050100000, seq: 1 }),
    makeRoundItem(sid, 'msg-B', { read: false, ts: 1794050200000, seq: 3 }),
    makeRoundItem(sid, 'msg-C', { read: false, ts: 1794050300000, seq: 5 }),
  ];
  const markCalls = [];
  const fetchRoundsCalls = [];
  const jumps = [];
  const opened = [];

  const marksClient = {
    subscribe: () => () => {},
    async postMark(payload) {
      markCalls.push(payload);
      const hit = serverItems.find(it => it.subject === payload.subject);
      if (hit && payload.kind === 'read' && payload.action === 'set') hit.read = payload.value;
      return { ok: true };
    },
    async fetchRounds(scope, s) {
      fetchRoundsCalls.push({ scope, sessionId: s });
      return { ok: true, scope, session_id: s, unread_count: serverItems.filter(x => x.read === false).length, items: serverItems.map(x => ({ ...x })) };
    },
    async fetchJson(p) {
      return { ok: true, turn: { text: `Full body for ${p}` } };
    },
  };

  const host = { doc, marksClient, activeSessionId: sid, engineFor: () => null, titleFor: it => it.session_name };
  const buildTurnSpec = (item, opts) => ctx.opcReadAloud.buildV2TurnSpec(item, host, opts);

  // Non-Manager / user turns get null
  assert.equal(ctx.opcV2Rounds.buildRoundsPlaylist({
    marksClient, sessionId: sid, currentSubject: `turn:${sid}@user-1`,
    initialItems: [makeRoundItem(sid, 'user-1', { read: null, role: 'user' })],
    onJumpTurn: j => jumps.push(j), buildTurnSpec,
  }), null, 'non-round / non-Manager turn gets null playlist');

  const plA = ctx.opcV2Rounds.buildRoundsPlaylist({
    marksClient,
    sessionId: sid,
    currentSubject: serverItems[0].subject,
    initialItems: serverItems.map(x => ({ ...x })),
    onJumpTurn: j => jumps.push(j),
    buildTurnSpec,
  });
  assert.ok(plA && plA.kind === 'rounds');

  // State on A
  const stA = plA.state();
  assert.equal(stA.previous, false);
  assert.equal(stA.next, true);
  assert.equal(stA.more, 2);
  assert.equal(stA.below, 2);
  assert.equal(stA.upcoming.message, 'msg-B');
  assert.equal(stA.labels.previous, null);
  assert.equal(stA.labels.markNext, '✓ Read & next');
  assert.equal(stA.labels.next, 'Next unread · 2 more');

  // Lead-in on A
  const specA = buildTurnSpec(serverItems[0], { sourceKind: 'conversation', playlist: plA });
  const leadA = plA.leadIn(specA);
  assert.equal(leadA.transition, 'start');
  assert.equal(leadA.below, 2);
  assert.equal(leadA.time, 1794050100);
  assert.equal(leadA.conversation, null);

  // A.prepare() builds B without calling open() or postMark()
  const prepB = await plA.prepare();
  assert.equal(prepB.message, 'msg-B');
  assert.equal(prepB.playlist, undefined);
  assert.equal(opened.length, 0, 'prepare never calls open');
  assert.equal(markCalls.length, 0, 'prepare never writes marks');

  // A.go({ mark: true, open }) marks A, opens B with a FRESH playlist anchored to B
  const noteAB = await plA.go({
    direction: 'next',
    mark: true,
    open(nextSpec, notice) { opened.push({ nextSpec, notice }); return true; },
  });
  assert.equal(noteAB, '');
  assert.equal(markCalls.length, 1);
  assert.equal(markCalls[0].subject, serverItems[0].subject, 'A marked read');
  assert.equal(opened.length, 1);
  const specB = opened[0].nextSpec;
  assert.equal(specB.message, 'msg-B');
  assert.ok(specB.playlist && specB.playlist !== plA, 'B receives a fresh playlist closure (R2.1)');
  assert.equal(jumps.length, 1);
  assert.equal(jumps[0].subject, serverItems[1].subject);

  // Transition leadIn from A -> B reads B's own below count (1), not A's (2)
  const leadAB = plA.leadIn(specB);
  assert.equal(leadAB.transition, 'next');
  assert.equal(leadAB.below, 1);

  // B's state and prepare() warm C without opening
  const plB = specB.playlist;
  const stB = plB.state();
  assert.equal(stB.more, 1);
  assert.equal(stB.below, 1);
  assert.equal(stB.upcoming.message, 'msg-C');
  const prepC = await plB.prepare();
  assert.equal(prepC.message, 'msg-C');
  assert.equal(opened.length, 1, 'B.prepare() never calls open');

  // B.go({ mark: true, open }) marks B (never A!), opens C with fresh playlist_C
  await plB.go({
    direction: 'next',
    mark: true,
    open(nextSpec, notice) { opened.push({ nextSpec, notice }); return true; },
  });
  assert.equal(markCalls.length, 2);
  assert.equal(markCalls[1].subject, serverItems[1].subject, 'B marked read, never re-marking A');
  assert.equal(opened.length, 2);
  const specC = opened[1].nextSpec;
  assert.equal(specC.message, 'msg-C');
  assert.ok(specC.playlist && specC.playlist !== plB && specC.playlist !== plA);
  assert.equal(plB.leadIn(specC).below, 0);

  // C's state: no more unread; C.go({ mark: true }) marks C and returns 'All read'
  const plC = specC.playlist;
  const stC = plC.state();
  assert.equal(stC.next, false);
  assert.equal(stC.more, 0);
  assert.equal(stC.below, 0);
  assert.equal(stC.labels.next, 'Next unread', 'a captured list never claims the server has nothing newer');
  const noteEnd = await plC.go({
    direction: 'next',
    mark: true,
    open() { throw new Error('must not open when all read'); },
  });
  assert.equal(markCalls.length, 3);
  assert.equal(markCalls[2].subject, serverItems[2].subject);
  assert.equal(noteEnd, 'All read');
});

test('Piece (a2): buildRoundsPlaylist counts only unread below for leadIn and wraps to oldest unread above', async () => {
  const { ctx, doc } = bootV2Env();
  const sid = 'cc-aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee';
  const serverItems = [
    makeRoundItem(sid, 'msg-A', { read: false, ts: 1794050100000, seq: 1 }),
    makeRoundItem(sid, 'msg-B', { read: false, ts: 1794050200000, seq: 2 }),
    makeRoundItem(sid, 'msg-C', { read: true, ts: 1794050300000, seq: 3 }),
  ];
  const marksClient = {
    subscribe: () => () => {},
    postMark: async () => ({ ok: true }),
    fetchRounds: async () => ({ ok: true, items: serverItems.map(x => ({ ...x })) }),
  };
  const host = { doc, marksClient, activeSessionId: sid, engineFor: () => null, titleFor: it => it.session_name };
  const buildTurnSpec = (item, opts) => ctx.opcReadAloud.buildV2TurnSpec(item, host, opts);

  const plB = ctx.opcV2Rounds.buildRoundsPlaylist({
    marksClient, sessionId: sid, currentSubject: serverItems[1].subject,
    initialItems: serverItems, onJumpTurn: () => {}, buildTurnSpec,
  });
  const stB = plB.state();
  assert.equal(stB.more, 1, 'one unread exists above');
  assert.equal(stB.below, 0, 'zero unread below B (Dan ruling [ap:A8GTE6])');
  assert.equal(stB.upcoming.message, 'msg-A');

  const opened = [];
  await plB.go({ direction: 'next', mark: false, open(s, notice) { opened.push({ s, notice }); return true; } });
  assert.equal(opened.length, 1);
  assert.equal(opened[0].s.message, 'msg-A');
  assert.match(opened[0].notice, /oldest unread/);
  const wrapLead = plB.leadIn(opened[0].s);
  assert.equal(wrapLead.transition, 'wrapped');
  assert.equal(wrapLead.below, 1, 'B is unread below A');
});

test('Piece (a2): buildItemsPlaylist walks 3 Starred entries Next & Previous, skips tool calls, writes zero marks, and leads with conversation name', async () => {
  const { ctx, doc } = bootV2Env();
  assert.equal(typeof ctx.opcV2Rounds.buildItemsPlaylist, 'function', 'buildItemsPlaylist exported on opcV2Rounds');

  const sid1 = 'cc-11111111-2222-4333-8444-555555555555';
  const sid2 = 'agy-22222222-3333-4444-8555-666666666666';
  const entries = [
    makeStarItem(sid1, 'star-A', { ts: 1794050100000, runtime: 'claude', sessionName: 'Manager-Session-401' }),
    makeStarItem(sid1, 'tool-X', { ts: 1794050150000, runtime: 'claude', sessionName: 'Manager-Session-401', kind: 'call' }),
    makeStarItem(sid2, 'star-B', { ts: 1794050200000, runtime: 'antigravity', sessionName: 'Neon-Session-12' }),
    makeStarItem(sid1, 'star-C', { ts: 1794050300000, runtime: 'claude', sessionName: 'Manager-Session-401' }),
  ];
  const noteFetches = [];
  let postMarkCount = 0;
  const marksClient = {
    async postMark() { postMarkCount++; return { ok: true }; },
    async fetchNote(kind, noteId) {
      noteFetches.push({ kind, noteId });
      return { ok: true, note: { captured_body: { text: `Saved full text for ${noteId}` } } };
    },
    async fetchJson(p) {
      return { ok: true, note: { captured_body: { text: `Saved via fetchJson ${p}` } } };
    },
  };
  const host = { doc, marksClient, activeSessionId: sid1, engineFor: () => null, titleFor: it => it.session_name };
  const buildTurnSpec = (item, opts) => ctx.opcReadAloud.buildV2TurnSpec(item, host, opts);

  const plA = ctx.opcV2Rounds.buildItemsPlaylist({
    marksClient, entries, currentSubject: entries[0].subject, buildTurnSpec,
  });
  assert.ok(plA && plA.kind === 'items');

  const stA = plA.state();
  assert.equal(stA.position, 1);
  assert.equal(stA.count, 3, 'tool call skipped');
  assert.equal(stA.previous, false);
  assert.equal(stA.next, true);
  assert.equal(stA.labels.previous, '◂ Previous');
  assert.equal(stA.labels.next, 'Next ▸');
  assert.equal(stA.labels.markNext, null);
  assert.equal(stA.upcoming.message, 'star-B');
  assert.equal(stA.upcoming.backend, 'antigravity');

  // prepare() returns spec without calling open
  const prepB = await plA.prepare();
  assert.equal(prepB.message, 'star-B');
  assert.equal(prepB.contextQuery, null);
  assert.equal(prepB.contextNote, 'without the conversation (a starred item)');
  assert.equal(prepB.playlist, undefined);

  // Lead-in for A
  const specA = buildTurnSpec(entries[0], { sourceKind: 'starred', playlist: plA });
  const leadA = plA.leadIn(specA);
  assert.equal(leadA.transition, 'start');
  assert.equal(leadA.time, 1794050100);
  assert.equal(leadA.conversation, 'Manager-Session-401');
  assert.equal(leadA.below, null);

  // Mutate original array after creation to verify immutability
  entries.length = 0;
  assert.equal(plA.state().count, 3, 'immutable snapshot unaffected by caller array mutation');

  // Next: A -> B
  const opened = [];
  await plA.go({ direction: 'next', open(s) { opened.push(s); return true; } });
  assert.equal(opened.length, 1);
  const specB = opened[0];
  assert.equal(specB.message, 'star-B');
  assert.equal(specB.text, `Saved full text for ${sid2}@star-B`);
  assert.equal(specB.contextQuery, null);
  assert.ok(specB.playlist && specB.playlist !== plA);
  assert.equal(plA.leadIn(specB).conversation, 'Neon-Session-12');
  assert.equal(plA.leadIn(specB).transition, 'next');

  // Next: B -> C
  const plB = specB.playlist;
  assert.equal(plB.state().position, 2);
  assert.equal(plB.state().previous, true);
  assert.equal(plB.state().next, true);
  await plB.go({ direction: 'next', open(s) { opened.push(s); return true; } });
  const specC = opened[1];
  assert.equal(specC.message, 'star-C');
  const plC = specC.playlist;
  assert.equal(plC.state().position, 3);
  assert.equal(plC.state().next, false);
  assert.equal(plC.state().labels.next, 'End of the list');
  assert.equal(await plC.go({ direction: 'next', open() { throw new Error('must not wrap'); } }), 'End of the list');

  // Previous: B -> A
  await plB.go({ direction: 'previous', open(s) { opened.push(s); return true; } });
  const specBackA = opened[2];
  assert.equal(specBackA.message, 'star-A');
  assert.equal(specBackA.playlist.state().position, 1);
  assert.equal(specBackA.playlist.state().previous, false);

  assert.equal(postMarkCount, 0, 'Starred listening writes zero read marks');
  assert.equal(noteFetches.length, 3);
});

test('Piece (a2): switching UI session or Conversation -> All mid-postMark leaves Rounds playlist bound to captured session', async () => {
  const { ctx, doc } = bootV2Env();
  const sid1 = 'cc-11111111-2222-4333-8444-555555555555';
  const sid2 = 'cc-99999999-8888-4777-8666-555555555555';
  const s1Items = [
    makeRoundItem(sid1, 'r-1', { read: false, ts: 1794050100000, seq: 1 }),
    makeRoundItem(sid1, 'r-2', { read: false, ts: 1794050200000, seq: 2 }),
    makeRoundItem(sid1, 'r-3', { read: false, ts: 1794050300000, seq: 3 }),
  ];
  const s2Items = [
    makeRoundItem(sid2, 'other-1', { read: false, ts: 1794050400000, seq: 1 }),
  ];

  let releaseMark = null;
  const roundsCalls = [];
  const marksClient = ctx.opcV2Marks.createMarksClient({
    doc,
    fetchImpl: async (urlStr, init = {}) => {
      const u = new URL(urlStr, 'http://127.0.0.1:9911');
      if (u.pathname === '/api/v2/marks' && init.method === 'POST') {
        const body = JSON.parse(init.body);
        await new Promise(resolve => { releaseMark = resolve; });
        const hit = s1Items.find(x => x.subject === body.subject);
        if (hit) hit.read = body.value;
        return { ok: true, status: 200, json: async () => ({ ok: true }) };
      }
      if (u.pathname === '/api/v2/rounds') {
        const scope = u.searchParams.get('scope');
        const sess = u.searchParams.get('session');
        roundsCalls.push({ scope, sess });
        const list = scope === 'all' ? [] : (sess === sid2 ? s2Items : s1Items);
        return {
          ok: true, status: 200,
          json: async () => ({ ok: true, scope, session_id: sess, rev: '1', unread_count: list.filter(x => x.read === false).length, items: list.map(x => ({ ...x })) }),
        };
      }
      return { ok: true, status: 200, json: async () => ({ ok: true }) };
    },
  });

  const capturedCalls = [];
  const hostEl = doc.createElement('div');
  const pane = ctx.opcV2Rounds.mountV2Rounds(hostEl, {
    marksClient,
    sessionId: sid1,
    defaultScope: 'conversation',
    callbacks: {
      onReadAloud(item, opts) { capturedCalls.push({ item, opts }); },
    },
  });
  await flush();
  await flush();

  // Header Play unread button must be visible in conversation scope when unread > 0
  const playBtn = hostEl.querySelector('.v2-play-unread-btn');
  assert.ok(playBtn && !playBtn.hidden, '▶ Play unread shown in header');
  assert.equal(playBtn.textContent, '▶ Play unread');
  playBtn.click();
  assert.equal(capturedCalls.length, 1);
  assert.equal(capturedCalls[0].item.subject, s1Items[0].subject);
  assert.equal(capturedCalls[0].opts.sourceKind, 'conversation');
  assert.equal(capturedCalls[0].opts.playlistSpec?.kind, 'rounds');

  const host = { doc, marksClient, activeSessionId: sid1, engineFor: () => null, titleFor: it => it.session_name };
  const buildTurnSpec = (item, opts) => ctx.opcReadAloud.buildV2TurnSpec(item, host, opts);
  const pl = ctx.opcV2Rounds.buildRoundsPlaylist({
    marksClient,
    sessionId: capturedCalls[0].opts.playlistSpec.sessionId,
    currentSubject: capturedCalls[0].opts.playlistSpec.currentSubject,
    initialItems: capturedCalls[0].opts.playlistSpec.initialItems,
    onJumpTurn: () => {},
    buildTurnSpec,
  });

  // Start go({ mark: true }) -> pauses inside postMark
  const opened = [];
  const goPromise = pl.go({ direction: 'next', mark: true, open(s) { opened.push(s); return true; } });
  await flush();
  assert.equal(typeof releaseMark, 'function', 'postMark is in flight');

  // Switch the UI pane to session 2 AND then to All scope mid-mark!
  pane.setSession(sid2);
  pane.setScope('all');
  await flush();
  roundsCalls.length = 0;

  // Finish postMark -> playlist must fetchRounds for sid1 ('conversation') and open r-2 (never sid2 / All)
  // (the UI pane's own marks subscription may separately poll its new 'all' scope).
  releaseMark();
  await goPromise;
  const convCalls = roundsCalls.filter(c => c.scope === 'conversation');
  assert.equal(convCalls.length, 1);
  assert.deepEqual(convCalls[0], { scope: 'conversation', sess: sid1 });
  assert.equal(opened.length, 1);
  assert.equal(opened[0].message, 'r-2');
  assert.equal(opened[0].playlist.state().upcoming.message, 'r-3');
  pane.destroy();
});

test('Piece (a2): failed postMark, failed fetchRounds, and failed fetchNote reject loudly without All read or advancing', async () => {
  const { ctx, doc } = bootV2Env();
  const sid = 'cc-11111111-2222-4333-8444-555555555555';
  const items = [
    makeRoundItem(sid, 'm1', { read: false, ts: 1794050100000 }),
    makeRoundItem(sid, 'm2', { read: false, ts: 1794050200000 }),
  ];
  const host = { doc, activeSessionId: sid, engineFor: () => null, titleFor: it => it.session_name };
  const buildTurnSpec = (item, opts) => ctx.opcReadAloud.buildV2TurnSpec(item, host, opts);

  // 1. Failed postMark
  let fetchCalled = false;
  let openCalled = false;
  const plFailMark = ctx.opcV2Rounds.buildRoundsPlaylist({
    marksClient: {
      subscribe: () => () => {},
      postMark: async () => { throw new Error('mark store 503'); },
      fetchRounds: async () => { fetchCalled = true; return { ok: true, items }; },
    },
    sessionId: sid, currentSubject: items[0].subject, initialItems: items, onJumpTurn: () => {}, buildTurnSpec,
  });
  await assert.rejects(
    () => plFailMark.go({ direction: 'next', mark: true, open() { openCalled = true; return true; } }),
    /mark store 503/,
  );
  assert.equal(fetchCalled, false, 'failed postMark does not advance to fetchRounds');
  assert.equal(openCalled, false, 'failed postMark does not open next');

  // 2. Failed fetchRounds
  const plFailRead = ctx.opcV2Rounds.buildRoundsPlaylist({
    marksClient: {
      subscribe: () => () => {},
      postMark: async () => ({ ok: true }),
      fetchRounds: async () => { throw new Error('rounds read 503'); },
    },
    sessionId: sid, currentSubject: items[0].subject, initialItems: items, onJumpTurn: () => {}, buildTurnSpec,
  });
  await assert.rejects(
    () => plFailRead.go({ direction: 'next', mark: false, open() { openCalled = true; return true; } }),
    /rounds read 503/,
  );
  assert.equal(openCalled, false, 'failed fetchRounds never says All read or opens next');

  // 3. Failed fetchNote in Starred playlist
  const starItems = [
    makeStarItem(sid, 's1', { ts: 1794050100000 }),
    makeStarItem(sid, 's2', { ts: 1794050200000 }),
  ];
  const plFailNote = ctx.opcV2Rounds.buildItemsPlaylist({
    marksClient: {
      fetchNote: async () => { throw new Error('note read 503'); },
    },
    entries: starItems, currentSubject: starItems[0].subject, buildTurnSpec,
  });
  await assert.rejects(
    () => plFailNote.go({ direction: 'next', open() { openCalled = true; return true; } }),
    /note read 503/,
  );
  assert.equal(openCalled, false, 'failed fetchNote rejects loudly without advancing');
});

test('Piece (a2): thinking-block 🔊 calls onReadAloud with part thinking:0, sourceKind conversation, turn.thinking, and playlist null', () => {
  const { ctx, doc } = bootV2Env();
  const sid = 'cc-11111111-2222-4333-8444-555555555555';
  const calls = [];
  const turn = {
    subject: `turn:${sid}@m-think`,
    session_id: sid,
    runtime: 'claude',
    role: 'assistant',
    seq: 4,
    ts: 1794050100000,
    text: 'Visible answer.',
    thinking: 'Internal reasoning step one and step two.',
    tools: [],
  };
  const turnCtx = {
    doc,
    thinkingAllOpen: () => false,
    isProseRound: () => true,
    isMarkableTurn: () => true,
    paintTurnMarkControls: () => {},
    onReadAloud: (t, opts) => calls.push({ t, opts }),
    openTagPopover: () => {},
  };
  const el = ctx.opcV2Conversation.patchTurnNode(null, sid, turn, turnCtx);

  const det = el.querySelector('.v2-thinking');
  assert.ok(det, 'thinking details created');
  const sum = det.querySelector('summary');
  assert.ok(sum, 'thinking summary created');
  const btn = sum.querySelector('.v2-thinking-aloud');
  assert.ok(btn, 'thinking summary carries 🔊 button');
  assert.equal(btn.textContent, '🔊');

  const ev = btn.click();
  assert.equal(ev.defaultPrevented, true, 'prevents toggling <details> when clicking 🔊');
  assert.equal(ev.stopped, true);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].t.subject, turn.subject);
  assert.equal(calls[0].opts.sourceKind, 'conversation');
  assert.equal(calls[0].opts.part, 'thinking:0');
  assert.equal(calls[0].opts.text, 'Internal reasoning step one and step two.');
  assert.equal(calls[0].opts.playlist, null);

  // Patching updated thinking text preserves the 🔊 button
  ctx.opcV2Conversation.patchTurnNode(el, sid, { ...turn, thinking: 'Updated reasoning.' }, turnCtx);
  assert.ok(sum.querySelector('.v2-thinking-aloud'), '🔊 button survives thinking text patch');
  sum.querySelector('.v2-thinking-aloud').click();
  assert.equal(calls.length, 2);
  assert.equal(calls[1].opts.text, 'Updated reasoning.');
});

test('Piece (a2): buildV2TurnSpec reads note.meta.backend when runtime is absent and still refuses missing engine', () => {
  const { ctx, doc } = bootV2Env();
  const host = { doc, activeSessionId: '', engineFor: () => null, titleFor: it => it.session_name || it.session_id };
  const archived = {
    subject: 'turn:agy-33333333-4444-4555-8666-777777777777@step-9',
    session_id: 'agy-33333333-4444-4555-8666-777777777777',
    session_name: 'Archived Neon',
    runtime: null,
    meta: { backend: 'antigravity' },
    ts: 1794050100000,
    excerpt: 'short',
  };
  const spec = ctx.opcReadAloud.buildV2TurnSpec(archived, host, { sourceKind: 'starred' });
  assert.equal(spec.backend, 'antigravity');
  assert.equal(spec.conversation, '33333333-4444-4555-8666-777777777777');

  assert.throws(
    () => ctx.opcReadAloud.buildV2TurnSpec({ ...archived, meta: {} }, host, { sourceKind: 'starred' }),
    /engine not known/,
  );
});
