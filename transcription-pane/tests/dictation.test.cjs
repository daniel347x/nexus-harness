// 🎙 (static/dictation.js, static/dictation-worklet.js) offline: the recorder's taps and states over fake browser audio,
// the WAV it posts to /api/dictation, where the words go, failures kept for a retry; and the worklet's 16 kHz capture.
// Fakes stand in for getUserMedia, AudioContext, AudioWorkletNode, fetch and the timers: this proves the module's own
// logic, not Chrome on iOS (a real-phone check is Dan's).
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const src = fs.readFileSync(path.join(__dirname, '../static/dictation.js'), 'utf8');
const workletSrc = fs.readFileSync(path.join(__dirname, '../static/dictation-worklet.js'), 'utf8');

const flush = () => new Promise(resolve => setImmediate(resolve));
async function settle(n = 6) { for (let i = 0; i < n; i++) await flush(); }

function button() {
  const handlers = {};
  return { dataset: {}, attrs: {}, textContent: '', title: '', hidden: false, handlers,
    setAttribute(name, value) { this.attrs[name] = value; },
    addEventListener(type, fn) { (handlers[type] ||= []).push(fn); },
    fire(type, event = {}) { const e = { type, pointerId: 1, pointerType: 'touch', clientX: 10, clientY: 10, defaultPrevented: false,
      preventDefault() { this.defaultPrevented = true; }, ...event }; for (const fn of handlers[type] || []) fn(e); return e; } };
}

function rig({ deny = null, replies = [] } = {}) {
  let clock = 1000;
  const timers = [], log = { notes: [], inserted: [], fetches: [], tracks: [], contexts: [], nodes: [], awake: 0, released: 0, modules: [] };
  const timerApi = {
    setTimeout: (fn, ms) => { const t = { fn, at: clock + ms, once: true }; timers.push(t); return t; },
    clearTimeout: t => { if (t) t.cleared = true; },
    setInterval: (fn, ms) => { const t = { fn, at: clock + ms, every: ms }; timers.push(t); return t; },
    clearInterval: t => { if (t) t.cleared = true; },
  };
  const advance = ms => {
    clock += ms;
    for (const t of [...timers]) if (!t.cleared && t.at <= clock) { if (t.once) t.cleared = true; else t.at += t.every; t.fn(); }
  };
  class Context {
    constructor() { this.state = 'suspended'; this.destination = { id: 'destination' }; log.contexts.push(this);
      this.audioWorklet = { addModule: async url => { log.modules.push(url); } }; }
    resume() { this.state = 'running'; return Promise.resolve(); }
    createMediaStreamSource(stream) { return { stream, connect: to => { this.sourceTo = to; }, disconnect() {} }; }
    createGain() { return { gain: { value: 1 }, connect: to => { this.gainTo = to; }, disconnect() {} }; }
    close() { this.state = 'closed'; return Promise.resolve(); }
  }
  class Node {
    constructor(ctx, name, options) { this.ctx = ctx; this.name = name; this.options = options; this.sent = []; log.nodes.push(this);
      this.port = { postMessage: msg => { this.sent.push(msg); if (msg === 'flush') queueMicrotask(() => this.port.onmessage?.({ data: 'done' })); }, onmessage: null }; }
    connect(to) { this.to = to; } disconnect() {}
    say(data) { this.port.onmessage?.({ data }); }
  }
  const media = { getUserMedia: async constraints => {
    log.constraints = constraints;
    if (deny) throw Object.assign(new Error('denied'), { name: deny });
    const track = { stopped: false, stop() { this.stopped = true; }, listeners: {}, addEventListener(type, fn) { this.listeners[type] = fn; } };
    log.tracks.push(track);
    return { getTracks: () => [track], getAudioTracks: () => [track] };
  } };
  const queue = [...replies];
  const doc = { hidden: false, listeners: {}, addEventListener(type, fn) { this.listeners[type] = fn; } };
  const ctx = vm.createContext({ performance: { now: () => clock }, document: doc, confirm: () => true, queueMicrotask, Uint8Array, Int16Array, ArrayBuffer, DataView });
  vm.runInContext(src, ctx);
  const b = button();
  let draft = 'd1';
  const recorder = ctx.opcDictation.create({ button: b, notice: (text, error) => log.notes.push({ text, error }),
    insert: (text, id) => log.inserted.push({ text, id }), draftId: () => draft,
    awake: () => { log.awake++; return () => { log.released++; }; },
    timers: timerApi, now: () => clock, mediaDevices: media, AudioContext: Context, AudioWorkletNode: Node,
    fetch: async (url, init) => {
      log.fetches.push({ url, init });
      const reply = queue.shift() || { status: 200, body: { text: 'hello world', provider: 'elevenlabs', seconds: 0.8 } };
      if (reply.throws) throw new Error(reply.throws);
      return { ok: reply.status < 400, status: reply.status, json: async () => reply.body };
    } });
  const tap = (held = 0) => { b.fire('pointerdown'); clock += held; b.fire('pointerup'); b.fire('click'); };
  return { b, recorder, log, tap, advance, doc, setDraft: id => { draft = id; }, node: () => log.nodes.at(-1), ctx };
}

function header(bytes) {
  const v = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const text = (at, n) => String.fromCharCode(...bytes.slice(at, at + n));
  return { riff: text(0, 4), wave: text(8, 4), fmt: text(12, 4), format: v.getUint16(20, true), channels: v.getUint16(22, true),
    rate: v.getUint32(24, true), bits: v.getUint16(34, true), data: text(36, 4), size: v.getUint32(40, true),
    samples: Array.from(new Int16Array(bytes.buffer.slice(bytes.byteOffset + 44, bytes.byteOffset + bytes.byteLength))) };
}

test('a tap records, the next stops, releases the microphone and adds the words at the end of the draft it began on', async () => {
  const r = rig();
  assert.equal(r.b.dataset.state, 'idle');
  r.tap();
  assert.equal(r.b.dataset.state, 'starting');
  await settle();
  assert.equal(r.recorder.state(), 'recording');
  assert.equal(r.b.attrs['aria-pressed'], 'true');
  assert.equal(r.log.constraints.audio.echoCancellation, true);
  assert.deepEqual(r.log.modules, ['/dictation-worklet.js']);
  assert.equal(r.node().name, 'opc-dictation-capture');
  assert.equal(r.node().options.processorOptions.rate, 16000);
  assert.equal(r.log.contexts[0].gainTo, r.log.contexts[0].destination, 'pulled by the destination through a muted gain');
  assert.equal(r.log.awake, 1, 'the screen is held awake while it records');
  assert.equal(r.log.notes.at(-1).error, false);
  r.node().say({ rate: 16000 });
  r.node().say(Int16Array.from([1, 2, 3]));
  r.advance(1500);
  r.node().say(Int16Array.from([4, 5]));
  assert.match(r.b.textContent, /^0:0[12]$/, 'the button shows the time');
  r.setDraft('d2');  // another draft took the box meanwhile
  r.tap();
  await settle();
  assert.equal(r.log.fetches.length, 1, 'the click after a handled lift is swallowed: one stop, one send');
  const sent = r.log.fetches[0];
  assert.equal(sent.url, '/api/dictation');
  assert.equal(sent.init.method, 'POST');
  assert.equal(sent.init.headers['Content-Type'], 'audio/wav');
  assert.deepEqual(header(sent.init.body), { riff: 'RIFF', wave: 'WAVE', fmt: 'fmt ', format: 1, channels: 1, rate: 16000, bits: 16,
    data: 'data', size: 10, samples: [1, 2, 3, 4, 5] });
  assert.ok(r.node().sent.includes('flush'), 'the tail is flushed before the context closes');
  assert.deepEqual(r.log.inserted, [{ text: 'hello world', id: 'd1' }]);
  assert.equal(r.log.tracks[0].stopped, true, 'the microphone is released at the stop');
  assert.equal(r.log.contexts[0].state, 'closed');
  assert.equal(r.log.released, 1);
  assert.equal(r.recorder.state(), 'idle');
  assert.match(r.log.notes.at(-1).text, /Added 2 words/);
});

test('a refused microphone says how to allow it and sends nothing', async () => {
  const r = rig({ deny: 'NotAllowedError' });
  r.tap();
  await settle();
  assert.equal(r.recorder.state(), 'idle');
  assert.equal(r.log.notes.at(-1).error, true);
  assert.match(r.log.notes.at(-1).text, /not allowed/);
  assert.equal(r.log.contexts[0].state, 'closed');
  assert.equal(r.log.fetches.length, 0);
});

test('words that do not come back keep the recording: ↻ sends the very same WAV again; a long press can discard it', async () => {
  const r = rig({ replies: [{ status: 502, body: { error: 'ElevenLabs answered 500' } }, { throws: 'offline' },
    { status: 404, body: null }, { status: 200, body: { text: 'second try' } }] });
  r.tap(); await settle();
  r.node().say(Int16Array.from([7, 8, 9]));
  r.tap(); await settle();
  assert.equal(r.recorder.state(), 'failed');
  assert.equal(r.b.textContent, '↻');
  assert.match(r.log.notes.at(-1).text, /ElevenLabs answered 500.*kept/);
  assert.equal(r.log.notes.at(-1).error, true);
  r.tap(); await settle();
  assert.match(r.log.notes.at(-1).text, /could not reach the pane server/);
  r.tap(); await settle();
  assert.match(r.log.notes.at(-1).text, /needs restarting once/);
  r.tap(); await settle();
  assert.equal(r.log.fetches.length, 4);
  for (const f of r.log.fetches) assert.equal(f.init.body, r.log.fetches[0].init.body, 'the same recording each time');
  assert.deepEqual(r.log.inserted, [{ text: 'second try', id: 'd1' }]);
  assert.equal(r.recorder.state(), 'idle');
  const d = rig({ replies: [{ status: 502, body: { error: 'down' } }] });
  d.tap(); await settle();
  d.node().say(Int16Array.from([1]));
  d.tap(); await settle();
  d.tap(700);  // press and hold
  await settle();
  assert.equal(d.recorder.state(), 'idle');
  assert.equal(d.recorder.held(), null);
  assert.equal(d.log.fetches.length, 1, 'a discard sends nothing');
});

test('it stops by itself, words still coming, when the page is hidden; with no sound at all it sends nothing', async () => {
  const r = rig();
  r.tap(); await settle();
  r.node().say(Int16Array.from([3, 3]));
  r.doc.hidden = true; r.doc.listeners.visibilitychange();
  await settle();
  assert.equal(r.log.fetches.length, 1);
  assert.match(r.log.notes.find(n => /background/.test(n.text)).text, /stopped/);
  const s = rig();
  s.tap(); await settle();
  s.advance(3000);
  await settle();
  assert.equal(s.recorder.state(), 'idle');
  assert.equal(s.log.fetches.length, 0);
  assert.match(s.log.notes.at(-1).text, /no sound/);
  assert.equal(s.log.tracks[0].stopped, true);
});

test('a press never takes the focus, a finger that moves does nothing, a mouse acts on its click', async () => {
  const r = rig();
  const down = r.b.fire('pointerdown');
  assert.equal(down.defaultPrevented, true, 'the press is cancelled so the draft keeps its focus');
  r.b.fire('pointerup', { clientX: 60 });
  await settle();
  assert.equal(r.recorder.state(), 'idle');
  r.b.fire('pointerdown', { pointerType: 'mouse' }); r.b.fire('pointerup', { pointerType: 'mouse' });
  assert.equal(r.recorder.state(), 'idle', 'a mouse waits for its click');
  r.b.fire('click');
  await settle();
  assert.equal(r.recorder.state(), 'recording');
});

test('the worklet brings 48 kHz stereo to 16 kHz mono 16-bit PCM in quarter-second chunks, flushing the tail', () => {
  const posted = [];
  let Processor = null;
  const ctx = vm.createContext({ sampleRate: 48000, Int16Array, Math,
    AudioWorkletProcessor: class { constructor() { this.port = { postMessage: (m) => posted.push(m), onmessage: null }; } },
    registerProcessor: (name, cls) => { assert.equal(name, 'opc-dictation-capture'); Processor = cls; } });
  vm.runInContext(workletSrc, ctx);
  const p = new Processor({ processorOptions: { rate: 16000 } });
  assert.equal(posted.shift().rate, 16000);
  const frames = 128, blocks = 120;  // 15360 input frames = 5120 output samples
  for (let b = 0; b < blocks; b++) {
    const left = new Float32Array(frames).fill(0.5), right = new Float32Array(frames).fill(-0.25);
    assert.equal(p.process([[left, right]]), true);
  }
  p.port.onmessage({ data: 'flush' });
  assert.equal(posted.at(-1), 'done');
  const chunks = posted.slice(0, -1);
  assert.equal(chunks[0].length, 4000, 'a quarter of a second at 16 kHz');
  const all = chunks.flatMap(c => Array.from(c));
  assert.equal(all.length, 5120);
  assert.ok(all.every(v => v === Math.round(0.125 * 0x7fff) || v === Math.floor(0.125 * 0x7fff)), 'the mono mean of both channels');
  const slow = []; let Slow = null;
  vm.runInContext(workletSrc, vm.createContext({ sampleRate: 8000, Int16Array, Math,
    AudioWorkletProcessor: class { constructor() { this.port = { postMessage: (m) => slow.push(m) }; } },
    registerProcessor: (n, cls) => { Slow = cls; } }));
  new Slow({ processorOptions: { rate: 16000 } });
  assert.equal(slow[0].rate, 8000, 'never upsampled: the input rate is named instead');
});
