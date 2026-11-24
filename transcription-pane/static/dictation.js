// 🎙 Dictation through this page's own microphone (the phone's /m; m.js mounts it on #m-mic).
//
// Since 2026-11-23 Wispr Flow's iPhone keyboard records inside itself, so it hears nothing while it is hidden. Here the
// page records instead, and the keyboard can stay down the whole time: read and scroll any view while talking.
//
// One tap starts a recording. While it records, each tap ends a CHUNK and keeps recording (the timer starts again):
// the chunk goes to the pane server (POST /api/dictation, dictation.py) at once, so chunks are transcribed side by side,
// but they reach the draft strictly in the order recorded, one at a time: options.deliver(text, draftId) appends it at
// the end of the draft the recording began on (after a blank line) and sends it to Refine as a highlighted passage, and
// the next chunk waits until that Refine is through. Recording has no press and hold: a long press is a tap. ⏸ beside
// the box (options.pauseButton) pauses; paused, the big button is a stop (⏹): a tap is Finish and send (the last chunk
// goes in like the others, then options.send, once every chunk is in and refined), and a press and hold there opens the
// finish menu: Finish and send, Finish (nothing sent: the only stop without a Send), or Cancel (still paused). ▶ beside
// the box resumes. Finishing waits for every chunk still out, in order. Beside the box only one button shows, chosen by the state: ⌨ (options.keyboardButton,
// hidden while a recording is on), ⏸ while recording, ▶ while paused.
//
// The microphone is opened on the first tap and HELD for the page session, each later recording reusing it (iOS
// announces each new microphone use); it is released when the page is hidden or goes away, when another text box takes
// the focus (Wispr's keyboard may want the microphone there), when its sound stops (a call), or after IDLE_MS without
// a recording (tests/phone-no-microphone.test.cjs). Between recordings the capture node is paused: nothing is kept.
//
// The button is the recording's only sign: red with the time since the last chunk while it records, a small count of
// chunks still on their way, amber (…) while a finish waits for them, ↻ when a chunk's words did not come back after
// three tries (the chunk is kept and the ones after it wait: a tap sends it again; a long press offers to discard it).
(function () {
  'use strict';
  const RATE = 16000;
  const SILENT_MS = 2500;           // no samples at all by then: the microphone is not giving sound
  const HOLD_MS = 550;              // a press this long on the paused button (⏹) opens the finish menu
  const GHOST_MS = 450;             // after a hold's lift, a menu click with no press of its own is the lift's (ignored)
  const LONG_PRESS_MS = 650;        // ↻ held this long offers to discard
  const MIN_CHUNK = 0.5;            // seconds: a shorter chunk (a tap with nothing said) is dropped
  const IDLE_MS = 10 * 60 * 1000;   // the held microphone is released after this long without a recording
  const RETRIES = [2000, 5000, 12000];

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

  // @beacon[
  //   id=opc-pane@opcDictation.create,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=🎙 on the phone's text box, in chunks: the first tap opens the page's own microphone (getUserMedia and an AudioContext started inside the tap, held for the page session; dictation-worklet.js brings it to 16 kHz mono PCM off the main thread, paused between recordings), each tap while recording ends a chunk at the worklet's flush with no gap and keeps recording (no press and hold while recording: a long press is a tap), each chunk posts as one WAV to /api/dictation at once (three retries), and the chunks reach the draft strictly in recorded order, one at a time, through options.deliver (append after a blank line, then Refine as a highlighted passage; the next waits for it). Beside the box one button by state: ⌨ (options.keyboardButton, hidden while a recording is on), ⏸ (options.pauseButton) while recording: the chunk so far goes exactly as a tap sends it and the held microphone rests; ▶ while paused resumes. Paused, the big button is a stop (⏹): a tap is Finish and send (through options.send once every chunk is in and refined); a press and hold there opens the finish menu (Finish and send · Finish, nothing sent · Cancel, still paused; the hold's own lift never chooses an item). The button alone shows the state (idle · starting · recording with the time since the last chunk and a count of chunks on their way · paused ⏹ · finishing · failed ↻, the failed chunk kept and the later ones waiting, a long press discarding it). The microphone is released on a hidden page, another text box's focus, an ended track or IDLE_MS idle; the screen is held awake while recording (options.awake). Its press never takes the draft's focus.,
  // ]
  function create(options) {
    const button = options.button, say = options.notice || (() => {});
    const deliver = options.deliver || (async () => 'appended'), sendDraft = options.send || null, menu = options.menu || null;
    const pauser = options.pauseButton || null, keyboard = options.keyboardButton || null;
    const draftId = options.draftId || (() => null), ownBox = options.ownBox || (() => false);
    const timers = options.timers || globalThis, now = options.now || (() => performance.now());
    const post = options.fetch || ((url, init) => fetch(url, init));
    const media = () => options.mediaDevices || globalThis.navigator?.mediaDevices;
    const Context = options.AudioContext || globalThis.AudioContext || globalThis.webkitAudioContext;
    const Worklet = options.AudioWorkletNode || globalThis.AudioWorkletNode;
    const worklet = options.workletUrl || '/dictation-worklet.js', limit = options.maxSeconds || 1200;
    let state = 'idle', mic = null, rec = null, press = null, swallowUntil = 0, seq = 0, pumping = false, finishing = null;
    let liftedAt = -Infinity, menuPressed = false;  // the hold's lift, and a press of the menu's own since it opened
    const queue = [];  // chunks in recorded order: {seq, id, recording, body, seconds, state sending|ready|failed|delivering, text, tries}

    function paint() {
      button.dataset.state = state;
      if (queue.length) button.dataset.pending = String(queue.length); else delete button.dataset.pending;
      const seconds = rec ? (now() - rec.started) / 1000 : 0, out = queue.length ? ' · ' + queue.length + ' on the way' : '';
      const [face, label] = {
        idle: ['🎙', 'Dictate: tap to record with this page\'s microphone'],
        starting: ['🎙', 'Opening the microphone…'],
        recording: [clock(seconds), 'Recording ' + clock(seconds) + out + ': tap to send this chunk and keep talking; ⏸ beside the box pauses'],
        paused: ['⏹', 'Paused' + out + ': tap to finish and send; press and hold for Finish and send · Finish (nothing sent) · Cancel; ▶ beside the box resumes'],
        finishing: ['…', 'Finishing: the last chunks are coming in' + out],
        failed: ['↻', 'A chunk\'s words did not come back; it is kept: tap to try again, press and hold to discard it'],
      }[state];
      button.textContent = face; button.title = label; button.setAttribute('aria-label', label);
      button.setAttribute('aria-pressed', String(state === 'recording'));
      // Beside the box, one button by the state: ⌨ unless a recording is on, ⏸ while recording, ▶ while paused.
      const live = state === 'recording' || state === 'paused';
      if (keyboard) keyboard.hidden = live;
      if (pauser) {
        pauser.hidden = !live;
        const word = state === 'paused' ? 'Resume recording' : 'Pause: this chunk goes now, recording waits';
        pauser.textContent = state === 'paused' ? '▶' : '⏸'; pauser.title = word; pauser.setAttribute('aria-label', word);
        pauser.dataset.state = state === 'paused' ? 'paused' : 'recording';
      }
    }
    // Pause: the chunk so far goes exactly as a tap sends it; the held microphone rests until resume.
    async function pause() {
      const r = rec; if (!r || state !== 'recording') return;
      await cut();
      if (rec !== r || state !== 'recording') return;
      try { mic?.node.port.postMessage('pause'); } catch (_) {}
      timers.clearInterval(r.ticker); timers.clearTimeout(r.silent); r.heard = true;
      state = 'paused'; paint();
    }
    function resume() {
      const r = rec; if (!r || state !== 'paused') return;
      try { mic?.node.port.postMessage('resume'); } catch (_) {}
      r.started = now(); state = 'recording'; paint();
      r.ticker = timers.setInterval(paint, 500);
    }

    // ---- The held microphone
    function closeMic(m) {
      timers.clearTimeout(m.idle);
      try { m.node && (m.node.port.onmessage = null); } catch (_) {}
      for (const track of m.stream?.getTracks?.() || []) { try { track.stop(); } catch (_) {} }
      try { m.source?.disconnect(); m.node?.disconnect(); m.mute?.disconnect(); } catch (_) {}
      try { m.ctx?.close?.()?.catch?.(() => {}); } catch (_) {}
    }
    function releaseMic() { const m = mic; if (!m || rec) return; mic = null; closeMic(m); }
    function idleLater() { if (!mic || rec) return; timers.clearTimeout(mic.idle); mic.idle = timers.setTimeout(releaseMic, IDLE_MS); }
    function heard(m, data) {
      if (data && typeof data === 'object' && !(data instanceof Int16Array) && 'rate' in data) { m.rate = data.rate; return; }
      if (data === 'done') { const done = m.flushed; m.flushed = null; done?.(); return; }
      const r = rec;
      if (!r || mic !== m || !(data instanceof Int16Array) || !data.length) return;
      r.chunks.push(data); r.samples += data.length; r.heard = true;
      if (r.samples >= limit * m.rate) void cut();  // a very long chunk ends by itself; the recording goes on
    }

    async function start() {
      state = 'starting'; paint();
      const r = { id: draftId(), chunks: [], samples: 0, started: now(), outcomes: [], heard: false };
      rec = r;
      let m = mic;
      try {
        if (!media()?.getUserMedia || !Context || !Worklet) throw new Error('this browser gives the page no microphone recorder');
        if (m) { timers.clearTimeout(m.idle); m.ctx.resume?.()?.catch?.(() => {}); }  // inside the tap, as iOS wants
        else {
          m = { ctx: new Context(), rate: RATE };  // inside the tap: iOS starts audio only from a user gesture
          const resumed = m.ctx.resume?.();
          m.stream = await media().getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
          await resumed;
          await m.ctx.audioWorklet.addModule(worklet);
          m.source = m.ctx.createMediaStreamSource(m.stream);
          m.node = new Worklet(m.ctx, 'opc-dictation-capture', { numberOfInputs: 1, numberOfOutputs: 1, outputChannelCount: [1], processorOptions: { rate: RATE } });
          m.mute = m.ctx.createGain(); m.mute.gain.value = 0;  // pulled by the destination, heard by nobody
          m.node.port.onmessage = event => heard(m, event.data);
          m.source.connect(m.node); m.node.connect(m.mute); m.mute.connect(m.ctx.destination);
          for (const track of m.stream.getAudioTracks?.() || [])
            track.addEventListener?.('ended', () => { if (mic !== m) return; if (rec) void finish(false, 'ended'); else releaseMic(); });
          m.ctx.onstatechange = () => { if (mic === m && rec && state === 'recording' && m.ctx.state !== 'running' && m.ctx.state !== 'suspended') void finish(false, 'interrupted'); };
          if (rec !== r) { closeMic(m); return; }  // cancelled while the permission prompt was up
          mic = m;
        }
        if (rec !== r) return;
        m.node.port.postMessage('resume');
        r.awake = options.awake ? options.awake() : null;
        r.started = now(); state = 'recording'; paint();
        r.ticker = timers.setInterval(paint, 500);
        r.silent = timers.setTimeout(() => { if (rec === r && !r.heard) void finish(false, 'silent'); }, SILENT_MS);
        say('🎙 Recording: tap 🎙 to send each chunk and keep talking; ⏸ beside the box pauses, then ⏹ finishes and sends.', false);
      } catch (error) {
        if (m && m !== mic) closeMic(m);
        if (rec !== r) return;  // cancelled meanwhile
        rec = null; state = 'idle'; paint();
        const name = error?.name || '';
        say(name === 'NotAllowedError' || name === 'SecurityError'
          ? '🎙 The microphone was not allowed. Allow it for this site in Chrome, then tap 🎙 again.'
          : name === 'NotFoundError' ? '🎙 No microphone was found.'
          : '🎙 Could not start recording: ' + (error?.message || name || 'unknown error'), true);
      }
    }

    // One chunk: everything heard since the last cut (or the start), up to the worklet's flush, where the next chunk
    // begins with no gap. The timer starts again at the tap.
    async function cut() {
      const r = rec, m = mic;
      if (!r || !m || r.cutting) return;
      r.cutting = true; r.started = now(); paint();
      await new Promise(done => {
        m.flushed = done;
        try { m.node.port.postMessage('flush'); } catch (_) { done(); }
        timers.setTimeout(done, 400);
      });
      const chunks = r.chunks, samples = r.samples;
      r.chunks = []; r.samples = 0; r.cutting = false;
      if (samples / m.rate < MIN_CHUNK) return;  // a tap with (almost) nothing said
      const item = { seq: ++seq, id: r.id, recording: r, body: wav(chunks, m.rate), seconds: samples / m.rate, state: 'sending', tries: 0 };
      queue.push(item); paint();
      void transcribe(item);
    }

    async function transcribe(item) {
      item.state = 'sending'; item.sentAt = now(); paint();
      try {
        let response;
        try { response = await post('/api/dictation', { method: 'POST', headers: { 'Content-Type': 'audio/wav' }, body: item.body }); }
        catch (error) { throw Object.assign(new Error('could not reach the pane server (' + (error?.message || 'network') + ')'), { retry: true }); }
        const reply = await response.json().catch(() => null);
        if (!response.ok) {
          if (response.status === 404) throw new Error('the pane server needs restarting once for 🎙 (its route is new)');
          throw Object.assign(new Error(reply?.error || ('the pane server answered ' + response.status)),
            { retry: response.status >= 500 || response.status === 429 });
        }
        item.text = String(reply?.text || '').trim(); item.state = 'ready';
        item.timing = { back: (now() - item.sentAt) / 1000, provider: reply?.seconds };
        paint(); void pump();
      } catch (error) {
        item.tries++;
        if (error.retry && item.tries <= RETRIES.length) {
          timers.setTimeout(() => { if (queue.includes(item) && item.state === 'sending') void transcribe(item); }, RETRIES[item.tries - 1]);
          return;
        }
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
          let outcome = 'empty';
          if (item.text) {
            try { outcome = await deliver(item.text, item.id); }
            catch (error) { outcome = 'failed'; say('🎙 Chunk ' + item.seq + ': ' + (error?.message || error), true); }
            say('🎙 Chunk ' + item.seq + ': ' + words(item.text) + ' words (' + clock(item.seconds) + ' of audio, back in ' +
              item.timing.back.toFixed(1) + ' s of which ElevenLabs ' + (item.timing.provider ?? '?') + ' s; Refine ' + outcome + ').', false);
          }
          item.recording.outcomes.push(outcome);
          queue.shift(); paint();
        }
      } finally { pumping = false; }
      settle();
    }

    // Not recording: the button follows the queue; an emptied queue completes a finish (and its Send).
    function settle() {
      if (rec) { paint(); return; }
      if (queue.some(item => item.state === 'failed')) { state = 'failed'; paint(); return; }
      if (queue.length) { state = 'finishing'; paint(); return; }
      const f = finishing; finishing = null;
      state = 'idle'; paint(); idleLater();
      if (!f) return;
      const outcomes = f.recording.outcomes, bad = outcomes.findIndex(o => o !== 'applied' && o !== 'empty');
      if (!f.send) {
        if (outcomes.length) say('🎙 Finished: every chunk is in the draft.', false);
        try { options.finished?.(f.recording.id); } catch (_) {}  // the final structure pass (m.js), nothing sent
        return;
      }
      if (!outcomes.some(o => o !== 'empty')) { say('🎙 Finished; nothing was sent: no chunk had words.', false); return; }
      if (bad >= 0) { say('🎙 Finished; nothing was sent: chunk ' + (bad + 1) + '\'s Refine ' + outcomes[bad] + '. Check the draft, then tap Send.', true); return; }
      void Promise.resolve().then(() => sendDraft?.(f.recording.id)).catch(error => say('🎙 Finished, but Send failed: ' + (error?.message || error), true));
    }

    async function finish(send, why) {
      const r = rec;
      if (!r || r.finishing) return;
      r.finishing = true; setMenu(false);
      await cut();  // the last chunk, as the others
      rec = null;
      timers.clearInterval(r.ticker); timers.clearTimeout(r.silent);
      try { mic?.node.port.postMessage('pause'); } catch (_) {}
      try { r.awake?.(); } catch (_) {}
      finishing = { send, recording: r };
      if (why === 'silent') {
        say('🎙 The microphone gave no sound, so nothing was recorded. Check that no other app holds it, then try again.', true);
        releaseMic();
      } else {
        const reason = { hidden: ' (the page went to the background)', ended: ' (the microphone stopped)',
          interrupted: ' (the audio was interrupted)' }[why];
        if (reason) say('🎙 Recording finished' + reason + '; its last chunk is on its way.', false);
        if (why === 'ended') releaseMic();
      }
      settle();
    }

    function setMenu(open) {
      if (!menu?.root) return;
      if (open && menu.root.hidden) menuPressed = false;
      menu.root.hidden = !open; button.setAttribute('aria-expanded', String(!!open));
    }
    // A long press means something only paused (the finish menu) and on ↻ (discard); recording, it is a tap. Paused, a
    // tap is the menu's Finish and send.
    function act(long) {
      if (state === 'idle') return void start();
      if (state === 'recording') return void cut();
      if (state === 'paused') return void (long ? setMenu(true) : finish(true, 'stop'));
      if (state === 'starting') { const r = rec; rec = null; if (r) { state = 'idle'; paint(); } return; }
      if (state === 'finishing') { say('🎙 Still finishing: ' + queue.length + ' chunk' + (queue.length === 1 ? '' : 's') + ' on the way.', false); return; }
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

    // The tap rule ⌨ uses: the press is cancelled so it never takes the draft's focus (on iOS a press on a button blurs
    // the focused field, and the keyboard would go); a touch acts on its lift within 12 px and the click after it is
    // swallowed once; a click alone (mouse, keyboard, VoiceOver) acts too. Only while paused, a press held HOLD_MS opens
    // the finish menu instead, at once, under the finger; its lift then does nothing (nor a click it sends to the menu).
    button.addEventListener('pointerdown', event => {
      event.preventDefault();
      press = { id: event.pointerId, x: event.clientX, y: event.clientY, at: now(), held: false };
      if (state === 'paused') press.timer = timers.setTimeout(() => { if (press && state === 'paused') { press.held = true; setMenu(true); } }, HOLD_MS);
    });
    const drop = () => { if (press) timers.clearTimeout(press.timer); press = null; };
    button.addEventListener('pointercancel', drop);
    button.addEventListener('pointerup', event => {
      const p = press; drop();
      if (!p || p.id !== event.pointerId) return;
      if (p.held) { swallowUntil = now() + 1000; liftedAt = now(); return; }
      if (event.pointerType === 'mouse' || Math.hypot(event.clientX - p.x, event.clientY - p.y) > 12) return;
      swallowUntil = now() + 1000;
      act(now() - p.at >= LONG_PRESS_MS);
    });
    button.addEventListener('click', event => {
      if (swallowUntil && now() < swallowUntil) { swallowUntil = 0; event.preventDefault(); return; }
      swallowUntil = 0; act(false);
    });
    button.addEventListener('contextmenu', event => { event.preventDefault(); if (state === 'paused') setMenu(true); });
    if (pauser) {  // ⏸ / ▶: the same tap rule, one tap each way
      let down = null, skip = 0;
      const flip = () => void (state === 'paused' ? resume() : pause());
      pauser.addEventListener('pointerdown', event => { event.preventDefault(); down = { id: event.pointerId, x: event.clientX, y: event.clientY }; });
      pauser.addEventListener('pointerup', event => {
        const d = down; down = null;
        if (!d || d.id !== event.pointerId || event.pointerType === 'mouse' || Math.hypot(event.clientX - d.x, event.clientY - d.y) > 12) return;
        skip = now() + 1000; flip();
      });
      pauser.addEventListener('click', event => { if (skip && now() < skip) { skip = 0; event.preventDefault(); return; } skip = 0; flip(); });
    }
    if (menu?.root) {
      menu.root.addEventListener('pointerdown', event => { event.preventDefault(); menuPressed = true; });  // the draft keeps its focus
      // The menu opens under the finger that held ⏹: iOS may send that finger's lift as a click on the item now under it.
      // A click with no press of its own on the menu, that soon after the lift, is that one: ignored.
      const chosen = fn => () => { if (!menuPressed && now() - liftedAt < GHOST_MS) return; fn(); };
      menu.send?.addEventListener('click', chosen(() => void finish(true, 'menu')));
      menu.finish?.addEventListener('click', chosen(() => void finish(false, 'menu')));
      menu.cancel?.addEventListener('click', chosen(() => setMenu(false)));
      globalThis.document?.addEventListener?.('pointerdown', event => {
        if (!menu.root.hidden && !menu.root.contains?.(event.target) && event.target !== button) setMenu(false);
      }, true);
      globalThis.document?.addEventListener?.('keydown', event => { if (event.key === 'Escape') setMenu(false); });
    }
    const away = () => { if (rec) void finish(false, 'hidden').then(releaseMic); else releaseMic(); };
    globalThis.document?.addEventListener?.('visibilitychange', () => { if (globalThis.document.hidden) away(); });
    globalThis.addEventListener?.('pagehide', away);
    globalThis.document?.addEventListener?.('focusin', event => {
      const node = event.target;
      if (!rec && mic && node && /^(TEXTAREA|INPUT)$/.test(node.tagName || '') && !ownBox(node)) releaseMic();
    });
    paint();
    return { state: () => state, act, cut, finish, pending: () => queue.length, held: () => queue.filter(i => i.state === 'failed') };
  }

  globalThis.opcDictation = { create, wav };
})();
