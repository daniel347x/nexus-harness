// engine() is the shared microphone/PCM/transcription owner, with no draft or Send.
// create() below retains the existing recorder view and draft routing for callers
// not yet on the composer, including the deferred desktop main and start boxes.
// The following control description is that retained view, not the composer's machine.
//
// 🎙 Dictation through this page's own microphone (the phone's /m; m.js mounts it on #m-mic).
//
// Since 2026-11-23 Wispr Flow's iPhone keyboard records inside itself, so it hears nothing while it is hidden. Here the
// page records instead, and the keyboard can stay down the whole time: read and scroll any view while talking.
//
// One tap on the big button starts a recording. While it records, the button beside the box (options.pauseButton, ⏎)
// ends a CHUNK and keeps recording (the timer starts again): the chunk goes to the pane server (POST /api/dictation,
// dictation.py) at once, so chunks are transcribed side by side, but they reach the draft strictly in the order recorded,
// one at a time: options.deliver(text, draftId, doubted) appends it at the end of the draft the recording began on (after
// a blank line) and sends it to Refine as a highlighted passage, with the words ElevenLabs doubted in it (dictation.py
// doubted_spans; null from an older server), and the next chunk waits until that Refine is through. Since
// Leg 8 the big button pauses (⏸: the chunk so far goes the same way) and, paused, resumes (▶); it has no press and hold
// (a long press is a tap). Paused, the button beside the box is 📤: a tap is Finish and send (the last chunk goes in like
// the others, then options.send, once every chunk is in and refined), and a press and hold there opens the finish menu:
// Finish and send, Finish (nothing sent: the only stop without a Send), or Cancel (still paused). While a Finish and send
// waits for its last chunks, options.pending(id, true) lets m.js show its ✕ Cancel send, and cancelSend() makes it a plain
// Finish. Every finish that sends nothing ends in options.finished (m.js: the final structure pass, whatever the length).
// Finishing waits for every chunk still out, in order. Beside the box only one button shows, chosen by the state: ⌨
// (options.keyboardButton, hidden while a recording is on), ⏎ while recording, 📤 while paused.
//
// The microphone is opened on the first tap and HELD for the page session, each later recording reusing it (iOS
// announces each new microphone use); it is released when the page is hidden or goes away, when another text box takes
// the focus (Wispr's keyboard may want the microphone there), when its sound stops (a call), or after IDLE_MS (an hour)
// without a recording (tests/phone-no-microphone.test.cjs). Read Aloud also releases it: any current recording finishes
// without sending, its last chunk still delivered, before speech plays. The next 🎙 tap acquires a fresh stream.
// Between ordinary recordings the capture node is paused: nothing is kept.
//
// A held stream can die under it (Leg 11, 2026-11-24: after Wispr Flow's keyboard used the microphone, the page went on
// recording 218 s of exact digital zeros, transcribed as nothing, with no word to Dan). So a stream is DEAD when its track
// says so (muted: iOS gave the microphone to another app; or ended) or when DEAD_MS of EXACT zeros come in: never a low
// level, since a live microphone always carries its noise floor (Dan's real recordings: at most 45 ms of exact zeros, at
// the very start of a fresh stream, under 1 ms anywhere after; thousands of non-zero samples in every quarter second of
// his thinking time). Only a dead stream is replaced (reconnect): iOS mutes or ends a live track when the page asks for
// the microphone again (WebKit bugs 179363, 264288), so a healthy one is never re-taken. A dead one is replaced at once
// while recording (a new getUserMedia into the same capture node: the recording carries on, and Dan is told), and inside
// the next tap otherwise; dead again before any sound, or refused, the recording stops and says "🎙 isn't hearing you:
// tap 🎙 to reconnect". A chunk whose words come back empty says so (no chunk is dropped silently); its recording is kept
// on the pane server.
//
// What belongs to ONE RECORDING and what to the PAGE (Leg 18): each recording owns its draft id (captured at its start),
// its chunks' places in the queue, and its own finish — its Finish-and-send flag, its ✕ cancel (cancelSend(id)) and its
// completion, which fires when none of its chunks is on its way any more, whatever another recording does. A LIVE
// recording writes into the draft in the box: when the box moves to another draft while it records or is paused (＋, a
// pill's tap, a delete), the page calls follow(), which cuts the chunk so far for the draft it was said into and goes on
// into the box's draft in the same state; the part said before is a finished recording of its own (its last chunks land
// there in order, then its plain Finish: nothing sent). The box is re-read at every chunk boundary the recording makes
// itself as well (toBox: ▶, ⏎, ⏸, a finish), so a box move whose follow() never came (Leg 3: on Dan's phone a paused
// recording stayed on pill 1 after ＋, and every later word went there) costs at most the words in flight at that
// moment, never the next ones. The page owns the microphone (held once, paused between
// recordings), the ONE chunk queue (strictly in recorded order across recordings: an older turn's chunks always land
// before a younger one's), the transcription pump, and the big button's face, which follows the recording now in
// progress, else the most recent finish still draining. So Dan may tap ＋ and start the next turn's recording while the
// previous turn's last chunks, final structure pass and Send still run on the draft they began on.
// options.began(id)/options.ended(id) let the page hold a draft against a sweep while words are on their way into it
// (m.js: drafts.hold/unhold); ended comes only when no recording targets that draft any more. A pill whose finish still
// SENDS stays frozen: options.busyDraft(id) (m.js: such a drain, or its gate wait) makes a tap on 🎙 refuse with a word to
// say so — ＋ opens a fresh pill to record — and a live recording never follows the box onto it.
//
// The big button is the recording's sign: red (⏸) while it records, a small count of chunks still on their way, amber
// (…) while a finish waits for them, ↻ when a chunk's words did not come back (the chunk is kept and the ones after it
// wait: a tap sends it again; a long press offers to discard it). ⏎ beside it shows the time since the
// last chunk.
(function () {
  'use strict';
  const RATE = 16000;
  const SILENT_MS = 2500;           // no samples at all by then: the page's audio is not running
  const DEAD_MS = 2000;             // this long of EXACT digital zeros (every sample 0) is a dead stream, never a quiet room
  const HOLD_MS = 550;              // a press this long on 📤 beside the box (paused) opens the finish menu
  const GHOST_MS = 450;             // after a hold's lift, a menu click with no press of its own is the lift's (ignored)
  const LONG_PRESS_MS = 650;        // ↻ held this long offers to discard
  const MIN_CHUNK = 0.5;            // seconds: a shorter chunk (a tap with nothing said) is dropped
  const IDLE_MS = 60 * 60 * 1000;   // the held microphone is released after an hour without a recording (Dan, Leg 11)
  const AUDIO = { audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true } };
  // Why a stream is dead, in Dan's words on screen.
  const DEAD_WHY = { silent: 'only exact digital silence came in for ' + DEAD_MS / 1000 + ' s',
    muted: 'iOS muted it: another app, Wispr\'s keyboard perhaps, took the microphone', ended: 'its track ended',
    nosound: 'no sound came in at all', closed: 'its audio had closed' };

  // One canonical 16-bit PCM WAV around the recorded chunks (Int16Array each).
  function wav(chunks, rate) {
    const samples = chunks.reduce((n, c) => n + c.length, 0);
    const buffer = new ArrayBuffer(44 + samples * 2), view = new DataView(buffer);
    const text = (at, s) => { for (let i = 0; i < s.length; i++) view.setUint8(at + i, s.charCodeAt(i)); };
    text(0, 'RIFF'); view.setUint32(4, 36 + samples * 2, true); text(8, 'WAVE'); text(12, 'fmt ');
    view.setUint32(16, 16, true); view.setUint16(20, 1, true); view.setUint16(22, 1, true);
    view.setUint32(24, rate, true); view.setUint32(28, rate * 2, true); view.setUint16(32, 2, true); view.setUint16(34, 16, true);
    text(36, 'data'); view.setUint32(40, samples * 2, true);
    const pcm = new Int16Array(buffer, 44);
    let at = 0; for (const c of chunks) { pcm.set(c, at); at += c.length; }
    return new Uint8Array(buffer);
  }
  const clock = s => { s = Math.max(0, Math.floor(s)); return Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0'); };
  const words = text => text.split(/\s+/).filter(Boolean).length;

  const playbackOwners = new Set();
  let sharedPlayback = null;
  function prepareAllPlayback() {
    if (sharedPlayback) return sharedPlayback;
    const work = [...playbackOwners].map(prepare => prepare()).filter(Boolean);
    if (!work.length) return null;
    sharedPlayback = Promise.all(work).finally(() => { sharedPlayback = null; });
    return sharedPlayback;
  }
  // @beacon[
  //   id=opc-pane@dictationWireButton,
  //   slice_labels=opc-pane,opc-composer,
  //   kind=ast,
  //   comment=The shared recorder tap owner for legacy and composer controls. A touch or pen acts on lift within slop and consumes its one following native click even after layout retargets it; a new press expiry or keyboard activation releases that swallow. Optional hold callbacks preserve the paused Finish menu and cleanup removes every listener.,
  // ]
  function wireButton(el, act, options = {}) {
    const doc = options.document || el.ownerDocument || globalThis.document;
    const timers = options.timers || globalThis, now = options.now || (() => performance.now());
    const holdable = options.holdable || (() => false), listeners = [];
    const on = (node, type, fn, capture) => {
      node?.addEventListener?.(type, fn, capture); listeners.push(() => node?.removeEventListener?.(type, fn, capture));
    };
    let press = null, swallowUntil = 0, swallowTouch = false;
    const drop = () => { if (press) timers.clearTimeout(press.timer); press = null; };
    on(doc, 'pointerdown', () => { if (swallowTouch) { swallowUntil = 0; swallowTouch = false; } }, true);
    on(doc, 'click', event => {
      if (!swallowTouch) return;
      const late = now() < swallowUntil; swallowUntil = 0; swallowTouch = false;
      if (late && event.detail !== 0) { event.preventDefault(); event.stopImmediatePropagation(); }
    }, true);
    on(el, 'pointerdown', event => {
      event.preventDefault();
      press = { id: event.pointerId, x: event.clientX, y: event.clientY, at: now(), held: false };
      if (holdable()) press.timer = timers.setTimeout(() => {
        if (press && holdable()) { press.held = true; options.onHold?.(); }
      }, HOLD_MS);
    });
    on(el, 'pointercancel', drop);
    on(el, 'pointerup', event => {
      const p = press; drop();
      if (!p || p.id !== event.pointerId) return;
      const touch = event.pointerType === 'touch' || event.pointerType === 'pen';
      if (p.held) {
        swallowTouch = touch; swallowUntil = now() + (touch ? GHOST_MS : 1000); options.onHeldLift?.(); return;
      }
      if (event.pointerType === 'mouse' || Math.hypot(event.clientX - p.x, event.clientY - p.y) > 12) return;
      swallowTouch = touch; swallowUntil = now() + (touch ? GHOST_MS : 1000);
      act(now() - p.at >= LONG_PRESS_MS);
    });
    on(el, 'click', event => {
      if (swallowUntil && now() < swallowUntil) { swallowUntil = 0; swallowTouch = false; event.preventDefault(); return; }
      swallowUntil = 0; swallowTouch = false; act(false);
    });
    on(el, 'contextmenu', event => { event.preventDefault(); if (holdable()) options.onHold?.(); });
    return () => { drop(); for (const remove of listeners) remove(); };
  }
  // @beacon[
  //   id=opc-pane@dictationEngine,
  //   slice_labels=opc-pane,opc-composer,
  //   kind=ast,
  //   comment=The shared microphone engine only: held stream keyed worklet PCM flush boundaries WAV dead-stream replacement single-attempt transcription and server trace headers. Owns no words pills destinations work list or Send. The composer drives it directly; the deferred desktop recorder delegates to the same engine.,
  // ]
  function engine(options = {}) {
    const doc = options.document || globalThis.document, timers = options.timers || globalThis;
    const now = options.now || (() => performance.now()), say = options.notice || (() => {});
    const media = () => options.mediaDevices || globalThis.navigator?.mediaDevices;
    const Context = options.AudioContext || globalThis.AudioContext || globalThis.webkitAudioContext;
    const Worklet = options.AudioWorkletNode || globalThis.AudioWorkletNode;
    const post = options.fetch || ((...args) => fetch(...args)), listeners = [];
    let mic = null, openingMic = null, closingMic = null, recording = null, playbackHandoff = null, flushId = 0;
    const boundaries = [];
    const listenOn = (node, type, fn) => {
      node?.addEventListener?.(type, fn); listeners.push(() => node?.removeEventListener?.(type, fn));
    };
    const stopAll = stream => { for (const track of stream?.getTracks?.() || []) { try { track.stop(); } catch (_) {} } };
    // The capture is gone. Called only by the audio owner's own events (a processor error, a closed context, a
    // postMessage that threw, the microphone being closed): its port stops listening at once, so no late sample or
    // 'done' can ever reach a later chunk, and every boundary still waiting on it settles with one explicit error
    // that the boundary's own consumer says on screen.
    function captureEnded(m, cause) {
      if (!m) return;
      m.dead = m.dead || 'closed';
      try { if (m.node) { m.node.port.onmessage = null; m.node.onprocessorerror = null; } } catch (_) {}
      const waiting = boundaries.filter(b => b.mic === m);
      if (!waiting.length) return;
      const error = Object.assign(new Error('audio capture ended before flush completed'), cause ? { cause } : {});
      for (const boundary of waiting) {
        const at = boundaries.indexOf(boundary); if (at >= 0) boundaries.splice(at, 1);
        boundary.reject(error);
      }
    }
    function closeMic(m) {
      if (!m) return;
      timers.clearTimeout(m.idle);
      captureEnded(m);  // its port detaches and any flush still in flight is answered
      stopAll(m.stream);
      try { m.source?.disconnect(); m.node?.disconnect(); m.mute?.disconnect(); } catch (_) {}
      try { closingMic = Promise.resolve(m.ctx?.close?.()).catch(() => {}); } catch (_) {}
    }
    function release() {
      if (recording || !mic) return;
      if (boundaries.length) return Promise.allSettled(boundaries.map(b => b.done)).then(release);
      const m = mic; mic = null; closeMic(m);
    }
    function idleLater() {
      if (!mic || recording) return;
      timers.clearTimeout(mic.idle); mic.idle = timers.setTimeout(release, IDLE_MS);
    }
    function deadMic(m) {
      if (!m) return null;
      if (m.dead) return m.dead;
      for (const track of m.stream?.getAudioTracks?.() || []) {
        if (track.readyState === 'ended') return 'ended';
        if (track.muted === true) return 'muted';
      }
      return null;
    }
    function fault(r, why, error) {
      if (recording !== r || r.finishing) return;
      if (mic) mic.dead = mic.dead || why;
      const detail = DEAD_WHY[why] + (error ? '; ' + (error.message || error.name || error) : '');
      say(why === 'nosound' && !r.sound
        ? '🎙 isn\'t hearing you: the microphone gave no sound, so nothing was recorded. Tap 🎙 to reconnect.'
        : '🎙 isn\'t hearing you (' + detail + '): recording stopped. Tap 🎙 to reconnect; what it heard before goes in as usual.', true);
      options.onStop?.('deaf');
    }
    function listen(r) {
      r.heard = false; timers.clearTimeout(r.silent);
      r.silent = timers.setTimeout(() => { if (recording === r && !r.paused && !r.heard) fault(r, 'nosound'); }, SILENT_MS);
    }
    function watchTracks(m) {
      for (const track of m.stream?.getAudioTracks?.() || []) {
        const current = () => mic === m && (m.stream?.getAudioTracks?.() || []).includes(track);
        track.addEventListener?.('mute', () => {
          if (!current() || recording?.reconnecting) return;
          m.dead = 'muted'; if (recording && !recording.paused) void reconnect(recording, 'muted');
        });
        track.addEventListener?.('unmute', () => { if (current() && m.dead === 'muted') m.dead = null; });
        track.addEventListener?.('ended', () => {
          if (!current() || recording?.reconnecting) return;
          m.dead = 'ended'; if (recording && !recording.paused) void reconnect(recording, 'ended'); else if (!recording) release();
        });
      }
    }
    async function reconnect(r, why) {
      const m = mic;
      if (!m || recording !== r || r.reconnecting || r.finishing) return;
      if (r.reconnected) return fault(r, why);
      r.reconnecting = true; let stream = null;
      try {
        if (!media()?.getUserMedia) throw new Error('this browser gives the page no microphone');
        globalThis.opcReadAloud?.applyAudioRoute?.(true);
        stream = await media().getUserMedia(AUDIO);
        if (recording !== r || mic !== m || r.finishing) { stopAll(stream); return; }
        const source = m.ctx.createMediaStreamSource(stream);
        try { m.source?.disconnect(); } catch (_) {}
        stopAll(m.stream); m.stream = stream; m.source = source; m.dead = null;
        source.connect(m.node); watchTracks(m);
        r.reconnected = true; r.zeros = 0; listen(r);
        say('🎙 The microphone had gone silent (' + DEAD_WHY[why] + '); it is reconnected and recording. Say again anything from the last few seconds.', true);
      } catch (error) {
        if (stream && m.stream !== stream) stopAll(stream);
        if (recording === r) fault(r, why, error);
      } finally { r.reconnecting = false; }
    }
    function packet(r, rate) {
      const chunks = r.chunks, samples = r.samples, live = r.live;
      r.chunks = []; r.samples = 0; r.live = 0;
      if (samples / rate < MIN_CHUNK) return null;
      return { body: wav(chunks, rate), seconds: samples / rate, silent: live < samples / 1000 };
    }
    function settleBoundary(boundary, value) {
      const at = boundaries.indexOf(boundary); if (at < 0) return;
      boundaries.splice(at, 1);
      boundary.resolve(value);
    }
    // PCM lands on the flush boundary now open for THIS microphone, else on the recording capturing now; a 'done'
    // completes the head boundary only when it names that same flush, so a newer chunk is never settled out of order.
    function heard(m, data) {
      if (data && typeof data === 'object' && !(data instanceof Int16Array) && 'rate' in data) { m.rate = data.rate; return; }
      if (data && typeof data === 'object' && data.type === 'done') {
        const head = boundaries[0];
        if (head && head.mic === m && head.id === data.id) settleBoundary(head, packet(head.recording, head.rate));
        return;
      }
      const head = boundaries[0];
      const r = head && head.mic === m ? head.recording : recording;
      if (!r || mic !== m || !(data instanceof Int16Array) || !data.length) return;
      r.chunks.push(data); r.samples += data.length; r.heard = true;
      let live = 0, last = -1;
      for (let i = 0; i < data.length; i++) if (data[i] !== 0) { live++; last = i; }
      r.live += live;
      if (last >= 0) { r.zeros = data.length - 1 - last; r.sound = true; r.reconnected = false; }
      else r.zeros += data.length;
      if (recording === r && !r.paused && r.zeros >= DEAD_MS / 1000 * m.rate) { m.dead = 'silent'; void reconnect(r, 'silent'); }
      if (!boundaries.length && r.samples >= (options.maxSeconds || 1200) * m.rate) options.onCut?.();
    }
    async function start() {
      const r = { chunks: [], samples: 0, live: 0, zeros: 0, sound: false, heard: false, reconnected: false, paused: false };
      recording = r;
      let m = mic;
      try {
        if (!media()?.getUserMedia || !Context || !Worklet) throw new Error('this browser gives the page no microphone recorder');
        globalThis.opcReadAloud?.close?.(); globalThis.opcReadAloud?.applyAudioRoute?.(true);
        const retook = m && (deadMic(m) || (m.ctx.state === 'closed' ? 'closed' : null));
        if (retook) { mic = null; closeMic(m); m = null; }
        if (m) { timers.clearTimeout(m.idle); m.ctx.resume?.()?.catch?.(() => {}); }
        else {
          m = openingMic = { ctx: new Context(), rate: RATE };
          const resumed = m.ctx.resume?.();
          const others = [...playbackOwners].filter(prepare => prepare !== preparePlayback).map(prepare => prepare()).filter(Boolean);
          if (others.length) await Promise.all(others);
          m.stream = await media().getUserMedia(AUDIO);
          if (recording !== r) { closeMic(m); globalThis.opcReadAloud?.applyAudioRoute?.(); return; }
          const companionCommit = typeof document !== 'undefined' ? document.querySelector?.('meta[name="opc-companion-commit"]')?.content?.trim() : '';
          const defaultWorkletUrl = /^[0-9a-f]{40}$/.test(companionCommit || '') ? `/src/companion/${companionCommit}/dictation-worklet.js` : '/dictation-worklet.js';
          await resumed; await m.ctx.audioWorklet.addModule(options.workletUrl || defaultWorkletUrl);
          m.source = m.ctx.createMediaStreamSource(m.stream);
          m.node = new Worklet(m.ctx, 'opc-dictation-capture', { numberOfInputs: 1, numberOfOutputs: 1, outputChannelCount: [1], processorOptions: { rate: RATE } });
          m.mute = m.ctx.createGain(); m.mute.gain.value = 0;
          m.node.port.onmessage = event => heard(m, event.data);
          m.node.onprocessorerror = () => captureEnded(m);
          m.source.connect(m.node); m.node.connect(m.mute); m.mute.connect(m.ctx.destination);
          watchTracks(m);
          m.ctx.onstatechange = () => {
            if (mic !== m) return;
            if (m.ctx.state === 'closed') captureEnded(m);
            if (recording && !recording.paused && m.ctx.state !== 'running' && m.ctx.state !== 'suspended') options.onStop?.('interrupted');
          };
          if (recording !== r) { closeMic(m); return; }
          mic = m;
        }
        if (recording !== r) return;
        r.awake = options.awake?.();
        if (!r.paused) { m.node.port.postMessage('resume'); listen(r); }
      } catch (error) {
        if (m && m !== mic) closeMic(m);
        if (recording !== r) return;
        recording = null; throw error;
      } finally { if (openingMic === m) openingMic = null; }
    }
    function cut() {
      const r = recording, m = mic;
      if (!r || !m) return Promise.resolve(null);
      const boundary = { id: ++flushId, mic: m, recording: r, rate: m.rate };
      boundary.done = new Promise((resolve, reject) => { boundary.resolve = resolve; boundary.reject = reject; });
      boundaries.push(boundary);
      try { m.node.port.postMessage({ type: 'flush', id: boundary.id }); }
      catch (error) { captureEnded(m, error); }
      return boundary.done;
    }
    function pause() {
      const r = recording; if (!r) return;
      r.paused = true; timers.clearTimeout(r.silent);
      try { mic?.node.port.postMessage('pause'); } catch (_) {}
    }
    function resume() {
      const r = recording; if (!r) return;
      globalThis.opcReadAloud?.close?.(); globalThis.opcReadAloud?.applyAudioRoute?.(true);
      r.paused = false; r.zeros = 0; r.reconnected = false;
      try { mic?.node.port.postMessage('resume'); } catch (_) {}
      listen(r); const why = deadMic(mic); if (why) void reconnect(r, why);
    }
    function stop() {
      const r = recording; recording = null;
      if (r) { r.finishing = true; timers.clearTimeout(r.silent); try { r.awake?.(); } catch (_) {} }
      try { mic?.node.port.postMessage('pause'); } catch (_) {}
      idleLater();
    }
    // One attempt per chunk: a fault is the chunk's own, said on screen, and Dan sends it again with ↻.
    async function transcribe(body, { trace } = {}) {
      let response;
      try { response = await post('/api/dictation', { method: 'POST', headers: { 'Content-Type': 'audio/wav',
        ...(trace ? { 'X-Dictation-Trace': trace } : {}) }, body: body.body }); }
      catch (error) { throw new Error('could not reach the pane server (' + (error?.message || 'network') + ')'); }
      const reply = await response.json().catch(() => null);
      if (!response.ok) throw new Error(response.status === 404 ? 'the pane server needs restarting once for 🎙 (its route is new)'
        : reply?.error || 'the pane server answered ' + response.status);
      return { ...reply, text: String(reply?.text || '').trim(), doubted: Array.isArray(reply?.doubted) ? reply.doubted : null };
    }
    function preparePlayback() {
      if (playbackHandoff) return playbackHandoff;
      if (!mic && !recording && !openingMic) return null;
      playbackHandoff = (async () => {
        await options.beforePlayback?.();
        stop(); await release(); if (openingMic) closeMic(openingMic); await closingMic;
      })().finally(() => { playbackHandoff = null; });
      return playbackHandoff;
    }
    playbackOwners.add(preparePlayback);
    const away = () => {
      if (recording) Promise.resolve(options.onStop?.('hidden')).then(release);
      else release();
    };
    listenOn(doc, 'visibilitychange', () => { if (doc.hidden) away(); });
    listenOn(doc?.defaultView || globalThis, 'pagehide', away);
    listenOn(doc, 'focusin', e => {
      if (!recording && mic && /^(TEXTAREA|INPUT)$/.test(e.target?.tagName || '') && !options.ownBox?.(e.target)) release();
    });
    return { start, cut, pause, resume, stop, transcribe, release, preparePlayback,
      hasAudio: () => !!recording && !recording.paused && !!mic,
      hasMic: () => !!mic || !!openingMic,
      dead: () => deadMic(mic),
      async destroy() {
        await preparePlayback(); playbackOwners.delete(preparePlayback);
        for (const remove of listeners) remove();
      } };
  }
  // @beacon[
  //   id=opc-pane@opcDictation.create,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Legacy recorder view and ordered delivery retained for the deferred desktop callers. Delegates held microphone worklet PCM health WAV and transcription IO to the shared engine. Existing per-draft finishes follow semantics trace controls and the shared touch-click correction remain until those callers migrate; the composer never calls this draft owner.,
  // ]
  function create(options) {
    const doc = options.document || globalThis.document;
    const button = options.button, say = options.notice || (() => {});
    const deliver = options.deliver || (async () => 'appended'), sendDraft = options.send || null, menu = options.menu || null;
    const pauser = options.pauseButton || null, keyboard = options.keyboardButton || null;
    const draftId = options.draftId || (() => null), ownBox = options.ownBox || (() => false);
    const timers = options.timers || globalThis, now = options.now || (() => performance.now());
    let state = 'idle', rec = null, seq = 0, pumping = false, turn = 0;
    const diagnostics = [];
    let traceSeq = 0, tracedTo = 0;  // rows numbered as written; the last one already sent to the server with a chunk
    // Passive evidence only: no text/audio/key capture, storage, IO, timers or effect on dispatch.
    function trace(r, phase, detail = {}) {
      try {
        diagnostics.push({ at: new Date().toISOString(), turn: r?.turn ?? null, draftId: r?.id ?? null,
          managerId: options.targetId?.() ?? null, managerLifecycle: options.targetLifecycle?.() ?? null,
          boxDraftId: draftId(), phase, ...detail });
        Object.defineProperty(diagnostics.at(-1), 'n', { value: ++traceSeq });  // not copied into the Finish trace
        if (diagnostics.length > 200) diagnostics.shift();
      } catch (_) { /* Diagnostics never stop a recording or Send. */ }
    }
    // Leg 3 (12-03): the recorder's own trace rides on each chunk to the pane server, which keeps it beside that recording
    // (dictation.py pageTrace), so where a chunk went, and why, is never asked of Dan. Ids, states and phases only, no
    // words or audio: this moment's snapshot and the rows written since the last chunk's (at most 24), under 15 KB.
    function traceHeader(item) {
      try {
        const fresh = diagnostics.filter(row => row.n > tracedTo).slice(-24);
        if (fresh.length) tracedTo = fresh.at(-1).n;
        const skip = new Set(['at', 'turn', 'draftId', 'boxDraftId', 'phase', 'managerId', 'managerLifecycle']);
        const rows = fresh.map(row => [row.at.slice(11, 23), row.turn, row.draftId, row.boxDraftId, row.phase,
          Object.fromEntries(Object.entries(row).filter(([key]) => !skip.has(key)))]);
        const snap = { v: 1, chunk: item.seq, chunkDraft: item.id, tries: item.tries, state, box: draftId(),
          rec: rec ? { id: rec.id, seen: rec.seen, turn: rec.turn } : null, manager: options.targetId?.() ?? null,
          queue: queue.slice(0, 12).map(i => [i.seq, i.id, i.state]),
          records: [...records].slice(-8).map(x => [x.id, x.turn, x === rec ? 'live' : x.sends ? 'sending' : 'draining']), rows };
        let text = encodeURIComponent(JSON.stringify(snap));
        while (text.length > 15000 && snap.rows.length) { snap.rows.shift(); text = encodeURIComponent(JSON.stringify(snap)); }
        return text.length > 15000 ? null : text;
      } catch (_) { return null; }  // never stops a chunk
    }
    const finishes = [];  // each finished recording's drain: {send, recording}, completed on its own (Leg 18)
    let deafened = false;  // the last recording stopped deaf: the big button says so until the next tap (the status line moves on)
    let liftedAt = -Infinity, menuPressed = false;  // the hold's lift, and a press of the menu's own since it opened
    const queue = [];  // chunks in recorded order: {seq, id, recording, body, seconds, state sending|ready|failed|delivering, text, tries}
    const records = new Set(), listeners = [];
    const finishLabel = options.finishLabel || 'Finish and send';
    const listenOn = (node, type, fn, capture) => { node?.addEventListener?.(type, fn, capture); listeners.push(() => node?.removeEventListener?.(type, fn, capture)); };
    const settled = () => Promise.all([...records].map(r => r.done));
    const capture = engine({ ...options,
      onStop: why => { if (why === 'deaf') deafened = true; return finish(false, why); },
      onCut: () => void cut(),
      beforePlayback: () => rec ? finish(false, 'playback') : null,
    });

    function paint() {
      button.dataset.state = state;
      // The face's "on the way" count is its own subject's share of the queue: the recording now in progress, else the
      // most recent finish still draining. Another recording's chunks are not this face's business.
      const subject = rec || finishes.at(-1)?.recording || null;
      const waiting = subject ? queue.filter(item => item.recording === subject).length : 0;
      if (waiting) button.dataset.pending = String(waiting); else delete button.dataset.pending;
      const seconds = rec ? (now() - rec.started) / 1000 : 0, out = waiting ? ' · ' + waiting + ' on the way' : '';
      if (deafened && state === 'idle') button.dataset.deaf = 'true'; else delete button.dataset.deaf;
      const [face, label] = {
        idle: ['🎙', deafened ? '🎙 isn\'t hearing you: tap to reconnect (a new microphone)' : 'Record with ElevenLabs using this page\'s microphone. Wispr\'s keyboard is separate. The chunk button appears once recording starts.'],
        starting: ['🎙', 'Opening the microphone…'],
        recording: ['⏸', 'Recording ' + clock(seconds) + out + ': tap to pause (the chunk so far goes now); ⏎ beside the box sends this chunk and keeps recording'],
        paused: ['▶', 'Paused' + out + ': tap to resume recording; the button beside the box ' +
          (sendDraft ? 'finishes with ' + finishLabel : 'finishes and structures the draft without sending') + ' (press and hold for the finish menu)'],
        finishing: ['…', 'Finishing: the last chunks are coming in' + out + (finishes.find(f => f.recording === subject)?.send ? ', then Send' : '') + '. Tap to start the next turn\'s recording meanwhile'],
        failed: ['↻', 'A chunk\'s words did not come back; it is kept: tap to try again, press and hold to discard it'],
      }[state];
      button.textContent = face + (state === 'idle' && button.dataset.idleLabel ? ' ' + button.dataset.idleLabel : '');
      button.title = label; button.setAttribute('aria-label', label);
      button.setAttribute('aria-pressed', String(state === 'recording'));
      // Beside the box, one button by the state: ⌨ unless a recording is on; ⏎ while recording (its face also shows the time
      // since the last chunk); 📤 while paused.
      const live = state === 'recording' || state === 'paused';
      if (keyboard) keyboard.hidden = live;
      if (pauser) {
        pauser.hidden = !live;
        const word = state === 'paused'
          ? (sendDraft ? finishLabel + ': the last chunk goes in, then the whole draft is structured before the action; press and hold for ' + finishLabel + ' · Finish · Cancel' : 'Finish: the last chunk goes in, then the whole draft is structured; nothing is sent')
          : 'Send this chunk (' + clock(seconds) + ') and keep recording';
        pauser.textContent = state === 'paused' ? (sendDraft ? '📤' : '■') : '⏎'; pauser.title = word; pauser.setAttribute('aria-label', word);
        pauser.dataset.state = state === 'paused' ? 'paused' : 'recording';
        if (state === 'recording') pauser.dataset.clock = clock(seconds); else delete pauser.dataset.clock;
      }
    }
    // Pause (the big button while recording): the chunk so far goes exactly as ⏎ sends it; the held microphone rests until resume.
    async function pause() {
      const r = rec; if (!r || state !== 'recording') return;
      toBox(r, 'pause');
      await cut();
      if (rec !== r || state !== 'recording') return;
      capture.pause();
      timers.clearInterval(r.ticker); timers.clearTimeout(r.silent); r.heard = true;
      state = 'paused'; paint();
    }
    // Resume (▶): a stream that died while paused (its track muted or ended: Wispr's keyboard used the microphone) is
    // replaced at once, inside this tap; a healthy one simply goes on.
    function resume() {
      const r = rec; if (!r || state !== 'paused') return;
      toBox(r, 'resume');  // paused, nothing is in flight: every word from here on belongs to the pill in the box
      capture.resume();
      r.started = now(); r.zeros = 0; r.reconnected = false; state = 'recording'; paint();
      r.ticker = timers.setInterval(paint, 500);
    }

    // ---- The held microphone
    function releaseMic() { capture.release(); }
    // @beacon[
    //   id=opc-pane@dictationPreparePlayback,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=The deferred recorder's Read Aloud handoff delegates to the shared microphone engine. Its beforePlayback hook finishes without Send before that engine releases the stream and context; text and finish drains stay with their original drafts.,
    // ]
    function preparePlayback() {
      return capture.preparePlayback();
    }

    async function start() {
      // The busy pill stays frozen (Leg 18): a recording never begins on a draft whose turn is still finishing — its
      // own drain (a finish, send or plain) or its gate wait. ＋ opens a fresh pill to record at once.
      const target = draftId();
      if (options.busyDraft?.(target)) {
        say(options.busyMessage || '🎙 This turn is still sending: tap ＋ for a fresh pill (✕ cancels the send).', false);
        return;
      }
      deafened = false; state = 'starting'; paint();
      // seen: the box the recorder last heard of (its start, follow, a split); toBox acts only on a box it never heard of.
      const r = { id: target, seen: target, turn: ++turn, started: now(), outcomes: [] };
      r.done = new Promise(done => { r.resolve = done; }); records.add(r);
      rec = r;
      trace(r, 'recording started');
      try { options.began?.(r.id); } catch (_) {}  // m.js: the draft this recording targets is not empty for a sweep
      const retook = capture.dead();
      try {
        await capture.start();
        if (rec !== r) return;
        r.started = now(); state = 'recording'; paint();
        r.ticker = timers.setInterval(paint, 500);
        say((retook ? '🎙 A new microphone stream (the held one was dead: ' + DEAD_WHY[retook] + '). ' : '🎙 ') +
          'Recording: ⏎ beside the box sends each chunk and keeps recording; ⏸ above pauses, then the button beside the box ' +
          (sendDraft ? 'runs ' + finishLabel : 'finishes and structures the draft without sending') + '.', false);
      } catch (error) {
        if (rec !== r) return;  // cancelled meanwhile
        rec = null; state = 'idle'; paint();
        records.delete(r); r.resolve();
        release(r);
        const name = error?.name || '';
        say(name === 'NotAllowedError' || name === 'SecurityError'
          ? '🎙 The microphone was not allowed. Allow it for this site in Chrome, then tap 🎙 again.'
          : name === 'NotFoundError' ? '🎙 No microphone was found.'
          : '🎙 Could not start recording: ' + (error?.message || name || 'unknown error'), true);
      }
    }

    // One chunk: everything heard since the last cut (or the start), up to the worklet's flush, where the next chunk
    // begins with no gap. The timer starts again at the tap.
    function cut() {
      const r = rec;
      if (!r) return;
      if (r.cutting) return r.cutting;
      r.started = now(); paint();
      r.cutting = (async () => {
        let packet;
        try { packet = await capture.cut(); }
        catch (error) { say('🎙 ' + (error?.message || error) + '.', true); return; }
        if (!packet) return;
        const item = { seq: ++seq, id: r.id, recording: r, ...packet, state: 'sending', tries: 0 };
        queue.push(item); paint();
        void transcribe(item);
      })().finally(() => { r.cutting = null; });
      return r.cutting;
    }

    async function transcribe(item) {
      item.state = 'sending'; item.sentAt = now(); paint();
      try {
        const traced = traceHeader(item);
        const reply = await capture.transcribe(item, { trace: traced });
        item.text = String(reply?.text || '').trim(); item.state = 'ready'; item.saved = reply?.saved || null;
        trace(item.recording, 'chunk transcribed', { chunk: item.seq, words: words(item.text) });
        item.doubted = Array.isArray(reply?.doubted) ? reply.doubted : null;  // the words ElevenLabs doubted, for Refine
        item.timing = { back: (now() - item.sentAt) / 1000, provider: reply?.seconds };
        paint(); void pump();
      } catch (error) {
        item.tries++;
        item.state = 'failed'; item.error = error.message; paint();
        say('🎙 Chunk ' + item.seq + '\'s words did not come back: ' + error.message + '. It is kept, and the chunks after it wait: ' +
          (rec ? 'finish, then ' : '') + 'tap ↻ to send it again.', true);
        settle();
      }
    }

    // Strictly in recorded order, one at a time: the next chunk reaches the draft only once deliver (its append and its
    // Refine) is through for the one before it, whatever order their words came back in.
    async function pump() {
      if (pumping) return;
      pumping = true;
      try {
        while (queue.length && queue[0].state === 'ready') {
          const item = queue[0]; item.state = 'delivering'; paint();
          trace(item.recording, 'chunk Refine entered', { chunk: item.seq });
          let outcome = 'empty';
          if (item.text) {
            try { outcome = await deliver(item.text, item.id, item.doubted, item.recording.sendContext); }
            catch (error) { outcome = 'failed'; say('🎙 Chunk ' + item.seq + ': ' + (error?.message || error), true); }
            const doubted = item.doubted?.length ? ', ' + item.doubted.length + ' doubted' : '';
            say('🎙 Chunk ' + item.seq + ': ' + words(item.text) + ' words' + doubted + ' (' + clock(item.seconds) + ' of audio, back in ' +
              item.timing.back.toFixed(1) + ' s of which ElevenLabs ' + (item.timing.provider ?? '?') + ' s; Refine ' + outcome + ').', false);
          } else {
            // Never dropped silently: an empty answer says so, and the recording stays on the pane server.
            say('🎙 No speech heard in that ' + clock(item.seconds) + ' chunk' + (item.silent ? ' (the microphone gave only silence)' : '') +
              ': nothing was added. Its recording is kept on the pane server' + (item.saved ? ' as ' + item.saved : '') + '.', true);
          }
          item.recording.outcomes.push(outcome);
          trace(item.recording, 'chunk Refine returned', { chunk: item.seq, outcome });
          queue.shift(); paint();
        }
      } finally { pumping = false; }
      settle();
    }

    // Not recording: the button follows the queue; every finished recording completes its own drain, whatever another
    // recording does. Every finish that sends nothing (Finish, a cancelled send, a Finish and send stopped below, an
    // automatic stop) ends in options.finished: m.js's final structure pass, so the draft is structured once at the end
    // whatever happened.
    function settle() {
      drain();
      if (rec) { paint(); return; }
      if (queue.some(item => item.state === 'failed')) { state = 'failed'; paint(); return; }
      if (finishes.some(f => queue.some(item => item.recording === f.recording))) { state = 'finishing'; paint(); return; }
      state = 'idle'; paint();
    }
    // Each finish completes when none of ITS recording's chunks is on its way any more (a failed one waits for its ↻
    // retry): the send (or the plain finish's options.finished) then runs on its own draft, even while a younger
    // recording is in progress.
    function drain() {
      for (const f of [...finishes]) {
        const mine = queue.filter(item => item.recording === f.recording);
        if (mine.some(item => item.state === 'failed')) continue;
        if (mine.length) continue;
        finishes.splice(finishes.indexOf(f), 1);
        complete(f);
      }
    }
    function complete(f) {
      trace(f.recording, 'chunks drained', { sendRequested: !!f.send, outcomes: [...f.recording.outcomes] });
      release(f.recording);  // m.js: its pill may be empty again for a sweep, unless another recording still writes there
      const id = f.recording.id, outcomes = f.recording.outcomes, bad = outcomes.findIndex(o => o !== 'applied' && o !== 'empty');
      const unsent = (text, error, stopped) => {
        trace(f.recording, 'plain Finish entered', { sendStopped: !!stopped });
        if (text) say(text, error);
        if (stopped) try { options.pending?.(id, false); } catch (_) {}  // a Finish and send that will not send
        return Promise.resolve().then(() => options.finished?.(id,f.recording.sendContext));  // final structure, nothing sent
      };
      const done = () => { records.delete(f.recording); f.recording.resolve(); };
      if (!f.send || !outcomes.some(o => o !== 'empty') || bad >= 0) {
        f.recording.sends = false;  // its pill is no longer frozen for 🎙 (sendingOn)
        const work = !f.send ? unsent(f.recording.followed ? '🎙 Every chunk said before you switched drafts is in the draft it was said into; the recording goes on in the box.'
            : outcomes.length ? '🎙 Finished: every chunk is in the draft.' : '', false, false)
          : !outcomes.some(o => o !== 'empty') ? unsent('🎙 Finished; nothing was sent: no chunk had words.', false, true)
          : unsent('🎙 Finished; nothing was sent: chunk ' + (bad + 1) + '\'s Refine ' + outcomes[bad] + '. Check the draft, then tap Send.', true, true);
        void work.catch(error => say('🎙 Finish failed: ' + (error?.message || error) + '. Your words are kept.', true)).finally(done);
        return;
      }
      // The chunks-phase pending carries on into the Send's own wait (the final pass) without a gap: its ✕ never
      // flickers and its guard never restarts. A press that finds this finish already spent is taken by that wait
      // (the gate's cancel falls through when cancelSend reports false).
      void Promise.resolve().then(() => {
        trace(f.recording, 'automatic Send entered');
        return sendDraft?.(id,f.recording.sendContext);
      }).then(result => {
        trace(f.recording, 'automatic Send returned', { outcome: result === 'cancelled' ? 'structure wait cancelled' :
          result?.reason ? 'Send stopped' : 'returned to receipt owner', reasonAvailable: !!result?.reason });
      }).catch(error => {
        trace(f.recording, 'automatic Send threw');
        say('🎙 Finished, but Send failed: ' + (error?.message || error), true);
        try { options.pending?.(id, false); } catch (_) {}
      }).finally(done);
    }

    function finish(send, why) {
      const r = rec;
      if (!r) return;
      if (r.finishing) return r.finishPromise;
      toBox(r, 'finish');  // the last chunk, and a Finish and send, belong to the pill in the box
      if (send) r.sendContext=options.captureSend?.(r.id); // synchronous in 📤, before the last chunks or any selection change
      trace(r, 'finish requested', { sendRequested: !!send, reason: why || 'unspecified' });
      r.finishing = true; r.sends = !!send; setMenu(false);
      r.finishPromise = (async () => {
        await cut();  // the last chunk, as the others; an in-flight ⏎ flush is shared, not bypassed
        if (rec === r) rec = null;
        timers.clearInterval(r.ticker); timers.clearTimeout(r.silent);
        capture.stop();
        finishes.push({ send, recording: r });
        if (send) try { options.pending?.(r.id, true); } catch (_) {}  // m.js: ✕ Cancel send while the last chunks come in
        const reason = { hidden: ' (the page went to the background)', ended: ' (the microphone stopped)',
          interrupted: ' (the audio was interrupted)', playback: ' (Read Aloud is taking the speaker)' }[why];
        if (reason) say('🎙 Recording finished' + reason + '; its last chunk is on its way.', false);
        if (why === 'ended' || why === 'deaf') releaseMic();  // deaf: the next tap opens a new microphone inside that tap
        settle();
      })();
      return r.finishPromise;
    }

    // ✕ Cancel send (m.js) while a Finish and send waits for its last chunks: it becomes a plain Finish, for THAT
    // recording's drain alone (its draft id; without one, the oldest waiting finish). The chunks still on their way land
    // and refine in order, the final structure pass runs (settle → options.finished), and nothing is sent.
    function cancelSend(id = null) {
      const f = id == null ? finishes.find(x => x.send) : finishes.find(x => x.send && x.recording.id === id);
      if (!f) return false;
      f.send = false; f.recording.sends = false; paint();
      trace(f.recording, 'automatic Send cancelled');
      say('🎙 Send cancelled: nothing will be sent; the chunks still coming in land as usual.', false);
      try { options.pending?.(f.recording.id, false); } catch (_) {}
      return true;
    }

    // A draft's hold against a sweep (m.js drafts.unhold) goes only when no recording, live or draining, writes there any more.
    function release(r) {
      if ([...records].some(x => x !== r && x.id === r.id)) return;
      try { options.ended?.(r.id); } catch (_) {}
    }
    // @beacon[
    //   id=opc-pane@dictationFollow,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=The box moved to another draft while a recording is live (m.js showActiveDraft: ＋, a pill's tap, a delete, Restore, a sent draft): the chunk being spoken is cut for the draft it was said into, then the same recording goes on into the box's draft in the same state (recording or paused). The part said before becomes a finished recording of its own: its chunks still on their way land there in order, then its plain Finish; nothing is sent. Never onto a draft whose finish still sends (busyDraft): the recording then stays where it is and answers busy. Resolves followed, same, busy or none.,
    // ]
    function follow() {
      const r = rec;
      if (!r || r.finishing) return Promise.resolve('none');
      if (r.following) return r.following;
      const next = draftId();
      if (next == null || next === r.id) return Promise.resolve('same');
      r.seen = next;  // the recorder has heard of this box: what follow decides here, toBox never overrides
      if (options.busyDraft?.(next)) { trace(r, 'box on a sending draft; recording stays'); return Promise.resolve('busy'); }
      r.following = (async () => {
        // What was said before the switch lands where it was said: one cut at the switch (a ⏎ cut already on its way is
        // shared). Paused, the pause already cut it.
        if (state === 'recording') await cut();
        if (rec !== r || r.finishing) return 'none';  // its own finish (or a stop) took it meanwhile
        const target = draftId();                      // the box may have moved on again meanwhile: where it is now
        if (target != null) r.seen = target;
        if (target == null || target === r.id) return 'same';
        if (options.busyDraft?.(target)) { trace(r, 'box on a sending draft; recording stays'); return 'busy'; }
        split(r, target);
        return 'followed';
      })().finally(() => { r.following = null; });
      return r.following;
    }
    // @beacon[
    //   id=opc-pane@dictationToBox,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=The one rule for where a live recording writes, checked at every chunk boundary the recording makes itself (▶ resume, ⏎, ⏸, a finish): the draft in the box. If the box moved and the recorder never heard of it (no follow() came; Leg 3: on Dan's phone a paused recording stayed on pill 1 after ＋ and every later word went there, out of view), the recording moves to the box's draft here (split), so a lost box event costs at most the words in flight at that moment. A move follow() already heard and refused (a pill whose Send still waits) stays refused. Never onto a draft whose finish still sends (busyDraft), and never while its own cut or follow is under way (they settle the move).,
    // ]
    function toBox(r, where) {
      if (!r || rec !== r || r.finishing || r.cutting || r.following) return false;
      const target = draftId();
      if (target == null || target === r.id || target === r.seen) return false;  // where it writes, or a box follow() decided on
      r.seen = target;
      if (options.busyDraft?.(target)) { trace(r, 'box on a sending draft; recording stays', { at: where }); return false; }
      trace(r, 'box moved without a follow; recording goes to the box', { at: where, to: target });
      split(r, target);
      return true;
    }
    // The recording so far becomes a finished part on its own draft (Leg 18's per-recording drain); the recording itself
    // goes on into `target`, with its microphone, state, timers and face unchanged.
    function split(r, target) {
      const part = { id: r.id, turn: r.turn, outcomes: r.outcomes, followed: true };
      const mine = queue.filter(item => item.recording === r);
      trace(r, 'recording follows the box', { to: target });
      r.id = target; r.seen = target; r.outcomes = []; r.turn = ++turn;
      try { options.began?.(target); } catch (_) {}
      trace(r, 'recording continues');
      if (mine.length || part.outcomes.length) {
        part.done = new Promise(done => { part.resolve = done; }); records.add(part);
        for (const item of mine) item.recording = part;
        finishes.push({ send: false, recording: part });
      } else release(part);  // nothing of it on its way or landed: its draft may be swept now
      settle();
    }

    function setMenu(open) {
      if (!menu?.root) return;
      if (open && menu.root.hidden) menuPressed = false;
      menu.root.hidden = !open; (pauser || button).setAttribute('aria-expanded', String(!!open));
    }
    // The big button above the box: start · pause (the chunk so far goes) · resume. While an older turn's finish still
    // drains ('…'), a tap starts the NEXT turn's recording at once (＋ may have opened a fresh pill): the old finish
    // completes on its own (drain). A long press is a tap there, except on ↻ (discard); it opens no menu.
    function actTop(long) {
      if (state === 'idle' || state === 'finishing') return void start();
      if (state === 'recording') return void pause();
      if (state === 'paused') return resume();
      if (state === 'starting') { const r = rec; rec = null; capture.stop(); if (r) { records.delete(r); r.resolve(); state = 'idle'; paint(); release(r); } return; }
      if (state === 'failed') {
        const failed = queue.filter(item => item.state === 'failed');
        if (!long) { for (const item of failed) { item.tries = 0; void transcribe(item); } settle(); return; }
        const sure = typeof globalThis.confirm !== 'function' ||
          globalThis.confirm('Discard ' + (failed.length === 1 ? 'this chunk' : 'these ' + failed.length + ' chunks') + '? Their words will not be added.');
        if (!sure) return;
        for (const item of failed) queue.splice(queue.indexOf(item), 1);
        say('🎙 Discarded ' + failed.length + ' chunk' + (failed.length === 1 ? '' : 's') + '.', false);
        paint(); void pump();
      }
    }
    // The button beside the box: recording, a tap sends this chunk and keeps recording (a long press is a tap); paused, a
    // tap is Finish and send, and a press and hold opens the finish menu instead (wire).
    function actBottom() {
      if (state === 'recording') { toBox(rec, 'chunk'); return void cut(); }
      if (state === 'paused') return void finish(!!sendDraft, 'stop');
    }

    // The tap rule both buttons use (⌨'s): the press is cancelled so it never takes the draft's focus (on iOS a press on a
    // button blurs the focused field, and the keyboard would go); a touch acts on its lift within 12 px and the click after
    // it is swallowed once; a click alone (mouse, keyboard, VoiceOver) acts too. Where holdable() says so (only the button
    // beside the box, while paused), a press held HOLD_MS opens the finish menu instead, at once, just above the finger; its
    // lift then does nothing (nor a click it sends to the menu).
    function wire(el, act, holdable = () => false) {
      listeners.push(wireButton(el, act, { document: doc, timers, now, holdable,
        onHold: () => setMenu(true), onHeldLift: () => { liftedAt = now(); } }));
    }
    wire(button, actTop);
    if (pauser) wire(pauser, actBottom, () => state === 'paused');
    if (menu?.root) {
      listenOn(menu.root, 'pointerdown', event => { event.preventDefault(); menuPressed = true; });  // the draft keeps its focus
      // The menu opens just above the finger that held 📤: iOS may still send that finger's lift as a click on an item.
      // A click with no press of its own on the menu, that soon after the lift, is that one: ignored.
      const chosen = fn => () => { if (!menuPressed && now() - liftedAt < GHOST_MS) return; fn(); };
      listenOn(menu.send, 'click', chosen(() => void finish(!!sendDraft, 'menu')));
      listenOn(menu.finish, 'click', chosen(() => void finish(false, 'menu')));
      listenOn(menu.cancel, 'click', chosen(() => setMenu(false)));
      listenOn(doc, 'pointerdown', event => {
        if (!menu.root.hidden && !menu.root.contains?.(event.target) && event.target !== (pauser || button)) setMenu(false);
      }, true);
      listenOn(doc, 'keydown', event => { if (event.key === 'Escape') setMenu(false); });
    }
    paint();
    return { state: () => state, act: actTop, beside: actBottom, cut, finish, cancelSend, preparePlayback, settled, follow,
      async destroy() { await preparePlayback(); await settled(); await capture.destroy(); for (const remove of listeners) remove(); },
      sending: () => finishes.some(f => f.send),
      // The draft the live recording writes into (null with none), and whether a finished one on `id` will still send.
      target: () => rec?.id ?? null,
      sendingOn: id => [...records].some(x => x.id === id && x !== rec && x.sends),
      diagnostics: () => diagnostics.map(row => ({ ...row, ...(row.outcomes ? { outcomes: [...row.outcomes] } : {}) })),
      // The page's own row in the recorder's trace (m.js: the box showing a draft while a recording is live). Passive.
      note: (phase, detail = {}) => trace(rec, phase, detail),
      draining: id => [...records].some(r => r.id === id && r !== rec),
      pending: () => queue.length, held: () => queue.filter(i => i.state === 'failed') };
  }

  globalThis.opcDictation = { create, engine, wireButton, wav, preparePlayback: prepareAllPlayback };
})();
