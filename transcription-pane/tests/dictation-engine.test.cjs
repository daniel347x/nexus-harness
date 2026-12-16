'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const settle = async () => { for (let i = 0; i < 8; i++) await new Promise(resolve => setImmediate(resolve)); };
function rig() {
  let clock = 0, permission = null;
  const scheduled = [], tracks = [], nodes = [], contexts = [], requests = [], notes = [], stopped = [];
  const timers = {
    setTimeout(fn, ms) { const t = { fn, at: clock + ms }; scheduled.push(t); return t; },
    clearTimeout(t) { if (t) t.off = true; },
    setInterval() {}, clearInterval() {},
  };
  const advance = async ms => {
    const end = clock + ms;
    for (;;) {
      const t = scheduled.filter(t => !t.off && t.at <= end).sort((a, b) => a.at - b.at)[0];
      if (!t) break;
      t.off = true; clock = t.at; t.fn(); await settle();
    }
    clock = end; await settle();
  };
  class Context {
    constructor() { contexts.push(this); this.state = 'suspended'; this.destination = {}; this.audioWorklet = { addModule: async () => {} }; }
    resume() { this.state = 'running'; return Promise.resolve(); }
    createMediaStreamSource() { return { connect() {}, disconnect() {} }; }
    createGain() { return { gain: {}, connect() {}, disconnect() {} }; }
    close() { this.state = 'closed'; return Promise.resolve(); }
  }
  class Worklet {
    constructor() {
      nodes.push(this); this.messages = []; this.holdFlush = false;
      this.port = { postMessage: message => {
        this.messages.push(message);
        if (message && typeof message === 'object' && message.type === 'flush' && !this.holdFlush) {
          const id = message.id;
          queueMicrotask(() => this.say({ type: 'done', id }));
        }
      } };
    }
    connect() {} disconnect() {}
    say(data) { this.port.onmessage?.({ data }); }
  }
  const listeners = new Map(), doc = {
    addEventListener(type, fn) { if (!listeners.has(type)) listeners.set(type, new Set()); listeners.get(type).add(fn); },
    removeEventListener(type, fn) { listeners.get(type)?.delete(fn); },
  };
  const ctx = vm.createContext({ document: doc, Uint8Array, Int16Array, ArrayBuffer, DataView, queueMicrotask, console, AbortController });
  for (const file of ['refine-core.js', 'structure-pass.js', 'composer-core.js', 'dictation.js', 'composer.js']) {
    vm.runInContext(fs.readFileSync(path.join(__dirname, '../static', file), 'utf8'), ctx);
  }
  const mediaDevices = { async getUserMedia() {
    const track = { readyState: 'live', muted: false, stop() { this.readyState = 'ended'; }, addEventListener() {} };
    tracks.push(track);
    if (permission) await permission;
    return { getTracks: () => [track], getAudioTracks: () => [track] };
  } };
  let answer = async () => ({ ok: true, json: async () => ({ text: 'words', doubted: [{ start: 0, end: 5, text: 'words' }] }) });
  const audio = { document: doc, timers, now: () => clock, AudioContext: Context, AudioWorkletNode: Worklet, mediaDevices,
    notice: text => notes.push(text), onStop: why => { stopped.push(why); engine.stop(); },
    fetch: (url, init) => { requests.push({ url, init }); return answer(); } };
  const engine = ctx.opcDictation.engine(audio);
  return { engine, ctx, audio, nodes, contexts, tracks, requests, notes, stopped, advance, doc, listeners,
    talk(n = 16000) { nodes.at(-1).say(Int16Array.from({ length: n }, (_, i) => i % 100)); },
    answer(fn) { answer = fn; },
    holdPermission(value) { permission = value; },
  };
}

test('the extracted engine reuses its held stream and returns exact WAV, not words or a destination', async () => {
  const r = rig(); await r.engine.start(); r.talk();
  const packet = await r.engine.cut();
  assert.equal(packet.body.byteLength, 32044); assert.equal(packet.seconds, 1);
  const view = new DataView(packet.body.buffer);
  assert.equal(view.getUint32(24, true), 16000); assert.equal(view.getUint32(40, true), 32000);
  assert.deepEqual(Object.keys(packet).sort(), ['body', 'seconds', 'silent']);
  r.engine.stop(); await r.engine.start(); assert.equal(r.tracks.length, 1);
  assert.equal(r.tracks[0].readyState, 'live');
  await r.engine.destroy(); assert.equal(r.tracks[0].readyState, 'ended');
  assert.ok(r.contexts.every(c => c.state === 'closed'));
  assert.ok([...r.listeners.values()].every(set => set.size === 0));
});

test('cut boundaries are distinct; a second cut does not share the first packet', async () => {
  const r = rig(); await r.engine.start(); r.talk(); const first = await r.engine.cut();
  r.talk(8000); const second = await r.engine.cut();
  assert.notEqual(first, second); assert.equal(first.seconds, 1); assert.equal(second.seconds, 0.5);
  const empty = await r.engine.cut(); assert.equal(empty, null);
  await r.engine.destroy();
});

test('releasing after Stop waits for its already-stamped flush, rather than losing the last samples', async () => {
  const r = rig(); await r.engine.start(); r.nodes[0].holdFlush = true;
  r.talk(); const cutting = r.engine.cut(); r.engine.stop(); const releasing = r.engine.release();
  assert.equal(r.tracks[0].readyState, 'live');
  const flush = r.nodes[0].messages.find(m => m && m.type === 'flush');
  assert.ok(flush && Number.isInteger(flush.id), 'the cut sent a keyed flush');
  r.nodes[0].say({ type: 'done', id: flush.id }); const packet = await cutting; await releasing;
  assert.equal(packet.seconds, 1); assert.equal(r.tracks[0].readyState, 'ended');
  await r.engine.destroy();
});

test('a late permission response after Stop does not leave a microphone alive', async () => {
  const r = rig(); let allow;
  r.holdPermission(new Promise(resolve => { allow = resolve; }));
  const starting = r.engine.start(); r.engine.stop(); allow(); await starting;
  assert.equal(r.tracks[0].readyState, 'ended');
  assert.ok(r.contexts.every(c => c.state === 'closed'));
  await r.engine.destroy();
});

test('the engine makes one attempt per chunk for a transient failure, then leaves Retry to the core', async () => {
  const r = rig();
  r.answer(async () => ({ ok: false, status: 503, json: async () => ({ error: 'offline fixture' }) }));
  const error = await r.engine.transcribe({ body: new Uint8Array(44) }, { trace: 'trace-token' }).catch(e => e);
  assert.equal(r.requests.length, 1, 'no automatic retry inside the engine');
  assert.match(error.message, /offline fixture/);
  assert.ok(r.requests.every(x => x.init.headers['X-Dictation-Trace'] === 'trace-token'));
  await r.advance(20000);
  assert.equal(r.requests.length, 1, 'no timer sends the chunk again');
  await r.engine.destroy();
});

test('a terminal transcription refusal is not retried, and a successful answer keeps Scribe doubt', async () => {
  const r = rig();
  r.answer(async () => ({ ok: false, status: 403, json: async () => ({ error: 'refused fixture' }) }));
  await assert.rejects(r.engine.transcribe({ body: new Uint8Array(44) }), /refused fixture/);
  assert.equal(r.requests.length, 1);
  r.answer(async () => ({ ok: true, json: async () => ({ text: ' words ', saved: 'server-file', doubted: [{ text: 'words', start: 0, end: 5 }] }) }));
  const reply = await r.engine.transcribe({ body: new Uint8Array(44) });
  assert.equal(reply.text, 'words'); assert.equal(reply.saved, 'server-file'); assert.equal(reply.doubted.length, 1);
  await r.engine.destroy();
});

test('no PCM at all stops with the existing no-sound diagnosis, not an empty invisible draft', async () => {
  const r = rig(); await r.engine.start(); await r.advance(2500);
  assert.deepEqual(r.stopped, ['deaf']); assert.match(r.notes.at(-1), /microphone gave no sound/);
  await r.engine.destroy();
});

test('the real shell and engine cut at a box change and send only after chunk Refine and final structure', async () => {
  const r = rig(), values = new Map(), events = [];
  // The direct engine above is idle; the shell creates its own one engine with the same fake audio.
  let serial = 0;
  const c = r.ctx.opcComposer.create({ core: r.ctx.ComposerCore, window: { addEventListener() {}, removeEventListener() {} },
    storage: { getItem: k => values.get(k), setItem: (k, v) => values.set(k, v) },
    uuid: () => 'id-' + ++serial, selected: 'Manager A', audio: r.audio, adapters: {
      main: {
        refine: async context => { events.push('refine'); return context.job.passage.toUpperCase(); },
        structure: async () => { events.push('structure'); return []; },
        send: async context => { events.push('send'); assert.equal(context.text, 'WORDS'); return { acknowledged: true }; },
      },
    } });
  c.record(); await settle(); r.talk(); c.finish({ send: true });
  assert.equal(c.state().pills.p1.phase, 'waiting'); assert.equal(c.state().shown.main, 'p2');
  await c.settled();
  assert.deepEqual(events, ['refine', 'structure', 'send']);
  assert.equal(c.state().pills.p1, undefined);
  const trace = JSON.parse(decodeURIComponent(r.requests[0].init.headers['X-Dictation-Trace']));
  assert.equal(trace.chunkDraft, 'p1'); assert.equal(trace.v, 1);
  await c.destroy(); await r.engine.destroy();
});
