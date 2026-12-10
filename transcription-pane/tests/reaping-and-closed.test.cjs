'use strict';
// P3 §4.8 & §5 W2.5r:
// 1. Health strip (#sessions-reaping beside #sessions-host-load in sessions.html & m-programs.html, no new pane)
//    paints the §4.8 reaping line from fixture health.lifecycle + Meta.reaping, hides in History and on failure.
// 2. Closed resumable sessions read "closed · resumable", clearly apart from "gone", across desktop (sessions.js + app.js)
//    and phone (m.js), and "gone" is never reconnectable.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {pane} = require('./pane-fixture.cjs');
const {phone} = require('./composer-phone-feedback-fixture.cjs');

const STATIC = path.join(__dirname, '../static');
const read = f => fs.readFileSync(path.join(STATIC, f), 'utf8');
const env = x => ({schemaVersion: 1, backend: 'claude', ...x});

function sessionsFixture(transport, {sidebarOnly = false} = {}) {
  const nodes = new Map();
  let now = Date.now();
  class Node {
    constructor(tag = 'div') {
      this.tag = tag; this.children = []; this.parentNode = null; this.content = '';
      this.attributes = {}; this.dataset = {}; this.value = ''; this.title = '';
      this.scrollTop = 0; this.clientHeight = 100; this.isConnected = true;
      this.style = {setProperty: (k, v) => { this.attributes[k] = v; }, removeProperty: k => { delete this.attributes[k]; }};
      const cls = new Set();
      this.classList = {add: x => cls.add(x), remove: x => cls.delete(x), toggle: (x, on) => (on ? cls.add(x) : cls.delete(x)), contains: x => cls.has(x)};
    }
    get hidden() { return Object.hasOwn(this.attributes, 'hidden'); }
    set hidden(v) { if (v) this.attributes.hidden = ''; else delete this.attributes.hidden; }
    set textContent(v) { this.content = v; this.replaceChildren(); }
    get textContent() { return this.content + this.children.map(x => x.textContent).join(''); }
    append(...items) { for (const x of items) { if (x.tag === 'fragment') { this.append(...[...x.children]); continue; } x.remove(); x.parentNode = this; this.children.push(x); } }
    prepend(x) { x.remove(); x.parentNode = this; this.children.unshift(x); }
    insertBefore(x, next) { x.remove(); x.parentNode = this; this.children.splice(next ? this.children.indexOf(next) : this.children.length, 0, x); }
    replaceChildren(...items) { for (const x of this.children) x.parentNode = null; this.children = []; this.append(...items); }
    remove() { if (this.parentNode) { const p = this.parentNode; p.children.splice(p.children.indexOf(this), 1); this.parentNode = null; } }
    setAttribute(k, v) { this.attributes[k] = v; }
    getAttribute(k) { return Object.hasOwn(this.attributes, k) ? this.attributes[k] : null; }
    removeAttribute(k) { delete this.attributes[k]; }
    toggleAttribute(name, force) { const on = force === undefined ? this.getAttribute(name) == null : !!force; on ? this.setAttribute(name, '') : this.removeAttribute(name); return on; }
    querySelector() { return null; }
    querySelectorAll() { return []; }
    hidePopover() {}
    matches() { return false; }
    addEventListener() {}
    get scrollHeight() { return 100; }
    getBoundingClientRect() { return {top: 0, bottom: 100, left: 0, right: 100, width: 100, height: 100}; }
  }
  const el = id => { if (!nodes.has(id)) { const n = new Node(); n.id = id; nodes.set(id, n); } return nodes.get(id); };
  for (const id of ['sessions-host-load', 'sessions-reaping']) { const p = new Node('p'); p.id = id; p.hidden = true; nodes.set(id, p); }
  const doc = {
    hidden: false, body: {dataset: {view: sidebarOnly ? 'programs' : ''}},
    getElementById: el, querySelector: sel => String(sel).startsWith('#') ? el(String(sel).slice(1)) : null,
    querySelectorAll: () => [], createElement: t => new Node(t), createDocumentFragment: () => new Node('fragment'),
    getSelection: () => null, addEventListener() {},
    defaultView: {localStorage: {getItem: () => null, setItem() {}, removeItem() {}}},
  };
  const ctx = {
    Date: class extends Date { static now() { return now; } },
    TextEncoder, TextDecoder, AbortController, URLSearchParams, Response,
    setTimeout: (fn, ms) => (ms === 0 ? queueMicrotask(fn) : 0), clearTimeout() {}, setInterval() {},
    BroadcastChannel: class { postMessage() {} },
    fetch: async (u, opts = {}) => {
      const url = String(u);
      const body = d => new Response(JSON.stringify(d));
      if (url === '/api/pins') return body({schemaVersion: 1, pins: {}});
      if (url.startsWith('/api/telemetry')) return body({schemaVersion: 1, backend: 'telemetry', status: 'unavailable', sessions: {}});
      if (url.startsWith('/api/opencode/')) return body({schemaVersion: 1, backend: 'opencode', status: 'complete', observedAt: now / 1000, sessions: [], active: [], messages: []});
      if (url.startsWith('/api/history/programs')) return body({schemaVersion: 1, backend: 'history', status: 'empty', units: [], claude: [], opencode: [], hasMore: false, total: {units: 0, sessions: 0}, archive: {lastSweepAt: null}});
      if (url.startsWith('/api/claude/turns')) return body(env({uuid: 'u', turnFacts: null}));
      if (url.startsWith('/api/claude/subagents')) return body(env({sessions: [], hasMore: false, status: 'complete'}));
      if (url.startsWith('/api/claude/events')) return body(env({
        sessionRef: 's1', scopeRef: 'm1', fileEpoch: 'e1', leafRef: 'l1', targetRef: null,
        events: [], branches: [], traces: [], diagnostics: [], status: 'complete', change: 'snapshot', hasMore: false, deltaCursor: null,
      }));
      if (url.startsWith('/api/claude/sessions')) {
        const q = new URLSearchParams(url.split('?')[1] || '');
        if (q.get('role') === 'Manager') return body(env({sessions: [], status: 'complete', hasMore: false}));
        const data = await transport(url, opts, q);
        return data instanceof Response ? data : body(data);
      }
      return body({error: 'inert ' + url});
    },
  };
  const shared = fs.readFileSync(path.join(__dirname, '../../chrome-extension/codenomad-session-watcher/tool-record-text.js'), 'utf8');
  const core = fs.readFileSync(path.join(__dirname, '../../chrome-extension/codenomad-session-watcher/tool-preview-core.js'), 'utf8');
  const files = ['conversation-reader.js', 'conversation-row.js', 'conversation.js', 'conversation-rounds.js', 'conversation-presenter.js', 'conversation-selection.js', 'sessions.js'];
  vm.runInNewContext(shared + '\n;\n' + core + '\n;\n' + files.map(read).join('\n;\n'), ctx);
  ctx.document = doc;
  const api = ctx.opcClaudeHistory.create(doc);
  const flush = async (n = 4) => { for (let i = 0; i < n; i++) await new Promise(r => setImmediate(r)); };
  return {api, el, flush};
}

test('W2.5r markup: #sessions-reaping sits beside #sessions-host-load in both desktop and phone Programs (no new pane)', () => {
  for (const file of ['sessions.html', 'm-programs.html']) {
    const html = read(file);
    assert.match(html, /<p id="sessions-host-load"[^>]*><\/p>\s*<p id="sessions-reaping"[^>]*><\/p>/, file);
  }
  const css = read('sessions.css');
  assert.match(css, /#sessions-host-load,\s*#sessions-reaping/);
});

test('W2.5r reaping line: desktop and phone paint §4.8 line from fixture lifecycle + watch queue, hide in History and on failure', async () => {
  const reaping = {
    resident: {job: 12, conductor: 6, manager: 2, standing: 3, base: 1, unknown: 0},
    past_grace: {count: 1, by_class: {job: 1}, without_item: 0},
    items_open: 3,
    oldest_item_s: 420,
    line: 'Reaping: resident 24 · past grace 1 · watch items 3 · oldest 420 s',
  };
  const row = {
    sessionRef: 'h1', uuid: '11111111-1111-4111-8111-111111111111', executionId: 'cc-11111111-1111-4111-8111-111111111111',
    storeRef: 's1', generation: 1, role: 'Manager', source: 'host', title: 'Mgr', cwd: '/w',
    lifecycle: 'live', state: 'ready', capabilities: {nativeInput: true, controls: true, reconnect: true},
    scopes: [{scopeRef: 'm1', label: 'main'}],
  };
  for (const sidebarOnly of [false, true]) {
    let fail = false;
    const f = sessionsFixture(async () => {
      if (fail) return new Response(JSON.stringify({error: 'host down'}), {status: 502});
      return env({sessions: [row], status: 'complete', hasMore: false, hostLoad: {rows_behind_sets: 0, loop_lag_ms_max_60s: 0}, reaping});
    }, {sidebarOnly});
    await f.api.list(); await f.flush();
    assert.equal(f.el('sessions-reaping').hidden, false);
    assert.equal(f.el('sessions-reaping').textContent, reaping.line);
    assert.match(f.el('sessions-reaping').title, /resident by class · job: 12/);
    assert.match(f.el('sessions-reaping').title, /past grace without item: 0/);
    // #sessions-host-load remains independent and hidden when load is 0.
    assert.equal(f.el('sessions-host-load').hidden, true);
    // Switching to History hides the reaping line.
    f.api.setView('history'); await f.flush();
    assert.equal(f.el('sessions-reaping').hidden, true);
    assert.equal(f.el('sessions-reaping').textContent, '');
    // Switching back and failing clears it.
    fail = true;
    f.api.setView('week'); await f.flush();
    assert.equal(f.el('sessions-reaping').hidden, true);
  }
});

test('W2.5r closed · resumable apart from gone on desktop (sessions.js + app.js) and phone (m.js)', async () => {
  const closedRow = {
    sessionRef: 's-closed', uuid: '22222222-2222-4222-8222-222222222222', executionId: 'agy-22222222-2222-4222-8222-222222222222',
    backend: 'antigravity', storeRef: 'st1', generation: 1, role: 'Manager', source: 'host', title: 'Closed Neon',
    cwd: '/w', lifecycle: 'sleeping', state: 'exited', closedResumable: true, gone: false, cardPhase: 'done',
    capabilities: {nativeInput: false, controls: false, reconnect: true},
    scopes: [{scopeRef: 'm-closed', label: 'main'}],
  };
  const goneRow = {
    sessionRef: 's-gone', uuid: '33333333-3333-4333-8333-333333333333', executionId: 'agy-33333333-3333-4333-8333-333333333333',
    backend: 'antigravity', storeRef: 'st1', generation: 1, role: 'Manager', source: 'host', title: 'Gone Neon',
    cwd: '/w', lifecycle: 'ended', state: 'exited', closedResumable: false, gone: true, cardPhase: 'gone',
    capabilities: {nativeInput: false, controls: false, reconnect: false},
    scopes: [{scopeRef: 'm-gone', label: 'main'}],
  };
  // 1. Desktop sessions.js sidebar rows (flat Managers view) + conversation activity banner.
  const f = sessionsFixture(async () => env({sessions: [closedRow, goneRow], status: 'complete', hasMore: false}));
  f.el('sessions-role').value = 'manager';
  await f.api.list(); await f.flush();
  for (const g of f.el('sessions-list').children) g.children[0]?.onclick?.();
  const listText = f.el('sessions-list').textContent;
  assert.match(listText, /host · closed · resumable · Send reconnects it/);
  assert.match(listText, /host · gone/);
  assert.doesNotMatch(listText, /Gone Neon[\s\S]*closed · resumable/);

  await f.api.browse(closedRow); await f.flush();
  assert.match(f.el('history-activity').textContent, /closed · resumable/);
  await f.api.browse(goneRow); await f.flush();
  assert.match(f.el('history-activity').textContent, /^gone\b/);
  assert.doesNotMatch(f.el('history-activity').textContent, /closed · resumable/);

  // 2. Desktop composer app.js: closed · resumable is reconnectable; gone is not.
  const p = pane();
  const closedTarget = {
    ...closedRow, targetRef: 'T'.repeat(32), scope: 'main',
  };
  const goneTarget = {
    ...goneRow, targetRef: 'G'.repeat(32), scope: 'main', capabilities: {nativeInput: false, controls: false, reconnect: true},
  };
  assert.equal(p.api.reconnectableManager(closedTarget), true);
  assert.match(p.api.endedManagerText(closedTarget), /closed · resumable/);
  assert.equal(p.api.reconnectableManager(goneTarget), false, 'a gone session must never be reconnectable');
  assert.match(p.api.endedManagerText(goneTarget), /gone/);
  assert.doesNotMatch(p.api.endedManagerText(goneTarget), /closed · resumable/);

  // 3. Phone m.js: closed · resumable vs gone in Chat state.
  const ph = phone();
  ph.ctx.phone.state.target = {...ph.target, backend: 'antigravity', executionId: closedRow.executionId, uuid: closedRow.uuid,
    lifecycle: 'sleeping', closedResumable: true, gone: false, capabilities: {nativeInput: false, controls: false, reconnect: true}};
  ph.ctx.phone.bindManager(ph.ctx.phone.state.target, true);
  assert.match(ph.ctx.document.getElementById('m-state').textContent, /closed · resumable/);

  ph.ctx.phone.state.target = {...ph.target, backend: 'antigravity', executionId: goneRow.executionId, uuid: goneRow.uuid,
    lifecycle: 'ended', closedResumable: false, gone: true, capabilities: {nativeInput: false, controls: false, reconnect: false}};
  ph.ctx.phone.bindManager(ph.ctx.phone.state.target, true);
  assert.match(ph.ctx.document.getElementById('m-state').textContent, /gone/);
  assert.doesNotMatch(ph.ctx.document.getElementById('m-state').textContent, /closed · resumable/);
});

test('R2 close, release and durability faults remain non-green on desktop and phone outside History', async () => {
  for(const sidebarOnly of [false,true]) {
    for(const fault of [
      {close_stuck:2}, {release_stuck:5}, {host_durability_unhealthy:true}, {available:false}
    ]) {
      let failed=false;
      const reaping={resident:{job:0},past_grace:{count:0},items_open:0,
        close_stuck:0,release_stuck:0,host_durability_unhealthy:false,available:true,
        closes_in_flight:{claude:4,neon:0,opencode:0},...fault};
      const f=sessionsFixture(async()=>failed?new Response('{}',{status:502}):
        env({sessions:[],status:'complete',hasMore:false,reaping}),{sidebarOnly});
      await f.api.list();await f.flush();
      const line=f.el('sessions-reaping');
      assert.equal(line.hidden,false);
      assert.match(line.textContent,/⚠/);
      assert.equal(line.style.fontWeight,'700');
      assert.equal(line.style.color,'#d58b17');
      assert.match(line.title,/terminating · claude: 4/);
      failed=true;
      await f.api.list();await f.flush();
      assert.equal(line.hidden,false,'an unavailable refresh must not hide an active fault');
      f.api.setView('history');await f.flush();
      assert.equal(line.hidden,true);
    }
  }
});
