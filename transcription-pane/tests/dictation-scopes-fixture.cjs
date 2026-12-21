// Offline page for the real note-editor and Reply dictation scopes: a small fake DOM, one virtual clock for the page, the
// structured lanes and the recorder, a fake microphone/audio worklet, and the pane server's own routes (dictation, note
// context, one sealed note-writer route for Refine, structure and the note writer). Provider calls are inert local JSON;
// no live key and never a network request. Test fixture only.
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { webcrypto } = require('node:crypto');

let appMetadataSeam = null;
function appMetadata() {
  if (!appMetadataSeam) appMetadataSeam = require('./_app_metadata_fixture.cjs').metadataApi();
  return appMetadataSeam;
}

const read = name => fs.readFileSync(path.join(__dirname, '../static', name), 'utf8');
const flush = () => new Promise(resolve => setImmediate(resolve));
async function settle(n = 80) { for (let i = 0; i < n; i++) await flush(); }

function element(tag, owner) {
  const handlers = {};
  const n = {
    tagName: String(tag || 'div').toUpperCase(), className: '', _text: '', value: '', hidden: false, title: '', type: '',
    disabled: false, readOnly: false, placeholder: '', maxLength: 0, spellcheck: false, checked: false, dataset: {}, children: [],
    attrs: {}, listeners: handlers, parentNode: null, ownerDocument: owner, isConnected: true, onclick: null,
    selectionStart: 0, selectionEnd: 0, scrollTop: 0, scrollHeight: 0, clientHeight: 0, offsetWidth: 0,
    style: { setProperty() {}, removeProperty() {}, transform: '', maxHeight: '' },
    get classList() {
      const list = () => String(this.className).split(/\s+/).filter(Boolean), set = v => { this.className = v.join(' '); };
      return { add: c => set([...new Set([...list(), c])]), remove: c => set(list().filter(x => x !== c)),
        contains: c => list().includes(c), toggle: (c, on = !list().includes(c)) => { set(on ? [...new Set([...list(), c])] : list().filter(x => x !== c)); return on; } };
    },
    setAttribute(k, v) { this.attrs[k] = String(v); }, getAttribute(k) { return this.attrs[k] ?? null; }, removeAttribute(k) { delete this.attrs[k]; },
    addEventListener(type, fn) { (handlers[type] ||= []).push(fn); }, removeEventListener() {},
    append(...nodes) { for (const c of nodes) { if (typeof c !== 'object') continue; c.parentNode = this; this.children.push(c); } },
    prepend(...nodes) { for (const c of nodes.reverse()) { c.parentNode = this; this.children.unshift(c); } },
    insertBefore(c, ref) { c.parentNode = this; const i = this.children.indexOf(ref); if (i < 0) this.children.push(c); else this.children.splice(i, 0, c); return c; },
    before(c) { this.parentNode?.insertBefore(c, this); },
    replaceChildren(...nodes) { this.children = []; this._text = ''; this.append(...nodes); },
    remove() { this.isConnected = false; if (this.parentNode) this.parentNode.children = this.parentNode.children.filter(c => c !== this); },
    focus() { if (this.ownerDocument) this.ownerDocument.activeElement = this; }, blur() {},
    setSelectionRange(a, b) { this.selectionStart = a; this.selectionEnd = b; },
    getBoundingClientRect: () => ({ top: 0, left: 0, right: 0, bottom: 0, width: 0, height: 0 }),
    click() { for (const fn of handlers.click || []) fn({ preventDefault() {}, stopPropagation() {}, target: this }); this.onclick?.(); },
    fire(type, extra = {}) {
      const event = { type, target: this, pointerId: 1, pointerType: 'touch', clientX: 10, clientY: 10, isPrimary: true,
        defaultPrevented: false, preventDefault() { this.defaultPrevented = true; }, stopPropagation() {}, ...extra };
      for (const fn of handlers[type] || []) fn(event);
      return event;
    },
    closest(sel) { for (let x = this; x; x = x.parentNode) if (matches(x, sel)) return x; return null; },
    contains(other) { return this === other || this.children.some(c => c.contains?.(other)); },
    querySelector(sel) { return find(this, sel); },
    querySelectorAll(sel) { const out = []; collect(this, sel, out); return out; },
  };
  Object.defineProperty(n, 'textContent', { get() { return this._text + this.children.map(c => c.textContent || '').join(''); },
    set(v) { this._text = String(v ?? ''); this.children = []; } });
  return n;
}
function matches(n, sel) {
  if (sel === 'textarea') return n.tagName === 'TEXTAREA';
  if (sel === 'input') return n.tagName === 'INPUT';
  const id = /^\[data-id="(.*)"\]$/.exec(sel); if (id) return n.dataset?.id === id[1];
  const cls = sel.startsWith('.') ? sel.slice(1) : null;
  return !!cls && String(n.className).split(/\s+/).includes(cls);
}
function find(n, sel) { for (const c of n.children || []) { if (matches(c, sel)) return c; const hit = find(c, sel); if (hit) return hit; } return null; }
function collect(n, sel, out) { for (const c of n.children || []) { if (matches(c, sel)) out.push(c); collect(c, sel, out); } }

function clock() {
  const c = { t: 1000, list: [], seq: 0 };
  c.setTimeout = (fn, ms = 0) => { const id = ++c.seq; c.list.push({ id, at: c.t + ms, fn }); return id; };
  c.clearTimeout = id => { c.list = c.list.filter(x => x.id !== id); };
  c.setInterval = (fn, ms) => { const id = ++c.seq; c.list.push({ id, at: c.t + ms, fn, every: ms }); return id; };
  c.clearInterval = c.clearTimeout;
  c.advance = async ms => {
    const end = c.t + ms;
    for (;;) {
      c.list.sort((a, b) => a.at - b.at); const x = c.list[0];
      if (!x || x.at > end) break;
      c.t = x.at; if (x.every) x.at += x.every; else c.list.shift();
      x.fn(); await settle(4);
    }
    c.t = end; await settle(4);
  };
  return c;
}

const HISTORY = '[USER]\nPlease look at the keyboard button.\n\n---\n\n[ASSISTANT]\nIt stays big while nothing records.';
const ITEM = 'ASSISTANT\nThe keyboard button stays big while nothing records; the menu sits under the thumb.';
const AFTER = '[USER]\nGood, thanks.';
const WRITER = '### The keyboard\nThe assistant says the keyboard button stays big while idle.';

function page(options = {}) {
  const c = clock(), store = options.storage || new Map();
  const state = {
    history: options.history ?? HISTORY, item: options.item ?? ITEM, after: options.after ?? AFTER,
    refineText: options.refineText ?? 'The cleaned dictated words are here.',
    structureOps: options.structureOps ?? [], saved: [], sends: [], notices: [], bodies: [], fetches: [],
    dictation: [], tracks: [], nodes: [], contexts: [], gum: 0, writers: [], plans: [], sendOptions: [], events: [],
  };
  const document = { activeElement: null, hidden: false, addEventListener() {}, removeEventListener() {} };
  document.body = element('body', document); document.activeElement = document.body;
  document.createElement = tag => element(tag, document);
  document.querySelector = sel => document.body.querySelector(sel);
  const localStorage = { getItem: k => store.has(k) ? store.get(k) : null, setItem: (k, v) => store.set(k, String(v)), removeItem: k => store.delete(k),
    key: i => [...store.keys()][i] ?? null, get length() { return store.size; } };
  class Context {
    constructor() { this.state = 'suspended'; this.destination = { id: 'destination' }; this.audioWorklet = { addModule: async () => {} }; state.contexts.push(this); }
    resume() { this.state = 'running'; return Promise.resolve(); }
    createMediaStreamSource(stream) { return { stream, connect() {}, disconnect() {} }; }
    createGain() { return { gain: { value: 1 }, connect() {}, disconnect() {} }; }
    close() { this.state = 'closed'; return Promise.resolve(); }
  }
  class WorkletNode {
    constructor(ctx, name, opts) { this.options = opts; state.nodes.push(this);
      this.port = { postMessage: msg => { this.sent ||= []; this.sent.push(msg); if (msg === 'flush' || (msg && typeof msg === 'object' && msg.type === 'flush')) queueMicrotask(() => this.port.onmessage?.({ data: typeof msg === 'object' ? { type: 'done', id: msg.id } : 'done' })); }, onmessage: null }; }
    connect() {} disconnect() {}
    say(data) { this.port.onmessage?.({ data }); }
  }
  const media = { getUserMedia: async () => {
    state.gum++;
    const track = { stopped: false, muted: false, readyState: 'live', stop() { this.stopped = true; this.readyState = 'ended'; },
      addEventListener() {}, removeEventListener() {} };
    state.tracks.push(track);
    return { getTracks: () => [track], getAudioTracks: () => [track] };
  } };
  const userText = body => (body.messages || []).map(m => typeof m.content === 'string' ? m.content : (m.content || []).map(b => b.text || '').join('')).join('\n')
    || (Array.isArray(body.user) ? body.user.map(b => b.text || '').join('') : String(body.user ?? ''));
  // Read the real writer and block-planner prompt prefixes after boot. Output allowance is shared by
  // all inference jobs, so it cannot distinguish Refine from a block writer or block planner.
  let writerSystems = [], plannerSystem = '';
  const systemText = body => {
    const content = body.system ?? body.messages?.find(message => message.role === 'system')?.content ?? '';
    return typeof content === 'string' ? content : content.map(part => part.text || '').join('');
  };
  const kindOf = body => userText(body).includes('STRUCTURE MODE') ? 'structure'
    : plannerSystem && systemText(body).startsWith(plannerSystem) ? 'plan'
    : writerSystems.some(prefix => systemText(body).startsWith(prefix)) ? 'writer' : 'refine';
  const defaultPlanFor = said => {
    const m = said.match(/<numbered-draft>\n([\s\S]*?)\n<\/numbered-draft>/);
    const count = m ? Math.max(1, m[1].split('\n').length) : 1;
    return JSON.stringify({
      blocks: [{ id: 'b1', kind: 'related', heading: 'Topic', summary: 'The assistant says the keyboard button stays big while idle.', ranges: [[1, count]], glue: [] }],
      omit: [], feedback: null,
    });
  };
  const runKind = async (kind, said) => {
    if (kind === 'structure') {
      state.events.push('structure entered');
      await options.beforeStructure?.();
      const ops = typeof state.structureOps === 'function' ? state.structureOps(said) : state.structureOps;
      state.events.push('structure finished'); return JSON.stringify(ops || []);
    }
    await options.beforeRefine?.(said);
    state.events.push('refine');
    return typeof state.refineText === 'function' ? state.refineText(said) : state.refineText;
  };
  // A keyed router still answers in its own choices envelope; Claude's Max route answers the writer's JSON.
  const envelope = (routed, text) => routed ? { choices: [{ finish_reason: 'stop', message: { content: text } }] } : { schemaVersion: 1, text };
  const fetch = async (url, init = {}) => {
    const u = String(url), text = String(init.body || '');
    state.fetches.push({ url: u, body: text });
    if (u.startsWith('/api/item-stars/note-context')) return { ok: true, status: 200, json: async () => ({ schemaVersion: 1, ...(options.kind ? { kind: options.kind } : {}),
      history: state.history, item: state.item, after: state.after, historyBytes: state.history.length, afterBytes: state.after.length }) };
    if (u.startsWith('/api/note-writer') || u.startsWith('https://')) {
      const routed = u.startsWith('https://');
      const body = JSON.parse(text), said = userText(body), kind = kindOf(body);
      if (kind === 'plan') {
        state.plans.push(body); state.bodies.push({ kind: 'plan', text: said, body }); state.events.push('plan');
        await options.beforePlan?.(body);
        return { ok: true, status: 200, json: async () => envelope(routed,
          typeof options.planText === 'function' ? options.planText(body, said) : options.planText ?? defaultPlanFor(said)) };
      }
      if (kind === 'writer') {
        state.writers.push(body); state.events.push('writer');
        await options.beforeWriter?.(body);
        return { ok: true, status: 200, json: async () => envelope(routed,
          typeof options.writerText === 'function' ? options.writerText(body) : options.writerText ?? WRITER) };
      }
      state.bodies.push({ kind, text: said, body });
      return { ok: true, status: 200, json: async () => envelope(routed, await runKind(kind, said)) };
    }
    if (u.startsWith('/api/dictation')) {
      const next = state.dictation.shift() || { text: 'Dictated words.', doubted: null };
      return { ok: true, status: 200, json: async () => ({ text: next.text, doubted: next.doubted ?? null, seconds: 0.5, saved: null }) };
    }
    throw new Error('unexpected fetch ' + u);
  };
  const ctx = { console, TextEncoder, TextDecoder, URL, URLSearchParams, crypto: webcrypto, AbortController, DOMException, ReadableStream, Headers,
    document, localStorage, fetch, confirm: () => true, performance: { now: () => c.t }, innerHeight: 800, innerWidth: 1200,
    setTimeout: (fn, ms) => ms ? c.setTimeout(fn, ms) : (setImmediate(fn), 0), clearTimeout: c.clearTimeout, setInterval: c.setInterval, clearInterval: c.clearInterval,
    queueMicrotask, Uint8Array, Int16Array, ArrayBuffer, DataView, navigator: { mediaDevices: media }, AudioContext: Context, AudioWorkletNode: WorkletNode,
    addEventListener() {}, removeEventListener() {},
    opcRefineSettings: () => ({ provider: 'anthropic', model: 'claude-opus-5-5', apiKey: 'offline-fixture-not-a-key', thinking: 'medium', historyMode: 'whole', budgetKb: 64 }) };
  ctx.window = { document, localStorage, innerHeight: 800, innerWidth: 1200, addEventListener() {}, removeEventListener() {} };
  ctx.globalThis = ctx;
  Object.defineProperty(ctx, 'opcAppMetadata', { enumerable: true, configurable: true, get: appMetadata });
  ctx.parent = { opcModelDescriptors: { state: { status: 'ready',
    models: JSON.parse(fs.readFileSync(path.join(__dirname, '../../config/models.json'), 'utf8')) } } };
  vm.createContext(ctx);
  vm.runInContext(['refine-defaults.js', 'refine-core.js', 'refine-settings.js', 'context-service.js', 'edit-records.js', 'structure-pass.js',
    'block-planner.js', 'dictation.js', 'dictation-flow.js', 'note-editor.js', 'composer-core.js', 'composer.js', 'composer-view.js', 'reply.js'].map(name => read(name)).join('\n;\n'), ctx);
  writerSystems = vm.runInContext('[NOTE_WRITER_SYSTEM_PROMPT].map(text => text.split("{{block_mark}}")[0])', ctx);
  plannerSystem = vm.runInContext('BLOCK_PLANNER_SYSTEM_PROMPT.split("\\n")[0]', ctx);
  const structureClock = { now: () => c.t, timers: c };
  ctx.opcNoteEditor.configure({ structureClock, notify: (text, error) => state.notices.push({ text, error }) });
  ctx.opcReply.configure({ structureClock, prefix: 'test_replies_v1:',
    host: { target: () => ({ session: 'claude:sess1', name: 'Manager-Session-1' }), focus() {},
      origin: () => options.origin || { executionId: 'fixture-Manager', uuid: 'fixture-uuid', generation: 1 },
      deliver: async context => {
        state.sends.push(context.text); state.sendOptions.push(context); state.events.push('send');
        if (options.beforeSend) return options.beforeSend(context);
        return { acknowledged: true, sendId: context.sendId };
      },
      send: (text, intent) => { state.sends.push(text); state.sendOptions.push(intent); state.events.push('send');
        return { id: 'd' + state.sends.length, store: { get: () => null, nameOf: () => 'yellow', mark() {} } }; } } });
  const q = sel => document.body.querySelector(sel);
  const tap = async sel => { const el = typeof sel === 'string' ? q(sel) : sel; assertNode(el, sel); el.fire('pointerdown'); el.fire('pointerup'); await settle(10); };
  const hold = async sel => { const el = typeof sel === 'string' ? q(sel) : sel; assertNode(el, sel); el.fire('pointerdown'); await c.advance(600); el.fire('pointerup'); await settle(10); };
  const talk = (n = 16000) => state.nodes.at(-1)?.say(Int16Array.from({ length: n }, (_, i) => (i * 7919) % 97 + 1));
  return { ctx, c, state, q, tap, hold, talk, document, advance: ms => c.advance(ms),
    bodies: kind => state.bodies.filter(b => !kind || b.kind === kind),
    replyDictation: (text, doubted = null) => state.dictation.push({ text, doubted }),
    lastDot: () => state.nodes.at(-1) };
}
function assertNode(el, sel) { if (!el) throw new Error('no element for ' + sel); }

module.exports = { page, element, settle, clock, read };
