// 🎙 Dictation through this page's own microphone (the phone's /m; m.js mounts it on #m-mic).
//
// Since 2026-11-23 Wispr Flow's iPhone keyboard records inside itself, so it hears nothing while it is hidden, and Dan
// cannot read the conversation he is answering. Here the page records instead: one tap on 🎙 opens the microphone and
// starts, the next stops it and releases the microphone, and the pane server (POST /api/dictation, dictation.py) turns
// the recording into text, added at the very end of the draft the recording began on, as Wispr's ✓ added it at the
// end. The keyboard plays no part, so it can stay down the whole time: read and scroll any view while talking. The
// microphone is open only between those two taps, never otherwise (tests/phone-no-microphone.test.cjs), so the page
// never competes with Wispr when it is not recording.
//
// The button is the recording's only sign: red with the time while it records, amber while the words come back, ↻ when
// they did not (the recording is kept: a tap sends it again; a long press offers to discard it). A recording stops by
// itself, and its words still come, when the page is hidden (the phone locked, another app), the microphone ends
// (a call), the limit is reached, or no sound arrives at all (then nothing is sent and it says so).
(function () {
  'use strict';
  const RATE = 16000;
  const SILENT_MS = 2500;   // no samples at all by then: the microphone is not giving sound
  const LONG_PRESS_MS = 650;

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

  // @beacon[
  //   id=opc-pane@opcDictation.create,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=🎙 on the phone's text box: a tap opens the page's own microphone (getUserMedia, an AudioContext started inside the tap, dictation-worklet.js bringing it to 16 kHz mono PCM off the main thread), the next tap stops it, releases the microphone and posts one WAV to /api/dictation; the words go at the very end of the draft the recording began on (options.insert(text, draftId)). The button alone shows the state (idle · starting · recording with its time · sending · failed ↻ with the recording kept for a retry, a long press discarding it). It stops by itself on a hidden page, an ended track, an interrupted context, the time limit, or no sound at all; it holds the screen awake while recording (options.awake). Its press never takes the draft's focus.,
  // ]
  function create(options) {
    const button = options.button, say = options.notice || (() => {}), insert = options.insert;
    const draftId = options.draftId || (() => null);
    const timers = options.timers || globalThis, now = options.now || (() => performance.now());
    const post = options.fetch || ((url, init) => fetch(url, init));
    const media = () => options.mediaDevices || globalThis.navigator?.mediaDevices;
    const Context = options.AudioContext || globalThis.AudioContext || globalThis.webkitAudioContext;
    const Worklet = options.AudioWorkletNode || globalThis.AudioWorkletNode;
    const worklet = options.workletUrl || '/dictation-worklet.js', limit = (options.maxSeconds || 1200) * 1000;
    let state = 'idle', rec = null, held = null, press = null, swallowUntil = 0;

    function paint() {
      button.dataset.state = state;
      const seconds = rec ? (now() - rec.started) / 1000 : 0;
      const [face, label] = {
        idle: ['🎙', 'Dictate: tap to record with this page\'s microphone, tap again to add the words at the end'],
        starting: ['🎙', 'Opening the microphone…'],
        recording: [clock(seconds), 'Recording ' + clock(seconds) + ': tap to stop and add the words at the end'],
        sending: ['…', 'Turning the recording into words…'],
        failed: ['↻', 'The words did not come back; the recording is kept: tap to try again, press and hold to discard it'],
      }[state];
      button.textContent = face; button.title = label; button.setAttribute('aria-label', label);
      button.setAttribute('aria-pressed', String(state === 'recording'));
    }

    function release(r) {
      if (!r) return;
      timers.clearInterval(r.ticker); timers.clearTimeout(r.silent);
      try { r.node && (r.node.port.onmessage = null); } catch (_) {}
      for (const track of r.stream?.getTracks?.() || []) { try { track.stop(); } catch (_) {} }
      try { r.source?.disconnect(); r.node?.disconnect(); r.mute?.disconnect(); } catch (_) {}
      try { r.ctx?.close?.()?.catch?.(() => {}); } catch (_) {}
      try { r.awake?.(); } catch (_) {}
      r.awake = null;
    }

    async function start() {
      state = 'starting'; paint();
      const r = { id: draftId(), chunks: [], samples: 0, rate: RATE, started: now(), stopping: false };
      rec = r;
      try {
        if (!media()?.getUserMedia || !Context || !Worklet) throw Object.assign(new Error('this browser gives the page no microphone recorder'), { kind: 'unsupported' });
        // The audio context first, inside the tap: iOS starts audio only from a user gesture.
        r.ctx = new Context();
        const resumed = r.ctx.resume?.();
        r.stream = await media().getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
        if (rec !== r) return release(r);  // stopped while the permission prompt was up
        await resumed;
        await r.ctx.audioWorklet.addModule(worklet);
        if (rec !== r) return release(r);
        r.source = r.ctx.createMediaStreamSource(r.stream);
        r.node = new Worklet(r.ctx, 'opc-dictation-capture', { numberOfInputs: 1, numberOfOutputs: 1, outputChannelCount: [1], processorOptions: { rate: RATE } });
        r.mute = r.ctx.createGain(); r.mute.gain.value = 0;  // pulled by the destination, heard by nobody
        r.node.port.onmessage = event => {
          const data = event.data;
          if (data && typeof data === 'object' && 'rate' in data && !(data instanceof Int16Array)) { r.rate = data.rate; return; }
          if (data === 'done') { r.flushed?.(); return; }
          if (!(data instanceof Int16Array) || !data.length) return;
          r.chunks.push(data); r.samples += data.length;
          if (r.samples >= (limit / 1000) * r.rate) void stop('limit');
        };
        r.source.connect(r.node); r.node.connect(r.mute); r.mute.connect(r.ctx.destination);
        for (const track of r.stream.getAudioTracks?.() || []) track.addEventListener?.('ended', () => void stop('ended'));
        r.ctx.onstatechange = () => { if (rec === r && state === 'recording' && r.ctx.state !== 'running') void stop('interrupted'); };
        r.awake = options.awake ? options.awake() : null;
        r.started = now(); state = 'recording'; paint();
        r.ticker = timers.setInterval(paint, 500);
        r.silent = timers.setTimeout(() => { if (rec === r && !r.samples) void stop('silent'); }, SILENT_MS);
        say('🎙 Recording: tap 🎙 again to stop and add the words at the end.', false);
      } catch (error) {
        release(r);
        if (rec !== r) return;  // cancelled meanwhile (a tap while it opened): the button is someone else's now
        rec = null; state = 'idle'; paint();
        const name = error?.name || '';
        say(name === 'NotAllowedError' || name === 'SecurityError'
          ? '🎙 The microphone was not allowed. Allow it for this site in Chrome, then tap 🎙 again.'
          : name === 'NotFoundError' ? '🎙 No microphone was found.'
          : '🎙 Could not start recording: ' + (error?.message || name || 'unknown error'), true);
      }
    }

    // Stop capture (the tail flushed from the worklet first), release the microphone, then send the recording.
    async function stop(why) {
      const r = rec;
      if (!r || r.stopping || state !== 'recording') return;
      r.stopping = true;
      await new Promise(done => {
        r.flushed = done;
        try { r.node.port.postMessage('flush'); } catch (_) { done(); }
        timers.setTimeout(done, 400);
      });
      rec = null; release(r);
      if (!r.samples) {
        state = 'idle'; paint();
        say(why === 'silent' ? '🎙 The microphone gave no sound, so nothing was recorded. Check that no other app holds it, then try again.'
          : '🎙 Nothing was recorded.', true);
        return;
      }
      const reason = { hidden: ' (the page went to the background)', ended: ' (the microphone stopped)', interrupted: ' (the audio was interrupted)',
        limit: ' (the time limit)' }[why] || '';
      if (reason) say('🎙 Recording stopped' + reason + '; its words are on their way.', false);
      await send({ id: r.id, body: wav(r.chunks, r.rate), seconds: r.samples / r.rate });
    }

    async function send(item) {
      state = 'sending'; held = null; paint();
      try {
        let response;
        try {
          response = await post('/api/dictation', { method: 'POST', headers: { 'Content-Type': 'audio/wav' }, body: item.body });
        } catch (error) { throw new Error('could not reach the pane server (' + (error?.message || 'network') + ')'); }
        const reply = await response.json().catch(() => null);
        if (!response.ok) {
          if (response.status === 404) throw new Error('the pane server needs restarting once for 🎙 (its route is new)');
          throw new Error(reply?.error || ('the pane server answered ' + response.status));
        }
        const text = String(reply?.text || '').trim();
        state = 'idle'; paint();
        if (!text) { say('🎙 No words were heard in that recording.', false); return; }
        insert(text, item.id);
        const count = text.split(/\s+/).length;
        say('🎙 Added ' + count + ' word' + (count === 1 ? '' : 's') + ' (' + clock(item.seconds) + ' of audio, ' +
          (reply?.provider || 'provider') + ' ' + (reply?.seconds ?? '?') + ' s).', false);
      } catch (error) {
        held = item; state = 'failed'; paint();
        say('🎙 The words did not come back: ' + error.message + '. The recording is kept: tap ↻ to try again.', true);
      }
    }

    function act(long) {
      if (state === 'idle') return void start();
      if (state === 'recording') return void stop('tap');
      if (state === 'starting') { const r = rec; rec = null; if (r) release(r); state = 'idle'; paint(); return; }
      if (state === 'failed') {
        if (!long) return void send(held);
        const sure = typeof globalThis.confirm !== 'function' || globalThis.confirm('Discard this recording? Its words will not be added.');
        if (sure) { held = null; state = 'idle'; paint(); say('🎙 Recording discarded.', false); }
      }
    }

    // The tap rule ⌨ uses: the press is cancelled so it never takes the draft's focus (on iOS a press on a button blurs
    // the focused field, and the keyboard would go); a touch acts on its lift within 12 px, and the click after it is
    // swallowed once; a click alone (mouse, keyboard, VoiceOver) acts too.
    button.addEventListener('pointerdown', event => {
      event.preventDefault();
      press = { id: event.pointerId, x: event.clientX, y: event.clientY, at: now() };
    });
    button.addEventListener('pointercancel', () => { press = null; });
    button.addEventListener('pointerup', event => {
      const p = press; press = null;
      if (!p || p.id !== event.pointerId || event.pointerType === 'mouse') return;
      if (Math.hypot(event.clientX - p.x, event.clientY - p.y) > 12) return;
      swallowUntil = now() + 1000;
      act(now() - p.at >= LONG_PRESS_MS);
    });
    button.addEventListener('click', event => {
      if (swallowUntil && now() < swallowUntil) { swallowUntil = 0; event.preventDefault(); return; }
      swallowUntil = 0; act(false);
    });
    button.addEventListener('contextmenu', event => event.preventDefault());
    const hidden = () => { if (globalThis.document?.hidden && state === 'recording') void stop('hidden'); };
    globalThis.document?.addEventListener?.('visibilitychange', hidden);
    paint();
    return { state: () => state, act, stop: () => stop('tap'), held: () => held };
  }

  globalThis.opcDictation = { create, wav };
})();
