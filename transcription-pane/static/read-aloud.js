/* Read Aloud: one conversation turn rewritten for listening, saved on the pane server with its ElevenLabs audio,
 * and played in a pop-over player. Shared by the desktop conversation viewer (sessions.js) and the phone page (m.js);
 * load refine-defaults.js and refine-core.js first.
 *
 * The rewrite is Refine's own call (opcRefineCore: the same provider, model, key, thinking, retry and Anthropic prompt
 * caching), with the read-aloud prompt parts (refine-defaults.js READ_ALOUD_*) and the conversation's prose BEFORE the
 * clicked message as its chat history (the server's Refine context readers, cut at that message). The pane server
 * keeps the result keyed to conversation + message, chunks it the old TypingMind widget's way and synthesizes each
 * chunk once through ElevenLabs (the key never reaches the page); the player plays chunk by chunk and prefetches the
 * next, so a long reply starts as soon as its first part is ready. A second click on the same turn replays it.
 */
(() => {
  'use strict';
  const RATE_KEY = 'pane_read_aloud_rate_v1';
  const RATES = [0.75, 1, 1.1, 1.2, 1.25, 1.35, 1.5, 1.75, 2];
  const DEFAULT_MODELS = { anthropic: 'claude-opus-5-5', openrouter: 'anthropic/claude-opus-5.5', deepinfra: 'zai-org/GLM-5.2' };
  const PROVIDER_LABEL = { anthropic: 'Anthropic', openrouter: 'OpenRouter', deepinfra: 'DeepInfra' };
  // A twentieth of a second of silence played inside the click itself, so iOS lets the same element play later
  // without a new tap (8 kHz, 8-bit mono PCM: 44-byte header, then 400 samples at the 128 midpoint).
  const SILENT_WAV = (() => {
    const bytes = new Uint8Array(444).fill(128), view = new DataView(bytes.buffer), text = (at, s) => [...s].forEach((c, i) => { bytes[at + i] = c.charCodeAt(0); });
    text(0, 'RIFF'); view.setUint32(4, 436, true); text(8, 'WAVEfmt '); view.setUint32(16, 16, true); view.setUint16(20, 1, true);
    view.setUint16(22, 1, true); view.setUint32(24, 8000, true); view.setUint32(28, 8000, true); view.setUint16(32, 1, true);
    view.setUint16(34, 8, true); text(36, 'data'); view.setUint32(40, 400, true);
    return 'data:audio/wav;base64,' + btoa(String.fromCharCode(...bytes));
  })();
  const DEFAULT_CPS = 15; // spoken characters per second, for the seek bar until a part's real length is known
  const jobs = new Map(); // item key → the rewrite in flight; it outlives a closed player, and a reopen attaches to it
  let current = null; // the one open player

  function store() { try { return globalThis.localStorage || null; } catch (_) { return null; } }
  function setting(key, fallback = null) { try { const v = store()?.getItem(key); return v === null || v === undefined ? fallback : v; } catch (_) { return fallback; } }
  function part(p) { const saved = setting(p.storage); return saved === null || p.requires.some(r => !saved.includes(r)) ? p.def : saved; }
  function parts() { return Object.fromEntries(READ_ALOUD_PARTS.map(p => [p.id, part(p)])); }
  function substitute(text, map) { let out = text; for (const k in map) out = out.split(k).join(map[k]); return out; }
  function kb(bytes) { return (bytes / 1024).toFixed(1) + ' KB'; }
  function clock(seconds) {
    if (!Number.isFinite(seconds) || seconds < 0) seconds = 0;
    const s = Math.floor(seconds), h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60, r = String(s % 60).padStart(2, '0');
    return h ? h + ':' + String(m).padStart(2, '0') + ':' + r : m + ':' + r;
  }
  function plain(message, extra = {}) { return Object.assign(new Error(message), extra); }

  // Refine's provider settings when the page passes none (the phone's rule: the saved model, else the first listed,
  // else the default). The desktop conversation frame passes the editor's own (app.js opcRefineSettings).
  function ownSettings() {
    const saved = setting('refine_provider', 'anthropic'), p = Object.hasOwn(DEFAULT_MODELS, saved) ? saved : 'anthropic';
    let model = setting('refine_' + p + '_model');
    if (!model || !model.trim()) {
      try { const list = JSON.parse(setting('refine_' + p + '_models_list', '[]')); model = Array.isArray(list) && typeof list[0] === 'string' && list[0].trim() ? list[0] : DEFAULT_MODELS[p]; }
      catch (_) { model = DEFAULT_MODELS[p]; }
    }
    const think = setting('refine_think_level', 'medium');
    return { provider: p, model, apiKey: (setting('refine_' + p + '_api_key', '') || '').trim(),
      thinking: opcRefineCore.THINK_LEVELS.includes(think) ? think : 'medium', outputTokens: null,
      historyMode: setting('refine_history_mode', 'whole') === 'budgeted' ? 'budgeted' : 'whole', budgetKb: 50 };
  }
  function settingsFor(spec) {
    let s = null;
    try { s = typeof spec.settings === 'function' ? spec.settings() : null; } catch (_) { s = null; }
    return s && typeof s.provider === 'string' ? { ...ownSettings(), ...s } : ownSettings();
  }

  // @beacon[
  //   id=opc-pane@readAloudRequest,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The one Read Aloud request assembly: the read-aloud prompt parts (saved overrides or defaults) through opcRefineCore.buildRequest in Refine's anti-injection order, chat history before the clicked message with its UTF-16 block boundaries (cached like Refine's), the message as the target, no dictionary or draft blocks.,
  // ]
  function request({ text, speaker, history = '', historyBoundaries = [] }, partSet = parts()) {
    return opcRefineCore.buildRequest({ transcription: text, history, historyBoundaries: history.trim() ? historyBoundaries : [], dictionaryTerms: [],
      parts: { system: partSet.read_aloud_system, context: partSet.read_aloud_context, finalfence: partSet.read_aloud_finalfence,
        transcription: substitute(partSet.read_aloud_message, { '{{speaker}}': speaker || 'the speaker', '{{message}}': '{{transcription}}' }) } });
  }

  function itemKey(spec) { return { backend: spec.backend, conversation: spec.conversation, message: spec.message, part: spec.part || 'text' }; }
  function keyString(spec) { return JSON.stringify(Object.values(itemKey(spec))); }
  async function sha256(text) {
    if (!globalThis.crypto?.subtle) throw plain('This page is not a secure context, so the message cannot be fingerprinted; open the pane at 127.0.0.1 or its https address.');
    const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text));
    return [...new Uint8Array(digest)].map(b => b.toString(16).padStart(2, '0')).join('');
  }
  async function api(method, path, body, signal) {
    const response = await fetch(path, { method, cache: 'no-store', signal,
      ...(body ? { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : {}) });
    const data = await response.json().catch(() => null);
    if (!response.ok) throw plain((data && data.error) || 'HTTP ' + response.status, { httpCode: response.status, reason: data && data.status });
    return data;
  }
  // The desktop's PaneActivity lease (app.js paneActivity): a pane-server restart waits while a rewrite runs.
  function lease() {
    const beacon = globalThis.navigator?.sendBeacon?.bind(globalThis.navigator);
    if (typeof beacon !== 'function' || typeof Blob !== 'function') return () => {};
    const id = globalThis.crypto?.randomUUID?.() || 'read-aloud-' + Date.now() + '-' + Math.random().toString(36).slice(2);
    const post = active => { try { beacon('/api/pane-activity', new Blob([JSON.stringify({ schemaVersion: 1, id, kind: 'read-aloud', active })], { type: 'text/plain' })); } catch (_) {} };
    post(true);
    const renew = setInterval(() => post(true), 60000);
    return () => { clearInterval(renew); post(false); };
  }
  function providerError(e, s) {
    if (e && (e.userCanceled || e.name === 'AbortError')) return 'Cancelled · nothing was saved.';
    if (e && e.wasAbort) return 'The rewrite ran past its time limit and was stopped; nothing was saved. Try again, or lower Refine\'s thinking level.';
    if (e && (e.status === 401 || e.status === 403)) return (PROVIDER_LABEL[s.provider] || s.provider) + ' rejected the Refine API key (HTTP ' + e.status + '). Check it in ⚙ Refine settings.';
    if (e && e.status === 429) return (PROVIDER_LABEL[s.provider] || s.provider) + ' is rate-limiting (HTTP 429) even after retries; try again in a minute.';
    return 'The rewrite failed: ' + ((e && e.message) || String(e));
  }

  // @beacon[
  //   id=opc-pane@readAloudRewrite,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=One turn's listening rewrite as a job that outlives its player: the conversation before the message (GET /api/read-aloud/context, Refine's history mode), Refine's provider call with the read-aloud request and a thinking-scaled deadline under a pane-activity lease, then POST /api/read-aloud/item with the message's SHA-256; a reopen attaches to the job in flight.,
  // ]
  function rewrite(spec, { noContext = false } = {}) {
    const key = keyString(spec);
    if (jobs.has(key)) return jobs.get(key);
    const job = { key, phase: 'start', text: 'Starting…', controller: new AbortController(), listeners: new Set() };
    const progress = (phase, text) => { job.phase = phase; job.text = text; for (const f of job.listeners) { try { f(phase, text); } catch (_) {} } };
    job.promise = (async () => {
      const release = lease(), s = settingsFor(spec), started = Date.now();
      try {
        if (!s.apiKey) throw plain('No Refine API key in this browser. Read Aloud rewrites with Refine\'s provider: add the key in ⚙ Refine settings (the editor) or Refine setup (the phone), then try again.');
        let ctx = null, contextNote = noContext ? 'without the conversation (your choice)' : spec.contextQuery ? '' : (spec.contextNote || 'no conversation context for this view');
        if (!noContext && spec.contextQuery) {
          progress('context', 'Reading the conversation before this message…');
          const q = new URLSearchParams({ ...spec.contextQuery, before: spec.message, historyMode: s.historyMode });
          if (s.historyMode === 'budgeted') q.set('budgetBytes', String(Math.max(5, Math.min(400, Number(s.budgetKb) || 50)) * 1024));
          try { ctx = await api('GET', '/api/read-aloud/context?' + q, null, job.controller.signal); }
          catch (e) {
            if (job.controller.signal.aborted) throw e;
            throw plain('Could not read the conversation before this message: ' + e.message, { contextFailed: true });
          }
        }
        const req = request({ text: spec.text, speaker: spec.speaker, history: ctx ? ctx.text : '', historyBoundaries: ctx ? ctx.historyBoundaries : [] });
        progress('rewrite', 'Rewriting for listening · ' + s.model + ' · thinking ' + s.thinking + ' · ' +
          (ctx ? kb(ctx.bytes) + ' of conversation before it' : contextNote));
        const deadline = Date.now() + ({ xhigh: 240000, max: 360000 }[s.thinking] || 120000) + 60000;
        let result;
        try {
          result = await opcRefineCore.callWithRetry({ provider: s.provider, model: s.model, apiKey: s.apiKey, thinking: s.thinking,
            ...(Number.isInteger(s.outputTokens) ? { outputTokens: s.outputTokens } : {}),
            system: req.system, user: req.user, anthropicUser: req.anthropicUser,
            cacheKey: 'read-aloud:' + spec.backend + ':' + spec.conversation, signal: job.controller.signal, deadline: () => deadline });
        } catch (e) { throw plain(providerError(e, s), { cancelled: !!(e && e.userCanceled) }); }
        const text = String(result.text || '').replace(/\s+$/, '');
        if (!text.trim()) throw plain('The rewrite came back empty; nothing was saved.');
        progress('save', 'Saving the spoken version…');
        const meta = { provider: s.provider, model: s.model, thinking: s.thinking, ms: Date.now() - started,
          contextTurns: ctx ? ctx.turns : 0, contextBytes: ctx ? ctx.bytes : 0, contextNote: ctx ? '' : contextNote,
          cost: typeof result.cost === 'number' ? result.cost : null, estimated: !!result.estimated, cache: result.cache || null,
          speaker: spec.speaker || null, title: spec.title || null, sourceChars: spec.text.length };
        return await api('POST', '/api/read-aloud/item', { schemaVersion: 1, key: itemKey(spec), sourceHash: await sha256(spec.text), text, meta });
      } catch (e) {
        if (job.controller.signal.aborted) throw plain('Cancelled · nothing was saved.', { cancelled: true });
        throw e;
      } finally { release(); jobs.delete(key); }
    })();
    jobs.set(key, job);
    return job;
  }

  function metadata(audio) {
    return new Promise((resolve, reject) => {
      if (audio.readyState >= 1) return resolve();
      const off = () => { audio.removeEventListener('loadedmetadata', ok); audio.removeEventListener('error', bad); };
      const ok = () => { off(); resolve(); }, bad = () => { off(); reject(plain('The browser could not play this part of the audio.')); };
      audio.addEventListener('loadedmetadata', ok); audio.addEventListener('error', bad);
    });
  }

  // @beacon[
  //   id=opc-pane@readAloudPlayer,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The pop-over's player over a saved item's chunks: one audio element, each part fetched by POST /api/read-aloud/audio (synthesized once, then cached) and the next prefetched while one plays (the widget's approach); one seek bar over the whole text from real or estimated part lengths; play/pause, back to the start, speed (kept in this browser), click a paragraph to jump.,
  // ]
  function createPlayer(view, item) {
    const audio = view.audio, n = item.chunks.length;
    const P = { index: 0, offset: 0, playing: false, ended: false, ticket: 0, destroyed: false, loaded: new Map(), pending: new Map() };
    const known = i => (P.loaded.get(i) && P.loaded.get(i).seconds) || item.chunks[i].seconds || null;
    function cps() {
      let chars = 0, seconds = 0;
      for (let i = 0; i < n; i++) { const k = known(i); if (k) { chars += item.chunks[i].chars; seconds += k; } }
      return seconds > 0 ? chars / seconds : DEFAULT_CPS;
    }
    const length = i => known(i) || item.chunks[i].chars / cps();
    const startOf = i => { let t = 0; for (let j = 0; j < i; j++) t += length(j); return t; };
    const total = () => startOf(n);
    const position = () => startOf(P.index) + (P.switching ? P.offset : (audio.currentTime || 0));
    async function load(i) {
      if (P.loaded.has(i)) return P.loaded.get(i);
      if (P.pending.has(i)) return P.pending.get(i);
      const promise = (async () => {
        const response = await fetch('/api/read-aloud/audio', { method: 'POST', cache: 'no-store', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ schemaVersion: 1, id: item.id, chunk: i }) });
        if (!response.ok) { const d = await response.json().catch(() => null); throw plain((d && d.error) || 'audio HTTP ' + response.status, { reason: d && d.status }); }
        const blob = await response.blob(), seconds = Number(response.headers.get('X-Read-Aloud-Seconds')) || null;
        if (P.destroyed) throw plain('closed');
        const entry = { url: URL.createObjectURL(blob), seconds };
        P.loaded.set(i, entry); item.chunks[i].cached = true;
        return entry;
      })();
      P.pending.set(i, promise);
      try { return await promise; } finally { P.pending.delete(i); }
    }
    async function playFrom(i, offset = 0, play = true) {
      const ticket = ++P.ticket;
      P.index = i; P.offset = offset; P.ended = false; P.switching = true;
      view.highlight(i); view.paint();
      let entry = P.loaded.get(i);
      if (!entry) {
        view.status((item.chunks[i].cached ? 'Loading' : 'Synthesizing') + ' part ' + (i + 1) + ' of ' + n + (item.chunks[i].cached ? '…' : ' with ElevenLabs…'));
        entry = await load(i);
      }
      if (ticket !== P.ticket || P.destroyed) return;
      if (audio.src !== entry.url) { audio.src = entry.url; await metadata(audio); }
      if (ticket !== P.ticket || P.destroyed) return;
      if (Number.isFinite(audio.duration) && audio.duration > 0) entry.seconds = audio.duration;
      try { audio.currentTime = Math.max(0, Math.min(offset, (entry.seconds || offset) - 0.05)); } catch (_) {}
      audio.defaultPlaybackRate = audio.playbackRate = view.rate; // a new src resets playbackRate to the default (Safari)
      P.switching = false;
      if (play) {
        try { await audio.play(); P.playing = true; view.ready('Playing part ' + (i + 1) + ' of ' + n); }
        catch (_) { P.playing = false; view.ready('Ready · press ▶ to play'); }
      } else { P.playing = false; view.ready('Paused · part ' + (i + 1) + ' of ' + n); }
      view.paint();
      if (i + 1 < n) load(i + 1).catch(() => {}); // the next part synthesizes while this one plays
    }
    function run(promise) { promise.catch(e => { if (!P.destroyed) { P.playing = false; view.fail(e); } }); }
    audio.onended = () => {
      if (P.destroyed) return;
      if (P.index + 1 < n) run(playFrom(P.index + 1));
      else { P.playing = false; P.ended = true; view.paint(); view.status('Finished · ⏮ or ▶ to hear it again'); }
    };
    audio.onpause = () => { if (!P.switching && !audio.ended) { P.playing = false; view.paint(); } };
    audio.onplay = () => { P.playing = true; view.paint(); };
    const player = {
      get playing() { return P.playing; }, get index() { return P.index; }, chunks: n,
      total, position, startOf,
      start() { run(playFrom(0)); },
      toggle() {
        if (P.playing) { audio.pause(); P.playing = false; view.status('Paused · part ' + (P.index + 1) + ' of ' + n); view.paint(); return; }
        if (P.ended) return run(playFrom(0));
        if (P.switching || !audio.src || audio.src === SILENT_WAV) return run(playFrom(P.index, P.offset));
        audio.defaultPlaybackRate = audio.playbackRate = view.rate;
        audio.play().then(() => { P.playing = true; view.status('Playing part ' + (P.index + 1) + ' of ' + n); view.paint(); }, e => view.fail(e));
      },
      restart() { run(playFrom(0, 0, true)); },
      seek(seconds) {
        let i = 0;
        while (i < n - 1 && seconds >= startOf(i + 1)) i++;
        run(playFrom(i, Math.max(0, seconds - startOf(i)), P.playing || P.ended || !audio.src));
      },
      jump(i) { run(playFrom(Math.max(0, Math.min(n - 1, i)), 0, true)); },
      rate(r) { audio.defaultPlaybackRate = audio.playbackRate = r; },
      destroy() {
        P.destroyed = true; P.ticket++;
        audio.onended = audio.onpause = audio.onplay = null;
        try { audio.pause(); audio.removeAttribute('src'); audio.load(); } catch (_) {}
        for (const entry of P.loaded.values()) { try { URL.revokeObjectURL(entry.url); } catch (_) {} }
        P.loaded.clear();
      },
    };
    return player;
  }

  function element(doc, tag, text, cls, attrs = {}) {
    const node = doc.createElement(tag);
    if (text !== undefined && text !== null) node.textContent = text;
    if (cls) node.className = cls;
    for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
    return node;
  }
  function savedRate(config) {
    const stored = Number(setting(RATE_KEY));
    if (Number.isFinite(stored) && stored >= 0.5 && stored <= 3) return stored;
    const configured = Number(config && config.playbackRate);
    return Number.isFinite(configured) && configured >= 0.5 && configured <= 3 ? configured : 1.35;
  }
  function describe(item, config) {
    const m = item.meta || {}, bits = [];
    if (m.model) bits.push('rewritten by ' + m.model + (m.thinking ? ' · ' + m.thinking : ''));
    if (m.contextTurns) bits.push(m.contextTurns + ' turns (' + kb(m.contextBytes || 0) + ') of context');
    else if (m.contextNote) bits.push(m.contextNote);
    if (typeof m.cost === 'number') bits.push((m.estimated ? '~$' : '$') + (m.cost < 0.01 ? m.cost.toFixed(4) : m.cost.toFixed(3)));
    if (m.cache && typeof opcRefineCore.cacheSummary === 'function') { const c = opcRefineCore.cacheSummary(m.cache); if (c) bits.push(c); }
    const voice = (item.voice && (item.voice.voiceName || item.voice.voiceId)) || (config && config.configured && (config.voiceName || config.voiceId));
    if (voice) bits.push('voice ' + voice);
    bits.push(item.chunks.length + (item.chunks.length === 1 ? ' part' : ' parts') + ' · ' + item.text.length.toLocaleString('en-US') + ' characters');
    if (item.createdAt) bits.push('saved ' + new Date(item.createdAt * 1000).toLocaleString());
    return bits.join(' · ');
  }

  // @beacon[
  //   id=opc-pane@readAloudOpen,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Open the Read Aloud pop-over for one turn at once, inside the click (its audio element unlocked there for iOS): a saved reading replays (GET /api/read-aloud/item), else the rewrite job runs with live status and elapsed time; then the text by paragraphs and the player. The speed select (0.75–2×, default 1.35×, kept in this browser) is filled and enabled from the start and sets playbackRate at once. Regenerate, Cancel, Read without the conversation, Copy text; closing stops playback while a rewrite keeps going and saves.,
  // ]
  function open(spec) {
    close();
    const doc = spec.doc || document, win = doc.defaultView || globalThis;
    const audio = new (win.Audio || Audio)();
    try { audio.src = SILENT_WAV; const p = audio.play(); if (p && p.then) p.then(() => { if (audio.src === SILENT_WAV) audio.pause(); }, () => {}); } catch (_) {}
    const overlay = element(doc, 'div', null, 'ra-overlay', { role: 'dialog', 'aria-modal': 'true', 'aria-label': 'Read aloud' });
    const panel = element(doc, 'div', null, 'ra-panel');
    const head = element(doc, 'div', null, 'ra-head');
    const closeBtn = element(doc, 'button', '✕', 'ra-close', { type: 'button', title: 'Close (Esc) · stops playback', 'aria-label': 'Close' });
    head.append(element(doc, 'strong', '🔊 Read aloud', 'ra-title'), element(doc, 'span', spec.title || '', 'ra-sub'), closeBtn);
    const statusRow = element(doc, 'div', null, 'ra-status', { role: 'status' });
    const stateText = element(doc, 'span', 'Starting…', 'ra-state'), elapsed = element(doc, 'span', '0:00', 'ra-elapsed');
    statusRow.append(stateText, elapsed);
    const controls = element(doc, 'div', null, 'ra-controls');
    const play = element(doc, 'button', '▶', 'ra-play', { type: 'button', title: 'Play / pause (Space)', 'aria-label': 'Play' });
    const restart = element(doc, 'button', '⏮', 'ra-restart', { type: 'button', title: 'Back to the beginning (Home)', 'aria-label': 'Back to the beginning' });
    const seek = element(doc, 'input', null, 'ra-seek', { type: 'range', min: '0', max: '0', step: '0.1', value: '0', 'aria-label': 'Position' });
    const time = element(doc, 'span', '0:00 / 0:00', 'ra-time');
    const rate = element(doc, 'select', null, 'ra-rate', { 'aria-label': 'Speed', title: 'Playback speed (kept in this browser)' });
    controls.append(play, restart, seek, time, rate);
    const textBox = element(doc, 'div', null, 'ra-text', { tabindex: '0' });
    textBox.append(element(doc, 'p', 'The spoken version appears here when it is ready.', 'ra-placeholder'));
    const foot = element(doc, 'div', null, 'ra-foot');
    const regen = element(doc, 'button', '↻ Regenerate', 'ra-regenerate', { type: 'button', title: 'Rewrite this turn again and make new audio (replaces the saved reading)' });
    const cancel = element(doc, 'button', 'Cancel', 'ra-cancel', { type: 'button', title: 'Stop the rewrite; nothing is saved' });
    const bare = element(doc, 'button', 'Read without the conversation', 'ra-bare', { type: 'button', title: 'Rewrite this turn without the conversation before it' });
    const copy = element(doc, 'button', 'Copy text', 'ra-copy', { type: 'button', title: 'Copy the spoken version' });
    const info = element(doc, 'div', null, 'ra-info');
    foot.append(regen, cancel, bare, copy);
    panel.append(head, statusRow, controls, textBox, foot, info);
    overlay.append(panel);
    for (const b of [play, restart, seek, regen, copy]) b.disabled = true; // the speed stays live: a choice made early applies when playback starts
    cancel.hidden = true; bare.hidden = true;

    const view = { spec, doc, audio, overlay, item: null, config: null, player: null, generation: 0, startedAt: Date.now(), readyAt: null,
      rate: 1.35, dragging: false, job: null, detach: null, closed: false };
    const setState = (text, kind = '') => { stateText.textContent = text; statusRow.dataset.kind = kind; };
    view.status = text => { if (!view.closed) setState(text); };
    view.ready = text => { if (view.readyAt === null) view.readyAt = Date.now(); setState(text || 'Ready', 'ok'); paintElapsed(); };
    view.fail = e => {
      if (view.closed) return;
      if (view.readyAt === null) view.readyAt = Date.now();
      setState((e && e.message) || String(e), 'error'); paintElapsed();
      regen.disabled = false; cancel.hidden = true; view.paint();
    };
    function paintElapsed() { elapsed.textContent = (view.readyAt === null ? '' : 'after ') + clock(((view.readyAt || Date.now()) - view.startedAt) / 1000); }
    view.highlight = i => {
      for (const p of textBox.querySelectorAll('.ra-chunk')) p.classList.toggle('ra-current', Number(p.dataset.index) === i);
      const node = textBox.querySelector('.ra-chunk[data-index="' + i + '"]');
      if (node && typeof node.scrollIntoView === 'function') { try { node.scrollIntoView({ block: 'nearest', behavior: 'smooth' }); } catch (_) {} }
    };
    view.paint = () => {
      const p = view.player;
      play.disabled = !p; restart.disabled = !p; seek.disabled = !p;
      play.textContent = p && p.playing ? '⏸' : '▶'; play.setAttribute('aria-label', p && p.playing ? 'Pause' : 'Play');
      if (!p) { time.textContent = '0:00 / 0:00'; return; }
      const total = p.total(), at = Math.min(total, p.position());
      seek.max = String(Math.max(0.1, total).toFixed(1));
      if (!view.dragging) seek.value = String(at.toFixed(1));
      time.textContent = clock(view.dragging ? Number(seek.value) : at) + ' / ' + clock(total);
    };
    function showText(item) {
      textBox.replaceChildren();
      if (!item) { textBox.append(element(doc, 'p', 'The spoken version appears here when it is ready.', 'ra-placeholder')); return; }
      item.chunks.forEach((chunk, i) => {
        const block = element(doc, 'div', null, 'ra-chunk', { 'data-index': String(i), title: 'Play from here' });
        for (const para of chunk.text.split(/\n[ \t]*\n/)) block.append(element(doc, 'p', para));
        block.addEventListener('click', () => { if (view.player && !(win.getSelection && String(win.getSelection()))) view.player.jump(i); });
        textBox.append(block);
      });
    }
    function fillRates() {
      const r = view.rate, list = RATES.includes(r) ? RATES : [...RATES, r].sort((a, b) => a - b);
      rate.replaceChildren(...list.map(v => { const o = element(doc, 'option', v + '×'); o.value = String(v); return o; }));
      rate.value = String(r);
    }

    async function start({ regenerate = false, noContext = false } = {}) {
      const generation = ++view.generation;
      if (view.player) { view.player.destroy(); view.player = null; }
      view.detach?.(); view.detach = null;
      view.startedAt = Date.now(); view.readyAt = null; view.item = null;
      showText(null); info.textContent = ''; bare.hidden = true; regen.disabled = true; copy.disabled = true;
      view.paint();
      try {
        let saved = null;
        if (!regenerate && !jobs.has(keyString(spec))) {
          setState('Looking for a saved reading…');
          const got = await api('GET', '/api/read-aloud/item?' + new URLSearchParams(itemKey(spec)));
          if (generation !== view.generation) return;
          view.config = got.config;
          if (got.found) saved = got.item;
        }
        if (!saved) {
          const job = rewrite(spec, { noContext });
          view.job = job;
          const listen = (phase, text) => { if (generation === view.generation) { setState(text); cancel.hidden = !['context', 'rewrite'].includes(phase); } };
          job.listeners.add(listen); view.detach = () => job.listeners.delete(listen);
          listen(job.phase, job.text);
          cancel.onclick = () => job.controller.abort();
          let reply;
          try { reply = await job.promise; }
          finally { cancel.hidden = true; view.detach?.(); view.detach = null; }
          if (generation !== view.generation) return;
          saved = reply.item; view.config = reply.config;
        }
        view.item = saved;
        view.rate = savedRate(view.config); fillRates();
        showText(saved); copy.disabled = false; regen.disabled = false;
        info.textContent = describe(saved, view.config);
        sha256(spec.text).then(hash => {
          if (generation === view.generation && hash !== saved.sourceHash)
            info.textContent = 'This message changed after it was saved; ↻ Regenerate reads the new version. · ' + describe(saved, view.config);
        }, () => {});
        if (view.config && view.config.configured === false) throw plain(view.config.error || 'ElevenLabs is not set up on the pane server.');
        view.player = createPlayer(view, saved);
        view.paint();
        view.player.start();
      } catch (e) {
        if (generation !== view.generation || view.closed) return;
        if (e && e.contextFailed) bare.hidden = false;
        view.fail(e);
      }
    }
    view.start = start;
    view.rate = savedRate(null); fillRates();

    const tick = setInterval(() => { if (view.readyAt === null) paintElapsed(); view.paint(); }, 250);
    function onKey(event) {
      if (view.closed) return;
      if (event.key === 'Escape') { event.preventDefault(); close(); return; }
      const t = event.target, typing = t && (t.tagName === 'SELECT' || t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'BUTTON');
      if (!view.player || typing && event.key !== 'Home') return;
      if (event.key === ' ') { event.preventDefault(); view.player.toggle(); }
      else if (event.key === 'Home') { event.preventDefault(); view.player.restart(); }
      else if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
        event.preventDefault(); view.player.seek(Math.max(0, view.player.position() + (event.key === 'ArrowLeft' ? -10 : 10)));
      }
    }
    doc.addEventListener('keydown', onKey, true);
    view.dispose = () => {
      view.closed = true; view.generation++;
      clearInterval(tick); doc.removeEventListener('keydown', onKey, true);
      view.detach?.();
      if (view.player) view.player.destroy(); else { try { audio.pause(); } catch (_) {} }
      overlay.remove();
    };
    closeBtn.onclick = () => close();
    overlay.addEventListener('click', event => { if (event.target === overlay) close(); });
    play.onclick = () => view.player && view.player.toggle();
    restart.onclick = () => view.player && view.player.restart();
    seek.addEventListener('input', () => { view.dragging = true; view.paint(); });
    seek.addEventListener('change', () => { view.dragging = false; if (view.player) view.player.seek(Number(seek.value)); });
    rate.onchange = () => {
      const r = Number(rate.value); if (!Number.isFinite(r)) return;
      view.rate = r; try { store()?.setItem(RATE_KEY, String(r)); } catch (_) {}
      if (view.player) view.player.rate(r);
    };
    regen.onclick = () => { void start({ regenerate: true }); };
    bare.onclick = () => { void start({ regenerate: true, noContext: true }); };
    copy.onclick = () => {
      const text = view.item ? view.item.text : '';
      const done = ok => { copy.textContent = ok ? '✓ Copied' : 'Copy failed'; setTimeout(() => { copy.textContent = 'Copy text'; }, 1200); };
      try { win.navigator.clipboard.writeText(text).then(() => done(true), () => done(false)); } catch (_) { done(false); }
    };
    (doc.body || doc.documentElement).append(overlay);
    current = view;
    try { closeBtn.focus({ preventScroll: true }); } catch (_) {}
    void start();
    return view;
  }

  function close() { const view = current; current = null; if (view) view.dispose(); }

  globalThis.opcReadAloud = Object.freeze({ open, close, request, parts, rewrite, ownSettings, itemKey, sha256, createPlayer,
    get current() { return current; }, get jobs() { return jobs; } });
})();
