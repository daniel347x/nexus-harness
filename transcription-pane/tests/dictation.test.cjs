// 🎙 (static/dictation.js, static/dictation-worklet.js) offline, over fake browser audio, fetch and timers. Leg 8's roles:
// the big button starts, pauses (⏸) and resumes (▶), a long press there a tap, never a menu; the one button beside the box
// by state (⌨ idle · ⏎ recording: a chunk each tap, transcribed side by side but delivered strictly in recorded order one at
// a time · 📤 paused: a tap is Finish and send, a press and hold opens Finish and send · Finish · Cancel, the hold's own
// lift choosing nothing); a Finish and send waiting for its last chunks reported as pending and cancelled into a plain
// Finish; every finish sending nothing ending in the final structure pass (options.finished); failures kept in their place, the microphone
// held across recordings and released when hidden, idle or another box takes the focus; and the worklet's 16 kHz capture
// with pause/resume/flush. This proves the module's own logic, not Chrome on iOS.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const src = fs.readFileSync(path.join(__dirname, '../static/dictation.js'), 'utf8');
const workletSrc = fs.readFileSync(path.join(__dirname, '../static/dictation-worklet.js'), 'utf8');

const flush = () => new Promise(resolve => setImmediate(resolve));
async function settle(n = 8) { for (let i = 0; i < n; i++) await flush(); }

function element(tag = 'BUTTON') {
  const handlers = {};
  return { tagName: tag, dataset: {}, attrs: {}, textContent: '', title: '', hidden: tag === 'DIV', handlers,
    setAttribute(name, value) { this.attrs[name] = value; },
    contains(node) { return node === this || (this.kids || []).includes(node); },
    addEventListener(type, fn) { (handlers[type] ||= []).push(fn); },
    removeEventListener(type, fn) { handlers[type]=(handlers[type]||[]).filter(value=>value!==fn); },
    fire(type, event = {}) { const e = { type, target: this, pointerId: 1, pointerType: 'touch', clientX: 10, clientY: 10, defaultPrevented: false,
      preventDefault() { this.defaultPrevented = true; }, ...event }; for (const fn of handlers[type] || []) fn(e); return e; } };
}

function rig({ deny = null, replies = [], deliverMs = 100, outcome = 'applied', sendResult, sendError, targetError = false, bind = false } = {}) {
  let clock = 1000;
  const timers = [], log = { notes: [], delivers: [], fetches: [], tracks: [], contexts: [], nodes: [], awake: 0, released: 0, sends: [], gum: 0, inFlight: 0, maxInFlight: 0,
    pending: [], finished: [] };
  const timerApi = {
    setTimeout: (fn, ms) => { const t = { fn, at: clock + ms, once: true }; timers.push(t); return t; },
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
      due.fn(); await settle();
    }
    clock = end; await settle();
  };
  class Context {
    constructor() { this.state = 'suspended'; this.destination = { id: 'destination' }; log.contexts.push(this);
      this.audioWorklet = { addModule: async () => {} }; }
    resume() { this.state = 'running'; return Promise.resolve(); }
    createMediaStreamSource(stream) { const s = { stream, connected: false, connect() { this.connected = true; }, disconnect() { this.connected = false; } };
      (log.sources ||= []).push(s); return s; }
    createGain() { return { gain: { value: 1 }, connect: to => { this.gainTo = to; }, disconnect() {} }; }
    close() { this.state = 'closed'; return Promise.resolve(); }
  }
  class Node {
    constructor(ctx, name, options) { this.name = name; this.options = options; this.sent = []; log.nodes.push(this);
      this.port = { postMessage: msg => { this.sent.push(msg);
        if (msg && typeof msg === 'object' && msg.type === 'flush') queueMicrotask(() => this.port.onmessage?.({ data: { type: 'done', id: msg.id } })); }, onmessage: null }; }
    connect() {} disconnect() {}
    say(data) { this.port.onmessage?.({ data }); }
  }
  // A track as iOS gives it: live, muted when another app (Wispr's keyboard) takes the microphone, ended when stopped.
  const media = { getUserMedia: async () => {
    log.gum++;
    log.policyAtCapture ||= [];
    log.policyAtCapture.push(ctx.opcReadAloud?.policy || null);
    if (deny) throw Object.assign(new Error('denied'), { name: deny });
    if (r.refuseNext) { r.refuseNext = false; throw Object.assign(new Error('Could not start audio source'), { name: 'NotReadableError' }); }
    const handlers = {};
    const track = { stopped: false, muted: false, readyState: 'live', stop() { this.stopped = true; this.readyState = 'ended'; },
      addEventListener(type, fn) { (handlers[type] ||= []).push(fn); },
      fire(type) { if (type === 'mute') this.muted = true; if (type === 'unmute') this.muted = false; if (type === 'ended') this.readyState = 'ended';
        for (const fn of handlers[type] || []) fn({ type }); } };
    log.tracks.push(track);
    if (r.holdCapture) await new Promise(resolve => { r.releaseCapture = resolve; });
    return { getTracks: () => [track], getAudioTracks: () => [track] };
  } };
  const queue = [...replies];
  const listeners = {}, doc = { hidden: false, addEventListener(type, fn) { (listeners[type] ||= []).push(fn); },
    removeEventListener(type, fn) { listeners[type]=(listeners[type]||[]).filter(value=>value!==fn); } };
  const fire = (type, event) => { for (const fn of listeners[type] || []) { fn(event); if(event?.immediateStopped)break; } };
  const ctx = vm.createContext({ performance: { now: () => clock }, document: doc, confirm: () => true, queueMicrotask, Uint8Array, Int16Array, ArrayBuffer, DataView,
    addEventListener() {} });
  vm.runInContext(src, ctx);
  const b = element(), root = element('DIV'), finish = element(), send = element(), cancel = element(), pause = element(), keyboard = element();
  root.kids = [finish, send, cancel];
  const recorder = ctx.opcDictation.create({ button: b, menu: { root, finish, send, cancel }, pauseButton: pause, keyboardButton: keyboard,
    notice: (text, error) => log.notes.push({ text, error }), draftId: () => r.draft,
    ...(bind ? {captureSend:id=>{const binding={id,manager:r.manager};(log.captures ||= []).push(binding);return binding;}} : {}),
    deliver: (text, id, doubted, binding) => { log.delivers.push({ text, id, doubted, at: clock,...(binding === undefined ? {} : {binding}) }); log.inFlight++; log.maxInFlight = Math.max(log.maxInFlight, log.inFlight);
      return new Promise(done => timerApi.setTimeout(() => { log.inFlight--; done(typeof outcome === 'function' ? outcome(text) : outcome); }, deliverMs)); },
    send: (id,binding) => { log.sends.push({ id, at: clock,...(binding === undefined ? {} : {binding}) }); if (sendError) throw new Error(sendError); return sendResult; },
    targetId: () => { if (targetError) throw new Error('diagnostic target unavailable'); return 'manager-fixture'; },
    pending: (id, on) => log.pending.push([id, on]), finished: (id,binding) => {log.finished.push(id);if(binding !== undefined)(log.finishedBindings ||= []).push(binding);},
    awake: () => { log.awake++; return () => { log.released++; }; }, ownBox: node => node === r.box,
    began: id => (log.began ||= []).push(id), ended: id => (log.ended ||= []).push(id),
    busyDraft: id => !!(r.busy && r.busy(id)),
    timers: timerApi, now: () => clock, mediaDevices: media, AudioContext: Context, AudioWorkletNode: Node,
    fetch: (url, init) => {
      log.fetches.push({ url, init, at: clock });
      const reply = queue.shift() || { status: 200, body: { text: 'words ' + log.fetches.length, seconds: 0.5 } };
      const answer = () => reply.throws ? Promise.reject(new Error(reply.throws))
        : Promise.resolve({ ok: reply.status < 400, status: reply.status, json: async () => reply.body });
      return reply.delay ? new Promise((res, rej) => timerApi.setTimeout(() => answer().then(res, rej), reply.delay)) : answer();
    } });
  const r = { b, pause, keyboard, recorder, log, advance, doc, fire, ctx, listenerCount:type=>(listeners[type]||[]).length,
    menu: { root, finish, send, cancel }, node: () => log.nodes.at(-1), draft: 'd1', box: element('TEXTAREA'),
    // The big button: start · ⏸ pause · ▶ resume (and ↻).
    tap: async () => { b.fire('pointerdown'); b.fire('pointerup'); b.fire('click'); await settle(); },
    hold: async () => { b.fire('pointerdown'); await advance(600); b.fire('pointerup'); b.fire('click'); await settle(); },
    // The button beside the box: ⏎ sends a chunk while recording; 📤 is Finish and send while paused (held: the menu).
    side: async () => { pause.fire('pointerdown'); pause.fire('pointerup'); pause.fire('click'); await settle(); },
    sideHold: async () => { pause.fire('pointerdown'); await advance(600); pause.fire('pointerup'); pause.fire('click'); await settle(); },
    // ⏸ on the big button, then a tap on 📤 beside the box: Finish and send.
    stop: async () => { await r.tap(); await r.side(); },
    // A menu item chosen by a tap of its own (its press lands on the menu first).
    choose: async item => { root.fire('pointerdown'); item.fire('click'); await settle(); },
    // ⏸, then a hold on 📤 and the menu's Finish: the one stop that sends nothing.
    finishOnly: async () => { await r.tap(); await r.sideHold(); await r.choose(finish); },
    talk: n => r.node().say(Int16Array.from({ length: n }, (_, i) => i % 100)),
    // Quarter-second blocks as the worklet posts them, over virtual time: Dan's real noise floor while he thinks (small
    // values, peak 27, about a quarter of the samples exactly 0 but never a run longer than a millisecond), or a dead
    // stream's exact zeros.
    quiet: async seconds => { for (let i = 0; i < seconds * 4; i++) { r.node().say(Int16Array.from({ length: 4000 }, (_, k) => k % 4 === 0 ? 0 : ((k * 7919) % 55) - 27)); await advance(250); } },
    zeros: async seconds => { for (let i = 0; i < seconds * 4; i++) { r.node().say(new Int16Array(4000)); await advance(250); } } };
  return r;
}

test('a touch continuation swallows its retargeted native click once, not a later deliberate control or keyboard click', async () => {
  const r=rig({deliverMs:2000}); await r.tap(); r.talk(16000); await r.tap();
  assert.equal(r.recorder.state(),'paused');
  r.fire('pointerdown',{target:r.pause});
  r.pause.fire('pointerdown');r.pause.fire('pointerup');await settle();
  assert.equal(r.pause.hidden,true,'the existing finishing state hides the second button');
  const other=element();let actions=0;other.addEventListener('click',()=>actions++);
  const click=detail=>({type:'click',target:other,detail,defaultPrevented:false,immediateStopped:false,
    preventDefault(){this.defaultPrevented=true;},stopImmediatePropagation(){this.immediateStopped=true;}});
  const late=click(1);r.fire('click',late);if(!late.immediateStopped)other.fire('click');
  assert.equal(actions,0,'the following touch click cannot activate the control now under that point');
  assert.equal(late.defaultPrevented,true);
  r.fire('pointerdown',{target:other});
  const fresh=click(1);r.fire('click',fresh);if(!fresh.immediateStopped)other.fire('click');
  assert.equal(actions,1,'a new deliberate press is not swallowed');
  const keyboard=click(0);r.fire('click',keyboard);if(!keyboard.immediateStopped)other.fire('click');
  assert.equal(actions,2,'the keyboard-only click path stays available');
  await r.advance(2500);
});

test('a pen activation swallows only its ensuing retargeted click and that swallow expires', async () => {
  const r=rig(); const other=element();
  const click=()=>({type:'click',target:other,detail:1,defaultPrevented:false,immediateStopped:false,
    preventDefault(){this.defaultPrevented=true;},stopImmediatePropagation(){this.immediateStopped=true;}});
  r.fire('pointerdown',{target:r.b});r.b.fire('pointerdown',{pointerType:'pen'});r.b.fire('pointerup',{pointerType:'pen'});
  const first=click();r.fire('click',first);
  assert.equal(first.defaultPrevented,true);
  const second=click();r.fire('click',second);
  assert.equal(second.defaultPrevented,false,'only one click is swallowed');
  r.fire('pointerdown',{target:r.b});r.b.fire('pointerdown',{pointerType:'pen'});r.b.fire('pointerup',{pointerType:'pen'});
  await r.advance(500);
  const expired=click();r.fire('click',expired);
  assert.equal(expired.defaultPrevented,false,'the touch/pen swallow expires well under a second');
});

test('keyboard activation immediately after a touch continuation is not mistaken for its native follow-up click', async () => {
  const r=rig({deliverMs:2000});await r.tap();r.talk(16000);await r.tap();
  r.fire('pointerdown',{target:r.pause});r.pause.fire('pointerdown');r.pause.fire('pointerup');await settle();
  const keyboard={type:'click',target:r.b,detail:0,defaultPrevented:false,immediateStopped:false,
    preventDefault(){this.defaultPrevented=true;},stopImmediatePropagation(){this.immediateStopped=true;}};
  r.fire('click',keyboard);
  if(!keyboard.immediateStopped)r.b.fire('click',{detail:0});
  await settle();
  assert.equal(keyboard.defaultPrevented,false);
  assert.equal(r.recorder.state(),'recording','the keyboard click starts the next recording immediately');
  await r.recorder.finish(false,'test');await r.advance(2500);
});

test('mouse click and mouse hold keep their existing activation and finish-menu behavior', async () => {
  const r=rig();
  const mouse=async el=>{
    r.fire('pointerdown',{target:el});el.fire('pointerdown',{pointerType:'mouse'});el.fire('pointerup',{pointerType:'mouse'});
    const click={type:'click',target:el,detail:1,defaultPrevented:false,immediateStopped:false,
      preventDefault(){this.defaultPrevented=true;},stopImmediatePropagation(){this.immediateStopped=true;}};
    r.fire('click',click);if(!click.immediateStopped)el.fire('click',{detail:1});await settle();
  };
  await mouse(r.b);assert.equal(r.recorder.state(),'recording');
  r.talk(16000);await mouse(r.b);assert.equal(r.recorder.state(),'paused');
  r.fire('pointerdown',{target:r.pause});r.pause.fire('pointerdown',{pointerType:'mouse'});await r.advance(600);
  r.pause.fire('pointerup',{pointerType:'mouse'});r.pause.fire('click',{detail:1});await settle();
  assert.equal(r.menu.root.hidden,false);assert.equal(r.recorder.state(),'paused');assert.equal(r.log.sends.length,0);
  await r.recorder.finish(false,'test');await r.advance(1000);
});

test('destroy removes the shared tap owner document listeners', async () => {
  const r=rig();
  assert.ok(r.listenerCount('click')>=2);
  assert.ok(r.listenerCount('pointerdown')>=2);
  await r.recorder.destroy();
  assert.equal(r.listenerCount('click'),0);
  assert.equal(r.listenerCount('pointerdown'),0);
});

test('Read Aloud releases the held microphone and context; the next dictation restores recording and acquires a working stream', async () => {
  const r = rig(), policies = [];
  r.ctx.opcReadAloud = { policy: 'playback', close() { policies.push('close player'); },
    applyAudioRoute(recording) { this.policy = recording ? 'recording' : 'playback'; policies.push(this.policy); } };
  await r.tap(); r.talk(16000); await r.stop(); await r.advance(500);
  assert.equal(r.log.tracks[0].stopped, false, 'ordinary dictations still reuse the held stream');
  assert.equal(r.log.contexts[0].state, 'running');
  await r.ctx.opcDictation.preparePlayback();
  assert.ok(r.log.tracks.every(t => t.stopped));
  assert.ok(r.log.contexts.every(c => c.state === 'closed'));
  assert.ok(r.log.sources.every(s => !s.connected));
  await r.tap();
  assert.equal(r.log.gum, 2);
  assert.equal(r.recorder.state(), 'recording');
  assert.equal(r.log.tracks[1].stopped, false);
  assert.deepEqual(policies, ['close player', 'recording', 'close player', 'recording']);
  assert.deepEqual(r.log.policyAtCapture, ['recording', 'recording'], 'the session switches BEFORE each getUserMedia');
  r.talk(16000); await r.stop(); await r.advance(500);
  assert.equal(r.log.delivers.length, 2);
  await r.ctx.opcDictation.preparePlayback();
  assert.ok(r.log.tracks.every(t => t.stopped), 'the second recording also yields all tracks');
});

test('Read Aloud during recording shares an in-flight flush and preserves the last chunk without an automatic Send', async () => {
  const r = rig();
  await r.tap(); r.talk(16000);
  const cutting = r.recorder.cut();
  const first = r.ctx.opcDictation.preparePlayback(), second = r.ctx.opcDictation.preparePlayback();
  assert.equal(first, second, 'all speech paths await one handoff');
  await cutting; await first; await r.advance(500);
  assert.equal(r.log.fetches.length, 1);
  assert.deepEqual(r.log.delivers.map(x => [x.id, x.text]), [['d1', 'words 1']]);
  assert.equal(r.log.sends.length, 0);
  assert.ok(r.log.tracks.every(t => t.stopped));
  assert.equal(r.log.contexts[0].state, 'closed');
  assert.equal(r.recorder.state(), 'idle');
  assert.match(r.log.notes.find(n => /Read Aloud/.test(n.text)).text, /Recording finished/);
});

test('Read Aloud during a paused recording finishes it without losing its queued words', async () => {
  const r = rig({ deliverMs: 1000 });
  await r.tap(); r.talk(16000); await r.tap();
  assert.equal(r.recorder.state(), 'paused');
  await r.ctx.opcDictation.preparePlayback();
  assert.equal(r.log.contexts[0].state, 'closed');
  await r.advance(1500);
  assert.deepEqual(r.log.finished, ['d1']);
  assert.equal(r.log.sends.length, 0);
  assert.equal(r.log.delivers.length, 1);
});

test('a microphone permission or reconnect answer arriving after Read Aloud cannot leave a live capture behind', async () => {
  for (const reconnect of [false, true]) {
    const r = rig();
    if (reconnect) { await r.tap(); r.talk(16000); }
    r.holdCapture = true;
    if (reconnect) { r.log.tracks[0].fire('mute'); await settle(); } else await r.tap();
    assert.ok(r.releaseCapture);
    await r.ctx.opcDictation.preparePlayback();
    assert.ok(r.log.contexts.every(c => c.state === 'closed'));
    r.releaseCapture(); await settle();
    assert.ok(r.log.tracks.every(t => t.stopped), 'late streams are stopped, including a replacement stream');
    assert.ok(['idle', 'finishing'].includes(r.recorder.state()));
    await r.advance(500);
    r.holdCapture = false;
    await r.tap();
    assert.equal(r.recorder.state(), 'recording', 'the next deliberate microphone use still works');
    assert.equal(r.log.tracks.at(-1).stopped, false);
  }
});

function header(bytes) {
  const v = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  return { rate: v.getUint32(24, true), bits: v.getUint16(34, true), size: v.getUint32(40, true) };
}

test('Finish diagnostics distinguish an unapplied chunk from the later plain final pass without changing dispatch', async () => {
  const r = rig({ outcome: 'discarded' });
  await r.tap();r.talk(16000);await r.stop();await r.advance(500);
  assert.equal(r.log.sends.length,0);
  assert.deepEqual(r.log.finished,['d1']);
  const events=r.recorder.diagnostics();
  assert.equal(events.find(row=>row.phase==='chunk Refine returned').outcome,'discarded');
  assert.deepEqual([...events.find(row=>row.phase==='chunks drained').outcomes],['discarded']);
  assert.equal(events.at(-1).phase,'plain Finish entered');
  assert.equal(events.at(-1).sendStopped,true);
  assert.ok(events.every(row=>row.draftId==='d1'&&row.managerId==='manager-fixture'&&typeof row.at==='string'));
  assert.doesNotMatch(JSON.stringify(events),/words 1|audio\/wav|api_key/);
});

test('Finish diagnostics distinguish a returned Send stop from a receipt-owned return and a thrown adapter', async () => {
  for (const config of [{sendResult:{reason:'Manager native input is not ready; draft kept'}},{sendResult:'cancelled'},{},{sendError:'fixture Send failure'}]) {
    const r=rig(config);
    await r.tap();r.talk(16000);await r.stop();await r.advance(500);
    assert.equal(r.log.sends.length,1);
    assert.equal(r.log.finished.length,0,'a Send outcome never starts a second plain finish');
    const events=r.recorder.diagnostics();
    assert.ok(events.some(row=>row.phase==='automatic Send entered'));
    const last=events.at(-1);
    assert.equal(last.phase,config.sendError?'automatic Send threw':'automatic Send returned');
    if (!config.sendError) assert.equal(last.outcome,config.sendResult==='cancelled'?'structure wait cancelled':config.sendResult?'Send stopped':'returned to receipt owner');
    if (config.sendResult?.reason) {
      assert.equal(last.reasonAvailable,true);
      assert.ok(!JSON.stringify(events).includes(config.sendResult.reason),'the trace never copies arbitrary error or message text');
    }
  }
});

test('diagnostic identity read failures do not interrupt Finish and send', async () => {
  const r=rig({targetError:true});
  await r.tap();r.talk(16000);await r.stop();await r.advance(500);
  assert.equal(r.log.sends.length,1);
  assert.equal(r.recorder.state(),'idle');
});

test('Finish diagnostics are bounded snapshots rather than a growing transcript', async () => {
  const r=rig();
  for (let i=0;i<35;i++) { await r.tap();r.talk(16000);await r.stop();await r.advance(500); }
  const events=r.recorder.diagnostics();
  assert.equal(events.length,200);
  assert.ok(events[0].turn>1);
  events[0].phase='changed outside the recorder';
  assert.notEqual(r.recorder.diagnostics()[0].phase,events[0].phase);
});

test('each tap on ⏎ beside the box while recording sends a chunk and keeps recording; the timer on ⏎ starts again; the microphone is opened once', async () => {
  const r = rig();
  await r.tap();
  assert.equal(r.recorder.state(), 'recording');
  assert.deepEqual(r.node().sent, ['resume']);
  assert.equal(r.b.textContent, '⏸', 'recording, the big button pauses');
  r.node().say({ rate: 16000 });
  r.talk(16000);           // one second
  await r.advance(3000);
  assert.equal(r.pause.textContent, '⏎'); assert.equal(r.pause.dataset.clock, '0:03', 'the time since the last chunk, on ⏎');
  await r.side();          // chunk 1
  assert.equal(r.recorder.state(), 'recording', 'still recording');
  assert.equal(r.pause.dataset.clock, '0:00', 'the timer starts again');
  assert.equal(r.log.fetches.length, 1);
  assert.deepEqual(header(r.log.fetches[0].init.body), { rate: 16000, bits: 16, size: 32000 });
  r.talk(24000);
  await r.side();          // chunk 2
  assert.equal(r.log.fetches.length, 2);
  assert.equal(header(r.log.fetches[1].init.body).size, 48000, 'the second chunk holds only what came after the first tap');
  await r.advance(1000);
  assert.deepEqual(r.log.delivers.map(d => [d.text, d.id]), [['words 1', 'd1'], ['words 2', 'd1']]);
  r.talk(100);             // a tap with nothing said is no chunk
  await r.side();
  assert.equal(r.log.fetches.length, 2);
  await r.stop(); await r.advance(500);
  assert.equal(r.recorder.state(), 'idle');
  assert.equal(r.log.tracks[0].stopped, false, 'the microphone stays held after a recording');
  await r.tap();
  assert.equal(r.log.gum, 1, 'a second recording reuses the held microphone: no new prompt or announcement');
  assert.equal(r.recorder.state(), 'recording');
});

test('the words ElevenLabs doubted ride along to deliver with their chunk, and its note counts them; a reply without them gives null', async () => {
  const doubted = [{ start: 13, end: 18, text: 'Boone', logprob: -1.02 }];
  const r = rig({ replies: [{ status: 200, body: { text: 'It needs the Boone tool.', seconds: 0.4, doubted } },
    { status: 200, body: { text: 'An older server.', seconds: 0.4 } }, { status: 200, body: { text: 'Nothing doubted.', seconds: 0.4, doubted: [] } }] });
  await r.tap(); r.node().say({ rate: 16000 });
  for (let i = 0; i < 3; i++) { r.talk(16000); await r.side(); }
  await r.advance(1000);
  assert.deepEqual(r.log.delivers.map(d => [d.text, d.doubted]),
    [['It needs the Boone tool.', doubted], ['An older server.', null], ['Nothing doubted.', []]]);
  assert.match(r.log.notes.find(n => /Chunk 1:/.test(n.text)).text, /Chunk 1: 5 words, 1 doubted \(/);
  assert.match(r.log.notes.find(n => /Chunk 2:/.test(n.text)).text, /Chunk 2: 3 words \(/);
  assert.match(r.log.notes.find(n => /Chunk 3:/.test(n.text)).text, /Chunk 3: 2 words \(/);
});

test('strict order: a slow first transcription and a fast second land first then second, and Refines run one at a time', async () => {
  const r = rig({ replies: [{ status: 200, body: { text: 'first, slow', seconds: 9 }, delay: 3000 }, { status: 200, body: { text: 'second, fast', seconds: 0.2 } }], deliverMs: 400 });
  await r.tap(); r.node().say({ rate: 16000 });
  r.talk(32000); await r.side();
  r.talk(16000); await r.side();
  await r.advance(100);
  assert.equal(r.log.delivers.length, 0, 'the fast second waits for the slow first');
  await r.advance(5000);
  assert.deepEqual(r.log.delivers.map(d => d.text), ['first, slow', 'second, fast']);
  assert.equal(r.log.maxInFlight, 1, 'one Refine at a time');
  assert.ok(r.log.delivers[1].at >= r.log.delivers[0].at + 400, 'the second starts only once the first is through');
  assert.match(r.log.notes.find(n => /Chunk 1:/.test(n.text)).text, /back in 3\.0 s of which ElevenLabs 9 s; Refine applied/);
});

test('the big button has no press and hold (a long press is a tap: pause, resume); paused, 📤 beside the box is Finish and send and its hold opens Finish and send · Finish · Cancel', async () => {
  const r = rig();
  await r.tap(); r.node().say({ rate: 16000 });
  r.talk(16000);
  await r.sideHold();
  assert.equal(r.menu.root.hidden, true, 'no menu from ⏎ while recording');
  assert.equal(r.recorder.state(), 'recording');
  assert.equal(r.log.fetches.length, 1, 'the long press on ⏎ sent the chunk, as a tap does');
  r.talk(16000);
  await r.hold();
  assert.equal(r.menu.root.hidden, true, 'no menu from the big button');
  assert.equal(r.recorder.state(), 'paused', 'a long press on ⏸ is a tap: paused');
  assert.equal(r.log.fetches.length, 2, 'the pause sent the chunk so far');
  r.b.fire('contextmenu'); assert.equal(r.menu.root.hidden, true, 'nor a right-click menu on the big button');
  assert.equal(r.b.textContent, '▶', 'paused, the big button resumes');
  assert.equal(r.pause.textContent, '📤', 'paused, beside the box: Finish and send');
  r.pause.fire('pointerdown'); await r.advance(600);
  assert.equal(r.menu.root.hidden, false, 'paused, the menu opens while the finger is still down on 📤');
  r.pause.fire('pointerup');
  r.menu.finish.fire('click'); r.menu.cancel.fire('click'); r.pause.fire('click'); await settle();
  assert.equal(r.menu.root.hidden, false, 'the lift\'s own click on an item under the finger (no press of its own) chooses nothing');
  assert.equal(r.recorder.state(), 'paused');
  await r.choose(r.menu.cancel);
  assert.equal(r.menu.root.hidden, true);
  assert.equal(r.recorder.state(), 'paused', 'Cancel goes back to paused');
  r.pause.fire('contextmenu'); assert.equal(r.menu.root.hidden, false, 'a right-click on 📤 opens it too'); await r.choose(r.menu.cancel);
  await r.sideHold(); assert.equal(r.menu.root.hidden, false);
  await r.advance(500); r.menu.finish.fire('click'); await settle();
  assert.notEqual(r.recorder.state(), 'paused', 'a click well after the lift is a choice (VoiceOver, a mouse)');
  assert.equal(r.menu.root.hidden, true);
  await r.advance(1000);
  assert.equal(r.recorder.state(), 'idle');
  assert.deepEqual(r.log.delivers.map(d => d.text), ['words 1', 'words 2']);
  assert.equal(r.log.sends.length, 0, 'Finish sends nothing');
  assert.deepEqual(r.log.finished, ['d1'], 'Finish ends in the final structure pass');
  assert.deepEqual(r.log.pending, [], 'and nothing was ever waiting to send');
  assert.equal(r.log.released, 1, 'the screen is let go');
  const q = rig({ deliverMs: 500 });
  await q.tap(); q.node().say({ rate: 16000 });
  q.talk(16000); await q.side();
  q.talk(16000); await q.stop(); await settle();
  assert.equal(q.recorder.state(), 'finishing');
  assert.ok(q.node().sent.includes('pause'), 'the capture rests between recordings');
  assert.equal(q.menu.root.hidden, true, 'a tap opens no menu');
  await q.advance(200);
  assert.equal(q.log.sends.length, 0, 'not before every chunk is in');
  await q.advance(2000);
  assert.equal(q.recorder.state(), 'idle', 'paused, one tap on 📤 finished it');
  assert.deepEqual(q.log.delivers.map(d => d.text), ['words 1', 'words 2']);
  assert.deepEqual(q.log.sends.map(x => x.id), ['d1'], 'the tap is Finish and send: that draft is sent, once');
  assert.ok(q.log.sends[0].at >= q.log.delivers[1].at + 500, 'Send follows the last chunk\'s Refine');
  const u = rig({ outcome: 'failed' });
  await u.tap(); u.node().say({ rate: 16000 });
  u.talk(16000); await u.stop(); await u.advance(1000);
  assert.equal(u.log.sends.length, 0, 'the tap sends nothing either when a Refine did not apply');
  assert.match(u.log.notes.at(-1).text, /nothing was sent: chunk 1's Refine failed/);
  assert.deepEqual(u.log.pending, [['d1', true], ['d1', false]], 'its wait ends');
  assert.deepEqual(u.log.finished, ['d1'], 'and the final structure pass still runs: one pass at the end, whatever happened');
  const s = rig({ deliverMs: 500 });
  await s.tap(); s.node().say({ rate: 16000 });
  s.talk(16000); await s.side();
  s.talk(16000); await s.tap(); await s.sideHold();
  await s.choose(s.menu.send);
  await s.advance(200);
  assert.equal(s.log.sends.length, 0, 'not before every chunk is in');
  await s.advance(2000);
  assert.deepEqual(s.log.delivers.map(d => d.text), ['words 1', 'words 2']);
  assert.deepEqual(s.log.sends.map(x => x.id), ['d1']);
  assert.ok(s.log.sends[0].at >= s.log.delivers[1].at + 500, 'Send follows the last chunk\'s Refine');
  const t = rig({ outcome: 'failed' });
  await t.tap(); t.node().say({ rate: 16000 });
  t.talk(16000); await t.tap(); await t.sideHold();
  await t.choose(t.menu.send); await t.advance(1000);
  assert.equal(t.log.sends.length, 0, 'a Refine that did not apply sends nothing');
  assert.match(t.log.notes.at(-1).text, /nothing was sent: chunk 1's Refine failed/);
  assert.deepEqual(t.log.finished, ['d1']);
});

test('a chunk that does not come back is kept in its place: the next waits, ↻ sends it again, then both land in order', async () => {
  const fail = { status: 502, body: { error: 'ElevenLabs answered 500' } };
  const r = rig({ replies: [fail, { status: 200, body: { text: 'second' } }, { status: 200, body: { text: 'first again' } }] });
  await r.tap(); r.node().say({ rate: 16000 });
  r.talk(16000); await r.side();
  r.talk(16000); await r.side();
  await r.advance(30000);
  assert.equal(r.log.fetches.length, 2, 'one call per chunk: a failed chunk is never automatically sent again');
  assert.equal(r.log.delivers.length, 0, 'the second waits behind the failed first');
  assert.match(r.log.notes.at(-1).text, /Chunk 1's words did not come back: ElevenLabs answered 500.*kept/);
  await r.stop(); await r.advance(1000);
  assert.equal(r.recorder.state(), 'failed');
  assert.equal(r.b.textContent, '↻');
  await r.tap(); await r.advance(1000);
  assert.deepEqual(r.log.delivers.map(d => d.text), ['first again', 'second']);
  assert.equal(r.log.fetches[2].init.body, r.log.fetches[0].init.body, 'the very same chunk is sent again');
  assert.equal(r.recorder.state(), 'idle');
  const d = rig({ replies: [{ status: 400, body: { error: 'bad' } }] });
  await d.tap(); d.node().say({ rate: 16000 });
  d.talk(16000); await d.stop(); await d.advance(1000);
  assert.equal(d.recorder.state(), 'failed', 'a refusal is not retried');
  assert.equal(d.keyboard.hidden, false, '⌨ beside the box again: nothing is recording');
  d.b.fire('pointerdown'); await d.advance(700); d.b.fire('pointerup'); await settle();
  assert.equal(d.recorder.state(), 'idle', 'a long press on ↻ discards');
  assert.equal(d.log.delivers.length, 0);
});

test('the held microphone is released when the page is hidden (finishing a recording), when another box takes the focus, and after an idle while', async () => {
  const r = rig();
  await r.tap(); r.node().say({ rate: 16000 });
  r.talk(16000);
  r.doc.hidden = true; r.fire('visibilitychange'); await r.advance(1000);
  assert.equal(r.log.fetches.length, 1, 'its last chunk still goes');
  assert.equal(r.log.tracks[0].stopped, true);
  assert.equal(r.log.contexts[0].state, 'closed');
  r.doc.hidden = false;
  await r.tap(); assert.equal(r.log.gum, 2, 'opened again after a release');
  await r.stop(); await r.advance(500);
  r.fire('focusin', { target: r.box }); assert.equal(r.log.tracks[1].stopped, false, 'the main box keeps it');
  r.fire('focusin', { target: element('TEXTAREA') }); assert.equal(r.log.tracks[1].stopped, true, 'a Reply or note box lets it go (Wispr may want it)');
  await r.tap(); await r.stop(); await r.advance(500);
  await r.advance(59 * 60 * 1000); assert.equal(r.log.tracks[2].stopped, false, 'still held after 59 idle minutes');
  await r.advance(2 * 60 * 1000); assert.equal(r.log.tracks[2].stopped, true, 'released after an idle hour');
});

// Leg 11: the 04:17 recording was 218 s of exact digital zeros from the held stream after Wispr's keyboard used the microphone.
test('a dead held stream: 2 s of exact zeros while recording bring a new stream at once and the recording carries on; Dan\'s quiet thinking time (a live noise floor) never does', async () => {
  const r = rig();
  await r.tap(); r.node().say({ rate: 16000 });
  r.talk(16000);
  await r.quiet(30);                                                  // half a minute of thinking: live, never exact zeros
  assert.equal(r.log.gum, 1, 'a quiet live microphone is never re-taken');
  await r.zeros(1.75);                                                // Wispr's keyboard took it: exact zeros
  assert.equal(r.log.gum, 1, 'not before 2 s of exact zeros');
  await r.zeros(0.25);
  assert.equal(r.log.gum, 2, 'at 2 s of exact zeros, a new stream');
  assert.equal(r.log.tracks[0].stopped, true, 'the dead one let go');
  assert.equal(r.log.sources.at(-1).stream.getAudioTracks()[0], r.log.tracks[1]);
  assert.equal(r.log.sources.at(-1).connected, true, 'the new stream feeds the same capture node');
  assert.equal(r.log.nodes.length, 1, 'no new capture node: the recording and its chunk go on');
  assert.equal(r.recorder.state(), 'recording');
  const note = r.log.notes.find(n => /had gone silent/.test(n.text));
  assert.ok(note && note.error, 'Dan is told, on screen');
  assert.match(note.text, /only exact digital silence came in for 2 s.*reconnected and recording.*Say again/);
  r.talk(16000);                                                      // the new stream hears him
  await r.side(); await r.advance(1000);
  assert.equal(r.log.delivers.length, 1, 'the chunk, silence and all, goes in as usual');
  await r.quiet(5); await r.zeros(2);                                 // dead again later: its own new stream
  assert.equal(r.log.gum, 3);
  assert.equal(r.recorder.state(), 'recording');
});

test('the track\'s own word: muted while held (Wispr took the microphone) means a new stream inside the next tap; muted while recording, at once; unmuted by itself, or healthy, it is reused, never re-taken', async () => {
  const r = rig();
  await r.tap(); r.node().say({ rate: 16000 }); r.talk(16000); await r.stop(); await r.advance(1000);
  for (let i = 0; i < 3; i++) { await r.tap(); r.talk(16000); await r.stop(); await r.advance(1000); }
  assert.equal(r.log.gum, 1, 'a healthy held microphone is reused for every recording: no new request, no announcement');
  r.log.tracks[0].fire('mute'); r.log.tracks[0].fire('unmute');
  await r.tap(); r.talk(16000); await r.stop(); await r.advance(1000);
  assert.equal(r.log.gum, 1, 'muted, then unmuted by itself: live again, reused');
  r.log.tracks[0].fire('mute');                                       // ⌨, then Wispr's keyboard used the microphone
  assert.equal(r.log.gum, 1, 'nothing happens while idle');
  await r.tap();
  assert.equal(r.log.gum, 2, 'the next tap opens a new stream, inside the tap');
  assert.equal(r.log.tracks[0].stopped, true);
  assert.match(r.log.notes.at(-1).text, /the held one was dead: iOS muted it/);
  assert.equal(r.recorder.state(), 'recording');
  r.node().say({ rate: 16000 }); r.talk(16000);
  r.log.tracks[1].fire('mute'); await settle();                       // muted mid-recording
  assert.equal(r.log.gum, 3, 'replaced at once');
  assert.equal(r.recorder.state(), 'recording');
  r.talk(16000); await r.tap();                                       // ⏸
  r.log.tracks[2].fire('mute');                                       // used by Wispr while paused
  await r.tap();                                                      // ▶
  assert.equal(r.log.gum, 4, 'resume replaces a stream that died while paused, inside its tap');
  r.talk(16000); await r.stop(); await r.advance(1000);
  assert.deepEqual(r.log.delivers.map(d => d.text), ['words 1', 'words 2', 'words 3', 'words 4', 'words 5', 'words 6', 'words 7'], 'every chunk went in, in order');
});

test('dead again after the new stream, or the new stream refused: the recording stops, "🎙 isn\'t hearing you: tap 🎙 to reconnect", the button marked; what it heard goes in; the next tap opens a new microphone', async () => {
  const r = rig();
  await r.tap(); r.node().say({ rate: 16000 }); r.talk(16000);
  await r.zeros(2); assert.equal(r.log.gum, 2);
  await r.zeros(2);                                                   // the new stream is dead too
  await r.advance(1000);
  assert.equal(r.log.gum, 2, 'no endless retaking');
  assert.equal(r.recorder.state(), 'idle', 'stopped');
  const note = r.log.notes.find(n => /isn't hearing you/.test(n.text));
  assert.ok(note && note.error); assert.match(note.text, /Tap 🎙 to reconnect/);
  assert.equal(r.b.dataset.deaf, 'true', 'the big button stays marked while the status line moves on');
  assert.match(r.b.title, /isn't hearing you: tap to reconnect/);
  assert.equal(r.log.tracks[1].stopped, true, 'the microphone let go');
  assert.equal(r.log.delivers[0]?.text, 'words 1', 'what it heard before the silence went in');
  assert.deepEqual(r.log.finished, ['d1'], 'as a Finish: the final structure pass');
  await r.tap();
  assert.equal(r.log.gum, 3, 'the next tap opens a new microphone'); assert.equal(r.b.dataset.deaf, undefined);
  assert.equal(r.recorder.state(), 'recording');
  const s = rig();
  await s.tap(); s.node().say({ rate: 16000 }); s.talk(16000);
  s.refuseNext = true; await s.zeros(2); await s.advance(1000);
  assert.equal(s.recorder.state(), 'idle');
  assert.match(s.log.notes.find(n => /isn't hearing you/.test(n.text)).text, /NotReadableError|Could not start audio source/);
});

test('a chunk whose words come back empty says so on screen, with where its recording is kept; a silent one says the microphone gave only silence', async () => {
  const r = rig({ replies: [{ status: 200, body: { text: '', seconds: 0.4, saved: '20261124T091732Z-6947f5b8' } },
    { status: 200, body: { text: '  ', seconds: 0.2, saved: '20261124T091839Z-343cf6fc' } }] });
  await r.tap(); r.node().say({ rate: 16000 });
  r.talk(48000); await r.side(); await r.advance(1000);
  assert.equal(r.log.delivers.length, 0, 'nothing to add');
  const said = r.log.notes.at(-1);
  assert.equal(said.error, true, 'on screen, never only in the log');
  assert.equal(said.text, '🎙 No speech heard in that 0:03 chunk: nothing was added. Its recording is kept on the pane server as 20261124T091732Z-6947f5b8.');
  await r.zeros(1.5); await r.side(); await r.advance(1000);
  assert.match(r.log.notes.at(-1).text, /No speech heard in that 0:01 chunk \(the microphone gave only silence\): nothing was added\. .*20261124T091839Z-343cf6fc/);
  assert.equal(r.recorder.state(), 'recording', 'and the recording goes on');
});

test('a refused microphone says how to allow it; no sound at all records nothing; a mouse acts on its click; a moving finger does nothing', async () => {
  const r = rig({ deny: 'NotAllowedError' });
  await r.tap();
  assert.equal(r.recorder.state(), 'idle');
  assert.match(r.log.notes.at(-1).text, /not allowed/);
  assert.equal(r.log.fetches.length, 0);
  const s = rig();
  await s.tap(); await s.advance(3000);
  assert.equal(s.recorder.state(), 'idle');
  assert.match(s.log.notes.find(n => /no sound/.test(n.text)).text, /nothing was recorded/);
  assert.equal(s.log.tracks[0].stopped, true);
  const m = rig();
  assert.equal(m.b.fire('pointerdown').defaultPrevented, true, 'the press never takes the draft\'s focus');
  m.b.fire('pointerup', { clientX: 60 }); await settle();
  assert.equal(m.recorder.state(), 'idle');
  m.b.fire('pointerdown', { pointerType: 'mouse' }); m.b.fire('pointerup', { pointerType: 'mouse' });
  assert.equal(m.recorder.state(), 'idle'); m.b.fire('click'); await settle();
  assert.equal(m.recorder.state(), 'recording');
});

test('the buttons by state: idle 🎙 above and ⌨ beside; recording ⏸ above (the chunk so far goes, the microphone rests) and ⏎ beside (a chunk, recording goes on); paused ▶ above (resumes) and 📤 beside (finishes and sends)', async () => {
  const r = rig();
  assert.equal(r.b.textContent, '🎙');
  assert.equal(r.pause.hidden, true, 'nothing beside the box but ⌨ until a recording is on');
  assert.equal(r.keyboard.hidden, false, 'idle: ⌨');
  await r.tap(); r.node().say({ rate: 16000 });
  assert.equal(r.b.textContent, '⏸'); assert.equal(r.pause.hidden, false); assert.equal(r.pause.textContent, '⏎');
  assert.equal(r.keyboard.hidden, true, 'recording: ⏎ alone, no ⌨');
  r.talk(16000);
  await r.side();
  assert.equal(r.recorder.state(), 'recording', '⏎ keeps recording'); assert.equal(r.log.fetches.length, 1, 'and its chunk goes');
  r.talk(16000);
  await r.tap();
  assert.equal(r.recorder.state(), 'paused');
  assert.equal(r.log.fetches.length, 2, 'the chunk so far goes at the pause, exactly once');
  assert.equal(r.node().sent.at(-1), 'pause');
  assert.equal(r.b.textContent, '▶'); assert.equal(r.pause.textContent, '📤'); assert.equal(r.pause.dataset.clock, undefined);
  assert.equal(r.pause.hidden, false); assert.equal(r.keyboard.hidden, true, 'paused: 📤 alone, no ⌨');
  assert.equal(r.log.tracks[0].stopped, false, 'the microphone stays held');
  await r.tap();
  assert.equal(r.recorder.state(), 'recording'); assert.equal(r.node().sent.at(-1), 'resume');
  r.talk(16000); r.b.fire('click'); await settle();  // a click alone (VoiceOver, a mouse) on ⏸
  assert.equal(r.recorder.state(), 'paused'); assert.equal(r.log.fetches.length, 3);
  await r.side();
  assert.notEqual(r.recorder.state(), 'recording', 'a tap on 📤 while paused finishes: it never resumes');
  await r.advance(1000);
  assert.equal(r.recorder.state(), 'idle'); assert.equal(r.pause.hidden, true); assert.equal(r.keyboard.hidden, false, '⌨ is back');
  assert.equal(r.b.textContent, '🎙');
  assert.deepEqual(r.log.delivers.map(d => d.text), ['words 1', 'words 2', 'words 3']);
  assert.deepEqual(r.log.sends.map(x => x.id), ['d1'], 'the tap on 📤 sent the draft');
  assert.equal(r.log.fetches.length, 3, 'the finish made no further chunk');
});

test('a Finish and send waiting for its last chunks is pending; cancelSend makes it a plain Finish: the chunks land and refine in order, the final pass runs, nothing is sent', async () => {
  for (const how of ['tap', 'menu']) {
    const r = rig({ deliverMs: 800 });
    await r.tap(); r.node().say({ rate: 16000 });
    r.talk(16000); await r.side();
    r.talk(16000); await r.tap();                                          // ⏸: chunk 2 goes
    if (how === 'tap') await r.side(); else { await r.sideHold(); await r.choose(r.menu.send); }
    assert.equal(r.recorder.state(), 'finishing');
    assert.deepEqual(r.log.pending, [['d1', true]], how + ': its wait is reported (m.js shows ✕ Cancel send)');
    assert.equal(r.recorder.sending(), true);
    assert.equal(r.recorder.cancelSend(), true);
    assert.deepEqual(r.log.pending.at(-1), ['d1', false]); assert.equal(r.recorder.sending(), false);
    await r.advance(4000);
    assert.equal(r.recorder.state(), 'idle');
    assert.deepEqual(r.log.delivers.map(d => d.text), ['words 1', 'words 2'], 'the chunks still coming in land, in order');
    assert.equal(r.log.sends.length, 0, how + ': nothing is sent');
    assert.deepEqual(r.log.finished, ['d1'], 'the final structure pass runs, as at a plain Finish');
    assert.equal(r.recorder.cancelSend(), false, 'nothing left to cancel');
  }
  const s = rig();
  await s.tap(); s.node().say({ rate: 16000 }); s.talk(16000); await s.stop(); await s.advance(2000);
  assert.deepEqual(s.log.sends.map(x => x.id), ['d1'], 'uncancelled, it sends');
  assert.deepEqual(s.log.pending, [['d1', true]], 'and m.js\'s own wait (the final pass) carries the pending on from there');
  assert.deepEqual(s.log.finished, [], 'Finish and send runs its final pass in m.js (sendDictated), not here');
});

test('after Finish (the hold menu: nothing sent), a new recording takes only its new chunks, and its 📤 tap sends once: nothing earlier is uploaded or refined again', async () => {
  const r = rig();
  await r.tap(); r.node().say({ rate: 16000 });
  r.talk(16000); await r.side();
  r.talk(16000); await r.finishOnly(); await r.advance(1000);
  assert.equal(r.recorder.state(), 'idle');
  assert.deepEqual(r.log.delivers.map(d => d.text), ['words 1', 'words 2']);
  assert.equal(r.log.sends.length, 0, 'the menu\'s Finish sends nothing');
  await r.tap();  // record again, on the same held microphone
  r.talk(16000); await r.stop(); await r.advance(1000);
  assert.equal(r.log.fetches.length, 3, 'one new upload: the earlier chunks are not sent again');
  assert.equal(header(r.log.fetches[2].init.body).size, 32000, 'only what the new recording heard');
  assert.deepEqual(r.log.delivers.map(d => d.text), ['words 1', 'words 2', 'words 3'], 'one new delivery (append, then Refine of that chunk alone)');
  assert.deepEqual(r.log.sends.map(x => x.id), ['d1'], 'the tap on 📤 sends once, for the new recording');
});

test('the worklet: 48 kHz stereo to 16 kHz mono PCM in quarter-second chunks, only between resume and pause, flushing at the cut', () => {
  const posted = [];
  let Processor = null;
  const ctx = vm.createContext({ sampleRate: 48000, Int16Array, Math,
    AudioWorkletProcessor: class { constructor() { this.port = { postMessage: m => posted.push(m), onmessage: null }; } },
    registerProcessor: (name, cls) => { assert.equal(name, 'opc-dictation-capture'); Processor = cls; } });
  vm.runInContext(workletSrc, ctx);
  const p = new Processor({ processorOptions: { rate: 16000 } });
  assert.equal(posted.shift().rate, 16000);
  const block = () => p.process([[new Float32Array(128).fill(0.5), new Float32Array(128).fill(-0.25)]]);
  for (let b = 0; b < 30; b++) block();
  assert.equal(posted.length, 0, 'paused until resumed: nothing is kept between recordings');
  p.port.onmessage({ data: 'resume' });
  for (let b = 0; b < 120; b++) assert.equal(block(), true);
  p.port.onmessage({ data: { type: 'flush', id: 1 } });
  assert.equal(posted.at(-1).type, 'done'); assert.equal(posted.at(-1).id, 1);
  const all = posted.slice(0, -1).flatMap(c => Array.from(c));
  assert.equal(posted[0].length, 4000);
  assert.equal(all.length, 5120);
  assert.ok(all.every(v => v === Math.round(0.125 * 0x7fff) || v === Math.floor(0.125 * 0x7fff)), 'the mono mean of both channels');
  posted.length = 0;
  p.port.onmessage({ data: 'pause' });
  for (let b = 0; b < 60; b++) block();
  p.port.onmessage({ data: { type: 'flush', id: 2 } });
  assert.equal(posted.length, 1); assert.equal(posted[0].type, 'done'); assert.equal(posted[0].id, 2); assert.equal(posted[0].length, undefined, 'nothing after a pause');
});

test('Leg 18 · a new recording starts while an older finish drains: the old turn completes on its own — sends once on its own draft — and the new one is never disturbed', async () => {
  const r = rig({ deliverMs: 300 });
  r.draft = 'a1'; await r.tap(); r.node().say({ rate: 16000 });
  r.talk(16000); await r.side(); r.talk(16000); await r.stop(); await settle();
  assert.equal(r.recorder.state(), 'finishing', 'A is finishing');
  r.draft = 'b1';                                     // ＋ moved the box to the fresh pill
  await r.tap();                                      // 🎙 starts the next recording at once
  assert.equal(r.recorder.state(), 'recording');
  assert.equal(r.recorder.state(), 'recording');
  r.talk(16000); await r.side();                      // B submits a chunk while A still transcribes
  await r.advance(2500);                              // A drains and sends — while B records on
  assert.deepEqual(r.log.sends.map(s => s.id), ['a1'], 'A sent once, by its own draft id');
  assert.deepEqual(r.log.delivers.map(d => d.id), ['a1', 'a1', 'b1'], 'A\'s chunks landed first, in order, then B\'s');
  assert.equal(r.recorder.state(), 'recording', 'B was never disturbed');
  r.talk(16000); await r.stop(); await r.advance(1500);
  assert.deepEqual(r.log.sends.map(s => s.id), ['a1', 'b1'], 'B then sent once, on its own draft');
  assert.deepEqual(r.log.finished, [], 'a sending finish hands its final pass to the Send (the gate), as before');
});

test('Leg 18 · cancelSend(id) cancels only that turn\'s finish while another recording runs; the button\'s "on the way" counts only its own subject', async () => {
  const r = rig({ deliverMs: 300 });
  r.draft = 'a1'; await r.tap(); r.node().say({ rate: 16000 });
  r.talk(16000); await r.side(); r.talk(16000); await r.stop(); await settle();
  assert.equal(r.recorder.state(), 'finishing');
  r.draft = 'b1'; await r.tap();                      // B records while A drains
  r.talk(16000);
  assert.equal(r.recorder.cancelSend('a1'), true, '✕ on A (tapped back on its pill) cancels A alone');
  assert.equal(r.recorder.cancelSend('a1'), false, 'nothing of A left to cancel');
  assert.equal(r.recorder.sending(), false);
  await r.advance(2000);
  assert.deepEqual(r.log.sends, [], 'nothing was sent');
  assert.deepEqual(r.log.finished, ['a1'], 'A\'s chunks still landed and its final pass ran');
  assert.equal(r.recorder.state(), 'recording', 'B records on, undisturbed');
  const pending = r.b.dataset.pending;                // the face counts only the recording in progress
  r.talk(16000); await r.side();                      // B queues a chunk: the count is B\'s share alone
  assert.equal(r.b.dataset.pending, '1');
  assert.ok(!pending || pending === '1', 'never A\'s draining chunks on B\'s face');
  await r.stop(); await r.advance(1500);
  assert.deepEqual(r.log.sends.map(s => s.id), ['b1']);
});

test('Leg 18 · 🎙 never records into the busy pill: a tap while its turn still finishing (its drain, or its gate wait) refuses with a word; ＋\'s fresh pill records at once', async () => {
  const r = rig({ deliverMs: 300 });
  r.draft = 'a1'; await r.tap(); r.node().say({ rate: 16000 });
  r.talk(16000); await r.side(); r.talk(16000); await r.stop(); await settle();
  assert.equal(r.recorder.state(), 'finishing');
  assert.equal(r.recorder.draining('a1'), true, 'the module reports the drain by draft id');
  assert.equal(r.recorder.draining('b1'), false);
  r.busy = id => r.recorder.draining(id);                 // as m.js wires it: its own drain, or its gate wait
  const gums=r.log.gum;
  await r.tap();                                          // 🎙 on the busy pill, no ＋ first
  assert.equal(r.recorder.state(), 'finishing', 'the busy pill stays frozen');
  assert.equal(r.log.gum, gums, 'no microphone was opened');
  assert.match(r.log.notes.at(-1).text, /This turn is still sending: tap ＋ for a fresh pill/, 'the refusal says what to do');
  r.draft = 'b1';                                         // ＋: the fresh pill
  await r.tap();
  assert.equal(r.recorder.state(), 'recording', 'the fresh pill records at once');
  await r.advance(2000);
  assert.deepEqual(r.log.sends.map(s => s.id), ['a1'], 'the old turn still sent itself, once');
  // The gate-wait phase (the recorder idle, the Send waiting on its final pass) refuses on the same pill.
  const q = rig({ deliverMs: 100 });
  q.draft = 'a1'; await q.tap(); q.node().say({ rate: 16000 });
  q.talk(16000); await q.stop(); await q.advance(600);    // its Send is away
  q.busy = id => id === 'a1';                             // m.js: draining(id) || sendGate.waitingOn(id)
  await q.tap();
  assert.notEqual(q.recorder.state(), 'recording', 'a waiting Send freezes 🎙 on that pill too');
  assert.match(q.log.notes.at(-1).text, /This turn is still sending/);
  q.busy = null;                                          // the wait is over (sent, or ✕ cancelled)
  await q.tap();
  assert.equal(q.recorder.state(), 'recording', 'once done, 🎙 works on that pill again');
});

test('Finish-and-send captures host binding at its tap and passes it through late delivery and Send unchanged',async()=>{
  const r=rig({bind:true,replies:[{status:200,body:{text:'Late final chunk.',seconds:1},delay:500}]});
  r.manager='Manager while recording';await r.tap();r.node().say({rate:16000});r.talk(16000);await r.tap();
  assert.equal(r.log.captures,undefined,'starting and pausing never capture a Send target');
  r.manager='Manager at Finish';await r.side();const captured=r.log.captures[0];
  r.manager='Manager selected later';await r.advance(1000);
  assert.equal(r.log.captures.length,1);assert.equal(captured.manager,'Manager at Finish');
  assert.equal(r.log.delivers[0].binding,captured);assert.equal(r.log.sends[0].binding,captured);
  assert.equal(r.log.sends.length,1);
});
test('a failed chunk keeps the captured finish context but still downgrades to plain Finish without Send',async()=>{
  const r=rig({bind:true,outcome:'failed',replies:[{status:200,body:{text:'A late chunk.',seconds:1},delay:500}]});
  r.manager='Manager at Finish';await r.tap();r.node().say({rate:16000});r.talk(16000);await r.stop();
  const captured=r.log.captures[0];r.manager='Another Manager';await r.advance(1000);
  assert.equal(r.log.sends.length,0);assert.equal(r.log.finishedBindings[0],captured);
  assert.ok(r.log.notes.some(note=>/nothing was sent: chunk 1.*Refine failed/.test(note.text)));
});

// Dan's report, 2026-12-03 (Manager-Session-355): ＋ while recording left the box on a new pill while every chunk kept
// landing in the old one (his trace: turn 5's draftId stayed e79ddeb0850b while the box showed bdc841747152). A live
// recording now follows the box at a chunk boundary (follow); the part said before finishes on its own draft.
test('a live recording follows the box: what was said before ＋ lands in the old draft, the rest in the box\'s; the part left takes a plain Finish; 📤 sends the box\'s draft only', async () => {
  const r = rig({ deliverMs: 100 });
  r.draft = 'a1'; await r.tap(); r.node().say({ rate: 16000 });
  r.talk(16000); await r.side();                      // ⏎: chunk 1, into a1
  r.talk(16000);                                      // said into a1, not cut yet
  r.draft = 'b1';                                     // ＋: the box moved to a fresh pill
  assert.equal(await r.recorder.follow(), 'followed');
  assert.equal(r.recorder.state(), 'recording', 'the recording goes on, in the same state');
  assert.equal(r.recorder.target(), 'b1');
  r.talk(16000); await r.side();                      // ⏎: chunk 3, said after ＋
  await r.advance(1500);
  assert.deepEqual(r.log.delivers.map(d => d.id), ['a1', 'a1', 'b1'], 'the chunk being spoken at ＋ is cut for a1; after it, b1');
  assert.deepEqual(r.log.finished, ['a1'], 'the part left behind ends in its plain Finish (the final structure pass)');
  assert.deepEqual(r.log.sends, [], 'nothing is sent from the draft left behind');
  assert.deepEqual(r.log.began, ['a1', 'b1']); assert.deepEqual(r.log.ended, ['a1'], 'a1\'s hold goes once its last chunk landed');
  assert.ok(r.log.notes.some(n => /said before you switched drafts is in the draft it was said into/.test(n.text)));
  r.talk(16000); await r.stop(); await r.advance(1500);
  assert.deepEqual(r.log.sends.map(s => s.id), ['b1'], '📤 sends the box\'s draft, once');
  assert.equal(await r.recorder.follow(), 'none', 'no live recording: nothing to follow');
});

test('paused, ＋ then ▶: the recording resumes into the box\'s draft; a second move before the cut lands follows to where the box is now', async () => {
  const r = rig({ deliverMs: 100 });
  r.draft = 'a1'; await r.tap(); r.node().say({ rate: 16000 });
  r.talk(16000); await r.tap();                       // ⏸: the chunk so far goes to a1
  assert.equal(r.recorder.state(), 'paused');
  r.draft = 'b1'; assert.equal(await r.recorder.follow(), 'followed');
  assert.equal(r.recorder.state(), 'paused', 'still paused');
  await r.tap();                                      // ▶
  r.talk(16000); await r.side(); await r.advance(1000);
  assert.deepEqual(r.log.delivers.map(d => d.id), ['a1', 'b1']);
  r.talk(16000);
  r.draft = 'c1'; const first = r.recorder.follow();   // ＋, and before its cut lands…
  r.draft = 'd1'; const second = r.recorder.follow();  // …a tap on another pill: one move, to where the box is
  assert.equal(await first, 'followed'); assert.equal(await second, 'followed');
  assert.equal(r.recorder.target(), 'd1');
  r.talk(16000); await r.side(); await r.advance(1000);
  assert.deepEqual(r.log.delivers.map(d => d.id), ['a1', 'b1', 'b1', 'd1']);
});

test('Leg 3 · a box move whose follow() never came: the recording goes to the box\'s draft at its next chunk boundary (▶, ⏎, a finish); a move follow() already heard is never overridden', async () => {
  // Dan's phone, 12-03 07:40 EST: paused in pill 1, ＋, ▶, words: they all went to pill 1 (the move never reached it).
  const r = rig({ deliverMs: 100 });
  r.draft = 'a1'; await r.tap(); r.node().say({ rate: 16000 });
  r.talk(16000); await r.tap();                       // ⏸: "testing" goes to a1
  r.draft = 'b1';                                     // ＋, and no follow() reaches the recorder
  await r.tap();                                      // ▶
  assert.equal(r.recorder.target(), 'b1', 'at ▶ the recording re-reads the box');
  r.talk(16000); await r.tap(); await r.advance(1000); // ⏸
  assert.deepEqual(r.log.delivers.map(d => d.id), ['a1', 'b1'], 'what was said after ＋ is in the box\'s draft');
  assert.deepEqual(r.log.finished, ['a1'], 'pill 1 keeps its words and takes its plain Finish');
  await r.tap(); r.talk(16000);                       // ▶, speaking
  r.draft = 'c1';                                     // the box moves mid-chunk, again with no follow()
  await r.side(); await r.advance(1000);              // ⏎
  assert.deepEqual(r.log.delivers.map(d => d.id), ['a1', 'b1', 'c1'], 'the chunk in flight goes to the box at ⏎');
  r.talk(16000); r.draft = 'd1'; await r.tap(); await r.side(); await r.advance(2500);  // a move, ⏸, 📤
  assert.deepEqual(r.log.delivers.map(d => d.id), ['a1', 'b1', 'c1', 'd1'], 'at ⏸ the chunk goes to the box');
  assert.deepEqual(r.log.sends.map(s => s.id), ['d1'], '📤 sends the pill in the box');
  // A move follow() heard and refused (a pill whose Send still waits) stays refused at the next chunk: the recording
  // keeps writing where it told Dan it writes, even after that Send is cancelled.
  const q = rig({ deliverMs: 300 });
  q.draft = 'a1'; await q.tap(); q.node().say({ rate: 16000 });
  q.talk(16000); await q.stop(); await settle();      // a1: Finish and send, its last chunk on its way
  q.busy = id => q.recorder.sendingOn(id);
  q.draft = 'b1'; await q.tap();                      // ＋'s fresh pill records
  q.draft = 'a1'; assert.equal(await q.recorder.follow(), 'busy');
  q.recorder.cancelSend('a1');                        // ✕: a1 no longer sends
  q.talk(16000); await q.tap(); await q.advance(2500); // ⏸
  assert.deepEqual(q.log.delivers.map(d => d.id), ['a1', 'b1'], 'b1\'s words stay in b1');
  // The recorder's own trace rides on each chunk to the server (kept beside the recording): ids, states, phases, no words.
  const sent = r.log.fetches.map(f => f.init.headers['X-Dictation-Trace']).filter(Boolean).map(t => JSON.parse(decodeURIComponent(t)));
  assert.equal(sent.length, r.log.fetches.length, 'every chunk carries the trace');
  assert.deepEqual(sent.map(s => s.chunkDraft), ['a1', 'b1', 'c1', 'd1']);
  assert.ok(sent[1].rows.some(row => row[4] === 'box moved without a follow; recording goes to the box' && row[5].to === 'b1'));
  assert.ok(sent.every(s => s.rows.every(row => !('text' in row[5]))) && !r.log.delivers.some(d => JSON.stringify(sent).includes(d.text)),
    'no words in the trace');
});

test('a live recording never follows onto a pill whose finish will still send; a plain finish does not freeze a pill', async () => {
  const r = rig({ deliverMs: 300 });
  r.draft = 'a1'; await r.tap(); r.node().say({ rate: 16000 });
  r.talk(16000); await r.stop(); await settle();      // a1: Finish and send, its last chunk on its way
  assert.equal(r.recorder.sendingOn('a1'), true);
  r.busy = id => r.recorder.sendingOn(id);            // as m.js wires it (or its gate wait)
  r.draft = 'b1'; await r.tap();                      // ＋'s fresh pill records at once
  r.draft = 'a1';                                     // Dan taps back on the sending pill (to ✕ its Send)
  assert.equal(await r.recorder.follow(), 'busy');
  assert.equal(r.recorder.target(), 'b1', 'the recording stays where it writes');
  r.talk(16000); await r.side(); await r.advance(2500);
  assert.deepEqual(r.log.delivers.map(d => d.id), ['a1', 'b1']);
  assert.deepEqual(r.log.sends.map(s => s.id), ['a1']);
  assert.equal(r.recorder.sendingOn('a1'), false, 'sent: no longer frozen');
  const q = rig({ deliverMs: 300 });
  q.draft = 'a1'; await q.tap(); q.node().say({ rate: 16000 });
  q.talk(16000); await q.stop(); await settle();
  assert.equal(q.recorder.sendingOn('a1'), true);
  q.recorder.cancelSend('a1');
  assert.equal(q.recorder.sendingOn('a1'), false, '✕ Cancel send: a plain finish, no longer frozen');
  q.busy = id => q.recorder.sendingOn(id);
  await q.tap();                                      // 🎙 again on a1 while its plain finish drains
  assert.equal(q.recorder.state(), 'recording', 'a plain finish never refuses the next recording');
  await q.advance(2000);
  assert.deepEqual(q.log.finished, ['a1']);
  assert.ok(!(q.log.ended || []).includes('a1'), 'a1 keeps its hold while the new recording writes there');
});
