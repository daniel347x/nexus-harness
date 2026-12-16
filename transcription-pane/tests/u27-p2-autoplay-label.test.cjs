// U27 P2 (Q4): the shared Read Aloud player's Auto-play switch names what it does for the adapter it drives.
// The actual static/read-aloud.js runs in a Node VM over a minimal document, inert saved-reading/media routes and
// empty or preseeded local storage: the real open/paint path is the boundary, never a copied label expression.
// A rounds playlist (and the no-adapter case) gets the read-marking wording; an items playlist keeps U60's
// playback-only wording. Auto-play itself stays off without a saved choice.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const staticDir = path.join(__dirname, '..', 'static');
const defaults = fs.readFileSync(path.join(staticDir, 'refine-defaults.js'), 'utf8');
const core = fs.readFileSync(path.join(staticDir, 'refine-core.js'), 'utf8');
const catalog = JSON.parse(fs.readFileSync(path.join(__dirname, '../../config/models.json'), 'utf8'));
const settings = '\nglobalThis.parent = { opcModelDescriptors: { state: { status: "ready", models: ' + JSON.stringify(catalog) + ' } } };\n'
  + fs.readFileSync(path.join(staticDir, 'refine-settings.js'), 'utf8')
  + '\nopcModelDescriptors.hydrate(' + JSON.stringify({ schema_version: 1, models: catalog }) + ');\n';
const contextService = fs.readFileSync(path.join(staticDir, 'context-service.js'), 'utf8');
const readAloud = fs.readFileSync(path.join(staticDir, 'read-aloud.js'), 'utf8');

// The oracle strings, from U27's P2: em dash U+2014, middle dot U+00B7.
const ROUNDS_OFF = 'Auto-play \u2014 marks each round read as it finishes \u00b7 Off';
const ROUNDS_ON = 'Auto-play \u2014 marks each round read as it finishes \u00b7 On';
const AUTO_KEY = 'pane_read_aloud_autoplay_v1';
// Lead-ins off so no optional spoken cue is requested; nothing else is preseeded.
const leadInsOff = { pane_read_aloud_lead_ins_v1: 'off' };
const SPEC = { backend: 'claude', conversation: 'c1', message: 'm1', text: 'A short reply to read aloud.', contextNote: 'none' };

function storage(saved = {}) {
  const values = new Map(Object.entries(saved));
  return {
    getItem: name => (values.has(name) ? values.get(name) : null),
    setItem: (name, value) => { values.set(name, String(value)); },
    removeItem: name => { values.delete(name); },
    clear: () => values.clear(),
  };
}

function plain(value) {
  return JSON.parse(JSON.stringify(value));
}

// Just enough DOM for open(): elements, attributes, classes, click listeners and an Audio stub that records
// nothing but its own state. Copied from the suite's existing player rig so this file runs alone.
function fakePage({ duration = 3 } = {}) {
  class Node {
    constructor(tag) {
      this.tagName = tag.toUpperCase(); this.children = []; this.parent = null; this.attrs = {}; this.dataset = {};
      this.className = ''; this.textContent = ''; this.disabled = false; this.hidden = false; this.value = ''; this.listeners = {};
      const self = this;
      this.classList = {
        toggle(c, on) { const s = new Set(self.className.split(' ').filter(Boolean)); if (on) s.add(c); else s.delete(c); self.className = [...s].join(' '); },
        add(c) { this.toggle(c, true); }, remove(c) { this.toggle(c, false); },
        contains(c) { return self.className.split(' ').includes(c); },
      };
    }
    setAttribute(k, v) { this.attrs[k] = String(v); if (k.startsWith('data-')) this.dataset[k.slice(5)] = String(v); }
    getAttribute(k) { return Object.hasOwn(this.attrs, k) ? this.attrs[k] : null; }
    append(...nodes) { for (const n of nodes) { n.parent = this; this.children.push(n); } }
    prepend(...nodes) { for (const n of nodes) n.parent = this; this.children.unshift(...nodes); }
    after(node) { node.parent = this.parent; this.parent.children.splice(this.parent.children.indexOf(this) + 1, 0, node); }
    replaceChildren(...nodes) { this.children = []; this.append(...nodes); }
    remove() { if (this.parent) this.parent.children = this.parent.children.filter(n => n !== this); this.parent = null; }
    addEventListener(type, f) { (this.listeners[type] ||= []).push(f); }
    removeEventListener(type, f) { this.listeners[type] = (this.listeners[type] || []).filter(g => g !== f); }
    focus() {}
    scrollIntoView() {}
    closest() { return null; }
    all() { return this.children.flatMap(n => [n, ...n.all()]); }
    querySelectorAll(sel) { const cls = sel.match(/^\.([\w-]+)/)[1]; return this.all().filter(n => n.className.split(' ').includes(cls)); }
    querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  }
  const audios = [];
  class Audio {
    get src() { return this._src || ''; }
    set src(value) { this._src = value; }
    constructor() { this.src = ''; this.readyState = 1; this.duration = duration; this.currentTime = 0; this.paused = true; this.ended = false;
      this.playbackRate = 1; this.defaultPlaybackRate = 1; audios.push(this); }
    play() { this.paused = false; this.ended = false; this.onplay?.(); return Promise.resolve(); }
    pause() { this.paused = true; this.onpause?.(); }
    removeAttribute() { this.src = ''; }
    load() {}
    addEventListener() {}
    removeEventListener() {}
  }
  const winListeners = {};
  const win = { Audio, getSelection: () => '', prompt: () => null,
    addEventListener(type, fn) { (winListeners[type] ||= []).push(fn); },
    removeEventListener(type, fn) { winListeners[type] = (winListeners[type] || []).filter(f => f !== fn); },
    fire(type) { for (const fn of winListeners[type] || []) fn(); } };
  const body = new Node('body');
  const doc = { defaultView: win, body, hidden: false, createElement: tag => new Node(tag),
    getElementById: () => null,
    addEventListener() {}, removeEventListener() {}, fire() {} };
  return { doc, body, audios, win, Node };
}

// An inert provider and store: every rewrite pass answers with fixed prose and every save succeeds, so the
// player reaches a real reading without any network.
function pipeline() {
  const calls = [];
  const item = { id: 'item-1', chunks: [], text: '', complete: true };
  let found = false, generation = 100, activeRun = null, segments = 0;
  const json = data => ({ ok: true, status: 200, json: async () => plain(data) });
  const snapshot = (since = undefined) => {
    const out = plain(item);
    if (since !== undefined) {
      const from = since <= out.chunks.length ? since : 0;
      delete out.text; out.since = from; out.chunkCount = out.chunks.length; out.chunks = out.chunks.slice(from);
    }
    return { found, item: out, config: { configured: true, playbackRate: 1.35 } };
  };
  const fetch = async (url, init = {}) => {
    url = String(url);
    const body = init.body ? JSON.parse(init.body) : null;
    if (url === '/api/read-aloud/settings') return json({ rewrite: null });
    if (url.startsWith('/api/read-aloud/context?')) return json({ text: '', bytes: 0, turns: 0, historyBoundaries: [] });
    if (url.startsWith('/api/read-aloud/item?')) {
      const q = new URLSearchParams(url.split('?')[1]);
      return json(snapshot(q.has('since') ? Number(q.get('since')) : undefined));
    }
    if (url.startsWith('https://openrouter.ai/')) {
      const content = body.messages[1].content;
      calls.push(Array.isArray(content) ? content.map(part => part.text).join('') : content);
      return json({ choices: [{ finish_reason: 'stop', message: { content: 'Spoken pass ' + (calls.length - 1) + '.' } }], usage: { cost: 0 } });
    }
    if (url === '/api/read-aloud/item') {
      if (!body.segment) { Object.assign(item, { chunks: [], text: '', createdAt: ++generation }); activeRun = body.run; segments = 0; }
      segments++;
      item.chunks = [...item.chunks, { index: item.chunks.length, text: body.text, chars: body.text.length, cached: false, seconds: 3 }];
      item.text = item.text ? item.text + '\n\n' + body.text : body.text;
      item.complete = body.done !== false;
      Object.assign(item, { meta: body.meta, sourceHash: body.sourceHash }); found = true;
      return json(snapshot(body.since));
    }
    if (url === '/api/read-aloud/audio') return { ok: true, blob: async () => new Blob(['RIFF']), headers: { get: () => '3' }, json: async () => ({}) };
    throw new Error('unexpected ' + url);
  };
  return { fetch, calls };
}

function bootWith(fetch, page, overrides = {}, saved = {}) {
  const context = { btoa, fetch, Blob, URL, crypto: globalThis.crypto, TextEncoder, AbortController, URLSearchParams, setInterval, clearInterval,
    setTimeout, clearTimeout, localStorage: storage({ refine_provider: 'openrouter', refine_openrouter_api_key: 'k-or', ...saved }), ...overrides };
  vm.createContext(context);
  vm.runInContext(defaults + '\n' + core + '\n' + settings + '\n' + contextService + '\n' + readAloud, context, { filename: 'read-aloud.vm.js' });
  return { api: context.opcReadAloud, page, store: context.localStorage };
}

async function settle() { for (let i = 0; i < 20; i++) await new Promise(r => setImmediate(r)); }
async function until(condition) { for (let i = 0; i < 400 && !condition(); i++) await settle(); assert.ok(condition(), 'condition never held'); }
function press(node) {
  assert.ok(node, 'the control exists in the player');
  const event = { button: 0, preventDefault() {}, stopPropagation() {} };
  if (typeof node.onclick === 'function') node.onclick(event);
  else for (const fn of node.listeners.click || []) fn(event);
}
function visible(node) {
  if (!node) return false;
  for (let n = node; n; n = n.parent) if (n.hidden) return false;
  return true;
}
function endPageAudio(audio) { audio.currentTime = audio.duration; audio.paused = true; audio.ended = true; audio.onended(); }

// The two adapter kinds the switch names, in the shape U59 §5.1 defines. Both record any go() they are given.
function roundsPlaylist(goCalls = []) {
  return { kind: 'rounds',
    state: () => ({ position: null, count: null, previous: false, next: true, more: 2, upcoming: null,
      labels: { previous: null, next: 'Next unread \u00b7 2 more', markNext: '\u2713 Read & next' } }),
    prepare: () => null,
    go: options => { goCalls.push(options); return Promise.resolve(null); },
    leadIn: () => null };
}
function itemsPlaylist(goCalls = []) {
  return { kind: 'items',
    state: () => ({ position: 1, count: 2, previous: true, next: true, more: null, upcoming: null,
      labels: { previous: '\u25c2 Previous', next: 'Next \u25b8', markNext: null } }),
    prepare: () => null,
    go: options => { goCalls.push(options); return Promise.resolve(null); },
    leadIn: () => null };
}

test('U27 P2 rounds Auto-play names its read marking', async () => {
  const p = pipeline(), page = fakePage(), f = bootWith(p.fetch, page, {}, leadInsOff);
  try {
    const view = f.api.open({ doc: page.doc, ...SPEC, text: 'Short.', playlist: roundsPlaylist() });
    await until(() => view.player);
    const auto = page.body.querySelector('.ra-auto');
    assert.ok(visible(auto), 'a rounds playlist shows the Auto-play switch');
    assert.equal(auto.textContent, ROUNDS_OFF);
    assert.equal(auto.getAttribute('aria-pressed'), 'false');
    assert.match(String(auto.title), /mark it read/);

    // The plan's no-adapter fallback: no playlist and no legacy next keeps the rounds wording, and the
    // switch's own visibility policy (hidden without an adapter) is unchanged.
    const bare = f.api.open({ doc: page.doc, ...SPEC, text: 'Short.' });
    await until(() => bare.player);
    const lone = page.body.querySelector('.ra-auto');
    assert.equal(lone.textContent, ROUNDS_OFF, 'with no adapter the switch still names the rounds marking');
    assert.ok(!visible(lone), 'and the existing visibility policy keeps it hidden');

    const again = f.api.open({ doc: page.doc, ...SPEC, text: 'Short.', playlist: roundsPlaylist() });
    await until(() => again.player);
    const toggle = page.body.querySelector('.ra-auto');
    assert.equal(toggle.textContent, ROUNDS_OFF);
    press(toggle);
    assert.equal(toggle.textContent, ROUNDS_ON, 'the same switch names the marking when it is on');
    assert.equal(toggle.getAttribute('aria-pressed'), 'true');
    assert.equal(f.store.getItem(AUTO_KEY), 'on');
  } finally { f.api.close(); }
});

test('U27 P2 items keep their playback-only Auto-play wording', async () => {
  const p = pipeline(), page = fakePage(), f = bootWith(p.fetch, page, {}, leadInsOff);
  try {
    const view = f.api.open({ doc: page.doc, ...SPEC, text: 'Short.', playlist: itemsPlaylist() });
    await until(() => view.player);
    const auto = page.body.querySelector('.ra-auto');
    assert.ok(visible(auto), 'an items playlist shows the Auto-play switch');
    assert.equal(auto.textContent, 'Auto-play next: Off');
    assert.equal(auto.getAttribute('aria-pressed'), 'false');
    assert.match(String(auto.title), /nothing is marked/, 'the items wording keeps its non-marking title');
    assert.doesNotMatch(String(auto.title), /mark it read/);
    press(auto);
    assert.equal(auto.textContent, 'Auto-play next: On');
    assert.equal(auto.getAttribute('aria-pressed'), 'true');
    assert.equal(f.store.getItem(AUTO_KEY), 'on');
  } finally { f.api.close(); }
});

test('U27 P2 Auto-play remains off without a saved choice', async () => {
  const p = pipeline(), page = fakePage(), goCalls = [], f = bootWith(p.fetch, page, {}, leadInsOff);
  try {
    const view = f.api.open({ doc: page.doc, ...SPEC, text: 'Short.', playlist: roundsPlaylist(goCalls) });
    await until(() => view.player?.playing);
    const auto = page.body.querySelector('.ra-auto');
    assert.equal(f.store.getItem(AUTO_KEY), null, 'opening a reading writes no Auto-play choice');
    assert.equal(auto.getAttribute('aria-pressed'), 'false', 'Auto-play is off without a saved choice');
    assert.match(auto.textContent, /Off$/);
    endPageAudio(view.audio); await settle();
    assert.deepEqual(goCalls, [], 'with Auto-play off, a reply that plays to its end neither marks nor advances');
    assert.equal(f.store.getItem(AUTO_KEY), null, 'and no choice is written by the end either');
    assert.equal(auto.getAttribute('aria-pressed'), 'false');
  } finally { f.api.close(); }
});
