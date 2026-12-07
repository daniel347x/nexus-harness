'use strict';
// Real-HTTP NP5 driver for test_card_map.py: loads the actual desktop (sessions.js + app.js) and phone (m.js)
// browser files against an ephemeral PaneHTTPServer and exercises 120 s idle + card-version move + busy turn.
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const readline = require('node:readline');
const {webcrypto} = require('node:crypto');
const {element, read} = require('./dictation-scopes-fixture.cjs');
const {pane} = require('./pane-fixture.cjs');

const STATIC = path.join(__dirname, '../static');
const baseUrl = process.argv[2];
const targetExecutionId = process.argv[3];
if (!baseUrl || !targetExecutionId) {
  console.error('usage: node np5_pages_driver.cjs <baseUrl> <executionId>');
  process.exit(2);
}

const jsonResp = (data, status = 200) => new Response(JSON.stringify(data), {
  status,
  headers: {'Content-Type': 'application/json'},
});

function makePageFetch(label, counters) {
  const inFlight = {cards: 0, maxCards: 0};
  counters[label] = {byPath: {}, inFlight};
  return async (url, opts = {}) => {
    const raw = String(url);
    const parsed = new URL(raw, baseUrl);
    const pathname = parsed.pathname;
    counters[label].byPath[pathname] = (counters[label].byPath[pathname] || 0) + 1;
    // Live HTTP routes handled by the real PaneHTTPServer under test:
    if (pathname === '/api/cards' || pathname.startsWith('/api/claude/')) {
      if (pathname === '/api/cards') {
        inFlight.cards += 1;
        if (inFlight.cards > inFlight.maxCards) inFlight.maxCards = inFlight.cards;
      }
      try {
        return await fetch(baseUrl + raw, {
          ...opts,
          headers: {
            ...(opts.headers || {}),
            Origin: baseUrl,
            Host: new URL(baseUrl).host,
          },
        });
      } finally {
        if (pathname === '/api/cards') inFlight.cards -= 1;
      }
    }
    // Unrelated local/OpenCode/usage routes stay inert so no live OpenCode or external store is touched.
    if (pathname === '/api/pins') return jsonResp({schemaVersion: 1, pins: {}});
    if (pathname === '/api/showcase') return jsonResp({schemaVersion: 1, showcase: {}});
    if (pathname === '/api/bookmarks') return jsonResp({schemaVersion: 1, bookmarks: {}});
    if (pathname === '/api/session-notes') return jsonResp({schemaVersion: 1, notes: {}});
    if (pathname === '/api/program-cards') return jsonResp({schemaVersion: 1, revision: 1, groups: [], reports: {}, pauses: {}, seals: {}});
    if (pathname === '/api/program-cards/progress') return jsonResp({schemaVersion: 1, progress: {}});
    if (pathname === '/api/history/trimmed') return jsonResp({schemaVersion: 1, backend: 'history', status: 'complete', trimmed: {}});
    if (pathname === '/api/telemetry') return jsonResp({schemaVersion: 1, backend: 'telemetry', status: 'unavailable', sessions: {}});
    if (pathname === '/api/usage') return jsonResp({schemaVersion: 1, now: Date.now() / 1000, ageSeconds: 1, claude: {}, neon: {}});
    if (pathname.startsWith('/api/opencode/')) return jsonResp({schemaVersion: 1, backend: 'opencode', status: 'complete', observedAt: Date.now() / 1000, sessions: [], active: [], messages: []});
    if (pathname.startsWith('/api/marks/')) return jsonResp({schemaVersion: 1, kind: pathname.split('/').pop(), revision: 1, unchanged: true, entries: {}});
    if (pathname === '/api/tool-selection') return jsonResp({schemaVersion: 1, epoch: 'e', revision: 1, selection: null});
    return jsonResp({error: 'inert fixture route: ' + pathname}, 404);
  };
}

function makeDesktop(counters, getNow) {
  const nodes = new Map();
  class Node {
    constructor(tag = 'div') {
      this.tag = tag; this.ownerDocument = doc; this.children = []; this.parentNode = null;
      this.content = ''; this.attributes = {}; this.dataset = {}; this.value = '';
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
    removeEventListener() {}
    focus() {}
    scrollIntoView() {}
    get scrollHeight() { return this.id === 'history-viewport' ? el('history-events').children.length * 100 : 100; }
    getBoundingClientRect() { return {top: 0, bottom: 100, left: 0, right: 100, width: 100, height: 100}; }
  }
  const el = id => { if (!nodes.has(id)) { const n = new Node(); n.id = id; nodes.set(id, n); } return nodes.get(id); };
  const doc = {
    hidden: false, activeElement: null, body: null,
    getElementById: el, querySelector: sel => String(sel).startsWith('#') ? el(String(sel).slice(1)) : null,
    querySelectorAll: () => [], createElement: t => new Node(t), createDocumentFragment: () => new Node('fragment'),
    getSelection: () => null, addEventListener() {}, removeEventListener() {},
    defaultView: {localStorage: {getItem: () => null, setItem() {}, removeItem() {}}, location: {origin: baseUrl, search: '?embedded=1'}},
  };
  doc.body = new Node('body');
  const pageFetch = makePageFetch('desktop', counters);
  const ctx = {
    Date: class extends Date { static now() { return getNow(); } },
    TextEncoder, TextDecoder, AbortController, DOMException, URL, URLSearchParams, Response,
    crypto: webcrypto, console,
    setTimeout: (fn, ms) => (ms === 0 ? queueMicrotask(fn) : setTimeout(fn, ms)),
    clearTimeout,
    setInterval() { return 0; },
    clearInterval() {},
    BroadcastChannel: class { postMessage() {} close() {} },
    fetch: pageFetch,
  };
  const files = [
    'conversation-reader.js', 'conversation-row.js', 'conversation.js', 'conversation-rounds.js',
    'conversation-selection.js', 'conversation-presenter.js', 'marks.js', 'seen-latest.js',
    'quota-halt.js', 'manager-order.js', 'sessions.js',
  ];
  const shared = fs.readFileSync(path.join(__dirname, '../../chrome-extension/codenomad-session-watcher/tool-record-text.js'), 'utf8');
  const core = fs.readFileSync(path.join(__dirname, '../../chrome-extension/codenomad-session-watcher/tool-preview-core.js'), 'utf8');
  vm.runInNewContext(
    shared + '\n;\n' + core + '\n;\n' + files.map(f => fs.readFileSync(path.join(STATIC, f), 'utf8')).join('\n;\n'),
    ctx,
  );
  ctx.document = doc;
  const api = ctx.opcClaudeHistory.create(doc);

  // Desktop composer (app.js) wired to the same desktop page's held /api/cards stream.
  const composer = pane();
  composer.ctx.fetch = makePageFetch('desktop_composer', counters);
  composer.ctx.document.getElementById = (() => {
    const orig = composer.ctx.document.getElementById;
    const frameNode = {
      id: 'claude-sessions-frame',
      contentWindow: {
        opcDesktopView: {
          watchComposer: (id, cb) => api.watchComposer(id, cb),
        },
      },
      addEventListener() {},
    };
    return id => (id === 'claude-sessions-frame' ? frameNode : orig(id));
  })();
  return {api, composer, ctx};
}

function makePhone(counters, getNow) {
  const elements = new Map(), store = new Map();
  const doc = {
    hidden: false, activeElement: null, addEventListener() {}, removeEventListener() {},
    querySelector() { return null; }, querySelectorAll() { return []; },
  };
  const makeEl = (tag, owner) => {
    const n = element(tag, owner);
    Object.defineProperties(n, {
      firstChild: { get() { return this.children[0] || null; } },
      lastChild: { get() { return this.children[this.children.length - 1] || null; } },
      nextSibling: {
        get() {
          if (!this.parentNode) return null;
          const idx = this.parentNode.children.indexOf(this);
          return idx >= 0 ? (this.parentNode.children[idx + 1] || null) : null;
        },
      },
    });
    return n;
  };
  doc.createElement = tag => makeEl(tag, doc);
  doc.body = makeEl('body', doc);
  doc.body.dataset.view = 'chat';
  doc.activeElement = doc.body;
  const el = id => {
    if (!elements.has(id)) { const node = makeEl('div', doc); node.id = id; elements.set(id, node); }
    return elements.get(id);
  };
  doc.getElementById = el;
  el('m-composer-problem').hidden = true;
  const problem = makeEl('span', doc); problem.className = 'm-problem-text'; el('m-composer-problem').append(problem);
  const pageFetch = makePageFetch('phone', counters);
  const ctx = {
    Date: class extends Date { static now() { return getNow(); } },
    URL, TextEncoder, TextDecoder, AbortController, DOMException, URLSearchParams, Response,
    crypto: webcrypto, document: doc, navigator: {}, console,
    window: {origin: baseUrl, location: {origin: baseUrl}, matchMedia: () => ({matches: true, addEventListener() {}}), addEventListener() {}},
    localStorage: {
      get length() { return store.size; },
      key: i => [...store.keys()][i] ?? null,
      getItem: k => store.get(k) ?? null,
      setItem: (k, v) => store.set(k, String(v)),
      removeItem: k => store.delete(k),
    },
    setTimeout: (fn, ms) => (ms === 0 ? queueMicrotask(fn) : setTimeout(fn, ms)),
    clearTimeout,
    setInterval() { return 0; },
    clearInterval() {},
    fetch: pageFetch,
  };
  vm.createContext(ctx);
  const deps = [
    'conversation-reader.js', 'conversation.js', 'conversation-selection.js',
    'refine-defaults.js', 'refine-core.js', 'refine-settings.js', 'context-service.js',
    'structure-pass.js', 'dictation.js', 'composer-core.js', 'composer.js', 'composer-view.js',
    'phone-composer.js', 'composer-delivery.js', 'manager-order.js', 'quota-halt.js', 'seen-latest.js',
  ];
  vm.runInContext(
    deps.map(read).join('\n;\n') + '\n;\n' +
    read('m.js').replace(/phoneManager\.start\(\);\s*$/, '') + '\nthis.phone = phoneManager;',
    ctx,
  );
  return {phone: ctx.phone, ctx};
}

const sleep = ms => new Promise(r => setTimeout(r, ms));
async function until(pred, timeoutMs = 5000, label = 'condition') {
  const end = Date.now() + timeoutMs;
  while (Date.now() < end) {
    if (pred()) return;
    await sleep(15);
  }
  throw new Error('timeout waiting for ' + label);
}

function resetCounts(counters) {
  for (const k of Object.keys(counters)) {
    counters[k].byPath = {};
    counters[k].inFlight.maxCards = counters[k].inFlight.cards;
  }
}

(async () => {
  let simNow = 1_800_000_000_000;
  const getNow = () => simNow;
  const counters = {};

  const desktop = makeDesktop(counters, getNow);
  const phone = makePhone(counters, getNow);

  // 1. Desktop loads list, opens the idle Neon Manager, starts its held /api/cards loop, and wires composer.
  await desktop.api.list();
  const neonRow = desktop.api.state.inventory.find(r => r.executionId === targetExecutionId);
  if (!neonRow) throw new Error('desktop did not find target Neon Manager ' + targetExecutionId);
  await desktop.api.browse(neonRow);
  desktop.composer.api.state.backend = 'claude';
  desktop.composer.api.state.claudeTarget = {
    ...neonRow,
    scope: 'main',
    backend: 'antigravity',
    capabilities: neonRow.capabilities || {nativeInput: true, controls: false, reconnect: true},
  };
  desktop.composer.api.syncComposerCardWatch();
  desktop.api.startCards();

  // 2. Phone loads Managers, selects the idle Neon Manager, opens initial chat, and starts its held /api/cards loop.
  await phone.phone.loadManagers();
  const phoneRow = phone.phone.state.managers.find(r => r.executionId === targetExecutionId);
  if (!phoneRow) throw new Error('phone did not find target Neon Manager ' + targetExecutionId);
  phone.phone.state.selected = phoneRow.executionId;
  phone.phone.bindManager(phoneRow, true);
  await phone.phone.readChat();
  phone.phone.startCards();

  // Wait until both pages received their initial card and have parked their held /api/cards request.
  await until(() =>
    desktop.api.state.cardsVersion && desktop.api.state.sessionCard &&
    desktop.composer.api.state.claudeManager?.liveState &&
    phone.phone.state.cardsVersion && phone.phone.state.cardsById?.has(targetExecutionId) &&
    counters.desktop.inFlight.cards === 1 && counters.phone.inFlight.cards === 1,
    5000, 'initial cards and parked holds',
  );

  // Let any microtasks settle before announcing ready.
  await sleep(50);
  const rl = readline.createInterface({input: process.stdin, crlfDelay: Infinity});
  const send = obj => process.stdout.write(JSON.stringify(obj) + '\n');
  send({
    phase: 'ready',
    desktopVersion: desktop.api.state.cardsVersion,
    phoneVersion: phone.phone.state.cardsVersion,
    composerPhase: desktop.composer.api.state.claudeManager?.phase ?? null,
    phonePhase: phone.phone.state.target?.phase ?? null,
  });

  for await (const line of rl) {
    if (!line.trim()) continue;
    const msg = JSON.parse(line);
    if (msg.cmd === 'quit') {
      desktop.api.stopCards();
      phone.phone.stopCards();
      send({phase: 'bye'});
      process.exit(0);
    }
    if (msg.cmd === 'idle') {
      resetCounts(counters);
      const totalMs = (msg.seconds || 120) * 1000;
      // Step in 200 ms increments over the full 120 s window:
      // - desktop sessions.js poll() every 600 ms (200 ticks)
      // - phone m.js poll() every 1000 ms (120 ticks)
      // - desktop app.js composer: verify no 2 s clock fires when idle
      for (let elapsed = 200; elapsed <= totalMs; elapsed += 200) {
        simNow += 200;
        if (elapsed % 600 === 0) await desktop.api.poll();
        if (elapsed % 1000 === 0) await phone.phone.poll();
      }
      await sleep(50);
      send({
        phase: 'idle_done',
        desktop: counters.desktop.byPath,
        desktop_composer: counters.desktop_composer.byPath,
        phone: counters.phone.byPath,
        desktopMaxCardsInFlight: counters.desktop.inFlight.maxCards,
        phoneMaxCardsInFlight: counters.phone.inFlight.maxCards,
      });
    } else if (msg.cmd === 'after_move') {
      const prevDesktopVer = desktop.api.state.cardsVersion;
      const prevPhoneVer = phone.phone.state.cardsVersion;
      resetCounts(counters);
      await until(() =>
        desktop.api.state.cardsVersion !== prevDesktopVer &&
        phone.phone.state.cardsVersion !== prevPhoneVer,
        5000, 'cards version move',
      );
      // Advance simulated time so any scheduled poll runs and verify no extra reads follow.
      const totalMs = (msg.seconds || 30) * 1000;
      for (let elapsed = 200; elapsed <= totalMs; elapsed += 200) {
        simNow += 200;
        if (elapsed % 600 === 0) await desktop.api.poll();
        if (elapsed % 1000 === 0) await phone.phone.poll();
      }
      await sleep(50);
      send({
        phase: 'after_move_done',
        desktopVersion: desktop.api.state.cardsVersion,
        phoneVersion: phone.phone.state.cardsVersion,
        desktop: counters.desktop.byPath,
        desktop_composer: counters.desktop_composer.byPath,
        phone: counters.phone.byPath,
      });
    } else if (msg.cmd === 'busy') {
      const prevDesktopVer = desktop.api.state.cardsVersion;
      const prevPhoneVer = phone.phone.state.cardsVersion;
      resetCounts(counters);
      await until(() =>
        desktop.api.state.cardsVersion !== prevDesktopVer &&
        phone.phone.state.cardsVersion !== prevPhoneVer &&
        desktop.api.state.sessionCard?.state?.turnInProgress === true &&
        phone.phone.state.cardsById?.get(targetExecutionId)?.state?.turnInProgress === true,
        5000, 'busy card update',
      );
      const totalMs = (msg.seconds || 3) * 1000;
      for (let elapsed = 200; elapsed <= totalMs; elapsed += 200) {
        simNow += 200;
        if (elapsed % 600 === 0) await desktop.api.poll();
        if (elapsed % 1000 === 0) await phone.phone.poll();
      }
      await sleep(50);
      send({
        phase: 'busy_done',
        desktopVersion: desktop.api.state.cardsVersion,
        phoneVersion: phone.phone.state.cardsVersion,
        desktop: counters.desktop.byPath,
        desktop_composer: counters.desktop_composer.byPath,
        phone: counters.phone.byPath,
      });
    }
  }
})().catch(err => {
  console.error(err && err.stack || err);
  process.exit(1);
});
