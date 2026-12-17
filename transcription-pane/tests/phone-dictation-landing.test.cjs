'use strict';
// Actual phone context/provider ports, core, shell and textarea view. PCM and the
// transcription reply are inert stand-ins; no microphone, provider or native host runs.
// The old deliverDictated/drafts fixture is gone. Edits drop an inapplicable result
// without a parked copy; a deleted pill keeps its stamped chunk in the one bin.
const test = require('node:test'), assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const { getMetadata, metadataApi } = require('./_app_metadata_fixture.cjs');
const read = name => fs.readFileSync(path.join(__dirname, '../static', name), 'utf8');
const tick = () => new Promise(resolve => setImmediate(resolve));
async function until(check) {
  for (let i = 0; i < 400; i++) { if (check()) return; await tick(); }
  throw new Error('The named phone event did not happen.');
}
function fixture() {
  const values = new Map([['refine_anthropic_api_key', 'offline-not-a-key']]), elements = new Map();
  const storage = { get length() { return values.size; }, key: i => [...values.keys()][i] ?? null,
    getItem: k => values.get(k) ?? null, setItem: (k, v) => values.set(k, String(v)), removeItem: k => values.delete(k) };
  const el = id => {
    if (!elements.has(id)) elements.set(id, { id, value: '', dataset: {}, style: { setProperty() {}, removeProperty() {} },
      textContent: '', hidden: false, disabled: false, selectionStart: 0, selectionEnd: 0, scrollTop: 0,
      scrollHeight: 0, clientHeight: 0, children: [], classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
      setAttribute(n, v) { this[n] = String(v); }, getAttribute(n) { return this[n] ?? null; },
      removeAttribute(n) { delete this[n]; }, toggleAttribute() {},
      setSelectionRange(a, b) { this.selectionStart = a; this.selectionEnd = b; },
      querySelector: () => null, querySelectorAll: () => [], replaceChildren() {}, append() {}, remove() {},
      addEventListener() {}, removeEventListener() {}, blur() {},
      getBoundingClientRect: () => ({ top: 0, bottom: 0, left: 0, right: 0, width: 0, height: 0 }) });
    return elements.get(id);
  };
  const target = { source: 'host', role: 'Manager', scope: 'main', uuid: '11111111-1111-4111-8111-111111111111',
    executionId: 'cc-11111111-1111-4111-8111-111111111111', generation: 1, targetRef: 'offline-target', backend: 'claude' };
  const pin = { leafRef: 'leaf-ref-frozen', fileEpoch: 'file-epoch-frozen', contextIdentity: 'context-identity-frozen' };
  const answers = [], held = [], calls = [], packets = [];
  const json = (data, status = 200) => ({ ok: status < 400, status, text: async () => JSON.stringify(data), json: async () => data });
  const ctx = { TextEncoder, TextDecoder, AbortController, DOMException, URLSearchParams,
    crypto: require('node:crypto').webcrypto, localStorage: storage, navigator: {},
    document: { getElementById: el, addEventListener() {}, removeEventListener() {}, hidden: false,
      querySelector: () => null, querySelectorAll: () => [], createElement: () => el('created-' + elements.size), activeElement: null },
    setTimeout: (fn, ms) => setTimeout(fn, Math.min(ms, 5)), clearTimeout,
    setInterval: () => 0, clearInterval() {},
    fetch: async (url, options) => {
      url = String(url);
      if (url === '/api/app/metadata') return json(getMetadata());
      if (url.startsWith('/api/claude/context?')) {
        const q = new URL(url, 'http://fixture').searchParams, history = '[USER]\nQuestion\n\n[ASSISTANT]\nAnswer';
        return json({ ...target, ...pin, schemaVersion: 1, backend: 'claude', status: 'stored', targetRevision: 0,
          historyMode: q.get('historyMode'), history, historyTurns: 2, users: 1,
          historyBytes: new TextEncoder().encode(history).length, historyBoundaries: [], leafUuid: null });
      }
      assert.equal(url, '/api/note-writer');
      const sent = JSON.parse(options.body);
      // A background structure pass between chunks answers an empty edit list; this suite is about chunk landings.
      if (String(sent.user || '').includes('STRUCTURE MODE')) return json({ schemaVersion: 1, text: '[]' });
      calls.push(sent);
      const next = answers.shift() || { text: 'Refined.' };
      const respond = () => json({ schemaVersion: 1, text: next.text });
      return next.hold ? new Promise(resolve => held.push(() => resolve(respond()))) : respond();
    } };
  vm.createContext(ctx);
  Object.defineProperty(ctx, 'opcAppMetadata', { enumerable: true, configurable: true, get: () => metadataApi() });
  vm.runInContext('globalThis.window=globalThis;window.matchMedia=()=>({matches:true,addEventListener(){}});', ctx);
  for (const name of ['conversation-reader.js', 'refine-defaults.js', 'refine-core.js',
    'refine-settings.js', 'context-service.js', 'structure-pass.js', 'dictation.js', 'composer-core.js', 'composer.js',
    'composer-view.js', 'phone-composer.js', 'composer-delivery.js']) vm.runInContext(read(name), ctx);
  ctx.opcModelDescriptors.hydrate(getMetadata());
  // Only audio/transcription is replaced. All text ownership, ordering, provider
  // assembly and apply behavior below are the actual production modules.
  const c = ctx.opcComposer.get({ storage, confirm: () => true, recorder: {
    start() {}, stop() {}, pause() {}, resume() {}, hasAudio: () => false,
    cut: () => packets.shift(), transcribe: async packet => packet,
  } });
  vm.runInContext(read('m.js').replace(/phoneManager\.start\(\);\s*$/, '') + '\nthis.phone=phoneManager;', ctx);
  ctx.phone.state.target = target; ctx.phone.state.selected = target.executionId;
  const box = el('m-draft'), id = () => c.state().shown.main;
  ctx.opcComposerView.mount({ composer: c, box: 'main', textarea: box, document: ctx.document });
  c.record();
  return { ctx, c, box, id, answers, held, calls, values,
    fill(text) { c.type(id(), text); },
    type(words) {
      const a = box.selectionStart, b = box.selectionEnd;
      box.value = box.value.slice(0, a) + words + box.value.slice(b);
      box.setSelectionRange(a + words.length, a + words.length);
      c.type(id(), box.value);
    },
    cut(text, doubted = null) {
      packets.push({ text, doubted }); c.dispatch({ type: 'say', audio: true }); c.chunk();
      return c.settled();
    },
  };
}
const userText = call => call.messages ? call.messages.map(m => (Array.isArray(m.content) ? m.content.map(c => c.text || '').join('') : String(m.content))).join('\n') : String(call.user ?? '');

test('typed and Wispr words stay in place while each next chunk appends and refines at the end', async () => {
  const f = fixture();
  f.answers.push({ text: 'Chunk one, refined.' }, { text: 'Chunk two, refined.' }, { text: 'Chunk three, refined.' });
  await f.cut('chunk one um'); assert.equal(f.box.value, 'Chunk one, refined.');
  f.box.setSelectionRange(f.box.value.length, f.box.value.length); f.type('\n\nTyped by hand at the end.');
  await f.cut('chunk two um');
  assert.equal(f.box.value, 'Chunk one, refined.\n\nTyped by hand at the end.\n\nChunk two, refined.');
  f.box.setSelectionRange(19, 19); f.type(' Wispr put this in the middle.');
  await f.cut('chunk three um');
  assert.equal(f.box.value, 'Chunk one, refined. Wispr put this in the middle.\n\nTyped by hand at the end.\n\nChunk two, refined.\n\nChunk three, refined.');
  assert.match(JSON.stringify(f.calls.at(-1)), /chunk three um/);
  assert.match(JSON.stringify(f.calls.at(-1)), /Wispr put this in the middle/);
  assert.equal(f.c.state().pills[f.id()].text, f.box.value);
});

test('typing during chunk Refine keeps every word and drops the result rather than parking another copy', async () => {
  const f = fixture(); f.fill('Earlier text.'); f.ctx.document.activeElement = f.box; f.box.setSelectionRange(13, 13);
  f.answers.push({ text: 'The chunk, refined.', hold: true });
  const outcome = f.cut('the chunk um'); await until(() => f.held.length);
  assert.equal(f.box.value, 'Earlier text.\n\nthe chunk um');
  assert.deepEqual([f.box.selectionStart, f.box.selectionEnd], [f.box.value.length, f.box.value.length]);
  f.type(' And Wispr\'s next words.'); f.held.shift()(); await outcome;
  assert.equal(f.box.value, 'Earlier text.\n\nthe chunk um And Wispr\'s next words.');
  const p = f.c.state().pills[f.id()];
  assert.equal(p.text, f.box.value); assert.equal(p.alt, undefined); assert.deepEqual(Array.from(p.work), []);
  const g = fixture(); g.fill('One two three.'); g.ctx.document.activeElement = g.box; g.box.setSelectionRange(4, 4);
  g.answers.push({ text: 'Chunk.', hold: true }); const later = g.cut('chunk'); await until(() => g.held.length);
  assert.deepEqual([g.box.selectionStart, g.box.selectionEnd], [4, 4]);
  g.held.shift()(); await later;
  const h = fixture(); h.fill('Above.');
  h.answers.push({ text: 'Below, refined.', hold: true });
  const quiet = h.cut('below um'); await until(() => h.held.length);
  assert.deepEqual([h.box.selectionStart, h.box.selectionEnd], [8, h.box.value.length],
    'with the keyboard down the appended chunk is selected for its Refine');
  h.held.shift()(); await quiet;
  assert.equal(h.box.value, 'Above.\n\nBelow, refined.');
});

test('doubted words use the actual phone provider request and never leave marker characters in the box', async () => {
  const f = fixture(); f.fill('We use the boom tool.');
  f.answers.push({ text: 'And it doesn\'t need the ⟦boom⟧ tool.' });
  const chunk = 'And it doesn\'t need the Boone tool.', doubted = [{ start: 24, end: 29, text: 'Boone', logprob: -1.02 }];
  await f.cut(chunk, doubted);
  assert.equal(f.box.value, 'We use the boom tool.\n\nAnd it doesn\'t need the boom tool.');
  assert.equal(f.c.state().pills[f.id()].text, f.box.value);
  const user = userText(f.calls.at(-1)), block = user.indexOf('===== WORDS THE SPEECH RECOGNISER DOUBTED (READ-ONLY) =====');
  assert.ok(block > user.indexOf('</chat-history>') && block < user.indexOf('<draft-before>'));
  assert.match(user, /LIKELY MIS-TRANSCRIPTIONS\. Take an easy hand with them/);
  assert.match(user, /<doubted-words>\n- And it doesn't need the ⟦Boone⟧ tool\.\n<\/doubted-words>/);
  assert.match(user, /<transcription>\nAnd it doesn't need the Boone tool\.\n<\/transcription>/);
  const plain = fixture(), shifted = fixture();
  for (const g of [plain, shifted]) g.fill('We use the boom tool.');
  await plain.cut(chunk); await shifted.cut(chunk, [{ start: 23, end: 28, text: 'Boone' }, { start: 'x' }, null]);
  assert.doesNotMatch(userText(plain.calls.at(-1)), /DOUBTED|⟦/);
  assert.deepEqual(shifted.calls.at(-1), plain.calls.at(-1));
});

test('a chunk cut before a pill switch keeps its stamped owner and doubted-word context', async () => {
  const f = fixture(); f.fill('Turn one.'); const first = f.id();
  f.answers.push({ text: 'The DeepSeek ⟦run⟧.' });
  const delivery = f.cut('The deep sync run.', [{ start: 4, end: 13, text: 'deep sync', logprob: -1.0 }]);
  f.c.plus('main'); assert.notEqual(f.id(), first);
  await delivery;
  assert.equal(f.c.state().pills[first].text, 'Turn one.\n\nThe DeepSeek run.');
  assert.equal(f.box.value, '');
  assert.match(userText(f.calls.at(-1)), /<doubted-words>\n- The ⟦deep sync⟧ run\.\n<\/doubted-words>/);
});

test('a deleted pill receives its stamped chunk in the bin, never in the unrelated box', async () => {
  const f = fixture(); f.fill('The original pill.'); const first = f.id();
  f.answers.push({ text: 'Words, refined.', hold: true });
  const delivery = f.cut('words um');
  f.c.delete(first); f.fill('The box\'s new pill.');
  await until(() => f.held.length); f.held.shift()(); await delivery;
  assert.equal(f.box.value, 'The box\'s new pill.');
  assert.equal(f.c.state().bin, first);
  assert.equal(f.c.state().pills[first].text, 'The original pill.\n\nWords, refined.');
  f.c.restore(); assert.equal(f.id(), first);
  assert.equal(f.box.value, 'The original pill.\n\nWords, refined.');
  assert.equal(f.calls.length, 1);
});
