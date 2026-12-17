// 🎙 The shared dictation adapter (static/dictation-flow.js) on the real recorder (static/dictation.js), offline over fake
// browser audio, timers and fetch: one shared append after a blank line, the scope's ordinary Refine called with exactly the
// appended region and the Scribe doubt, chunks delivered strictly in recorded order, a detached box and a gone target, the
// caret kept around a refined region, Finish as a final structure pass that never sends, Finish and send awaiting that pass,
// and the one playback handoff finishing every mounted recorder. No production module is substituted.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const read = name => fs.readFileSync(path.join(__dirname, '../static', name), 'utf8');
const flush = () => new Promise(resolve => setImmediate(resolve));
async function settle(n = 80) { for (let i = 0; i < n; i++) await flush(); }

function element(tag, owner) {
  const handlers = {};
  const n = {
    tagName: String(tag || 'div').toUpperCase(), className: '', _text: '', value: '', hidden: false, title: '', type: '',
    dataset: {}, children: [], attrs: {}, listeners: handlers, parentNode: null, isConnected: true, ownerDocument: owner,
    selectionStart: 0, selectionEnd: 0, scrollTop: 0, scrollHeight: 0, clientHeight: 0,
    setAttribute(k, v) { this.attrs[k] = String(v); }, getAttribute(k) { return this.attrs[k] ?? null; }, removeAttribute(k) { delete this.attrs[k]; },
    addEventListener(type, fn) { (handlers[type] ||= []).push(fn); }, removeEventListener() {},
    append(...nodes) { for (const c of nodes) { if (typeof c !== 'object') continue; c.parentNode = this; this.children.push(c); } },
    prepend(...nodes) { for (const c of nodes.reverse()) { c.parentNode = this; this.children.unshift(c); } },
    remove() { this.isConnected = false; if (this.parentNode) this.parentNode.children = this.parentNode.children.filter(c => c !== this); },
    focus() { if (this.ownerDocument) this.ownerDocument.activeElement = this; }, blur() {},
    setSelectionRange(a, b) { this.selectionStart = a; this.selectionEnd = b; },
    contains(other) { return this === other || this.children.some(c => c.contains?.(other)); },
    click() { for (const fn of handlers.click || []) fn({ preventDefault() {}, stopPropagation() {}, target: this }); },
    fire(type, extra = {}) {
      const event = { type, target: this, pointerId: 1, pointerType: 'touch', clientX: 10, clientY: 10, preventDefault() {}, stopPropagation() {}, ...extra };
      for (const fn of handlers[type] || []) fn(event);
      return event;
    },
  };
  Object.defineProperty(n, 'textContent', { get() { return this._text + this.children.map(c => c.textContent || '').join(''); },
    set(v) { this._text = String(v ?? ''); this.children = []; } });
  return n;
}

// One fake page: a virtual clock, the worklet's capture node, a fake microphone and the pane server's dictation route. The
// replies come in the order the test lists them; a reply's delay is virtual time, so transcriptions can pass one another.
function page() {
  let clock = 1000;
  const timers = [], log = { notes: [], writes: [], refines: [], fetches: [], tracks: [], nodes: [], landed: [], finalPass: [], finishes: [], captures: [], gum: 0 };
  const timerApi = {
    setTimeout: (fn, ms = 0) => { const t = { fn, at: clock + ms, once: true }; timers.push(t); return t; },
    clearTimeout: t => { if (t) t.cleared = true; },
    setInterval: (fn, ms) => { const t = { fn, at: clock + ms, every: ms }; timers.push(t); return t; },
    clearInterval: t => { if (t) t.cleared = true; },
  };
  const advance = async ms => {
    const end = clock + ms;
    for (;;) {
      const due = timers.filter(t => !t.cleared && t.at <= end).sort((a, b) => a.at - b.at)[0];
      if (!due) break;
      clock = Math.max(clock, due.at);
      if (due.once) due.cleared = true; else due.at += due.every;
      due.fn(); await settle(4);
    }
    clock = end; await settle(4);
  };
  class Context {
    constructor() { this.state = 'suspended'; this.destination = { id: 'destination' }; this.audioWorklet = { addModule: async () => {} }; }
    resume() { this.state = 'running'; return Promise.resolve(); }
    createMediaStreamSource(stream) { return { stream, connect() {}, disconnect() {} }; }
    createGain() { return { gain: { value: 1 }, connect() {}, disconnect() {} }; }
    close() { this.state = 'closed'; return Promise.resolve(); }
  }
  class Worklet {
    constructor(ctx, name, options) {
      this.options = options; this.sent = []; log.nodes.push(this);
      this.port = { postMessage: msg => { this.sent.push(msg);
        if (msg && typeof msg === 'object' && msg.type === 'flush') queueMicrotask(() => this.port.onmessage?.({ data: { type: 'done', id: msg.id } })); }, onmessage: null };
    }
    connect() {} disconnect() {}
    say(data) { this.port.onmessage?.({ data }); }
  }
  const media = { getUserMedia: async () => {
    log.gum++;
    const track = { stopped: false, muted: false, readyState: 'live', stop() { this.stopped = true; this.readyState = 'ended'; },
      addEventListener() {}, removeEventListener() {} };
    log.tracks.push(track);
    return { getTracks: () => [track], getAudioTracks: () => [track] };
  } };
  const doc = { activeElement: null, hidden: false, addEventListener() {}, removeEventListener() {}, createElement: tag => element(tag, doc) };
  doc.body = element('body', doc);
  const replies = [];
  const ctx = vm.createContext({ console, queueMicrotask, Uint8Array, Int16Array, ArrayBuffer, DataView, document: doc,
    navigator: { mediaDevices: media }, AudioContext: Context, AudioWorkletNode: Worklet,
    setTimeout: timerApi.setTimeout, clearTimeout: timerApi.clearTimeout, setInterval: timerApi.setInterval, clearInterval: timerApi.clearInterval,
    addEventListener() {}, removeEventListener() {} });
  vm.runInContext(read('dictation.js') + '\n;\n' + read('dictation-flow.js'), ctx);
  // What the pane server answers for one chunk (dictation.py's route shape): the words and ElevenLabs' doubted spans.
  const reply = (entry = {}) => {
    const answer = { ok: true, status: 200, json: async () => ({ text: entry.text ?? '', doubted: entry.doubted ?? null, seconds: 0.5 }) };
    if (!entry.delay) return Promise.resolve(answer);
    return new Promise(done => timerApi.setTimeout(() => done(answer), entry.delay));
  };
  const fetch = (url, init) => { log.fetches.push({ url, init, at: clock }); return reply(replies.shift() || {}); };
  function mount(o = {}) {
    const box = o.keepBox === false ? null : element('TEXTAREA', doc);
    if (box) box.value = o.text ?? '';
    const structure = o.structure === null ? null : {
      landed: id => log.landed.push(id),
      finalPass: id => { log.finalPass.push({ id, at: clock }); return Promise.resolve({ outcome: 'applied' }); },
    };
    const flow = ctx.opcDictationFlow.create({
      id: () => o.id || 'd1',
      text: () => o.gone ? null : (box ? box.value : o.detachedText ?? null),
      write: (id, text) => { log.writes.push({ id, text, at: clock }); if (box) box.value = text; if (o.onWrite) o.onWrite(text); },
      box: () => o.detachedBox ? null : box,
      busy: () => false,
      refine: async (id, region, doubted, binding) => {
        log.refines.push({ id, region: { ...region }, doubted, binding, at: clock });
        if (o.refineMs) await new Promise(done => timerApi.setTimeout(done, o.refineMs));
        return 'applied';
      },
      structure,
      notice: (text, error) => log.notes.push({ text, error }),
      awake: () => () => {},
      ...(o.finish ? { finish: (id, binding) => { log.finishes.push({ id, binding, at: clock, passes: log.finalPass.length }); return 'sent'; }, finishLabel: 'Finish and send' } : {}),
      ...(o.captureFinish ? { captureFinish: id => { const binding = { id, tag: 'captured' }; log.captures.push(binding); return binding; } } : {}),
      recorder: { timers: timerApi, now: () => clock, mediaDevices: media, AudioContext: Context, AudioWorkletNode: Worklet, fetch },
    });
    return { flow, box, side: () => byClass(flow.controls, 'opc-dictation-chunk'), mic: () => byClass(flow.controls, 'opc-dictation-mic'),
      menu: flow.controls.children.find(c => String(c.className).includes('opc-dictation-menu')) };
  }
  return { ctx, doc, advance, log, replies, mount, clock: () => clock };
}

function byClass(node, cls) {
  for (const child of node.children || []) {
    if (String(child.className).split(/\s+/).includes(cls)) return child;
    const hit = byClass(child, cls); if (hit) return hit;
  }
  return null;
}
const tap = async (el, advance) => {
  el.fire('pointerdown'); el.fire('pointerup'); await settle(10); if (!advance) await settle(10);
};
const hold = async (el, p) => { el.fire('pointerdown'); await p.advance(600); el.fire('pointerup'); await settle(10); };
const talk = (p, n = 16000) => p.log.nodes.at(-1).say(Int16Array.from({ length: n }, (_, i) => (i * 7919) % 97 + 1));

test('shared controls visibly name Record and ElevenLabs while keeping the existing chunk and Finish states', async () => {
  const p = page(), scope = p.mount(), mic = scope.mic(), side = scope.side();
  assert.equal(mic.textContent, '🎙 Record');
  assert.match(mic.title, /ElevenLabs/);
  assert.equal(side.hidden, true, 'the second button appears only after recording starts');
  await tap(mic);
  assert.equal(mic.textContent, '⏸');
  assert.equal(side.hidden, false);
  assert.equal(side.textContent, '⏎');
  talk(p); await tap(mic);
  assert.equal(scope.flow.state(), 'paused');
  assert.equal(mic.textContent, '▶');
  assert.equal(side.hidden, false);
  assert.equal(side.textContent, '■');
  await tap(side);
  assert.equal(scope.flow.state(), 'idle');
  assert.equal(mic.textContent, '🎙 Record');
  assert.equal(side.hidden, true);
});

test('deliver appends one blank line below the draft and Refines exactly the appended region with the Scribe doubt', async () => {
  const p = page(), chunks = p.mount({ text: 'Earlier words.' });
  chunks.box.selectionStart = chunks.box.selectionEnd = chunks.box.value.length; p.doc.activeElement = chunks.box;
  const doubted = [{ start: 4, end: 13, text: 'dictation' }];
  const outcome = await chunks.flow.deliver('The dictation words are here.', 'd1', doubted);
  assert.equal(outcome, 'applied');
  const next = 'Earlier words.\n\nThe dictation words are here.';
  assert.deepEqual(p.log.writes.map(w => w.text), [next], 'one shared append, after a blank line');
  assert.equal(chunks.box.value, next);
  assert.equal(p.log.refines.length, 1, 'the scope\'s ordinary Refine, once');
  const { id, region } = p.log.refines[0];
  assert.equal(id, 'd1');
  assert.equal(region.value, next, 'the whole box as it now stands');
  assert.equal(region.start, 'Earlier words.'.length + 2, 'the region starts at the appended words');
  assert.equal(region.end, next.length);
  assert.equal(next.slice(region.start, region.end), 'The dictation words are here.');
  assert.equal(p.log.refines[0].doubted, doubted, 'ElevenLabs\' doubted spans go to the scope untouched');
  assert.deepEqual([chunks.box.selectionStart, chunks.box.selectionEnd], [next.length, next.length], 'the caret follows the landing words');
});

test('a detached box still gets the words and its Refine; a gone target keeps the recording and writes nothing', async () => {
  const p = page();
  const away = p.mount({ text: 'Words in a closed view.', detachedBox: true });
  assert.equal(await away.flow.deliver('Late chunk.', 'd1', null), 'applied');
  assert.deepEqual(p.log.writes.map(w => w.text), ['Words in a closed view.\n\nLate chunk.'], 'the owner keeps the words with no box on screen');
  assert.equal(p.log.refines.length, 1);
  assert.equal(p.log.refines[0].region.value, 'Words in a closed view.\n\nLate chunk.');

  const gone = p.mount({ gone: true });
  assert.equal(await gone.flow.deliver('Its box closed.', 'd1', null), 'gone');
  assert.equal(p.log.writes.length, 1, 'a gone target writes nothing');
  assert.equal(p.log.refines.length, 1);
  assert.match(p.log.notes.at(-1).text, /recording is kept on the pane server/);
});

test('keepCaret maps the caret around the refined region and ignores a detached box', () => {
  const p = page(), box = element('TEXTAREA', p.doc);
  box.value = 'aaa bbb'; box.setSelectionRange(8, 8); box.scrollTop = 0; box.scrollHeight = 0; box.clientHeight = 0;
  p.ctx.opcDictationFlow.keepCaret(box, 'aaa bbb', 'aaa xxx bbb', 4, 7);
  assert.equal(box.value, 'aaa xxx bbb');
  assert.deepEqual([box.selectionStart, box.selectionEnd], [12, 12], 'a caret after the region moves by the growth');
  box.setSelectionRange(2, 2);
  p.ctx.opcDictationFlow.keepCaret(box, 'aaa xxx bbb', 'aaa yyy bbb', 4, 11);
  assert.deepEqual([box.selectionStart, box.selectionEnd], [2, 2], 'a caret before the region stays put');
  box.setSelectionRange(6, 6);
  p.ctx.opcDictationFlow.keepCaret(box, 'aaa yyy bbb', 'aaa z bbb', 4, 7);
  assert.deepEqual([box.selectionStart, box.selectionEnd], [5, 5], 'a caret inside the region lands after the shorter result');
  assert.doesNotThrow(() => p.ctx.opcDictationFlow.keepCaret(null, 'a', 'b', 0, 1));
});

test('chunks land strictly in recorded order when the first transcription comes back last', async () => {
  const p = page(), chunks = p.mount({ text: '' });
  p.replies.push({ text: 'one two', delay: 500 }, { text: 'three four', delay: 0 });
  await tap(chunks.mic());
  assert.equal(chunks.flow.recorder.state(), 'recording');
  talk(p); await tap(chunks.side());          // ⏎: chunk one, its words still out
  talk(p); await tap(chunks.side());          // ⏎: chunk two, its words back first
  await p.advance(1000);
  assert.deepEqual(p.log.writes.map(w => w.text), ['one two', 'one two\n\nthree four'], 'recorded order, one at a time');
  assert.deepEqual(p.log.refines.map(r => r.region.value), ['one two', 'one two\n\nthree four']);
  assert.equal(chunks.box.value, 'one two\n\nthree four');
  await chunks.flow.flush();
});

test('a plain Finish is the final structure pass and never a Send; Finish and send awaits that pass, then calls the host once', async () => {
  const p = page(), chunks = p.mount({ text: '', finish: true, captureFinish: true });
  p.replies.push({ text: 'First chunk.', doubted: null }, { text: 'Second chunk.', doubted: null });
  await tap(chunks.mic()); talk(p); await tap(chunks.mic());          // start, speak, ⏸ (the chunk goes)
  await hold(chunks.side(), p);                                       // the finish menu
  chunks.menu.fire('pointerdown'); chunks.menu.children[1].fire('click'); await settle();  // menu's Finish
  await p.advance(200);
  assert.equal(p.log.finalPass.length, 1, 'the one final structure pass');
  assert.equal(p.log.finishes.length, 0, 'Finish sends nothing');

  await tap(chunks.mic()); talk(p); await tap(chunks.mic());          // a second turn
  await hold(chunks.side(), p);
  chunks.menu.fire('pointerdown'); chunks.menu.children[0].fire('click'); await settle();
  await p.advance(200);
  assert.equal(p.log.finalPass.length, 2, 'the final pass ran before the action');
  assert.deepEqual(p.log.captures, [{ id: 'd1', tag: 'captured' }], 'the binding is captured inside the tap');
  assert.deepEqual(p.log.finishes.map(f => [f.id, f.binding, f.passes]), [['d1', p.log.captures[0], 2]], 'the pass is awaited before the host action');
});

test('a second scope\'s start and Read Aloud\'s one playback call finish every mounted recorder without sending', async () => {
  const p = page();
  const first = p.mount({ text: 'First scope.', id: 'd1' }), second = p.mount({ text: 'Second scope.', id: 'd2' });
  p.replies.push({ text: 'One for the note.', doubted: null }, { text: 'One for the reply.', doubted: null });
  await tap(first.mic()); talk(p);
  assert.equal(first.flow.recorder.state(), 'recording');
  await tap(second.mic());                                            // a new microphone hands the first scope off
  await settle();
  assert.notEqual(first.flow.recorder.state(), 'recording', 'the first recording is finished, never left capturing');
  talk(p);
  await p.ctx.opcDictation.preparePlayback();
  await settle();
  assert.deepEqual(p.log.writes.map(w => w.text).sort(), ['First scope.\n\nOne for the note.', 'Second scope.\n\nOne for the reply.']);
  assert.deepEqual(p.log.finalPass.map(f => f.id).sort(), ['d1', 'd2'], 'each plain finish lands its own final pass');
  assert.equal(p.log.finishes.length, 0, 'playback never sends');
  assert.ok(p.log.tracks.every(t => t.stopped), 'every held capture track is released');
  assert.deepEqual([first.flow.recorder.state(), second.flow.recorder.state()], ['idle', 'idle']);
});
