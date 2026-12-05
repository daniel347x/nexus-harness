'use strict';
// 🎙 Leg 11 (Dan, 2026-11-24: "go back and forth between manually typing, Wispr Flow, and the new record button"): where a
// chunk lands after typed or Wispr text, through the actual m.js deliverDictated and phoneRefine (drafts.js, refine-core.js;
// an inert provider). Each chunk goes at the very end of the box as it stands, after a blank line, and is refined there:
// text typed or put in by Wispr at the end or in the middle never moves it. With the keyboard up, a key or Wispr's words
// during the chunk's Refine never replace the chunk (its result parks; the chunk's words stay). A recording whose draft is
// gone puts its words in the box's draft and says so.
const test = require('node:test'), assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const { messageEvents, streamResponse } = require('./pane-fixture.cjs');
const read = name => fs.readFileSync(path.join(__dirname, '../static', name), 'utf8');
// The shared context service's real bytes, loaded right after the resolver when the asset exists and nothing before it.
const CONTEXT_SERVICE = (() => { const file = path.join(__dirname, '../static/context-service.js'); return fs.existsSync(file) ? fs.readFileSync(file, 'utf8') : ''; })();

function memoryStorage() {
  const m = new Map();
  return { get length() { return m.size; }, key: i => [...m.keys()][i] ?? null,
    getItem: k => (m.has(k) ? m.get(k) : null), setItem: (k, v) => { m.set(k, String(v)); }, removeItem: k => { m.delete(k); } };
}

// The phone page over a fake DOM (as phone-refine-edit-outage.test.cjs), its Manager a host Claude target; each Refine's
// answer is the next of `answers`, given at once or when the test lets it go (hold: true).
function fixture() {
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
  const answers = [], held = [], calls = [];
  const json = (data, status = 200) => ({ ok: status < 400, status, text: async () => JSON.stringify(data) });
  const ctx = { TextEncoder, TextDecoder, AbortController, DOMException, URLSearchParams, crypto: require('node:crypto').webcrypto,
    document: { getElementById: el, addEventListener() {}, removeEventListener() {}, hidden: false, querySelector: () => null,
      querySelectorAll: () => [], createElement: () => el('created-' + elements.size), activeElement: null },
    navigator: {}, window: { matchMedia: () => ({ matches: true, addEventListener() {} }), addEventListener() {} },
    localStorage: ls, setTimeout: (fn, ms) => setTimeout(fn, Math.min(ms, 5)), clearTimeout,
    setInterval() { throw new Error('phone provider has no deadline'); },
    fetch: async (url, options) => {
      url = String(url);
      if (url.startsWith('/api/claude/context?')) {
        const q = new URL(url, 'http://fixture').searchParams, text = '[USER]\nQuestion\n\n[ASSISTANT]\nAnswer';
        return json({ ...target, ...pin, schemaVersion: 1, backend: 'claude', status: 'stored', targetRevision: 0,
          historyMode: q.get('historyMode'), text, bytes: new TextEncoder().encode(text).length, historyBoundaries: [], leafUuid: null });
      }
      if (url.startsWith('/api/claude/events?')) {
        const info = { ...target, ...pin, leafUuid: null, schemaVersion: 1, backend: 'claude' };
        return json({ ...info, status: 'complete', events: [], targetInfo: info });
      }
      assert.equal(url, 'https://api.anthropic.com/v1/messages');
      calls.push(JSON.parse(options.body));
      const next = answers.shift() || { text: 'Refined.' };
      const respond = () => streamResponse(messageEvents({ stop_reason: 'end_turn', content: [{ type: 'text', text: next.text }] }));
      return next.hold ? new Promise(resolve => held.push(() => resolve(respond()))) : respond();
    } };
  vm.createContext(ctx);
  vm.runInContext(read('conversation.js') + '\n' + read('conversation-reader.js') + '\n' + read('conversation-selection.js') + '\n' + read('edit-records.js') + '\n' + read('drafts.js') + '\n' + read('refine-defaults.js') + '\n' +
    read('refine-core.js') + '\n' + read('dictation-flow.js') + '\n' + read('refine-settings.js') + (CONTEXT_SERVICE ? '\n' + CONTEXT_SERVICE : '') + '\n' +
    read('m.js').replace(/phoneManager\.start\(\);\s*$/, '') + '\nthis.phone=phoneManager;', ctx);
  const drafts = ctx.phone.drafts();
  assert.ok(drafts, 'drafts store present');
  drafts.load('');
  ctx.phone.state.target = target; ctx.phone.state.selected = target.executionId;
  const box = el('m-draft'), said = [];
  // Every status line, in order (the page shows only the latest).
  Object.defineProperty(el('m-status'), 'textContent', { get() { return said.at(-1) || ''; }, set(text) { said.push(String(text)); } });
  return { ctx, el, drafts, box, answers, held, calls, said, id: () => drafts.activeId(),
    // What the box's input listener does with a key or Wispr's words: the text at the selection, then into the draft.
    type: words => { const v = box.value, a = box.selectionStart, b = box.selectionEnd; box.value = v.slice(0, a) + words + v.slice(b);
      box.setSelectionRange(a + words.length, a + words.length); drafts.setText(drafts.activeId(), box.value); },
    deliver: (text, id, doubted) => ctx.phone.deliverDictated(text, id ?? drafts.activeId(), doubted),
    status: () => el('m-status').textContent };
}
const tick = async (n = 40) => { for (let i = 0; i < n; i++) await new Promise(resolve => setImmediate(resolve)); };
async function until(f, check) { for (let i = 0; i < 400; i++) { if (check()) return; await new Promise(resolve => setTimeout(resolve, 2)); } throw new Error('never happened'); }

test('typed text at the end, then Wispr\'s words in the middle: each next chunk still lands at the very end, after a blank line, refined there', async () => {
  const f = fixture();
  f.answers.push({ text: 'Chunk one, refined.' }, { text: 'Chunk two, refined.' }, { text: 'Chunk three, refined.' });
  assert.equal(await f.deliver('chunk one um'), 'applied');
  assert.equal(f.box.value, 'Chunk one, refined.');
  f.box.setSelectionRange(f.box.value.length, f.box.value.length); f.type('\n\nTyped by hand at the end.');
  assert.equal(await f.deliver('chunk two um'), 'applied');
  assert.equal(f.box.value, 'Chunk one, refined.\n\nTyped by hand at the end.\n\nChunk two, refined.');
  f.box.setSelectionRange(19, 19); f.type(' Wispr put this in the middle.');
  assert.equal(await f.deliver('chunk three um'), 'applied');
  assert.equal(f.box.value, 'Chunk one, refined. Wispr put this in the middle.\n\nTyped by hand at the end.\n\nChunk two, refined.\n\nChunk three, refined.');
  // Each chunk went to Refine as the passage, everything above it its draft-before context.
  const last = JSON.stringify(f.calls.at(-1));
  assert.match(last, /chunk three um/); assert.match(last, /Wispr put this in the middle/);
  assert.equal(f.drafts.get(f.id()).text, f.box.value, 'the draft holds what the box shows');
});

test('the keyboard up (⌨, Wispr): a key or Wispr\'s words during a chunk\'s Refine go where Dan\'s caret was, never over the chunk; its Refine then parks, and every word stays', async () => {
  const f = fixture();
  f.box.value = 'Earlier text.'; f.drafts.setText(f.id(), f.box.value);
  f.ctx.document.activeElement = f.box;                            // the keyboard is up in the box
  f.box.setSelectionRange(13, 13);                                 // his caret at the end
  f.answers.push({ text: 'The chunk, refined.', hold: true });
  const outcome = f.deliver('the chunk um');
  await until(f, () => f.held.length);                             // the chunk's Refine is out
  assert.equal(f.box.value, 'Earlier text.\n\nthe chunk um', 'the chunk is at the end');
  assert.deepEqual([f.box.selectionStart, f.box.selectionEnd], [f.box.value.length, f.box.value.length], 'not selected: his caret, past the chunk');
  f.type(' And Wispr\'s next words.');
  f.held.shift()();
  assert.equal(await outcome, 'discarded', 'the edit parks the Refine, as any edit does');
  assert.equal(f.box.value, 'Earlier text.\n\nthe chunk um And Wispr\'s next words.', 'the chunk\'s words and his are both there');
  assert.equal(f.drafts.get(f.id()).alt?.text, 'Earlier text.\n\nThe chunk, refined.', 'the refined chunk waits in the draft\'s menu');
  // His caret in the middle stays in the middle.
  const g = fixture();
  g.box.value = 'One two three.'; g.drafts.setText(g.id(), g.box.value);
  g.ctx.document.activeElement = g.box; g.box.setSelectionRange(4, 4);
  g.answers.push({ text: 'Chunk.', hold: true });
  const later = g.deliver('chunk');
  await until(g, () => g.held.length);
  assert.deepEqual([g.box.selectionStart, g.box.selectionEnd], [4, 4]);
  g.held.shift()(); await later;
  // With the keyboard down nothing can be typed: the chunk stays selected for its Refine, as before.
  const h = fixture();
  h.box.value = 'Above.'; h.drafts.setText(h.id(), h.box.value);
  h.answers.push({ text: 'Below, refined.', hold: true });
  const quiet = h.deliver('below um');
  await until(h, () => h.held.length);
  assert.deepEqual([h.box.selectionStart, h.box.selectionEnd], [8, h.box.value.length], 'the chunk selected');
  h.held.shift()();
  assert.equal(await quiet, 'applied');
  assert.equal(h.box.value, 'Above.\n\nBelow, refined.');
});

// The text of the user turn the provider was sent (every content block, in order).
const userText = call => call.messages.map(m => (Array.isArray(m.content) ? m.content.map(c => c.text || '').join('') : String(m.content))).join('\n');

test('🎙 the words ElevenLabs doubted go to the chunk\'s Refine as likely mis-transcriptions, marked only there: the box never shows a mark, even one the model echoes', async () => {
  const f = fixture();
  f.box.value = 'We use the boom tool.'; f.drafts.setText(f.id(), f.box.value);
  f.answers.push({ text: 'And it doesn\'t need the ⟦boom⟧ tool.' });
  const chunk = 'And it doesn\'t need the Boone tool.', doubted = [{ start: 24, end: 29, text: 'Boone', logprob: -1.02 }];
  assert.equal(await f.deliver(chunk, undefined, doubted), 'applied');
  assert.equal(f.box.value, 'We use the boom tool.\n\nAnd it doesn\'t need the boom tool.', 'the echoed marks are taken out');
  assert.equal(f.drafts.get(f.id()).text, f.box.value);
  const user = userText(f.calls.at(-1));
  const block = user.indexOf('===== WORDS THE SPEECH RECOGNISER DOUBTED (READ-ONLY) =====');
  assert.ok(block > user.indexOf('</chat-history>') && block < user.indexOf('<draft-before>'), 'after the history, before the draft and the chunk');
  assert.match(user, /LIKELY MIS-TRANSCRIPTIONS\. Take an easy hand with them/);
  assert.match(user, /<doubted-words>\n- And it doesn't need the ⟦Boone⟧ tool\.\n<\/doubted-words>/);
  assert.match(user, /<transcription>\nAnd it doesn't need the Boone tool\.\n<\/transcription>/, 'the chunk itself goes unmarked');
  // Spans that do not match the chunk (an older reply, a shifted offset) and no spans at all: the request of today.
  const plain = fixture(), shifted = fixture();
  for (const g of [plain, shifted]) { g.box.value = 'We use the boom tool.'; g.drafts.setText(g.id(), g.box.value); }
  assert.equal(await plain.deliver(chunk), 'applied');
  assert.equal(await shifted.deliver(chunk, undefined, [{ start: 23, end: 28, text: 'Boone' }, { start: 'x' }, null]), 'applied');
  assert.doesNotMatch(userText(plain.calls.at(-1)), /DOUBTED|⟦/);
  assert.deepEqual(shifted.calls.at(-1), plain.calls.at(-1), 'byte for byte the request without doubted words');
});

test('🎙 a detached turn\'s chunk (its draft not in the box) takes its doubted words to its own Refine too, and lands unmarked', async () => {
  const f = fixture();
  f.box.value = 'Turn one.'; f.drafts.setText(f.id(), f.box.value);
  const first = f.id();
  f.drafts.add('');                                                  // ＋: the next turn's pill is the box's now
  assert.notEqual(f.id(), first);
  f.answers.push({ text: 'The DeepSeek ⟦run⟧.' });
  assert.equal(await f.deliver('The deep sync run.', first, [{ start: 4, end: 13, text: 'deep sync', logprob: -1.0 }]), 'applied');
  assert.equal(f.drafts.get(first).text, 'Turn one.\n\nThe DeepSeek run.');
  assert.match(userText(f.calls.at(-1)), /<doubted-words>\n- The ⟦deep sync⟧ run\.\n<\/doubted-words>/);
});

test('a recording whose draft is gone: its words go to the end of the draft in the box, and the status line says so', async () => {
  const f = fixture();
  f.box.value = 'The box\'s draft.'; f.drafts.setText(f.id(), f.box.value);
  f.answers.push({ text: 'Words, refined.' });
  assert.equal(await f.deliver('words um', 'a-draft-since-deleted'), 'applied');
  assert.equal(f.box.value, 'The box\'s draft.\n\nWords, refined.');
  assert.ok(f.said.includes('🎙 The draft this recording began on is gone: its words went to the end of the draft in the box.'));
  await tick();
  assert.equal(f.calls.length, 1);
});
