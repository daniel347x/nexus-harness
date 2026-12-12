'use strict';
// The original U11 edited-word and checkpoint-2 outage controls, through the actual
// phone ports and core. Parked results are an accepted DROP: the edited words stay
// in the pill and its one snapshot, with no second sendable copy of the answer.
// The healthy control and the 502 case both retain their exact word-retention truth.
const test = require('node:test'), assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const __u13Reader = fs.readFileSync(path.join(__dirname, '../static/conversation-reader.js'), 'utf8');
const __u29Model = (fs.existsSync(path.join(__dirname, '../static/conversation.js')) ? fs.readFileSync(path.join(__dirname, '../static/conversation.js'), 'utf8') : '');
const __u23Selection = (fs.existsSync(path.join(__dirname, '../static/conversation-selection.js')) ? fs.readFileSync(path.join(__dirname, '../static/conversation-selection.js'), 'utf8') : '');
const { messageEvents, streamResponse } = require('./pane-fixture.cjs');
const read = name => fs.readFileSync(path.join(__dirname, '../static', name), 'utf8');
// The shared context service's real bytes, loaded right after the resolver when the asset exists and nothing before it.
const CONTEXT_SERVICE = (() => { const file = path.join(__dirname, '../static/context-service.js'); return fs.existsSync(file) ? fs.readFileSync(file, 'utf8') : ''; })();

function memoryStorage() {
  const m = new Map();
  return { get length() { return m.size; }, key: i => [...m.keys()][i] ?? null,
    getItem: k => (m.has(k) ? m.get(k) : null), setItem: (k, v) => { m.set(k, String(v)); }, removeItem: k => { m.delete(k); } };
}

function fixture(eventsMode) {
  const elements = new Map(), ls = memoryStorage();
  ls.setItem('refine_anthropic_api_key', 'offline-not-a-key');
  const el = id => {
    if (!elements.has(id)) elements.set(id, { id, value: '', dataset: {}, style: { setProperty() {}, removeProperty() {} }, textContent: '',
      hidden: false, disabled: false, selectionStart: 0, selectionEnd: 0, scrollTop: 0, scrollHeight: 0, clientHeight: 0, childElementCount: 0,
      children: [], classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
      setAttribute(n, v) { this[n] = String(v); }, getAttribute(n) { return this[n] ?? null; }, removeAttribute(n) { delete this[n]; }, toggleAttribute(name, force) { const on = force === undefined ? this.getAttribute(name) == null : !!force; on ? this.setAttribute(name, '') : this.removeAttribute(name); return on; },
      setSelectionRange(a, b) { this.selectionStart = a; this.selectionEnd = b; }, querySelector() { return null; }, querySelectorAll() { return []; },
      replaceChildren() {}, append() {}, prepend() {}, remove() {}, insertBefore() {}, appendChild() {}, focus() {}, blur() {},
      addEventListener() {}, removeEventListener() {}, closest() { return null; }, scrollIntoView() {},
      getBoundingClientRect() { return { top: 0, bottom: 0, left: 0, right: 0, width: 0, height: 0 }; } });
    return elements.get(id);
  };
  const pin = { leafRef: 'leaf-ref-frozen', fileEpoch: 'file-epoch-frozen', contextIdentity: 'context-identity-frozen' };
  const target = { source: 'host', role: 'Manager', scope: 'main', uuid: '11111111-1111-4111-8111-111111111111',
    executionId: 'cc-11111111-1111-4111-8111-111111111111', generation: 1, targetRef: 'offline-target', backend: 'claude' };
  const urls = []; let release = null;
  const json = (data, status = 200) => ({ ok: status < 400, status, text: async () => JSON.stringify(data) });
  const ctx = { TextEncoder, TextDecoder, AbortController, DOMException, URLSearchParams, crypto: require('node:crypto').webcrypto,
    document: { getElementById: el, addEventListener() {}, removeEventListener() {}, hidden: false, querySelector: () => null,
      querySelectorAll: () => [], createElement: () => el('created-' + elements.size) },
    navigator: {}, window: { matchMedia: () => ({ matches: true, addEventListener() {} }), addEventListener() {} },
    localStorage: ls, setTimeout: () => 1, clearTimeout() {}, setInterval() { throw new Error('phone provider has no deadline'); },
    fetch: async (url, options) => {
      url = String(url); urls.push(url);
      if (url.startsWith('/api/claude/context?')) {
        const q = new URL(url, 'http://fixture').searchParams, text = '[USER]\nQuestion\n\n[ASSISTANT]\nAnswer';
        return json({ ...target, ...pin, schemaVersion: 1, backend: 'claude', status: 'stored', targetRevision: 0,
          historyMode: q.get('historyMode'), text, bytes: new TextEncoder().encode(text).length, historyBoundaries: [], leafUuid: null });
      }
      if (url.startsWith('/api/claude/events?')) {
        if (eventsMode() === 'outage') return json({ error: 'bad gateway' }, 502);
        const info = { ...target, ...pin, leafUuid: null, schemaVersion: 1, backend: 'claude' };
        return json({ ...info, status: 'complete', events: [], targetInfo: info });
      }
      assert.equal(url, 'https://api.anthropic.com/v1/messages');
      return new Promise(resolve => { release = () => resolve(streamResponse(messageEvents({ stop_reason: 'end_turn',
        content: [{ type: 'text', text: 'clean' }] }))); });
    } };
  vm.createContext(ctx);
  vm.runInContext(__u29Model + '\n' + __u13Reader + '\n' + read('edit-records.js') + '\n' + read('drafts.js') + '\n' + read('refine-defaults.js') + '\n' + read('refine-core.js') + '\n' +
    read('refine-settings.js') + (CONTEXT_SERVICE ? '\n' + CONTEXT_SERVICE : '') + '\n' +
    __u23Selection + '\n' +
    read('structure-pass.js') + '\n' + read('dictation.js') + '\n' + read('composer-core.js') + '\n' + read('composer.js') + '\n' + read('composer-view.js') + '\n' + read('phone-composer.js') + '\n' + read('composer-delivery.js') + '\n' +
    read('m.js').replace(/phoneManager\.start\(\);\s*$/, '') + '\nthis.phone=phoneManager;', ctx);
  const composer = ctx.opcComposer.get();
  ctx.opcComposerView.mount({composer, box:'main', textarea:el('m-draft'), document:ctx.document});
  const id = composer.state().shown.main;
  composer.type(id, 'raw words');
  ctx.phone.state.target = target; ctx.phone.state.selected = target.executionId;
  return { ctx, el, composer, id, ls, urls, release: () => { const go = release; release = null; go(); } };
}

async function untilProvider(f) {
  for (let i = 0; i < 200; i++) { if (f.urls.some(u => u.startsWith('https://api.anthropic.com'))) return; await new Promise(r => setImmediate(r)); }
  throw new Error('provider was not called');
}

async function editedRun(mode) {
  let eventsMode = 'match';
  const f = fixture(() => eventsMode);
  const id = f.id;
  await f.ctx.phone.refine();
  await untilProvider(f);
  // Dan keeps dictating into the same draft while the provider works (what changedDraft does on input).
  f.composer.type(id, 'raw words and more');
  eventsMode = mode;
  f.release();
  await f.composer.settled();
  const d = f.composer.state().pills[id], saved = JSON.parse(f.ls.getItem('pane_composer_v1')).snapshot.pills.find(p => p.id === id);
  return { text: d.text, alt: d.alt, note: d.note, saved, box: f.el('m-draft').value,
    status: f.el('m-status').textContent, eventsReads: f.urls.filter(u => u.startsWith('/api/claude/events?')).length };
}

test('edited phone pill, healthy checkpoint-2 pin read: words kept and stale result dropped (control)', async () => {
  const r = await editedRun('match');
  console.log('# control', JSON.stringify(r));
  assert.equal(r.text, 'raw words and more');
  assert.equal(r.box, 'raw words and more');
  assert.equal(r.saved.text, 'raw words and more');
  assert.equal(r.alt, undefined, 'no parked words owner');
  assert.match(r.note, /dropped|did not apply/i);
});

test('edited phone pill, checkpoint-2 pin read outage (502): words kept in the one snapshot', async () => {
  const r = await editedRun('outage');
  console.log('# outage', JSON.stringify(r));
  assert.equal(r.text, 'raw words and more', 'the edited words are kept');
  assert.equal(r.box, 'raw words and more', 'the box keeps the edited words');
  assert.equal(r.saved.text, 'raw words and more', 'the one snapshot keeps the edited words');
  assert.equal(r.alt, undefined, 'the refused result is not parked in another owner');
  assert.match(r.note, /bad gateway|failed|dropped/i);
});
