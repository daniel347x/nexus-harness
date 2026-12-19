'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const STATIC_DIR = path.resolve(__dirname, '..', 'static');
const MARKS_SRC = fs.readFileSync(path.join(STATIC_DIR, 'v2-marks-client.js'), 'utf8');
const CORE_SRC = fs.readFileSync(path.join(STATIC_DIR, 'v2-conversation-core.js'), 'utf8');

class ClassList {
  constructor(el) {
    this.el = el;
    this.set = new Set();
  }
  add(...names) { names.filter(Boolean).forEach(n => this.set.add(n)); this._sync(); }
  remove(...names) { names.forEach(n => this.set.delete(n)); this._sync(); }
  toggle(name, force) {
    const on = force === undefined ? !this.set.has(name) : Boolean(force);
    if (on) this.set.add(name);
    else this.set.delete(name);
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
    this.scrollTop = 0;
    this.scrollHeight = 0;
    this.clientHeight = 500;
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
  append(...items) {
    for (const item of items) this.insertBefore(item, null);
  }
  appendChild(item) { return this.insertBefore(item, null); }
  insertBefore(item, ref) {
    if (item == null) return item;
    if (typeof item === 'string') {
      this.textContent += item;
      return item;
    }
    if (item.tagName === '#FRAGMENT') {
      const list = [...item.children];
      for (const child of list) this.insertBefore(child, ref);
      return item;
    }
    if (item.parentNode) item.remove();
    item.parentNode = this;
    if (ref == null) {
      this.children.push(item);
    } else {
      const idx = this.children.indexOf(ref);
      if (idx === -1) this.children.push(item);
      else this.children.splice(idx, 0, item);
    }
    return item;
  }
  remove() {
    if (!this.parentNode) return;
    const idx = this.parentNode.children.indexOf(this);
    if (idx >= 0) this.parentNode.children.splice(idx, 1);
    this.parentNode = null;
  }
  replaceChildren(...items) {
    for (const c of [...this.children]) c.parentNode = null;
    this.children = [];
    this.append(...items);
  }
  setAttribute(k, v) { this.attributes.set(String(k), String(v)); }
  getAttribute(k) { return this.attributes.has(String(k)) ? this.attributes.get(String(k)) : null; }
  removeAttribute(k) { this.attributes.delete(String(k)); }
  addEventListener(type, fn) {
    if (!this.listeners.has(type)) this.listeners.set(type, new Set());
    this.listeners.get(type).add(fn);
  }
  removeEventListener(type, fn) { this.listeners.get(type)?.delete(fn); }
  contains(other) {
    let cur = other;
    while (cur) {
      if (cur === this) return true;
      cur = cur.parentNode;
    }
    return false;
  }
  closest(sel) {
    let cur = this;
    while (cur) {
      if (matchesSimple(cur, sel)) return cur;
      cur = cur.parentNode;
    }
    return null;
  }
  querySelector(sel) {
    for (const child of this.children) {
      if (matchesSimple(child, sel)) return child;
      const found = child.querySelector(sel);
      if (found) return found;
    }
    return null;
  }
  querySelectorAll(sel) {
    const out = [];
    for (const child of this.children) {
      if (matchesSimple(child, sel)) out.push(child);
      out.push(...child.querySelectorAll(sel));
    }
    return out;
  }
}

function matchesSimple(node, sel) {
  if (!sel || !node || !node.classList) return false;
  if (sel.startsWith('.')) return node.classList.contains(sel.slice(1));
  if (sel.startsWith('[data-subject="') && sel.endsWith('"]')) {
    return node.dataset.subject === sel.slice(15, -2);
  }
  return node.tagName === sel.toUpperCase();
}

function makeHarness(responder) {
  const doc = {
    hidden: false,
    body: null,
    defaultView: null,
    listeners: new Map(),
    createElement(tag) { return new FakeNode(tag, doc); },
    createDocumentFragment() { return new FakeNode('#FRAGMENT', doc); },
    addEventListener(t, fn) {
      if (!this.listeners.has(t)) this.listeners.set(t, new Set());
      this.listeners.get(t).add(fn);
    },
    removeEventListener(t, fn) { this.listeners.get(t)?.delete(fn); },
    getSelection() { return { isCollapsed: true }; },
  };
  doc.body = new FakeNode('BODY', doc);

  const requests = [];
  const doFetch = async (urlStr) => {
    requests.push(urlStr);
    const parsed = new URL(urlStr, 'http://127.0.0.1:9911');
    if (parsed.pathname === '/api/v2/marks') {
      const sid = parsed.searchParams.get('session') || '';
      return {
        ok: true,
        status: 200,
        json: async () => ({
          ok: true,
          available: true,
          session_id: sid,
          session: { starred: false, pinned: false, name: null, manager_session: null, tags: [] },
          turns: {},
          tag_defs: [],
          round_reads_since: null,
        }),
      };
    }
    const answer = await responder(parsed);
    const status = answer.status || 200;
    return {
      ok: status >= 200 && status < 300,
      status,
      json: async () => answer.body,
    };
  };

  const sandbox = {
    console,
    URL,
    URLSearchParams,
    TextEncoder,
    TextDecoder,
    Date,
    Math,
    JSON,
    Number,
    String,
    Boolean,
    Array,
    Object,
    Map,
    Set,
    Promise,
    Error,
    RegExp,
    encodeURIComponent,
    decodeURIComponent,
    document: doc,
    setTimeout: () => 1,
    clearTimeout: () => {},
    setInterval: () => 2,
    clearInterval: () => {},
    addEventListener: () => {},
    removeEventListener: () => {},
    fetch: doFetch,
  };
  sandbox.globalThis = sandbox;
  sandbox.window = sandbox;
  doc.defaultView = sandbox;

  vm.createContext(sandbox);
  vm.runInContext(MARKS_SRC, sandbox, { filename: 'v2-marks-client.js' });
  vm.runInContext(CORE_SRC, sandbox, { filename: 'v2-conversation-core.js' });

  const host = doc.createElement('div');
  doc.body.append(host);
  const marksClient = sandbox.opcV2Marks.createMarksClient({ doc, fetchFn: doFetch });
  const ctrl = sandbox.opcV2Conversation.mountV2Conversation(host, {
    marksClient,
    showManagersDropdown: false,
    pollIntervalMs: 60000,
  });
  return { ctrl, requests, sandbox };
}

function flushMicrotasks() {
  return new Promise(resolve => setImmediate(resolve));
}

test('WO-15: Claude sends position+rev, handles changed:false, and recovers from 409 position_unknown by pruning stale DOM', async () => {
  const sid = 'cc-11111111-1111-1111-1111-111111111111';
  let turnCalls = 0;
  const seenQueries = [];

  const { ctrl } = makeHarness((parsed) => {
    assert.equal(parsed.pathname, `/api/v2/sessions/${sid}/turns`);
    seenQueries.push(Object.fromEntries(parsed.searchParams.entries()));
    turnCalls += 1;

    if (turnCalls === 1) {
      return {
        status: 200,
        body: {
          ok: true,
          changed: true,
          reset: true,
          reset_epoch: 0,
          rev: 101,
          position: 'a-3',
          turn_count: 2,
          copy: 'live',
          session: { id: sid, engine: 'claude', runtime: 'claude', state: 'open' },
          turns: [
            { seq: 0, subject: `turn:${sid}@u-1`, role: 'user', text: 'hello', ts: 1000, tools: [] },
            { seq: 1, subject: `turn:${sid}@msg_old`, role: 'assistant', text: 'old answer', ts: 2000, tools: [] },
          ],
        },
      };
    }
    if (turnCalls === 2) {
      return {
        status: 200,
        body: {
          ok: true,
          changed: false,
          reset_epoch: 0,
          rev: 101,
          position: 'a-3',
          turn_count: 2,
          copy: 'live',
          turns: [],
        },
      };
    }
    if (turnCalls === 3) {
      return {
        status: 409,
        body: { ok: false, status: 'position_unknown', error: "position_unknown: uuid 'a-3' not found" },
      };
    }
    return {
      status: 200,
      body: {
        ok: true,
        changed: true,
        reset: true,
        reset_epoch: 0,
        rev: 202,
        position: 'a-new',
        turn_count: 2,
        copy: 'live',
        session: { id: sid, engine: 'claude', runtime: 'claude', state: 'open' },
        turns: [
          { seq: 0, subject: `turn:${sid}@u-1`, role: 'user', text: 'hello', ts: 1000, tools: [] },
          { seq: 1, subject: `turn:${sid}@msg_new`, role: 'assistant', text: 'fresh answer', ts: 3000, tools: [] },
        ],
      },
    };
  });

  ctrl.setSession(sid);
  await flushMicrotasks();
  assert.equal(ctrl.turnsList.children.length, 2);
  assert.deepEqual(
    ctrl.turnsList.children.map(n => n.dataset.subject),
    [`turn:${sid}@u-1`, `turn:${sid}@msg_old`],
  );

  // Poll 2: must send canonical position=a-3 and rev=101 (never after_uuid), and keep DOM intact on changed:false.
  await ctrl.refresh(true);
  assert.equal(seenQueries[1].position, 'a-3');
  assert.equal(seenQueries[1].rev, '101');
  assert.equal(seenQueries[1].after_uuid, undefined);
  assert.equal(ctrl.turnsList.children.length, 2);

  // Poll 3 returns 409 position_unknown -> triggers immediate positionless Poll 4 full reset pruning msg_old.
  await ctrl.refresh(true);
  await flushMicrotasks();
  assert.equal(turnCalls, 4);
  assert.equal(seenQueries[2].position, 'a-3');
  assert.equal(seenQueries[3].position, undefined);
  assert.deepEqual(
    ctrl.turnsList.children.map(n => n.dataset.subject),
    [`turn:${sid}@u-1`, `turn:${sid}@msg_new`],
  );
  ctrl.destroy();
});

test('WO-15: Neon sends position=0 and position=<step_index> cleanly (never after_step_index)', async () => {
  const sid = 'agy-22222222-2222-2222-2222-222222222222';
  let turnCalls = 0;
  const seenQueries = [];

  const { ctrl } = makeHarness((parsed) => {
    seenQueries.push(Object.fromEntries(parsed.searchParams.entries()));
    turnCalls += 1;
    if (turnCalls === 1) {
      return {
        status: 200,
        body: {
          ok: true,
          changed: true,
          reset: true,
          reset_epoch: 0,
          rev: 11,
          position: 0,
          turn_count: 1,
          copy: 'live',
          session: { id: sid, engine: 'antigravity', runtime: 'antigravity', state: 'open' },
          turns: [{ seq: 0, subject: `turn:${sid}@step-0`, role: 'user', text: 'hi', ts: 1000, tools: [] }],
        },
      };
    }
    return {
      status: 200,
      body: {
        ok: true,
        changed: true,
        reset: false,
        reset_epoch: 0,
        rev: 22,
        position: 2,
        turn_count: 2,
        copy: 'live',
        session: { id: sid, engine: 'antigravity', runtime: 'antigravity', state: 'open' },
        turns: [{ seq: 2, subject: `turn:${sid}@step-2`, role: 'assistant', text: 'done', ts: 2000, tools: [] }],
      },
    };
  });

  ctrl.setSession(sid);
  await flushMicrotasks();
  await ctrl.refresh(true);
  assert.equal(seenQueries[1].position, '0');
  assert.equal(seenQueries[1].rev, '11');
  assert.equal(seenQueries[1].after_step_index, undefined);
  assert.equal(ctrl.turnsList.children.length, 2);

  await ctrl.refresh(true);
  assert.equal(seenQueries[2].position, '2');
  assert.equal(seenQueries[2].rev, '22');
  ctrl.destroy();
});

test('WO-15: OpenCode sends rev without position and keeps DOM intact on changed:false', async () => {
  const sid = 'ses_opencodepos001';
  let turnCalls = 0;
  const seenQueries = [];

  const { ctrl } = makeHarness((parsed) => {
    seenQueries.push(Object.fromEntries(parsed.searchParams.entries()));
    turnCalls += 1;
    if (turnCalls === 1) {
      return {
        status: 200,
        body: {
          ok: true,
          changed: true,
          reset: true,
          reset_epoch: 0,
          rev: 77,
          position: null,
          turn_count: 1,
          copy: 'live',
          session: { id: sid, engine: 'opencode', runtime: 'opencode', state: 'open' },
          turns: [{ seq: 0, subject: `turn:${sid}@msg_1`, role: 'assistant', text: 'initial', ts: 1000, tools: [] }],
        },
      };
    }
    return {
      status: 200,
      body: {
        ok: true,
        changed: false,
        reset_epoch: 0,
        rev: 77,
        position: null,
        turn_count: 1,
        copy: 'live',
        turns: [],
      },
    };
  });

  ctrl.setSession(sid);
  await flushMicrotasks();
  assert.equal(ctrl.turnsList.children.length, 1);

  await ctrl.refresh(true);
  assert.equal(seenQueries[1].position, undefined);
  assert.equal(seenQueries[1].rev, '77');
  assert.equal(ctrl.turnsList.children.length, 1, 'changed:false must NOT wipe OpenCode turns');
  ctrl.destroy();
});

test('toggleInlineToolDetail refreshes tool name from server and pretty-prints Neon timestamp+JSON output when opcToolReading is loaded', async () => {
  const sid = 'agy-11111111-2222-3333-4444-555555555555';
  const neonOutput = 'Created At: 2026-12-19T18:23:01Z\nCompleted At: 2026-12-19T18:23:02Z\n{"ok":true}';
  const { ctrl, sandbox } = makeHarness((parsed) => {
    if (parsed.pathname === `/api/v2/sessions/${sid}/turns`) {
      return {
        status: 200,
        body: {
          ok: true,
          changed: true,
          reset: true,
          reset_epoch: 0,
          rev: 5,
          position: 2,
          turn_count: 1,
          copy: 'live',
          session: { id: sid, engine: 'antigravity', runtime: 'antigravity', state: 'open' },
          turns: [{
            seq: 0,
            subject: `turn:${sid}@step-2`,
            role: 'assistant',
            text: '',
            ts: 1000,
            tools: [{ id: 'agy-step-2', name: 'unknown tool', status: 'ok', in_preview: '', in_bytes: 0, out_preview: 'Created At:', out_bytes: 90, has_ref: true }],
          }],
        },
      };
    }
    if (parsed.pathname === `/api/v2/sessions/${sid}/tools/agy-step-2`) {
      return {
        status: 200,
        body: {
          ok: true,
          tool: {
            id: 'agy-step-2',
            name: 'mcp_workflowy_node',
            status: 'ok',
            available: true,
            input: '{"verb":"read"}',
            input_bytes: 15,
            output: neonOutput,
            output_bytes: neonOutput.length,
          },
        },
      };
    }
    return { status: 404, body: { ok: false, error: 'unexpected: ' + parsed.pathname } };
  });

  // Load real tool-record-text.js + tool-reading.js into sandbox.
  const paneStatic = path.resolve(__dirname, '..', '..', 'transcription-pane', 'static');
  vm.runInContext(fs.readFileSync(path.join(paneStatic, 'tool-record-text.js'), 'utf8'), sandbox);
  vm.runInContext(fs.readFileSync(path.join(paneStatic, 'tool-reading.js'), 'utf8'), sandbox);

  ctrl.setSession(sid);
  await flushMicrotasks();

  const card = ctrl.turnsList.querySelector('.v2-tool-card');
  assert.ok(card);
  assert.equal(card._v2ToolSlots.name.textContent, 'unknown tool');
  card._v2ToolSlots.btn.onclick();
  await flushMicrotasks();

  assert.equal(card._v2ToolSlots.name.textContent, 'mcp_workflowy_node');
  const pres = card.querySelectorAll('pre');
  assert.equal(pres.length, 2);
  assert.equal(pres[0].textContent, '{\n  "verb": "read"\n}');
  assert.equal(pres[1].textContent, 'Created At: 2026-12-19T18:23:01Z\nCompleted At: 2026-12-19T18:23:02Z\n{\n  "ok": true\n}');
  ctrl.destroy();
});
