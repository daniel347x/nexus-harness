// ↩ Reply's store across pages (reply.js, U07-A3 from the bake-off reconnaissance [ap:607QV9]): every document is an owner of its
// own versions, so a reload is a new owner. Through the actual reply view on small fake pages that share one localStorage:
// (a) a reload sequence ends on the newest words, never an older page's; (b) finishing a reply (Delete, or emptying it) removes a
// predecessor's stored version only when its words are kept or were followed by later words, so words a later version merely
// reverted (the state an older page's stale merge left behind) stay stored and come back. Two live pages that both change the
// same words still keep both, as before; a reply finished on a later page still leaves nothing.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { webcrypto } = require('node:crypto');
const read = name => fs.readFileSync(path.join(__dirname, '../static', name), 'utf8');
const settle = async (n = 40) => { for (let i = 0; i < n; i++) await new Promise(setImmediate); };
const SOURCES = ['refine-defaults.js', 'refine-core.js', 'refine-settings.js', 'context-service.js', 'edit-records.js', 'structure-pass.js', 'note-editor.js', 'reply.js'].map(read).join('\n;\n');

// ---- a fake page: enough DOM for the reply view (box-structure.test.cjs's shape)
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

const KEY = 'item:claude:cc-11111111-2222-4333-8444-555555555555@msg_one';
const TURN = { star: { key: KEY, ref: null }, who: 'assistant', text: 'The turn being answered.' };
const LAYOUTS = [['desktop', 'pane_replies_v1:', false], ['phone', 'pane_m_v1:replies:', true]];

// One document: a fresh owner over the shared storage (a reload, or another tab). hide: storage keys this page cannot read.
function page(storage, clock, { prefix, sheet }, hide = null) {
  const document = { activeElement: null, addEventListener() {}, removeEventListener() {} };
  document.body = node('body', document); document.activeElement = document.body;
  document.createElement = tag => node(tag, document);
  document.querySelector = sel => document.body.querySelector(sel);
  document.querySelectorAll = sel => document.body.querySelectorAll(sel);
  const visible = () => [...storage.keys()].filter(k => !hide?.has(k));
  const localStorage = { getItem: k => hide?.has(k) || !storage.has(k) ? null : storage.get(k), setItem: (k, v) => storage.set(k, String(v)),
    removeItem: k => storage.delete(k), key: i => visible()[i] ?? null, get length() { return visible().length; } };
  const restoreSlot = [], listeners = [];
  const strip = { others() {}, store: { keepDeleted: entry => { restoreSlot.push(JSON.parse(JSON.stringify(entry))); return true; }, restorer() {} } };
  const fetch = async url => {
    const u = String(url);
    if (u.startsWith('/api/item-stars/note-context')) return { ok: true, status: 200,
      json: async () => ({ schemaVersion: 1, history: '', item: 'ASSISTANT\nThe turn being answered.', after: '', historyBytes: 0, afterBytes: 0 }) };
    if (u.startsWith('/api/note-writer')) return { ok: true, status: 200, json: async () => ({ schemaVersion: 1, text: '### The topic\nWhat the turn said.' }) };
    throw new Error('unexpected fetch ' + u);
  };
  class PageDate extends Date { static now() { return ++clock.t; } }  // one rising clock for every page: a reload is later
  const ctx = { console, TextEncoder, TextDecoder, URL, URLSearchParams, crypto: webcrypto, AbortController, DOMException, ReadableStream, Headers,
    Date: PageDate, document, localStorage, fetch, confirm: () => true, performance: { now: () => clock.t }, innerHeight: 800, innerWidth: 1200,
    setTimeout: (fn, ms) => (ms ? 0 : (setImmediate(fn), 0)), clearTimeout() {}, setInterval: () => 0, clearInterval() {},
    addEventListener: (type, fn) => listeners.push({ type, fn }), removeEventListener() {}, opcDrafts: { strip: () => strip },
    opcRefineSettings: () => ({ provider: 'anthropic', model: 'claude-opus-5-5', apiKey: 'offline-fixture-not-a-key', thinking: 'medium', historyMode: 'whole', budgetKb: 64 }) };
  ctx.window = { document, localStorage, innerHeight: 800, innerWidth: 1200, addEventListener() {}, removeEventListener() {} };
  ctx.globalThis = ctx;
  vm.createContext(ctx);
  vm.runInContext(SOURCES, ctx);
  ctx.opcNoteEditor.configure({ sheet, notify() {} });
  ctx.opcReply.configure({ sheet, prefix, host: { target: () => ({ session: 'claude:cc-1', name: 'Manager-Session-1' }), focus() {}, send() { throw new Error('no Send here'); } } });
  ctx.opcReply.shelf(node('div', document));
  const q = sel => document.body.querySelector(sel);
  const type = text => { const box = q('textarea'); box.value = text; for (const fn of box.listeners.input || []) fn({ target: box }); };
  return {
    ctx, q, type, restoreSlot,
    reply: () => { const r = ctx.opcReply.reply(KEY); return r && JSON.parse(JSON.stringify(r)); },
    open: () => assert.equal(ctx.opcReply.open(TURN), true),
    close: () => q('.opc-reply-close').click(),
    instruction: () => q('.dr-add').click(),             // ＋: back to the instruction box
    pill: () => q('.opc-reply-pill').click(),           // the first pill into the box
    storageEvent: () => { for (const l of listeners) if (l.type === 'storage') l.fn({ key: null }); },
  };
}
const stored = storage => [...storage.entries()].filter(([k]) => /replies/.test(k)).map(([, v]) => v).join('\n');

// Page 1 writes A (an instruction and one pill) and closes.
async function writeA(storage, clock, layout) {
  const one = page(storage, clock, layout);
  one.open();
  one.q('.opc-note-save').click(); await settle();    // ✍️ Short on the whole turn: one block, its pill in the box
  one.type('Old reply A'); one.instruction(); one.type('Old instruction A'); one.close();
  assert.deepEqual([one.reply().instruction.text, one.reply().pills.map(p => p.text)], ['Old instruction A', ['Old reply A']]);
  return one;
}
// Then page 2, a reload, takes A in and writes B over both; it closes.
async function aThenB(storage, clock, layout) {
  const one = await writeA(storage, clock, layout);
  const afterOne = new Set(storage.keys());
  const two = page(storage, clock, layout);
  assert.deepEqual([two.reply().instruction.text, two.reply().pills.map(p => p.text)], ['Old instruction A', ['Old reply A']], 'page 2 takes A in');
  two.open(); two.instruction(); two.type('New instruction B'); two.pill(); two.type('New reply B'); two.close();
  return { one, two, pageTwoKeys: new Set([...storage.keys()].filter(k => !afterOne.has(k))) };
}
const wordsOf = r => r && [r.instruction.text, r.pills.map(p => p.text)];

for (const [name, prefix, sheet] of LAYOUTS) {
  const layout = { prefix, sheet };

  test('U07-A3 a reload sequence ends on the newest words, ' + name, async () => {
    const storage = new Map(), clock = { t: 1_790_000_000_000 };
    await aThenB(storage, clock, layout);
    const three = page(storage, clock, layout);
    assert.deepEqual(wordsOf(three.reply()), ['New instruction B', ['New reply B']], 'a reload brought the older page\'s words back');
    three.open(); three.pill(); three.type('Third reply C'); three.close();
    const four = page(storage, clock, layout);
    assert.deepEqual(wordsOf(four.reply()), ['New instruction B', ['Third reply C']]);
  });

  test('U07-A3 Delete on a later page leaves nothing stored, and Restore holds the newest words, ' + name, async () => {
    const storage = new Map(), clock = { t: 1_790_000_000_000 };
    await aThenB(storage, clock, layout);
    const three = page(storage, clock, layout);
    three.open(); three.q('.opc-reply-delete').click();
    assert.equal(stored(storage), '', 'a stored version of the deleted reply is left');
    assert.equal(three.restoreSlot.length, 1);
    assert.deepEqual(wordsOf(three.restoreSlot[0].payload), ['New instruction B', ['New reply B']], 'Restore does not hold the words shown');
    assert.equal(page(storage, clock, layout).reply(), null, 'the deleted reply came back on a reload');
  });

  test('U07-A3 control: a reply emptied on a later page leaves nothing, after one reload or two, ' + name, async () => {
    for (const reloads of [1, 2]) {
      const storage = new Map(), clock = { t: 1_790_000_000_000 };
      await aThenB(storage, clock, layout);
      const last = reloads === 1 ? page(storage, clock, layout) : (page(storage, clock, layout), page(storage, clock, layout));
      last.open(); last.pill(); last.q('.opc-reply-drop').click(); last.instruction(); last.type(''); last.close();
      assert.equal(stored(storage), '', reloads + ' reload(s): an emptied reply left a stored version');
      assert.equal(page(storage, clock, layout).reply(), null, reloads + ' reload(s): the emptied reply came back');
    }
  });

  // The state an older page's stale merge left behind (main before this repair: a reload took the oldest owner in last and
  // republished it): a version later than B that only puts A's exact words back. Built here by a page that could not read
  // page 2's records, so it republishes A under a later time.
  async function reverted(storage, clock) {
    const { pageTwoKeys } = await aThenB(storage, clock, layout);
    assert.ok(pageTwoKeys.size > 0);
    const stale = page(storage, clock, layout, pageTwoKeys);
    assert.deepEqual(wordsOf(stale.reply()), ['Old instruction A', ['Old reply A']]);
    stale.open(); stale.close();                        // its close saves the copy it holds, under its own later time
    const four = page(storage, clock, layout);
    assert.deepEqual(wordsOf(four.reply()), ['Old instruction A', ['Old reply A']], 'the newest version shows: its A words');
    assert.ok(stored(storage).includes('New reply B'), 'B is stored, hidden behind the later A');
    return four;
  }

  test('U07-A3 Delete of a reply whose newer words were only reverted keeps those words stored; they come back, ' + name, async () => {
    const storage = new Map(), clock = { t: 1_790_000_000_000 };
    const four = await reverted(storage, clock);
    four.open(); four.q('.opc-reply-delete').click();
    assert.deepEqual(wordsOf(four.restoreSlot[0].payload), ['Old instruction A', ['Old reply A']], 'Restore holds what was shown');
    assert.ok(stored(storage).includes('New reply B') && stored(storage).includes('New instruction B'),
      'Delete erased newer words that neither a later version nor Restore holds');
    assert.ok(!stored(storage).includes('Old reply A'), 'the deleted words stayed stored');
    assert.deepEqual(wordsOf(page(storage, clock, layout).reply()), ['New instruction B', ['New reply B']], 'the kept words come back on the next load');
  });

  test('U07-A3 emptying a reply whose newer words were only reverted keeps those words stored; they come back, ' + name, async () => {
    const storage = new Map(), clock = { t: 1_790_000_000_000 };
    const four = await reverted(storage, clock);
    four.open(); four.pill(); four.q('.opc-reply-drop').click(); four.instruction(); four.type(''); four.close();
    assert.ok(stored(storage).includes('New reply B') && stored(storage).includes('New instruction B'), 'emptying erased newer words nothing else holds');
    assert.deepEqual(wordsOf(page(storage, clock, layout).reply()), ['New instruction B', ['New reply B']]);
  });

  test('U07-A3 control: two live pages that both change the instruction keep both, ' + name, async () => {
    const storage = new Map(), clock = { t: 1_790_000_000_000 };
    await writeA(storage, clock, layout);
    const p = page(storage, clock, layout), q = page(storage, clock, layout);
    p.open(); p.instruction(); q.open(); q.instruction();   // both show A
    p.type('from P');                                      // q has not taken this in when it types
    q.type('from Q');
    const both = 'from P\n\n---\n\nfrom Q';
    assert.equal(q.reply().instruction.text, both, 'the page that wrote second lost a side');
    assert.match(q.q('.opc-note-status').textContent, /Another tab changed this too/);
    p.storageEvent();
    assert.equal(p.reply().instruction.text, both, 'the other live page did not follow');
    assert.equal(q.q('textarea').value, both);
    p.close(); q.close();
  });
}
