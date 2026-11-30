// 🧱 The background structure pass in the Edit Note window (note-editor.js noteStructure) and the Reply view (reply.js
// replyStructure), Leg 15, through the actual modules on a small fake page (an inert provider stream, the note-context and
// note-writer routes stubbed, a fake clock for the lanes): a pass about 9 s after a region Refine that applied, none after a
// whole-box Refine; the request (the box's own context, its conflicting mode block left out, STRUCTURE MODE last and
// cached); Save or Send waiting in the bar under the box, with Save now / Send now and ✕ Cancel; ↶; the wording guard.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { webcrypto } = require('node:crypto');
const { streamResponse, messageEvents } = require('./pane-fixture.cjs');
const read = name => fs.readFileSync(path.join(__dirname, '../static', name), 'utf8');
const settle = async (n = 60) => { for (let i = 0; i < n; i++) await new Promise(setImmediate); };

// ---- a fake page: enough DOM for both windows
function node(tag, owner) {
  const n = {
    tagName: String(tag || 'div').toUpperCase(), className: '', _text: '', value: '', hidden: false, title: '', type: '', disabled: false,
    readOnly: false, placeholder: '', maxLength: 0, spellcheck: false, dataset: {}, children: [], attrs: {}, listeners: {}, parentNode: null,
    isConnected: true, selectionStart: 0, selectionEnd: 0, scrollTop: 0, scrollHeight: 0, clientHeight: 0, offsetWidth: 0, owner, onclick: null,
    style: { setProperty() {}, removeProperty() {} },
    get classList() {
      const list = () => String(this.className).split(/\s+/).filter(Boolean), set = v => { this.className = v.join(' '); };
      return { add: c => set([...new Set([...list(), c])]), remove: c => set(list().filter(x => x !== c)), contains: c => list().includes(c),
        toggle: (c, on = !list().includes(c)) => { set(on ? [...new Set([...list(), c])] : list().filter(x => x !== c)); return on; } };
    },
    setAttribute(k, v) { this.attrs[k] = String(v); }, getAttribute(k) { return this.attrs[k] ?? null; }, removeAttribute(k) { delete this.attrs[k]; },
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }, removeEventListener() {},
    append(...nodes) { for (const c of nodes) { if (typeof c !== 'object') continue; c.parentNode = this; this.children.push(c); } },
    prepend(...nodes) { for (const c of nodes.reverse()) { c.parentNode = this; this.children.unshift(c); } },
    insertBefore(c, ref) { c.parentNode = this; const i = this.children.indexOf(ref); if (i < 0) this.children.push(c); else this.children.splice(i, 0, c); return c; },
    replaceChildren(...nodes) { this.children = []; this._text = ''; this.append(...nodes); },
    remove() { this.isConnected = false; if (this.parentNode) this.parentNode.children = this.parentNode.children.filter(c => c !== this); },
    focus() { if (this.owner) this.owner.activeElement = this; }, blur() {},
    setSelectionRange(a, b) { this.selectionStart = a; this.selectionEnd = b; },
    getBoundingClientRect: () => ({ top: 0, left: 0, right: 0, bottom: 0, width: 0, height: 0 }),
    click() { for (const fn of this.listeners.click || []) fn({ preventDefault() {}, stopPropagation() {}, target: this }); this.onclick?.(); },
    closest(sel) { for (let x = this; x; x = x.parentNode) if (matches(x, sel)) return x; return null; },
    contains(other) { return this === other || this.children.some(c => c.contains?.(other)); },
    querySelector(sel) { return find(this, sel); },
    querySelectorAll(sel) { const out = []; collect(this, sel, out); return out; },
  };
  Object.defineProperty(n, 'textContent', { get() { return this._text + this.children.map(c => c.textContent || '').join(''); }, set(v) { this._text = String(v ?? ''); this.children = []; } });
  return n;
}
function matches(n, sel) {
  if (sel === 'textarea') return n.tagName === 'TEXTAREA';
  const id = /^\[data-id="(.*)"\]$/.exec(sel); if (id) return n.dataset?.id === id[1];
  return sel.startsWith('.') && String(n.className).split(/\s+/).includes(sel.slice(1));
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
      x.fn(); await settle();
    }
    c.t = end; await settle();
  };
  return c;
}

const HISTORY = '[USER]\nPlease look at the keyboard button.\n\n---\n\n[ASSISTANT]\nIt stays big while nothing records.';
const ITEM = 'ASSISTANT\nThe keyboard button stays big while nothing records; the menu sits under the thumb.';
const AFTER = '[USER]\nGood, thanks.';
const DRAFT = ['So the first thing I want to talk about is the cache and whether it is read on every call, and it is.',
  'The second thing is the keyboard button, which should stay big when nothing is recording at all.',
  'And the third thing is the menu under my thumb, which must never pick an item by itself, ever.',
  'RAW MIDDLE words to refine here.'].join('\n\n');
const HEADING = [{ op: 'heading', find: 'The second thing is the keyboard button', replace: '## The keyboard\n\nThe second thing is the keyboard button' }];

function page({ ops = HEADING, hold = false } = {}) {
  const c = clock(), store = new Map(), calls = { refine: 0, structure: 0, bodies: [] }, held = [], saves = [], sends = [];
  const document = { activeElement: null, addEventListener() {}, removeEventListener() {} };
  document.body = node('body', document); document.activeElement = document.body;
  document.createElement = tag => node(tag, document);
  document.querySelector = sel => document.body.querySelector(sel);
  const localStorage = { getItem: k => store.has(k) ? store.get(k) : null, setItem: (k, v) => store.set(k, String(v)), removeItem: k => store.delete(k),
    key: i => [...store.keys()][i] ?? null, get length() { return store.size; } };
  const answer = text => streamResponse(messageEvents({ stop_reason: 'end_turn', content: [{ type: 'text', text }] }));
  const fetch = async (url, init = {}) => {
    const u = String(url);
    if (u.startsWith('/api/item-stars/note-context')) return { ok: true, status: 200,
      json: async () => ({ schemaVersion: 1, history: HISTORY, item: ITEM, after: AFTER, historyBytes: HISTORY.length, afterBytes: AFTER.length }) };
    if (u.startsWith('/api/note-writer')) return { ok: true, status: 200, json: async () => ({ schemaVersion: 1, text: '### The keyboard\nThe assistant says the keyboard button stays big while idle.' }) };
    if (/anthropic\.com/.test(u)) {
      const body = String(init.body || '');
      if (body.includes('STRUCTURE MODE')) { calls.structure++; calls.bodies.push(body); if (hold) await new Promise(r => held.push(r)); return answer(JSON.stringify(ops)); }
      calls.refine++; return answer('Cleaned middle.');
    }
    throw new Error('unexpected fetch ' + u);
  };
  const ctx = { console, TextEncoder, TextDecoder, URL, URLSearchParams, crypto: webcrypto, AbortController, DOMException, ReadableStream, Headers,
    document, localStorage, fetch, confirm: () => true, performance: { now: () => c.t }, innerHeight: 800, innerWidth: 1200,
    setTimeout: (fn, ms) => ms ? c.setTimeout(fn, ms) : (setImmediate(fn), 0), clearTimeout: c.clearTimeout, setInterval: c.setInterval, clearInterval: c.clearInterval,
    opcRefineSettings: () => ({ provider: 'anthropic', model: 'claude-opus-5-5', apiKey: 'offline-fixture-not-a-key', thinking: 'medium', historyMode: 'whole', budgetKb: 64 }) };
  ctx.window = { document, localStorage, innerHeight: 800, innerWidth: 1200, addEventListener() {}, removeEventListener() {} };
  ctx.globalThis = ctx;
  vm.createContext(ctx);
  vm.runInContext(['refine-defaults.js', 'refine-core.js', 'refine-settings.js', 'context-service.js', 'edit-records.js', 'structure-pass.js', 'note-editor.js', 'reply.js'].map(read).join('\n;\n'), ctx);
  const structureClock = { now: () => c.t, timers: c };
  ctx.opcNoteEditor.configure({ structureClock, notify() {} });
  ctx.opcReply.configure({ structureClock, prefix: 'test_replies_v1:',
    host: { target: () => ({ session: 'claude:sess1', name: 'Manager-Session-1' }), focus() {},
      send: text => { sends.push(text); return { id: 'd' + sends.length, store: { get: () => null, nameOf: () => 'yellow', mark() {} } }; } } });
  const q = sel => document.body.querySelector(sel);
  return { ctx, c, calls, saves, sends, q, release: () => { for (const r of held.splice(0)) r(); },
    bar: () => q('.opc-structure-bar')?.hidden === false ? q('.opc-structure-text').textContent : null };
}

// ---- the Edit Note window
function openNote(f, kind = 'item') {
  const key = 'item:claude:sess1@m1';
  const context = kind === 'item' ? { item: key } : kind === 'session' ? { session: 'session:claude:sess1', title: 'A program' } : { view: { title: 'A view', renders: [{ label: 'root', request: {} }] } };
  assert.equal(f.ctx.opcNoteEditor.open({ title: 'Note', key: kind === 'item' ? key : kind + ':k', text: '', context, message: { text: 'The message.' },
    save: async text => { f.saves.push(text); return { ok: true }; } }), true);
  return f.q('textarea');
}
async function noteRegionRefine(f, box) {
  box.value = DRAFT; const at = DRAFT.indexOf('RAW MIDDLE'); box.setSelectionRange(at, DRAFT.length);
  f.q('.opc-note-refine').click(); await settle();
  assert.ok(box.value.endsWith('Cleaned middle.'), 'the Refine applied');
}

test('note: a region Refine that applied is followed by one pass about 9 s later; it lands, flashes, names what changed and offers ↶', async () => {
  const f = page(), box = openNote(f);
  await noteRegionRefine(f, box);
  await f.c.advance(8000); assert.equal(f.calls.structure, 0, 'not before the idle time');
  await f.c.advance(1500); assert.equal(f.calls.structure, 1, 'one pass after it');
  assert.match(box.value, /\n\n## The keyboard\n\nThe second thing is the keyboard button/);
  assert.ok(box.value.endsWith('Cleaned middle.'));
  assert.equal(f.bar(), '🧱 1 heading (The keyboard)'); assert.equal(f.q('.opc-structure-undo').hidden, false);
  assert.match(f.q('.opc-note-status').textContent, /🧱 Structure pass: 1 heading \(The keyboard\)\./);
  assert.ok(String(box.className).includes('opc-structured'), 'the box flashes');
  f.q('.opc-structure-undo').click();
  assert.doesNotMatch(box.value, /## The keyboard/, '↶ restores the text from before the pass'); assert.ok(box.value.endsWith('Cleaned middle.'));
  assert.equal(f.ctx.opcNoteEditor.text(), box.value);
});

test('note: a whole-note Refine triggers no pass', async () => {
  const f = page(), box = openNote(f);
  box.value = DRAFT; box.setSelectionRange(0, 0);
  f.q('.opc-note-refine').click(); await settle();
  assert.equal(f.calls.refine, 1);
  await f.c.advance(30000); assert.equal(f.calls.structure, 0);
});

test('note: the request is the note\'s own context (the noted item, the chat after it, NOTE MODE), then STRUCTURE MODE last, all cached; a View note\'s from the note alone', async () => {
  const f = page(), box = openNote(f);
  await noteRegionRefine(f, box); await f.c.advance(9500);
  const req = f.ctx.opcNoteEditor.structureRequest(), mode = vm.runInContext('REFINE_STRUCTURE_MODE_PREAMBLE', f.ctx);
  assert.deepEqual(JSON.parse(JSON.stringify(req.between)).map(t => t.split('\n')[0]), ['===== THE NOTED ITEM (READ-ONLY) =====',
    '===== CHAT AFTER THE NOTED ITEM (READ-ONLY) =====', '===== NOTE MODE (how to read everything here) =====', mode.split('\n')[0]]);
  const marks = req.anthropicUser.flatMap((b, i) => b.cache_control ? [i] : []);
  assert.equal(marks.length, 1); assert.ok(req.anthropicUser.slice(0, marks[0] + 1).map(b => b.text).join('').endsWith(mode), 'cached through STRUCTURE MODE');
  assert.ok(req.user.includes('It stays big while nothing records.') && req.user.includes('<draft>\n'));
  const v = page(), vbox = openNote(v, 'view');
  await noteRegionRefine(v, vbox); await v.c.advance(9500);
  const vreq = v.ctx.opcNoteEditor.structureRequest();
  assert.equal(v.calls.structure, 1); assert.equal(vreq.history, '', 'no conversation for a View note');
  assert.deepEqual(JSON.parse(JSON.stringify(vreq.between)).map(t => t.split('\n')[0]), ['===== NOTE MODE (how to read everything here) =====', mode.split('\n')[0]]);
});

test('note: Save waits for the running pass in the bar, with Save now and ✕ Cancel save; the pass lands, then the structured note is saved', async () => {
  const f = page({ hold: true }), box = openNote(f);
  await noteRegionRefine(f, box); await f.c.advance(9500);
  assert.equal(f.calls.structure, 1, 'the pass is out');
  f.q('.opc-note-save').click(); await settle();
  assert.match(f.bar(), /^🧱 Structuring the note … ~\d+ s$/);
  assert.equal(f.q('.opc-structure-now').hidden, false); assert.equal(f.q('.opc-structure-cancel').hidden, false);
  assert.deepEqual(f.saves, [], 'nothing saved while it waits');
  f.release(); await settle(); await f.c.advance(1000);
  assert.equal(f.saves.length, 1);
  assert.match(f.saves[0], /## The keyboard\n\nThe second thing is the keyboard button/, 'the pass landed before the Save');
});

test('note: a second Save is Save now (saved as it stood, the pass dropped); ✕ Cancel save saves nothing and the pass still lands', async () => {
  const f = page({ hold: true }), box = openNote(f);
  await noteRegionRefine(f, box); await f.c.advance(9500);
  f.q('.opc-note-save').click(); await settle();
  f.q('.opc-note-save').click(); await settle();
  assert.equal(f.saves.length, 1); assert.doesNotMatch(f.saves[0], /## The keyboard/, 'saved as it stood');
  const g = page({ hold: true }), gbox = openNote(g);
  await noteRegionRefine(g, gbox); await g.c.advance(9500);
  g.q('.opc-note-save').click(); await settle();
  g.q('.opc-structure-cancel').click(); await settle();
  assert.notEqual(g.bar(), null, 'a press in its first half second is ignored');
  await g.c.advance(600); g.q('.opc-structure-cancel').click(); await settle();
  assert.deepEqual(g.saves, []); assert.match(g.q('.opc-note-status').textContent, /Save cancelled: nothing was saved/);
  g.release(); await settle(); await g.c.advance(1000);
  assert.match(gbox.value, /## The keyboard/, 'the pass still lands'); assert.deepEqual(g.saves, []);
});

test('note: the window closed while a Save waits saves nothing; the wording guard keeps his words', async () => {
  const f = page({ hold: true }), box = openNote(f);
  await noteRegionRefine(f, box); await f.c.advance(9500);
  f.q('.opc-note-save').click(); await settle();
  f.ctx.opcNoteEditor.close(); f.release(); await settle(); await f.c.advance(1000);
  assert.deepEqual(f.saves, [], 'closing is not a Save');
  const g = page({ ops: [{ op: 'format', find: 'The second thing is the keyboard button', replace: 'The second thing is the big blue button' }] }), gbox = openNote(g);
  await noteRegionRefine(g, gbox); const before = gbox.value;
  await g.c.advance(9500);
  assert.equal(g.calls.structure, 1); assert.equal(gbox.value, before);
  assert.match(g.q('.opc-note-status').textContent, /Structure pass: nothing to change \(1 skipped\)/);
});

// ---- the Reply view: a pill from the block writer, then his words in it
async function openReplyPill(f) {
  const key = 'item:claude:sess1@m2';
  assert.equal(f.ctx.opcReply.open({ star: { key, ref: null }, who: 'assistant', text: 'The keyboard button stays big while idle.' }), true);
  f.q('.opc-note-save').click(); await settle();  // ✍️ Short: one block, its pill shown
  const box = f.q('textarea'), r = f.ctx.opcReply.reply(key);
  assert.equal(r.pills.length, 1, 'one pill');
  box.value = DRAFT; box.fire?.('input'); for (const fn of box.listeners.input || []) fn({ target: box });
  return { box, key };
}
async function replyRegionRefine(f, box) {
  const at = DRAFT.indexOf('RAW MIDDLE'); box.setSelectionRange(at, DRAFT.length); f.ctx.document.activeElement = box;
  f.q('.opc-note-refine').click(); await settle();
  assert.ok(box.value.endsWith('Cleaned middle.'), 'the Refine applied');
}

test('reply: a region Refine in a pill is followed by a pass that lands in it, keeps it refined and offers ↶; the request leaves REPLY MODE out', async () => {
  const f = page(), { box, key } = await openReplyPill(f);
  await replyRegionRefine(f, box);
  await f.c.advance(8000); assert.equal(f.calls.structure, 0);
  await f.c.advance(1500); assert.equal(f.calls.structure, 1);
  assert.match(box.value, /## The keyboard\n\nThe second thing is the keyboard button/);
  const pill = f.ctx.opcReply.reply(key).pills[0];
  assert.equal(pill.text, box.value); assert.equal(pill.refined, pill.text, 'still refined: RA&S and Send read it so');
  assert.equal(f.bar(), '🧱 1 heading (The keyboard)');
  const req = f.ctx.opcReply.structureRequest(), mode = vm.runInContext('REFINE_STRUCTURE_MODE_PREAMBLE', f.ctx);
  assert.deepEqual(JSON.parse(JSON.stringify(req.between)).map(t => t.split('\n')[0]), ['===== THE TURN BEING REPLIED TO (READ-ONLY) =====',
    '===== CHAT AFTER THE TURN (READ-ONLY) =====', mode.split('\n')[0]], 'REPLY MODE left out');
  assert.ok(!req.user.includes('REPLY MODE'));
  f.q('.opc-structure-undo').click();
  assert.doesNotMatch(box.value, /## The keyboard/); assert.equal(f.ctx.opcReply.reply(key).pills[0].text, box.value);
});

test('reply: a whole-box Refine triggers no pass', async () => {
  const f = page(), { box } = await openReplyPill(f);
  box.setSelectionRange(0, 0); f.q('.opc-note-refine').click(); await settle();
  assert.equal(f.calls.refine, 1); await f.c.advance(30000); assert.equal(f.calls.structure, 0);
});

test('reply: Send waits for a pass running on the pill it sends, with Send now and ✕ Cancel send; the pass lands, then it is sent', async () => {
  const f = page({ hold: true }), { box } = await openReplyPill(f);
  await replyRegionRefine(f, box); await f.c.advance(9500);
  assert.equal(f.calls.structure, 1, 'the pass is out');
  f.q('.opc-note-save').click(); await settle();  // the go button: Send · 1
  assert.match(f.bar(), /^🧱 Structuring your words … ~\d+ s$/);
  assert.equal(f.q('.opc-structure-cancel').hidden, false); assert.deepEqual(f.sends, []);
  f.release(); await settle(); await f.c.advance(1000);
  assert.equal(f.sends.length, 1); assert.match(f.sends[0], /## The keyboard\n\nThe second thing is the keyboard button/, 'the structured words sent');
  const g = page({ hold: true }), gg = await openReplyPill(g);
  await replyRegionRefine(g, gg.box); await g.c.advance(9500);
  g.q('.opc-note-save').click(); await settle(); g.q('.opc-note-save').click(); await settle();
  assert.equal(g.sends.length, 1, 'a second Send is Send now'); assert.doesNotMatch(g.sends[0], /## The keyboard\n\nThe second thing/, 'sent as it stood');
  const h = page({ hold: true }), hh = await openReplyPill(h);
  await replyRegionRefine(h, hh.box); await h.c.advance(9500);
  h.q('.opc-note-save').click(); await settle(); await h.c.advance(600);
  h.q('.opc-structure-cancel').click(); await settle();
  assert.deepEqual(h.sends, []); assert.match(h.q('.opc-note-status').textContent, /Send cancelled: nothing was sent/);
  h.release(); await settle(); await h.c.advance(1000);
  assert.match(hh.box.value, /## The keyboard/, 'the pass still lands'); assert.deepEqual(h.sends, []);
});
