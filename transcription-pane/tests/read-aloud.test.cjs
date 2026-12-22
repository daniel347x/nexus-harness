// Read Aloud's browser half: the request Refine's engine assembles from the read-aloud prompt parts, and the
// provider settings the player reads. Offline: the three real scripts in a Node VM, a localStorage stub, no
// page, no fetch, no provider key.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { createHash } = require('node:crypto');

const staticDir = path.join(__dirname, '..', 'static');
const defaults = fs.readFileSync(path.join(staticDir, 'refine-defaults.js'), 'utf8');
const core = fs.readFileSync(path.join(staticDir, 'refine-core.js'), 'utf8');
const catalog = JSON.parse(fs.readFileSync(path.join(__dirname, '../../config/models.json'), 'utf8'));
const settings = '\nglobalThis.parent = { opcModelDescriptors: { state: { status: "ready", models: ' + JSON.stringify(catalog) + ' } } };\n'
  + fs.readFileSync(path.join(staticDir, 'refine-settings.js'), 'utf8')
  + '\nopcModelDescriptors.hydrate(' + JSON.stringify({ schema_version: 1, models: catalog }) + ');\n';
const contextService = fs.readFileSync(path.join(staticDir, 'context-service.js'), 'utf8');
const readAloud = fs.readFileSync(path.join(staticDir, 'read-aloud.js'), 'utf8');
const SEPARATOR = '\n\n---\n\n';

function storage(saved = {}) {
  const values = new Map(Object.entries(saved));
  return {
    getItem: name => (values.has(name) ? values.get(name) : null),
    setItem: (name, value) => { values.set(name, String(value)); },
    removeItem: name => { values.delete(name); },
    clear: () => values.clear(),
  };
}

function boot(saved = {}) {
  const store = storage(saved);
  const context = { btoa, localStorage: store };
  vm.createContext(context);
  vm.runInContext(defaults + '\n' + core + '\n' + settings + '\n' + contextService + '\n' + readAloud, context, { filename: 'read-aloud.vm.js' });
  const parts = vm.runInContext('({system: READ_ALOUD_DEFAULT_SYSTEM_PROMPT, context: READ_ALOUD_DEFAULT_CONTEXT_PREAMBLE,'
    + ' message: READ_ALOUD_DEFAULT_MESSAGE_PREAMBLE, finalfence: READ_ALOUD_DEFAULT_FINAL_FENCE})', context);
  return { api: context.opcReadAloud, store, context, parts };
}

// Plain host objects: the VM's own prototypes must not decide a deep comparison.
function plain(value) {
  return JSON.parse(JSON.stringify(value));
}

function block(user, tag) {
  return user.match(new RegExp(`<${tag}>\\n([\\s\\S]*?)\\n</${tag}>`))?.[1] ?? null;
}

// The history the server's readers hand over: "[USER]/[ASSISTANT]" blocks joined by Refine's separator, with one
// cumulative UTF-16 end boundary per block (the leading separator belongs to the block after the first).
function historyOf(turns) {
  const history = turns.join(SEPARATOR);
  let end = 0;
  const boundaries = turns.map((turn, index) => {
    end += (index ? SEPARATOR.length : 0) + turn.length;
    return { id: 'block-' + index, end };
  });
  assert.equal(boundaries.at(-1).end, history.length);
  return { history, boundaries };
}

test('the request carries the read-aloud system prompt and the message between its tags', () => {
  const f = boot();
  const text = 'Manager said [ap:ABC123] and left /tmp/x alone.';
  const request = f.api.request({ text });
  assert.equal(request.system, f.parts.system);
  assert.equal(request.transcription, text);
  assert.equal(block(request.user, 'message'), text);
  assert.match(request.user, /\[ap:ABC123\]/);              // no dictionary was applied
  assert.doesNotMatch(request.user, /PROTECTED TERMS/);     // and none is claimed
  assert.doesNotMatch(request.user, /DRAFT BEFORE|DRAFT AFTER/);
  assert.equal(plain(request.anthropicUser).length, 1);
  assert.deepEqual(plain(request.anthropicUser), [{ type: 'text', text: request.user }]);
});

test('the user message orders the chat-history preamble, the message preamble and the final fence', () => {
  const f = boot();
  const { history, boundaries } = historyOf(['[USER]\nOld question.', '[ASSISTANT]\nOld answer.']);
  const text = 'New instruction to read.';
  const request = f.api.request({ text, speaker: 'the Conductor', history, historyBoundaries: boundaries });
  const order = ['===== CHAT HISTORY (READ-ONLY)', '<chat-history>', '</chat-history>', '===== MESSAGE TO READ ALOUD',
    '<message>', '</message>', '===== FINAL INSTRUCTION'].map(marker => request.user.indexOf(marker));
  assert.ok(order.every((at, index) => at >= 0 && (index === 0 || at > order[index - 1])), JSON.stringify(order));
  assert.equal(block(request.user, 'chat-history'), history);
  assert.equal(block(request.user, 'message'), text);
  assert.match(request.user, /written by the Conductor/);   // {{speaker}} substituted
  assert.doesNotMatch(request.user, /\{\{(speaker|message|context|transcription)\}\}/);
  assert.ok(request.user.endsWith(f.parts.finalfence));
  assert.ok(request.user.startsWith('===== CHAT HISTORY'));
});

test('no history means no chat-history block at all', () => {
  const f = boot();
  for (const history of ['', '   \n\t ']) {
    const request = f.api.request({ text: 'Only the message.', history, historyBoundaries: [{ id: 'stale', end: 1 }] });
    assert.doesNotMatch(request.user, /CHAT HISTORY|<chat-history>/);
    assert.ok(request.user.startsWith('===== MESSAGE TO READ ALOUD'));
    assert.equal(request.history, '');
    assert.equal(plain(request.anthropicUser).length, 1);
  }
  assert.equal(block(f.api.request({ text: 'Hi.' }).user, 'message'), 'Hi.');
});

test('an unknown speaker falls back to the neutral phrase instead of an empty slot', () => {
  const f = boot();
  const request = f.api.request({ text: 'Something to read.' });
  assert.match(request.user, /written by the speaker/);
});

test('the history is one Anthropic block per turn, cached on the last history turn', () => {
  const f = boot();
  const turns = ['[USER]\nOne.', '[ASSISTANT]\nTwo.', '[USER]\nThree.'];
  const { history, boundaries } = historyOf(turns);
  const request = f.api.request({ text: 'Read this.', history, historyBoundaries: boundaries });
  const blocks = plain(request.anthropicUser);
  assert.equal(blocks.length, 4);                                   // three turns + the volatile remainder
  assert.equal(blocks.map(entry => entry.text).join(''), request.user);
  assert.ok(blocks[0].text.startsWith('===== CHAT HISTORY (READ-ONLY)'));
  assert.ok(blocks[0].text.endsWith(turns[0]));
  assert.equal(blocks[1].text, SEPARATOR + turns[1]);
  assert.equal(blocks[2].text, SEPARATOR + turns[2]);
  assert.deepEqual(blocks.slice(0, 3).map(entry => entry.cache_control ? 'cached' : 'plain'),
    ['plain', 'plain', 'cached']);
  assert.deepEqual(blocks[2].cache_control, { type: 'ephemeral', ttl: '1h' });  // Refine's one-hour breakpoint
  assert.ok(blocks[3].text.startsWith('\n</chat-history>\n\n'));
  assert.ok(blocks[3].text.endsWith(f.parts.finalfence));
  assert.equal(blocks[3].cache_control, undefined);
});

test('unusable boundary metadata still splits the history at Refine separators, with no breakpoint moved', () => {
  const f = boot();
  const turns = ['[USER]\nOne.', '[ASSISTANT]\nTwo.', '[USER]\nThree.'];
  const { history } = historyOf(turns);
  for (const historyBoundaries of [undefined, [], [{ id: 'short', end: 3 }],
    historyOf(turns).boundaries.map(entry => ({ id: entry.id, end: entry.end + 40 }))]) {
    const blocks = plain(f.api.request({ text: 'x', history, historyBoundaries }).anthropicUser);
    assert.equal(blocks.length, 4);
    assert.equal(blocks[1].text, SEPARATOR + turns[1]);
    assert.equal(blocks[2].text, SEPARATOR + turns[2]);
    assert.equal(blocks[2].cache_control === undefined, false);
  }
});

test('a saved part overrides its default', () => {
  const f = boot({ refine_read_aloud_system_prompt: 'CUSTOM SPOKEN-WORD SYSTEM PROMPT',
    refine_read_aloud_message_preamble: '===== CUSTOM MESSAGE =====\n<message>\n{{message}}\n</message>' });
  const parts = f.api.parts();
  assert.deepEqual(Object.keys(parts).sort(), ['read_aloud_context', 'read_aloud_finalfence', 'read_aloud_message',
    'read_aloud_system']);
  assert.equal(parts.read_aloud_system, 'CUSTOM SPOKEN-WORD SYSTEM PROMPT');
  assert.equal(parts.read_aloud_message, '===== CUSTOM MESSAGE =====\n<message>\n{{message}}\n</message>');
  assert.equal(parts.read_aloud_context, f.parts.context);      // untouched parts keep their defaults
  assert.equal(parts.read_aloud_finalfence, f.parts.finalfence);
  const request = f.api.request({ text: 'Read me out.' });
  assert.equal(request.system, 'CUSTOM SPOKEN-WORD SYSTEM PROMPT');
  assert.match(request.user, /===== CUSTOM MESSAGE =====/);
  assert.equal(block(request.user, 'message'), 'Read me out.');
});

test('a saved part that lost its required placeholder falls back to the default', () => {
  const f = boot({ refine_read_aloud_message_preamble: 'a message with no slot',
    refine_read_aloud_context_preamble: 'history with no slot' });
  const parts = f.api.parts();
  assert.equal(parts.read_aloud_message, f.parts.message);
  assert.equal(parts.read_aloud_context, f.parts.context);
  const request = f.api.request({ text: 'Still readable.', history: 'Old turn.' });
  assert.equal(block(request.user, 'message'), 'Still readable.');
  assert.equal(block(request.user, 'chat-history'), 'Old turn.');
});

test('ownSettings starts from the shared defaults through the one resolver: Anthropic, claude-opus-5-5, medium thinking, whole history', () => {
  const f = boot();
  const s = plain(f.api.ownSettings());
  assert.deepEqual({ provider: s.provider, model: s.model, apiKey: s.apiKey, thinking: s.thinking,
    outputTokens: s.outputTokens, historyMode: s.historyMode, budgetKb: s.budgetKb },
  { provider: 'anthropic', model: 'claude-opus-5-5', apiKey: '', thinking: 'medium',
    outputTokens: 128000, historyMode: 'whole', budgetKb: 50 });
  assert.deepEqual(s.invalidFields, {});
});

test('ownSettings follows the saved Refine keys and refuses an unknown provider or thinking level', () => {
  const f = boot({ refine_provider: 'openrouter', refine_openrouter_api_key: 'offline-fixture-not-a-key',
    refine_openrouter_model: 'anthropic/claude-opus-5.5', refine_think_level: 'extreme',
    refine_history_mode: 'budgeted' });
  const settings = plain(f.api.ownSettings());
  assert.equal(settings.provider, 'openrouter');
  assert.equal(settings.model, 'anthropic/claude-opus-5.5');
  assert.equal(settings.apiKey, 'offline-fixture-not-a-key');
  assert.equal(settings.thinking, 'medium');       // 'extreme' is not one of Refine's levels
  assert.ok(settings.invalidFields.thinking, 'the substitution is marked, never silent');
  assert.equal(settings.historyMode, 'budgeted');
  assert.equal(boot({ refine_provider: 'no-such-provider' }).api.ownSettings().provider, 'anthropic');
  assert.equal(boot({ refine_history_mode: 'recent' }).api.ownSettings().historyMode, 'whole');
});

test('U32: no saved model resolves to the shared default, not the saved list head; an explicit override wins', () => {
  const listed = boot({ refine_provider: 'deepinfra', refine_deepinfra_models_list: '["first/model","second/model"]' });
  assert.equal(listed.api.ownSettings().model, 'zai-org/GLM-5.2', 'the shared default, as on every surface');
  const chosen = boot({ refine_provider: 'deepinfra', refine_deepinfra_models_list: '["first/model","second/model"]', refine_deepinfra_model: 'second/model' });
  assert.equal(chosen.api.ownSettings().model, 'second/model', 'an explicitly saved model id is the override');
  const empty = boot({ refine_provider: 'deepinfra', refine_deepinfra_models_list: '[]' });
  assert.equal(empty.api.ownSettings().model, 'zai-org/GLM-5.2');   // the shared default
  const broken = boot({ refine_provider: 'deepinfra', refine_deepinfra_models_list: 'not json' });
  assert.equal(broken.api.ownSettings().model, 'zai-org/GLM-5.2');
});

test('an item key carries the backend, conversation, message and part, defaulting to text', () => {
  const f = boot();
  assert.deepEqual(plain(f.api.itemKey({ backend: 'claude', conversation: 'conv-1', message: 'msg-1' })),
    { backend: 'claude', conversation: 'conv-1', message: 'msg-1', part: 'text' });
  assert.deepEqual(plain(f.api.itemKey({ backend: 'opencode', conversation: 'ses_1', message: 'msg_2',
    part: 'thinking:2' })), { backend: 'opencode', conversation: 'ses_1', message: 'msg_2', part: 'thinking:2' });
});

// The pop-over's speed control over a minimal fake page: just enough DOM for open(), an Audio stub that records its
// rates, and a fetch that answers a saved reading, so the select is exercised as the user's tap reaches it.
function fakePage({ duration = 3, phone = false, sourceDuration = null } = {}) {
  class Node {
    constructor(tag) {
      this.tagName = tag.toUpperCase(); this.children = []; this.parent = null; this.attrs = {}; this.dataset = {};
      this.className = ''; this.textContent = ''; this.disabled = false; this.hidden = false; this.value = ''; this.listeners = {};
      const self = this;
      this.classList = {
        toggle(c, on) { const s = new Set(self.className.split(' ').filter(Boolean)); if (on) s.add(c); else s.delete(c); self.className = [...s].join(' '); },
        add(c) { this.toggle(c, true); }, remove(c) { this.toggle(c, false); },
        contains(c) { return self.className.split(' ').includes(c); },
      };
    }
    setAttribute(k, v) { this.attrs[k] = String(v); if (k.startsWith('data-')) this.dataset[k.slice(5)] = String(v); }
    getAttribute(k) { return Object.hasOwn(this.attrs, k) ? this.attrs[k] : null; }
    append(...nodes) { for (const n of nodes) { n.parent = this; this.children.push(n); } }
    prepend(...nodes) { for (const n of nodes) n.parent = this; this.children.unshift(...nodes); }
    after(node) { node.parent = this.parent; this.parent.children.splice(this.parent.children.indexOf(this) + 1, 0, node); }
    replaceChildren(...nodes) { this.children = []; this.append(...nodes); }
    remove() { if (this.parent) this.parent.children = this.parent.children.filter(n => n !== this); this.parent = null; }
    addEventListener(type, f) { (this.listeners[type] ||= []).push(f); }
    removeEventListener(type, f) { this.listeners[type] = (this.listeners[type] || []).filter(g => g !== f); }
    focus() {}
    scrollIntoView() {}
    closest(selector) {
      const cls = selector.match(/^\.([\w-]+)/)?.[1];
      for (let node = this; node; node = node.parent) if (cls && node.className.split(' ').includes(cls)) return node;
      return null;
    }
    all() { return this.children.flatMap(n => [n, ...n.all()]); }
    querySelectorAll(sel) { const cls = sel.match(/^\.([\w-]+)/)[1]; return this.all().filter(n => n.className.split(' ').includes(cls)); }
    querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  }
  const audios = [];
  class Audio {
    get src() { return this._src || ''; }
    set src(value) { this._src = value; const seconds = sourceDuration?.(value); if (seconds > 0) this.duration = seconds; }
    constructor() { this.src = ''; this.readyState = 1; this.duration = duration; this.currentTime = 0; this.paused = true; this.ended = false;
      this.playbackRate = 1; this.defaultPlaybackRate = 1; audios.push(this); }
    play() { (this.plays ||= []).push({ src: this.src, at: this.currentTime });
      if (this.playError) { const error = this.playError; this.playError = null; return Promise.reject(error); }
      this.paused = false; this.ended = false; this.onplay?.(); return Promise.resolve(); }
    pause() { this.paused = true; this.onpause?.(); }
    removeAttribute() { this.src = ''; }
    load() {}
    addEventListener() {}
    removeEventListener() {}
  }
  const winListeners = {};
  const win = { Audio, getSelection: () => '', prompt: () => null,
    addEventListener(type, fn) { (winListeners[type] ||= []).push(fn); },
    removeEventListener(type, fn) { winListeners[type] = (winListeners[type] || []).filter(f => f !== fn); },
    fire(type) { for (const fn of winListeners[type] || []) fn(); } };
  const body = new Node('body');
  const listeners = {};
  const doc = { defaultView: win, body, hidden: false, createElement: tag => new Node(tag),
    getElementById: id => phone && id === 'm-mic' ? {} : null,
    addEventListener(type, fn) { (listeners[type] ||= []).push(fn); },
    removeEventListener(type, fn) { listeners[type] = (listeners[type] || []).filter(f => f !== fn); },
    fire(type) { for (const fn of listeners[type] || []) fn(); } };
  const item = { id: 'item-1', text: 'Hello there.', sourceHash: 'x', chunks: [{ text: 'Hello there.', chars: 12, seconds: 3, cached: true }] };
  const fetch = async (url) => {
    if (String(url).startsWith('/api/read-aloud/item')) return { ok: true, json: async () => ({ found: true, item, config: { configured: true, playbackRate: 1.35 } }) };
    return { ok: true, blob: async () => new Blob(['RIFF']), headers: { get: () => '3' }, json: async () => ({}) };
  };
  return { doc, body, audios, fetch, win, Node };
}

function bootPage(saved = {}, options = {}) {
  const page = fakePage(options), store = storage(saved);
  const context = { btoa, localStorage: store, fetch: page.fetch, Blob, URL, crypto: globalThis.crypto, TextEncoder,
    AbortController, URLSearchParams, setInterval, clearInterval, setTimeout, clearTimeout, navigator: options.navigator,
    opcDictation: options.dictation };
  if (options.document) {
    context.document = page.doc;
    // Startup only looks for marked settings hosts; the minimal selector stub handles classes, not attributes.
    page.doc.querySelectorAll = () => [];
  }
  vm.createContext(context);
  vm.runInContext(defaults + '\n' + core + '\n' + settings + '\n' + contextService + '\n' + readAloud, context, { filename: 'read-aloud.vm.js' });
  return { api: context.opcReadAloud, store, page, context };
}

async function settle() { for (let i = 0; i < 20; i++) await new Promise(r => setImmediate(r)); }

test('continuity: the actual sheet recovers on foreground and pageshow without overriding native Pause or Stop', async () => {
  const actions = {};
  const f = bootPage({}, { navigator: { audioSession: { type: 'auto' }, mediaSession: { setActionHandler(name, fn) { actions[name] = fn; } } } });
  try {
    const view = f.api.open({ doc: f.page.doc, backend: 'claude', conversation: 'c', message: 'foreground', text: 'Exact words.' });
    await settle();
    const audio = view.audio, source = audio.src;
    audio.currentTime = 1.25; f.page.doc.hidden = true; f.page.doc.fire('visibilitychange'); audio.pause();
    const plays = audio.plays.length;
    f.page.doc.hidden = false; f.page.doc.fire('visibilitychange'); f.page.win.fire('pageshow'); await settle();
    assert.equal(audio.src, source); assert.equal(audio.currentTime, 1.25);
    assert.equal(audio.plays.length, plays + 1); assert.equal(audio.paused, false);
    actions.pause();
    f.page.doc.fire('visibilitychange'); f.page.win.fire('pageshow'); await settle();
    assert.equal(audio.paused, true); assert.equal(audio.plays.length, plays + 1);
    actions.play(); await settle(); assert.equal(audio.paused, false);
    actions.stop(); await settle();
    assert.equal(f.api.current, null);
    assert.ok(Object.values(actions).every(value => value === null), 'closing releases only this sheet’s registered actions');
    const stopped = audio.plays.length;
    f.page.doc.fire('visibilitychange'); f.page.win.fire('pageshow'); await settle();
    assert.equal(audio.plays.length, stopped);
  } finally { f.api.close(); }
});

test('continuity: native Pause while a saved reading is loading prevents its first automatic play', async () => {
  const actions = {}, f = bootPage({}, { navigator: { mediaSession: { setActionHandler(name, fn) { actions[name] = fn; } } } });
  let release;
  const fetch = f.context.fetch;
  f.context.fetch = (url, init) => String(url).startsWith('/api/read-aloud/item?')
    ? new Promise(resolve => { release = () => resolve(fetch(url, init)); }) : fetch(url, init);
  try {
    const view = f.api.open({ doc: f.page.doc, backend: 'claude', conversation: 'c', message: 'held', text: 'Exact words.' });
    actions.pause(); release(); await settle();
    assert.ok(view.player); assert.equal(view.audio.paused, true); assert.equal(view.player.playing, false);
    actions.play(); await settle(); assert.equal(view.audio.paused, false);
  } finally { f.api.close(); }
});

for (const heldCue of [false, true]) test('continuity: foreground return releases an interrupted optional lead-in' + (heldCue ? ' whose fetch is still pending' : ' that already started'), async () => {
  const rig = documentRig({ holdCue: heldCue, saved: { pane_read_aloud_lead_ins_v1: 'on' }, seconds: 30 });
  const spec = { ...NATIVE, text: 'Exact body words.', part: 'text' };
  rig.save(spec);
  const view = rig.api.open({ ...spec, doc: rig.page.doc });
  try {
    await until(() => heldCue ? rig.cueWaits.length === 1 && view.player : rig.urls.get(view.audio.src)?.role === 'cue');
    rig.page.doc.hidden = true; rig.page.doc.fire('visibilitychange'); view.audio.pause();
    rig.page.doc.hidden = false; rig.page.doc.fire('visibilitychange'); await settle();
    await until(() => rig.urls.get(view.audio.src)?.role === 'reading' && view.player.playing);
    const source = view.audio.src;
    if (heldCue) { rig.cueWaits[0].release(); await settle(); }
    assert.equal(view.audio.src, source); assert.equal(rig.page.audios.length, 1);
    assert.equal(view.item.text, '## Saved topic\n\nExact saved words.');
    assert.equal(rig.posts.length, 0);
  } finally { rig.close(); await settle(); }
});

test('speaker route defaults before unlock and every body play, with one live choice in player and phone settings', async () => {
  const calls = [], session = { get type() { return this.value; }, set type(v) { this.value = v; calls.push(v); } };
  const f = bootPage({}, { phone: true, navigator: { audioSession: session }, document: true });
  try {
    const view = f.api.open({ doc: f.page.doc, backend: 'claude', conversation: 'c1', message: 'route', text: 'Hello.' });
    assert.equal(session.type, 'playback', 'policy is requested synchronously before the unlock');
    const first = f.page.body.querySelector('.ra-route-toggle');
    assert.equal(first.textContent, 'Loud speaker');
    assert.equal(first.attrs['aria-pressed'], 'false');
    await settle();
    assert.ok(view.player.playing);
    const host = new f.page.Node('div'); f.page.body.append(host);
    f.api.settingsPanel(host, { doc: f.page.doc });
    assert.equal(f.page.body.querySelectorAll('.ra-route-toggle').length, 2);
    first.onclick();
    assert.equal(session.type, 'play-and-record');
    assert.equal(f.store.getItem('pane_read_aloud_route_v1'), 'earpiece');
    assert.ok(f.page.body.querySelectorAll('.ra-route-toggle').every(n => n.textContent === 'Earpiece requested'));
    assert.match(f.page.body.querySelector('.ra-route-note').textContent, /cannot force or verify the earpiece/);
    const audio = f.page.audios[0];
    assert.equal(audio.paused, false, 'switching route never restarts or pauses the reading');
    assert.equal(f.page.audios.length, 1);
    first.onclick();
    session.value = 'play-and-record';  // an interruption changed platform state
    f.page.doc.fire('visibilitychange');
    assert.equal(session.type, 'playback', 'foreground return restores the chosen policy');
    f.page.doc.fire('visibilitychange');  // the requested type can stay unchanged while iOS changes the underlying route
    assert.deepEqual(calls.slice(-2), ['auto', 'playback'], 'recovery forces WebKit to reapply an unchanged override');
    view.player.toggle(); session.value = 'play-and-record'; view.player.toggle(); await settle();
    assert.equal(session.type, 'playback', 'resume reapplies it too');
    session.value = 'play-and-record'; view.player.restart(); await settle();
    assert.equal(session.type, 'playback', 'restart also uses the same owner');
    assert.ok(calls.filter(v => v === 'playback').length >= 5);
  } finally { f.api.close(); }
});

test('earpiece preference survives reload without acquiring a microphone; unsupported or refused routing remains honest', async () => {
  for (const navigator of [undefined, { audioSession: { get type() { return 'auto'; }, set type(_) { throw Error('refused'); } } },
    { audioSession: { get type() { return 'auto'; }, set type(_) {} } }]) {
    const f = bootPage({ pane_read_aloud_route_v1: 'earpiece' }, { phone: true, navigator });
    try {
      f.api.open({ doc: f.page.doc, backend: 'claude', conversation: 'c1', message: 'route', text: 'Hello.' });
      await settle();
      assert.equal(f.api.audioRoute(), 'earpiece');
      assert.equal(f.page.body.querySelector('.ra-route-toggle').textContent, 'Earpiece requested');
      assert.match(f.page.body.querySelector('.ra-route-note').textContent, /cannot select|refused|did not accept/);
      assert.equal(f.page.audios[0].paused, false, 'a routing limitation never refuses otherwise usable speech');
      assert.equal(f.page.audios.length, 1);
    } finally { f.api.close(); }
  }
  const f = bootPage();
  f.context.localStorage = { getItem() { throw Error('storage unavailable'); }, setItem() { throw Error('storage unavailable'); } };
  assert.equal(f.api.audioRoute(), 'speaker');
  f.api.chooseAudioRoute('earpiece');
  assert.equal(f.api.audioRoute(), 'earpiece', 'an unavailable store still permits a choice for this page');
});

test('audible playback waits for the microphone handoff; close during that wait cannot start stale speech', async () => {
  for (const close of [false, true]) {
    let release, handoffs = 0;
    const held = new Promise(resolve => { release = resolve; });
    const writes = [], session = { value: 'auto', get type() { return this.value; }, set type(value) { this.value = value; writes.push(value); } };
    const f = bootPage({}, { navigator: { audioSession: session }, dictation: { preparePlayback() { handoffs++; return held; } } });
    const audioPlays = [];
    const view = f.api.open({ doc: f.page.doc, backend: 'claude', conversation: 'c1', message: 'gate', text: 'Hello.' });
    assert.deepEqual(writes, [], 'do not change session type while the microphone is still flushing');
    const audio = f.page.audios[0], play = audio.play.bind(audio);
    audio.play = () => { audioPlays.push({ src: audio.src, type: session.type }); return play(); };
    await settle();
    assert.equal(audioPlays.length, 0, 'only the synchronous silent unlock ran before the mic released');
    assert.ok(handoffs >= 2, 'open and the actual part both consult the recorder');
    if (close) f.api.close();
    session.type = 'play-and-record';
    release(); await settle();
    assert.equal(audioPlays.length, close ? 0 : 1);
    if (!close) {
      assert.equal(audioPlays[0].type, 'playback');
      assert.ok(view.player.playing);
      f.api.close();
    }
  }
});

test('a genuine enumerated receiver uses setSinkId on the same element, and Speaker clears that sink', async () => {
  let enumerations = 0;
  const f = bootPage({}, { phone: true, navigator: { audioSession: { type: 'auto' }, mediaDevices: {
    enumerateDevices: async () => { enumerations++; return [{ kind: 'audioinput', label: 'Receiver microphone', deviceId: 'not-an-output' },
      { kind: 'audiooutput', label: 'Earpiece Speaker', deviceId: 'receiver-output' }]; },
  } } });
  const sinks = [];
  f.page.win.Audio.prototype.setSinkId = async function(id) { sinks.push(id); this.sinkId = id; };
  try {
    const view = f.api.open({ doc: f.page.doc, backend: 'claude', conversation: 'c1', message: 'sinks', text: 'Hello.' });
    await settle();
    assert.equal(enumerations, 0, 'the default does not need device permission or enumeration');
    const audio = view.audio, src = audio.src;
    f.api.chooseAudioRoute('earpiece'); await settle();
    assert.deepEqual(sinks, ['receiver-output']);
    assert.equal(audio.sinkId, 'receiver-output');
    assert.match(f.page.body.querySelector('.ra-route-note').textContent, /Earpiece output accepted/);
    assert.equal(f.context.navigator.audioSession.type, 'play-and-record');
    f.api.chooseAudioRoute('speaker'); await settle();
    assert.deepEqual(sinks, ['receiver-output', '']);
    assert.equal(audio.src, src);
    assert.equal(f.page.audios.length, 1);
    assert.equal(f.context.navigator.audioSession.type, 'playback');
  } finally { f.api.close(); }
});

test('missing and refused receiver outputs are disclosed, and a delayed sink selection cannot beat a later Speaker tap', async () => {
  for (const mode of ['missing', 'refused', 'delayed']) {
    let release;
    const f = bootPage({}, { phone: true, navigator: { audioSession: { type: 'auto' }, mediaDevices: {
      enumerateDevices: async () => mode === 'missing' ? [] : [{ kind: 'audiooutput', label: 'Receiver', deviceId: 'receiver' }],
    } } });
    f.page.win.Audio.prototype.setSinkId = async function(id) {
      if (mode === 'refused') throw Error('not permitted');
      if (id && mode === 'delayed') await new Promise(resolve => { release = resolve; });
      this.sinkId = id;
    };
    try {
      const view = f.api.open({ doc: f.page.doc, backend: 'claude', conversation: 'c1', message: 'sinks', text: 'Hello.' });
      await settle();
      f.api.chooseAudioRoute('earpiece'); await settle();
      if (mode === 'delayed') {
        f.api.chooseAudioRoute('speaker'); release(); await settle();
        assert.equal(view.audio.sinkId, '');
        assert.equal(f.page.body.querySelector('.ra-route-toggle').textContent, 'Loud speaker');
        assert.doesNotMatch(f.page.body.querySelector('.ra-route-note').textContent, /Earpiece output accepted/);
      } else assert.match(f.page.body.querySelector('.ra-route-note').textContent, /No earpiece output|could not select/);
      assert.ok(view.player.playing, 'a limited receiver selector does not stop usable audio');
    } finally { f.api.close(); }
  }
});

test('the speed select is enabled from the moment the pop-over opens, set to 1.35× by default', async () => {
  const f = bootPage();
  f.api.open({ doc: f.page.doc, backend: 'claude', conversation: 'c1', message: 'm1', text: 'Hello there.' });
  try {
    const rate = f.page.body.querySelector('.ra-rate');
    assert.equal(rate.tagName, 'SELECT');
    assert.equal(rate.disabled, false);
    assert.equal(rate.value, '1.35');
    assert.deepEqual(rate.children.map(o => o.value), ['0.75', '1', '1.1', '1.2', '1.25', '1.35', '1.5', '1.75', '2']);
    await settle();
    assert.equal(rate.disabled, false);                   // still live once the saved reading is playing
    assert.equal(f.page.audios[0].playbackRate, 1.35);
  } finally { f.api.close(); }
});

test('choosing a speed changes the playing audio at once and is kept for the next replay', async () => {
  const f = bootPage();
  f.api.open({ doc: f.page.doc, backend: 'claude', conversation: 'c1', message: 'm1', text: 'Hello there.' });
  try {
    await settle();
    const rate = f.page.body.querySelector('.ra-rate'), audio = f.page.audios[0];
    rate.value = '1.75'; rate.onchange();
    assert.equal(audio.playbackRate, 1.75);
    assert.equal(audio.defaultPlaybackRate, 1.75);
    assert.equal(f.store.getItem('pane_read_aloud_rate_v1'), '1.75');
  } finally { f.api.close(); }
  f.api.open({ doc: f.page.doc, backend: 'claude', conversation: 'c1', message: 'm1', text: 'Hello there.' });
  try {
    assert.equal(f.page.body.querySelector('.ra-rate').value, '1.75');
    await settle();
    assert.equal(f.page.audios[1].playbackRate, 1.75);  // the replay of the saved reading plays at the kept speed
  } finally { f.api.close(); }
});

test('a speed chosen before playback starts (while the reading loads) is the one it plays at', async () => {
  const f = bootPage();
  f.api.open({ doc: f.page.doc, backend: 'claude', conversation: 'c1', message: 'm1', text: 'Hello there.' });
  try {
    const rate = f.page.body.querySelector('.ra-rate');
    rate.value = '0.75'; rate.onchange();
    await settle();
    assert.equal(f.page.body.querySelector('.ra-rate').value, '0.75');
    assert.equal(f.page.audios[0].playbackRate, 0.75);
  } finally { f.api.close(); }
});

test('no Read Aloud model chosen: the rewrite keeps Refine\'s provider, model and key exactly', () => {
  const f = boot({ refine_provider: 'anthropic', refine_anthropic_api_key: 'k-ant', refine_openrouter_api_key: 'k-or' });
  const refine = f.api.ownSettings();
  assert.equal(f.api.withChoice(refine, null), refine);
  assert.equal(f.api.withChoice(refine, { provider: 'anthropic', model: 'claude-opus-5-5' }), refine);
});

test('a Read Aloud model override switches provider, model and that provider\'s Refine key; thinking stays', () => {
  const f = boot({ refine_provider: 'anthropic', refine_anthropic_api_key: 'k-ant', refine_openrouter_api_key: ' k-or ',
    refine_think_level: 'high', refine_openrouter_models_list: '["anthropic/claude-opus-5.5","x-ai/grok-5"]' });
  const s = f.api.withChoice(f.api.ownSettings(), { provider: 'openrouter', model: 'x-ai/grok-5' });
  assert.deepEqual([s.provider, s.model, s.apiKey, s.thinking, s.outputTokens, s.readAloudModel],
    ['openrouter', 'x-ai/grok-5', 'k-or', 'high', catalog.refine.output_policies.default.default_tokens, true]);
  const first = f.api.withChoice(f.api.ownSettings(), { provider: 'openrouter', model: null });
  assert.equal(first.model, 'anthropic/claude-opus-5.5');           // provider only: the resolver's model
  assert.deepEqual(plain(f.api.refineModels('deepinfra')), ['zai-org/GLM-5.2']);
});

test('a Read Aloud thinking level applies on its own or with its own model; an unknown level is ignored', () => {
  const f = boot({ refine_provider: 'anthropic', refine_anthropic_api_key: 'k-ant', refine_openrouter_api_key: 'k-or', refine_think_level: 'medium' });
  const alone = f.api.withChoice(f.api.ownSettings(), { provider: null, model: null, thinking: 'max' });
  assert.deepEqual([alone.provider, alone.model, alone.apiKey, alone.thinking, alone.readAloudModel, alone.readAloudThinking],
    ['anthropic', 'claude-opus-5-5', 'k-ant', 'max', undefined, true]);  // Refine's model and key, its own level
  const both = f.api.withChoice(f.api.ownSettings(), { provider: 'openrouter', model: 'x-ai/grok-5', thinking: 'low' });
  assert.deepEqual([both.provider, both.model, both.apiKey, both.thinking], ['openrouter', 'x-ai/grok-5', 'k-or', 'low']);
  const odd = f.api.withChoice(f.api.ownSettings(), { provider: null, model: null, thinking: 'extreme' });
  assert.equal(odd.thinking, 'medium');
  // The desktop passes the editor's own Refine settings; the override wins over them the same way.
  assert.equal(f.api.withChoice({ ...f.api.ownSettings(), thinking: 'xhigh' }, { thinking: 'low' }).thinking, 'low');
});

test('U32 §7 player scope: local playback toggles never touch the shared rewrite settings; the shared choice applies over them; a running reading keeps its captured settings', async () => {
  const p = pipeline();
  let sharedChoice = null;
  const settingsPosts = [];
  const wrappedFetch = async (url, init = {}) => {
    if (String(url) === '/api/read-aloud/settings') {
      if (init.method === 'POST') settingsPosts.push(init.body ? JSON.parse(init.body) : null);
      return { ok: true, status: 200, json: async () => plain({ rewrite: sharedChoice, key: { set: true, masked: '…key' },
        voiceId: 'v', voiceName: 'Voice', modelId: 'eleven_multilingual_v2', defaultModelId: 'eleven_multilingual_v2', voices: [], models: [] }) };
    }
    return p.fetch(url, init);
  };
  const f = bootWith(wrappedFetch, null, {}, { refine_provider: 'openrouter', refine_openrouter_api_key: 'k-or',
    refine_openrouter_model: 'anthropic/claude-opus-5.5', refine_think_level: 'low' });
  const short = { backend: 'claude', conversation: 'scope', message: 'm1', text: 'One pass of words.', contextNote: 'none' };

  // 1. The rewrite uses Refine's own settings through the one resolver.
  await f.api.rewrite(short).promise; await settle();
  assert.equal(p.requests.length, 1);
  assert.equal(p.requests[0].model, 'anthropic/claude-opus-5.5');
  assert.equal(p.requests[0].reasoning.effort, 'low');

  // 2. Local playback choices (rate, default-off Auto-play, default-on spoken lead-ins) change
  //    only this origin's playback: no shared-settings POST happens, and the next rewrite is unchanged.
  f.store.setItem('pane_read_aloud_rate_v1', '2');
  f.store.setItem('pane_read_aloud_autoplay_v1', 'on');
  f.store.setItem('pane_read_aloud_lead_ins_v1', 'off');
  await f.api.rewrite({ ...short, message: 'm2' }).promise; await settle();
  assert.deepEqual(settingsPosts, [], 'a local toggle never routes through the shared settings');
  assert.equal(p.requests.length, 2);
  assert.equal(p.requests[1].model, 'anthropic/claude-opus-5.5');
  assert.equal(p.requests[1].reasoning.effort, 'low');

  // 3. The shared server rewrite choice applies over the page's settings, not shadowed by them.
  sharedChoice = { provider: 'openrouter', model: 'x-ai/grok-5', thinking: 'max' };
  await f.api.rewrite({ ...short, message: 'm3' }).promise; await settle();
  assert.equal(p.requests.length, 3);
  assert.equal(p.requests[2].model, 'x-ai/grok-5');
  assert.equal(p.requests[2].reasoning.effort, 'max');

  // 4. An activated reading keeps the settings it captured: edits while its provider call is
  //    pending do not reach it; only the next reading takes them.
  sharedChoice = null;
  const release = p.hold(3);
  const held = f.api.rewrite({ ...short, message: 'm4' });
  await settle();
  f.store.setItem('refine_think_level', 'xhigh');
  f.store.setItem('refine_openrouter_model', 'another/model');
  sharedChoice = { provider: 'openrouter', model: 'x-ai/grok-5', thinking: 'max' };
  release();
  await held.promise; await settle();
  assert.equal(p.requests.length, 4);
  assert.equal(p.requests[3].model, 'anthropic/claude-opus-5.5', 'the running reading keeps its captured model');
  assert.equal(p.requests[3].reasoning.effort, 'low', 'and its captured thinking level');
  await f.api.rewrite({ ...short, message: 'm5' }).promise; await settle();
  assert.equal(p.requests.length, 5);
  assert.equal(p.requests[4].model, 'x-ai/grok-5', 'the next reading takes the new shared choice');
  assert.equal(p.requests[4].reasoning.effort, 'max');
});

test('the rewrite job sends the Read Aloud thinking level to the provider and saves it with the reading', async () => {
  const calls = [];
  const fetch = async (url, init = {}) => {
    calls.push({ url: String(url), body: init.body ? JSON.parse(init.body) : null });
    const json = data => ({ ok: true, status: 200, json: async () => data });
    if (String(url) === '/api/read-aloud/settings') return json({ rewrite: { provider: null, model: null, thinking: 'max' } });
    if (String(url).startsWith('https://openrouter.ai/')) return json({ choices: [{ finish_reason: 'stop', message: { content: 'Spoken words.' } }] });
    if (String(url) === '/api/read-aloud/item') return json({ found: true, item: { id: 'item-1', text: 'Spoken words.',
      sourceHash: calls.at(-1).body.sourceHash, createdAt: 100, chunks: [{ index: 0, text: 'Spoken words.', chars: 13 }] } });
    throw new Error('unexpected ' + url);
  };
  const context = { btoa, fetch, crypto: globalThis.crypto, TextEncoder, AbortController, URLSearchParams, setInterval, clearInterval, setTimeout, clearTimeout,
    localStorage: storage({ refine_provider: 'openrouter', refine_openrouter_api_key: 'k-or', refine_openrouter_model: 'anthropic/claude-opus-5.5', refine_think_level: 'low' }) };
  vm.createContext(context);
  vm.runInContext(defaults + '\n' + core + '\n' + settings + '\n' + contextService + '\n' + readAloud, context, { filename: 'read-aloud.vm.js' });
  await context.opcReadAloud.rewrite({ backend: 'claude', conversation: 'c1', message: 'm1', text: 'Hello there.', contextNote: 'none' }).promise;
  const provider = calls.find(c => c.url.startsWith('https://openrouter.ai/'));
  assert.deepEqual(plain(provider.body.reasoning), { effort: 'max' });          // not Refine's 'low'
  assert.equal(provider.body.model, 'anthropic/claude-opus-5.5');              // the model stays Refine's
  assert.equal(calls.find(c => c.url === '/api/read-aloud/item').body.meta.thinking, 'max');
});

function settingsPage(views) {
  const page = fakePage(), store = storage(), calls = [];
  const fetch = async (url, init = {}) => {
    calls.push({ url: String(url), method: init.method, body: init.body ? JSON.parse(init.body) : null });
    const answer = views[String(url)];
    const data = typeof answer === 'function' ? answer(calls.at(-1).body) : answer;
    return { ok: !(data && data.error && data.status), status: data && data.status && data.error ? 502 : 200, json: async () => data };
  };
  const context = { btoa, localStorage: store, fetch, URLSearchParams, setTimeout, clearTimeout };
  vm.createContext(context);
  vm.runInContext(defaults + '\n' + core + '\n' + settings + '\n' + contextService + '\n' + readAloud, context, { filename: 'read-aloud.vm.js' });
  return { api: context.opcReadAloud, page, calls, store };
}

test('phone/pop-over prompt reset removes only Read Aloud overrides and never regenerates or changes Refine', async () => {
  const f = settingsPage({ '/api/read-aloud/settings': VIEW });
  f.store.setItem('refine_read_aloud_system_prompt', 'old plain-text prompt');
  f.store.setItem('refine_read_aloud_final_fence', 'old fence');
  f.store.setItem('refine_system_prompt', 'my own Refine prompt');
  const host = f.page.doc.createElement('div');
  f.api.settingsPanel(host, { doc: f.page.doc, open: true });
  await settle();
  const before = f.calls.length;
  host.all().find(n => n.tagName === 'BUTTON' && n.textContent === 'Restore Read Aloud prompt defaults').onclick();
  assert.equal(f.store.getItem('refine_read_aloud_system_prompt'), null);
  assert.equal(f.store.getItem('refine_read_aloud_final_fence'), null);
  assert.equal(f.store.getItem('refine_system_prompt'), 'my own Refine prompt');
  assert.equal(f.calls.length, before);
  assert.match(host.querySelector('.ra-set-status').textContent, /restored in this browser.*Regenerate/);
});

const VIEW = { configured: true, key: { set: true, masked: '…WXYZ' }, voiceId: 'v-old', voiceName: 'Rachel', modelId: 'eleven_multilingual_v2',
  configPath: '/private-fixture/elevenlabs.json',
  defaultModelId: 'eleven_multilingual_v2', rewrite: { provider: null, model: null }, voices: [{ id: 'v-old', name: 'Rachel' }],
  models: [{ id: 'eleven_multilingual_v2', name: 'Eleven Multilingual v2' }, { id: 'eleven_v3', name: 'Eleven v3' }], modelsFromAccount: false };

test('the settings section reads nothing until opened, then shows the masked key and today\'s choices', async () => {
  const f = settingsPage({ '/api/read-aloud/settings': VIEW });
  const host = f.page.doc.createElement('div');
  const panel = f.api.settingsPanel(host, { doc: f.page.doc });
  assert.equal(f.calls.length, 0);
  panel.box.open = true; for (const fn of panel.box.listeners.toggle) fn();
  await settle();
  const one = cls => host.querySelector('.' + cls);
  assert.equal(one('ra-set-keynow').textContent, 'Saved · …WXYZ');
  assert.equal(one('ra-set-key').value, '');                       // the key itself is never filled back in
  assert.equal(one('ra-set-rewrite').value, '');                   // Same as Refine
  assert.equal(one('ra-set-voice').value, 'v-old');
  assert.deepEqual(one('ra-set-voice').children.map(o => o.textContent), ['Rachel']);
  assert.equal(one('ra-set-model').value, 'eleven_multilingual_v2');
  assert.deepEqual(f.calls.map(c => c.method + ' ' + c.url), ['GET /api/read-aloud/settings']);
});

test('↻ Load voices fills the picker from the account and a pick is saved server-side with its name', async () => {
  const loaded = { ...VIEW, voices: [{ id: 'v-a', name: 'Adam', category: 'cloned' }, { id: 'v-old', name: 'Rachel', category: 'premade' }] };
  const f = settingsPage({ '/api/read-aloud/settings': body => (body ? { ...loaded, voiceId: body.voiceId, voiceName: body.voiceName } : VIEW),
    '/api/read-aloud/settings/catalog': loaded });
  const host = f.page.doc.createElement('div');
  f.api.settingsPanel(host, { doc: f.page.doc, open: true });
  await settle();
  const button = text => host.all().find(n => n.tagName === 'BUTTON' && n.textContent === text);
  button('↻ Load voices').onclick();
  await settle();
  const voice = host.querySelector('.ra-set-voice');
  assert.deepEqual(voice.children.map(o => o.value), ['v-a', 'v-old']);
  voice.value = 'v-a'; voice.onchange();
  await settle();
  assert.deepEqual(plain(f.calls.at(-1)), { url: '/api/read-aloud/settings', method: 'POST', body: { schemaVersion: 1, voiceId: 'v-a', voiceName: 'Adam' } });
  assert.equal(host.querySelector('.ra-set-status').textContent, 'Voice Adam saved');
});

test('voice settings: an uncached account list loads automatically on opening, with a real saved choice and configuration home', async () => {
  const loaded = { ...VIEW, voices: [{ id: 'v-old', name: 'Rachel' }, { id: 'v-new', name: 'Narrator' }] };
  const f = settingsPage({ '/api/read-aloud/settings': { ...VIEW, voices: null },
    '/api/read-aloud/settings/catalog': loaded });
  const host = f.page.doc.createElement('div');
  f.api.settingsPanel(host, { doc: f.page.doc, open: true }); await settle();
  assert.deepEqual(f.calls.map(call => call.method + ' ' + call.url),
    ['GET /api/read-aloud/settings', 'POST /api/read-aloud/settings/catalog']);
  assert.deepEqual(host.querySelector('.ra-set-voice').children.map(option => option.textContent), ['Rachel', 'Narrator']);
  assert.equal(host.querySelector('.ra-set-voice').value, 'v-old');
  assert.match(host.querySelector('.ra-set-config-location').textContent, /private-fixture\/elevenlabs\.json/);
  assert.match(host.querySelector('.ra-set-voice-status').textContent, /2 account voices/);
});

test('voice settings: unavailable or malformed voice lists keep the saved choice and the last-good account list', async () => {
  for (const response of [{ status: 'tts-unavailable', error: 'Account offline' }, {}]) {
    const f = settingsPage({ '/api/read-aloud/settings': VIEW, '/api/read-aloud/settings/catalog': response });
    const host = f.page.doc.createElement('div');
    const panel = f.api.settingsPanel(host, { doc: f.page.doc, open: true }); await settle();
    host.all().find(node => node.textContent === '↻ Load voices').onclick(); await settle();
    assert.equal(panel.view.voiceId, 'v-old');
    assert.equal(host.querySelector('.ra-set-voice').value, 'v-old');
    assert.deepEqual(host.querySelector('.ra-set-voice').children.map(option => option.textContent), ['Rachel']);
    assert.match(host.querySelector('.ra-set-voice-status').textContent, /unavailable.*saved choice.*kept/i);
    assert.equal(host.querySelector('.ra-set-voice').disabled, false);
  }
});

test('voice settings: a successful voice save changes future cues without replacing current speech or saved readings', async () => {
  let selected = 'voice-a';
  const rig = documentRig({ cueVoice: () => selected, seconds: 30,
    saved: { pane_read_aloud_autoplay_v1: 'on', pane_read_aloud_lead_ins_v1: 'on' } });
  const first = { ...NATIVE, time: null, message: 'voice-before', text: 'First source.' };
  const next = { ...NATIVE, time: null, message: 'voice-after', text: 'New source after the voice save.' };
  rig.save(first);
  const originalFetch = rig.context.fetch;
  rig.context.fetch = (url, init = {}) => {
    if (String(url) !== '/api/read-aloud/settings') return originalFetch(url, init);
    const body = init.body ? JSON.parse(init.body) : null;
    if (body?.voiceId) selected = body.voiceId;
    return rig.json({ ...VIEW, voiceId: selected, voiceName: selected === 'voice-a' ? 'Alpha' : 'Beta',
      voices: [{ id: 'voice-a', name: 'Alpha' }, { id: 'voice-b', name: 'Beta' }] });
  };
  const playlist = { kind: 'rounds', state: () => ({ next: true, labels: { next: 'Next', markNext: 'Read & next' } }), go() {} };
  let view = rig.api.open({ ...first, doc: rig.page.doc, playlist });
  try {
    await u60Body(rig, view); endPageAudio(view.audio);
    await until(() => rig.urls.get(view.audio.src)?.role === 'cue');
    const oldCue = view.audio.src, oldWords = view.item.text;
    assert.equal(rig.urls.get(oldCue).selectedVoice, 'voice-a');
    const host = rig.page.doc.createElement('div'); rig.page.body.append(host);
    rig.api.settingsPanel(host, { doc: rig.page.doc, open: true }); await settle();
    const select = host.querySelector('.ra-set-voice'); select.value = 'voice-b'; select.onchange(); await settle();
    assert.equal(selected, 'voice-b');
    assert.match(host.querySelector('.ra-set-status').textContent, /Voice Beta saved/);
    assert.equal(view.audio.src, oldCue, 'the settings save never interrupts or replaces current speech');
    assert.equal(view.item.text, oldWords);
    rig.save(next);
    view = rig.api.open({ ...next, audio: view.audio, doc: rig.page.doc, playlist });
    await u60Body(rig, view); endPageAudio(view.audio);
    await until(() => rig.urls.get(view.audio.src)?.role === 'cue');
    assert.equal(rig.urls.get(view.audio.src).selectedVoice, 'voice-b', 'there is no stale page-global countdown clip');
    assert.ok(rig.revoked.includes(oldCue), 'the previous cue URL is released by its owner');
    assert.equal(rig.page.audios.length, 1);
  } finally { rig.close(); await settle(); }
});

test('a pasted key is sent once and cleared from the field; the rewrite model saves provider and model', async () => {
  const f = settingsPage({ '/api/read-aloud/settings': body => ({ ...VIEW, ...(body && body.rewriteProvider ? { rewrite: { provider: body.rewriteProvider, model: body.rewriteModel } } : {}) }) });
  const host = f.page.doc.createElement('div');
  f.api.settingsPanel(host, { doc: f.page.doc, open: true });
  await settle();
  const key = host.querySelector('.ra-set-key');
  key.value = ' sk_new0123456789abcdef ';
  host.all().find(n => n.textContent === 'Save key').onclick();
  await settle();
  assert.deepEqual(plain(f.calls.at(-1).body), { schemaVersion: 1, apiKey: 'sk_new0123456789abcdef' });
  assert.equal(key.value, '');
  const rewrite = host.querySelector('.ra-set-rewrite');
  rewrite.value = 'deepinfra|zai-org/GLM-5.2'; rewrite.onchange();
  await settle();
  assert.deepEqual(plain(f.calls.at(-1).body), { schemaVersion: 1, rewriteProvider: 'deepinfra', rewriteModel: 'zai-org/GLM-5.2' });
  rewrite.value = ''; rewrite.onchange();
  await settle();
  assert.deepEqual(plain(f.calls.at(-1).body), { schemaVersion: 1, rewriteProvider: '' });
});

test('the rewrite thinking select offers Refine\'s levels, shows the saved one and saves its own field', async () => {
  let saved = null;
  const f = settingsPage({ '/api/read-aloud/settings': body => {
    if (body && 'rewriteThinking' in body) saved = body.rewriteThinking || null;
    return { ...VIEW, rewrite: { provider: null, model: null, thinking: saved } };
  } });
  saved = 'high';
  const host = f.page.doc.createElement('div');
  f.api.settingsPanel(host, { doc: f.page.doc, open: true });
  await settle();
  const think = host.querySelector('.ra-set-thinking');
  assert.deepEqual(think.children.map(o => o.value), ['', 'low', 'medium', 'high', 'xhigh', 'max']);
  assert.equal(think.value, 'high');
  think.value = 'max'; think.onchange();
  await settle();
  assert.deepEqual(plain(f.calls.at(-1).body), { schemaVersion: 1, rewriteThinking: 'max' });
  assert.equal(host.querySelector('.ra-set-status').textContent, 'Rewrite thinking max saved');
  assert.equal(host.querySelector('.ra-set-rewrite').value, '');   // the model stays Same as Refine
  think.value = ''; think.onchange();
  await settle();
  assert.deepEqual(plain(f.calls.at(-1).body), { schemaVersion: 1, rewriteThinking: '' });
  assert.equal(think.value, '');
});

// −10s / +10s over a saved item's parts: the real player (createPlayer) over an audio stub whose metadata arrives a
// turn after its src changes, and a fetch that can hold one part's synthesis back until the test releases it.
function skipRig({ seconds = [30, 30, 30], header = seconds, chars = null, held = [] } = {}) {
  class Audio {
    constructor() { this._src = ''; this.readyState = 0; this.duration = NaN; this.currentTime = 0; this.paused = true; this.error = null;
      this.playbackRate = 1; this.defaultPlaybackRate = 1; this.listeners = {}; }
    get src() { return this._src; }
    set src(v) { this._src = v; this.load(); }
    addEventListener(t, f) { (this.listeners[t] ||= []).push(f); }
    removeEventListener(t, f) { this.listeners[t] = (this.listeners[t] || []).filter(g => g !== f); }
    play() { this.paused = false; if (!this.hung) return Promise.resolve(); this.onplay?.(); return new Promise(() => {}); }
    pause() { this.paused = true; }
    removeAttribute() { this._src = ''; }
    // hang: while set, a load never gets anything, as on a stalled phone: play was asked for, and no sound comes.
    load() {
      const v = this._src;
      this.readyState = 0; this.currentTime = 0; this.ended = false; this.hung = !!this.hang;
      if (!this.hung) setImmediate(() => { if (this._src === v && !this.hung) { this.readyState = 1; for (const f of this.listeners.loadedmetadata || []) f(); } });
    }
  }
  const release = new Map(), fetched = [];
  const fetch = async (url, init) => {
    const { chunk } = JSON.parse(init.body);
    fetched.push(chunk);
    if (held.includes(chunk)) await new Promise((resolve, reject) => release.set(chunk, error => error ? reject(error) : resolve()));
    return { ok: true, blob: async () => new Blob(['part ' + chunk]), headers: { get: k => (k === 'X-Read-Aloud-Seconds' ? String(header[chunk]) : null) } };
  };
  const context = { btoa, localStorage: storage(), fetch, Blob, URL, setTimeout, clearTimeout, setInterval, clearInterval };
  vm.createContext(context);
  vm.runInContext(defaults + '\n' + core + '\n' + settings + '\n' + contextService + '\n' + readAloud, context, { filename: 'read-aloud.vm.js' });
  const statuses = [], failures = [], audio = new Audio();
  const view = { audio, rate: 1.35, highlight() {}, paint() {}, status: t => statuses.push(t), ready: t => statuses.push(t), fail: e => failures.push(e) };
  const item = { id: 'item-1', chunks: seconds.map((s, i) => ({ text: 'Part ' + i + '.', chars: chars ? chars[i] : 450,
    seconds: held.includes(i) || header[i] !== s ? null : s, cached: !held.includes(i) })) };
  const player = context.opcReadAloud.createPlayer(view, item);
  return { player, audio, statuses, failures, fetched, release: (i, error) => release.get(i)(error), item };
}

// Dan's iPhone went silent after the first part. A part whose load hangs must come back on every control, not only on a
// tap of another part ([ap:CGDBS0] Finding 1, [ap:NY3S3U]).
for (const [control, press, at = 0] of [
  ['Play', player => { player.toggle(); player.toggle(); }],
  ['Play on the lock screen', player => player.resume()],
  ['a tap on that part', player => player.jump(1)],
  ['returning to the page', player => player.recover()],
  ['+10 s', player => player.skip(10), 10],
  ['the seek bar', player => player.seek(45), 15],
]) test('a part that never starts is loaded again by ' + control, async () => {
  const r = skipRig();
  r.player.start(); await settle();
  r.audio.hang = true; r.audio.ended = true; r.audio.onended(); await settle();
  assert.deepEqual([r.player.index, r.audio.paused, r.audio.readyState], [1, false, 0]);  // asked to play, no sound
  r.audio.hang = false; press(r.player); await settle();
  assert.deepEqual([r.player.index, r.audio.paused, r.audio.readyState, r.player.playing], [1, false, 1, true]);
  assert.equal(r.audio.currentTime, at);
  assert.equal(r.statuses.at(-1), 'Playing part 2 of 3');
  assert.deepEqual(r.failures, []);
  r.player.destroy();
});

for (const [control, press] of [
  ['Play', player => { player.toggle(); player.toggle(); }],
  ['returning to the page', player => player.recover()],
]) test('a skip whose own load hangs is taken up again by ' + control + ', at the place skipped to', async () => {
  const r = skipRig();
  r.player.start(); await settle();
  r.audio.hang = true; r.player.skip(40); await settle();
  assert.deepEqual([r.player.index, r.audio.readyState], [1, 0]);
  r.audio.hang = false; press(r.player); await settle();
  assert.deepEqual([r.player.index, r.audio.currentTime, r.audio.paused, r.player.playing], [1, 10, false, true]);
  r.player.destroy();
});

test('the end of a part is taken from the audio element: once, and never before it has ended', async () => {
  const r = skipRig();
  r.player.start(); await settle();
  r.audio.onended(); await settle();                      // a stray event while the part still plays
  assert.equal(r.player.index, 0);
  r.audio.ended = true; r.audio.onended(); r.audio.onended(); await settle();
  assert.equal(r.player.index, 1);                        // two end events move on by one part
  r.player.destroy();
});

test('after a part fails to load, the clock and +10 s count from that part, not from the one before it', async () => {
  const r = skipRig({ held: [1] });
  r.player.start(); await settle();
  r.audio.currentTime = 30; r.audio.ended = true; r.audio.onended(); await settle();
  r.release(1, new Error('synthesis failed')); await settle();
  assert.equal(r.failures.length, 1);
  assert.equal(r.player.position(), 30);                  // the start of part 2; the old part's 30 s are not added again
  r.item.chunks[1].seconds = 30;
  r.player.skip(10); await settle(); r.release(1); await settle();
  assert.deepEqual([r.player.index, r.audio.currentTime], [1, 10]);
  r.player.destroy();
});

test('a far block tap requests that exact part immediately, bypassing all intervening synthesis', async () => {
  const r = skipRig({ seconds: [30, 30, 30, 30, 30, 30], held: [0] });
  r.player.start(); await settle();                       // the first audio is still being made
  r.player.jump(4); await settle();
  assert.deepEqual(r.fetched, [0, 4, 5]);                 // selected part, then only its immediate neighbour
  assert.deepEqual([r.player.index, r.audio.currentTime, r.player.playing], [4, 0, true]);
  r.release(0, new Error('superseded first synthesis failed')); await settle();
  assert.equal(r.player.index, 4);
  assert.equal(r.statuses.at(-1), 'Playing part 5 of 6');
  assert.deepEqual(r.failures, []);                       // old failure cannot overwrite the successful tap
  r.player.destroy();
});

test('tapping an unsynthesized block silences the old audio at once and newest tap wins', async () => {
  const r = skipRig({ seconds: [30, 30, 30, 30, 30, 30], held: [1, 4] });
  r.player.start(); await settle();                       // part 1 plays while part 2 prefetch is blocked
  assert.equal(r.audio.paused, false);
  r.player.jump(4);
  assert.equal(r.audio.paused, true);                    // don't keep speaking the wrong paragraph
  await settle();
  assert.deepEqual(r.fetched, [0, 1, 4]);
  r.player.jump(2); await settle();                      // a second tap does not wait for the first target
  assert.deepEqual([r.player.index, r.audio.currentTime, r.player.playing], [2, 0, true]);
  r.release(4); r.release(1); await settle();
  assert.deepEqual([r.player.index, r.audio.currentTime], [2, 0]);
  assert.ok(!r.fetched.includes(5));                     // superseded targets don't prefetch
  const fetched = r.fetched.slice();
  r.player.jump(0); await settle();                      // already-loaded part replays without a fetch
  assert.deepEqual(r.fetched, fetched);
  assert.equal(r.player.index, 0);
  r.player.destroy();
});

test('pause during a tapped block synthesis keeps that block paused on arrival without prefetching more', async () => {
  const r = skipRig({ held: [2] });
  r.player.start(); await settle();
  r.player.jump(2); await settle();
  assert.equal(r.player.playing, true);                  // pause icon reflects pending play intent
  r.player.toggle();
  assert.equal(r.player.playing, false);
  r.release(2); await settle();
  assert.deepEqual([r.player.index, r.audio.currentTime, r.audio.paused, r.player.playing], [2, 0, true, false]);
  assert.equal(r.statuses.at(-1), 'Paused · part 3 of 3');
  r.player.destroy();
});

test('closing a pending block drops late audio and errors without restarting playback', async () => {
  const r = skipRig({ held: [0] });
  r.player.start(); await settle();
  r.player.destroy();
  r.release(0, new Error('late failure')); await settle();
  assert.equal(r.audio.paused, true);
  assert.deepEqual(r.failures, []);
});

test('after a selected block fails, Play retries that block rather than replaying the old audio', async () => {
  const r = skipRig({ held: [2] });
  r.player.start(); await settle();
  r.player.jump(2); await settle();
  r.release(2, new Error('temporary selected-part failure')); await settle();
  assert.equal(r.audio.paused, true);
  assert.equal(r.failures.length, 1);
  r.player.toggle(); await settle();
  assert.deepEqual(r.fetched, [0, 1, 2, 2]);
  r.release(2); await settle();
  assert.deepEqual([r.player.index, r.audio.currentTime, r.player.playing], [2, 0, true]);
  r.player.destroy();
});

test('−10s from 3 s into a part lands 7 s before the end of the part before it', async () => {
  const r = skipRig();
  r.player.start(); await settle();
  r.player.seek(63); await settle();                      // part 3 of 3, 3 s in
  assert.deepEqual([r.player.index, r.audio.currentTime], [2, 3]);
  r.player.skip(-10); await settle();
  assert.deepEqual([r.player.index, r.audio.currentTime, r.player.position()], [1, 23, 53]);
  assert.equal(r.player.playing, true);
  assert.equal(r.audio.playbackRate, 1.35);                // the speed survives the part switch
  assert.deepEqual(r.failures, []);
});

test('two quick taps move 20 s: the second counts from the first one\'s target, not the old audio', async () => {
  const r = skipRig();
  r.player.start(); await settle();
  r.player.seek(33); await settle();                      // part 2, 3 s in
  r.player.skip(-10); r.player.skip(-10);                 // the second tap lands before the first switch has loaded
  await settle();
  assert.deepEqual([r.player.index, r.audio.currentTime, r.player.position()], [0, 13, 13]);
  r.player.skip(10); r.player.skip(10); r.player.skip(10); await settle();
  assert.deepEqual([r.player.index, r.audio.currentTime], [1, 13]);
});

test('+10s into a part not synthesized yet waits for it, keeps the target, and the old part\'s end does not hijack it', async () => {
  const r = skipRig({ held: [2] });
  r.player.start(); await settle();
  r.player.seek(55); await settle();                      // part 2, 25 s in; part 3 synthesizing
  r.player.skip(10); await settle();
  assert.equal(r.statuses.at(-1), 'Synthesizing part 3 of 3 with ElevenLabs…');
  assert.equal(r.player.position(), 65);
  r.player.skip(10);                                      // a second tap while it waits adds up
  assert.equal(r.player.position(), 75);
  r.audio.onended();                                      // part 2 runs out meanwhile: nothing else starts
  assert.equal(r.player.index, 2);
  r.release(2); await settle();
  assert.deepEqual([r.player.index, r.audio.currentTime, r.player.playing], [2, 15, true]);
  assert.equal(r.statuses.at(-1), 'Playing part 3 of 3');
});

test('a target past a part\'s real end (its length was only estimated) carries on into the next part', async () => {
  const r = skipRig({ seconds: [30, 10, 30], header: [30, 4, 30], chars: [450, 150, 450], held: [1] });
  assert.equal(r.item.chunks[1].seconds, null);           // part 2's length is an estimate until it is fetched
  r.player.start(); await settle();
  r.player.seek(25); await settle();
  r.player.skip(10); await settle();                      // 5 s into part 2 by its estimate (10 s); it is only 4 s long
  assert.deepEqual([r.player.index, r.player.position()], [1, 35]);
  r.release(1); await settle();
  assert.deepEqual([r.player.index, r.audio.currentTime, r.player.playing], [2, 1, true]);
});

test('−10s near the start goes to 0; +10s past the very end finishes playback', async () => {
  const r = skipRig();
  r.player.start(); await settle();
  r.player.seek(4); await settle();
  r.player.skip(-10); await settle();
  assert.deepEqual([r.player.index, r.audio.currentTime], [0, 0]);
  r.player.seek(85); await settle();
  r.player.skip(10); await settle();
  assert.deepEqual([r.player.index, r.player.playing, r.player.position()], [2, false, 90]);
  assert.equal(r.audio.paused, true);
  assert.equal(r.statuses.at(-1), 'Finished · ⏮ or ▶ to hear it again');
  r.player.skip(-10); await settle();                     // back from the end plays the last 10 s
  assert.deepEqual([r.player.index, r.audio.currentTime, r.player.playing], [2, 20, true]);
});

test('a skip while paused moves the position and stays paused', async () => {
  const r = skipRig();
  r.player.start(); await settle();
  r.player.toggle();                                      // pause
  r.player.skip(10); await settle();
  assert.deepEqual([r.player.index, r.audio.currentTime, r.player.playing], [0, 10, false]);
});

test('the pop-over shows ⏮ −10s ▶ +10s, enabled once the reading plays, and each tap skips 10 s', async () => {
  const f = bootPage();
  f.api.open({ doc: f.page.doc, backend: 'claude', conversation: 'c1', message: 'm1', text: 'Hello there.' });
  try {
    const controls = f.page.body.querySelector('.ra-controls');
    assert.deepEqual(controls.children.slice(0, 4).map(b => b.textContent), ['⏮', '−10s', '▶', '+10s']);
    const back = controls.querySelector('.ra-back'), forward = controls.querySelector('.ra-forward');
    assert.equal(back.disabled, true);
    await settle();
    assert.deepEqual([back.disabled, forward.disabled], [false, false]);
    const audio = f.page.audios[0];
    audio.currentTime = 2.5;
    back.onclick(); await settle();
    assert.equal(audio.currentTime, 0);
    forward.onclick(); await settle();                    // the one 3 s part: past its end is the end
    assert.equal(f.api.current.player.playing, false);
    assert.equal(f.page.body.querySelector('.ra-state').textContent, 'Finished · ⏮ or ▶ to hear it again');
  } finally { f.api.close(); }
});

// ---- A long message rewritten in passes (splitPasses, the pass-by-pass job, the player that grows) ----

const PARA = i => 'Paragraph ' + i + ' ' + 'carries a thought the listener should hear in full, plainly. '.repeat(4).trim();
const LONG = ['# A long reply', ...Array.from({ length: 20 }, (_, i) => PARA(i))].join('\n\n');

test('a short message is one pass, unchanged; one long paragraph is cut only at sentence ends', () => {
  const f = boot();
  const short = '  Short **message** with [ap:ABC123].\n\n';
  assert.deepEqual(plain(f.api.splitPasses(short)), [short]);
  const sentence = i => 'Sentence ' + i + ' explains one more thing, e.g. a detail, at a reasonable length for the ear.';
  const paragraph = Array.from({ length: 40 }, (_, i) => sentence(i)).join(' ');
  const passes = f.api.splitPasses(paragraph);
  assert.ok(passes.length >= 2, passes.map(p => p.length).join(' + '));
  for (const p of passes) { assert.match(p, /^Sentence \d+ /); assert.match(p, /ear\.$/); }
  assert.equal(passes.join(' '), paragraph);
  assert.ok(passes[0].length <= f.api.PASSES.first);
});

test('passes cut between Markdown blocks: never inside a code block, a table or a list item; a heading stays with what follows', () => {
  const f = boot();
  const fence = '```js\nconst a = 1;\n\nconst b = 2;\n```';
  const table = '| a | b |\n|---|---|\n' + Array.from({ length: 12 }, (_, i) => '| row ' + i + ' | value ' + i + ' |').join('\n');
  const list = '1. First item with words:\n   - nested detail\n\n   A continuation paragraph of the first item.\n2. Second item.';
  const text = ['# Title', PARA(0), PARA(1), '## Code', fence, PARA(2), table, PARA(3), 'The list:', list, PARA(4), PARA(5),
    '## Closing', ...Array.from({ length: 14 }, (_, i) => PARA(6 + i))].join('\n\n');
  const passes = f.api.splitPasses(text);
  assert.ok(passes.length >= 3, passes.map(p => p.length).join(' + '));
  assert.ok(passes[0].length <= 1000);
  assert.ok(passes.slice(1, -1).every(p => p.length > passes[0].length));   // each later pass larger than the first
  const words = s => s.split(/\s+/).filter(Boolean).join(' ');
  assert.equal(words(passes.join('\n\n')), words(text));                    // nothing lost or doubled
  for (const piece of [fence, table, 'The list:\n\n' + list]) assert.ok(passes.some(p => p.includes(piece)), piece.slice(0, 24));
  for (const p of passes.slice(0, -1)) assert.doesNotMatch(p.split('\n').pop(), /^#{1,6}\s|:\s*$/);
});

test('a later pass carries the message spoken so far and the rest still to rewrite, in their own fixed wrappers', () => {
  const f = boot();
  const { history, boundaries } = historyOf(['[USER]\nOld question.', '[ASSISTANT]\nOld answer.']);
  const request = f.api.request({ text: 'The middle part.', speaker: 'the Manager', history, historyBoundaries: boundaries,
    spokenBefore: 'What was said first.', messageAfter: 'The **raw** rest.' });
  const order = ['\n<chat-history>\n', '===== SPOKEN SO FAR (READ-ONLY)', '\n<spoken-before>\n', '===== MESSAGE TO READ ALOUD', '\n<message>\n',
    '===== REST OF THE MESSAGE (READ-ONLY)', '\n<message-after>\n', '===== FINAL INSTRUCTION'].map(marker => request.user.indexOf(marker));
  assert.ok(order.every((at, i) => at >= 0 && (!i || at > order[i - 1])), JSON.stringify(order));
  assert.equal(block(request.user, 'spoken-before'), 'What was said first.');
  assert.equal(block(request.user, 'message'), 'The middle part.');
  assert.equal(block(request.user, 'message-after'), 'The **raw** rest.');
  assert.doesNotMatch(request.user, /DRAFT BEFORE|DRAFT AFTER|\{\{(spoken_before|message_after)\}\}/);
  const blocks = plain(request.anthropicUser);                     // the history stays the cached prefix, the rest volatile
  assert.deepEqual(blocks.map(b => b.cache_control ? 'cached' : 'plain'), ['plain', 'cached', 'plain']);
  assert.ok(blocks[2].text.includes('\n<spoken-before>\n') && blocks[2].text.includes('\n<message-after>\n'));
  assert.equal(blocks.map(b => b.text).join(''), request.user);
  const first = f.api.request({ text: 'The first part.', messageAfter: 'The rest.' });
  assert.doesNotMatch(first.user, /SPOKEN SO FAR/);
  assert.match(first.user, /REST OF THE MESSAGE/);
  assert.match(f.parts.system, /SPOKEN SO FAR\s+\(<spoken-before>\)/);    // the system prompt explains the parts
});

// Inert provider and A1-shaped store: any supplied since (including zero) omits text and keeps absolute indexes.
// Saves enforce the shipped run/segment/source checks. Hooks schedule wire faults, never replace the real player/job.
function pipeline({ fail = null, fullReplies = false, spoken = k => 'SPOKEN ' + k + '.', finishReason = () => 'stop', context = null,
  config = { configured: true, playbackRate: 1.35 }, envelope = reply => reply, saveError = null } = {}) {
  const calls = [], requests = [], systems = [], posts = [], gets = [], audio = [], wires = [], gates = new Map(), saves = new Map();
  const item = { id: 'item-1', chunks: [], text: '', complete: true };
  let found = false, generation = 100, activeRun = null, segments = 0;
  const json = data => ({ ok: true, status: 200, json: async () => plain(data) });
  const error = (status, message) => ({ ok: false, status, json: async () => ({ status: 'replaced', error: message }) });
  const snapshot = (since = undefined) => {
    const out = plain(item);
    if (since !== undefined && !fullReplies) {
      const from = since <= out.chunks.length ? since : 0;
      delete out.text; out.since = from; out.chunkCount = out.chunks.length; out.chunks = out.chunks.slice(from);
    }
    return { found, item: out, config };
  };
  const fetch = async (url, init = {}) => {
    url = String(url);
    const body = init.body ? JSON.parse(init.body) : null;
    if (url === '/api/read-aloud/settings') return json({ rewrite: null });
    if (url.startsWith('/api/read-aloud/context?')) return json(context || { text: '', bytes: 0, turns: 0, historyBoundaries: [] });
    if (url.startsWith('/api/read-aloud/item?')) {
      gets.push(url);
      const q = new URLSearchParams(url.split('?')[1]);
      return json(snapshot(q.has('since') ? Number(q.get('since')) : undefined));
    }
    if (url.startsWith('https://openrouter.ai/')) {
      const k = calls.length, content = body.messages[1].content;
      requests.push(body);
      calls.push(Array.isArray(content) ? content.map(part => part.text).join('') : content);
      const system = body.messages[0].content;
      systems.push(Array.isArray(system) ? system.map(part => part.text).join('') : system);
      if (gates.has(k)) await gates.get(k);
      if (fail === k) return { ok: false, status: 400, json: async () => ({ error: { message: 'bad pass' } }) };
      return json({ choices: [{ finish_reason: finishReason(k), message: { content: spoken(k) } }], usage: { cost: 0.01 } });
    }
    if (url === '/api/read-aloud/item') {
      posts.push(body);
      if (saves.has(body.segment)) await saves.get(body.segment);
      if (saveError && saveError.segment === body.segment) return error(saveError.status, saveError.message);
      if (body.segment && (activeRun !== body.run || segments !== body.segment || item.sourceHash !== body.sourceHash || item.complete))
        return error(409, 'this reading was restarted meanwhile (another tab or device); what was already rewritten stays in this player');
      if (!body.segment) {
        Object.assign(item, { chunks: [], text: '', createdAt: ++generation }); activeRun = body.run; segments = 0;
      }
      segments++;
      item.chunks = [...item.chunks, { index: item.chunks.length, text: body.text, chars: body.text.length, cached: false, seconds: 3 }];
      item.text = item.text ? item.text + '\n\n' + body.text : body.text;
      item.complete = body.done !== false;
      Object.assign(item, { meta: body.meta, sourceHash: body.sourceHash }); found = true;
      const wire = envelope(snapshot(body.since), { body, item, snapshot });
      wires.push(plain(wire));
      return json(wire);
    }
    if (url === '/api/read-aloud/audio') { audio.push(body.chunk); return { ok: true, blob: async () => new Blob(['RIFF']), headers: { get: () => '3' }, json: async () => ({}) }; }
    throw new Error('unexpected ' + url);
  };
  const hold = k => { let open; gates.set(k, new Promise(r => { open = r; })); return () => open(); };
  const holdSave = k => { let open; saves.set(k, new Promise(r => { open = r; })); return () => open(); };
  const replace = (patch = {}) => { activeRun = 'another-tab-run'; Object.assign(item, { createdAt: ++generation, text: 'OTHER TAB.',
    chunks: [{ index: 0, text: 'OTHER TAB.', chars: 10, seconds: 3 }], complete: true }, patch); found = true; };
  return { fetch, calls, requests, systems, posts, gets, audio, wires, hold, holdSave, replace, item };
}

function bootWith(fetch, page = null, overrides = {}, saved = {}) {
  const context = { btoa, fetch, Blob, URL, crypto: globalThis.crypto, TextEncoder, AbortController, URLSearchParams, setInterval, clearInterval,
    setTimeout, clearTimeout, localStorage: storage({ refine_provider: 'openrouter', refine_openrouter_api_key: 'k-or', ...saved }), ...overrides };
  vm.createContext(context);
  vm.runInContext(defaults + '\n' + core + '\n' + settings + '\n' + contextService + '\n' + readAloud, context, { filename: 'read-aloud.vm.js' });
  return { api: context.opcReadAloud, page, store: context.localStorage };
}
async function until(cond) { for (let i = 0; i < 400 && !cond(); i++) await settle(); assert.ok(cond(), 'condition never held'); }
const SPEC = { backend: 'claude', conversation: 'c1', message: 'm1', text: LONG, contextNote: 'none' };

function suspendedProducer() {
  let clock = 1000, serial = 0;
  const intervals = new Map(), visibility = new Set(), p = pipeline(), release = p.hold(1);
  const doc = { hidden: false,
    addEventListener(type, fn) { if (type === 'visibilitychange') visibility.add(fn); },
    removeEventListener(type, fn) { if (type === 'visibilitychange') visibility.delete(fn); } };
  class ClockDate extends Date { static now() { return clock; } }
  const f = bootWith(p.fetch, null, { Date: ClockDate, DOMException,
    setInterval(fn, ms) { const id = ++serial; intervals.set(id, { fn, ms }); return id; },
    clearInterval(id) { intervals.delete(id); } });
  const job = f.api.rewrite({ ...SPEC, doc });
  return { p, job, release,
    visibility(on) { doc.hidden = !on; for (const fn of visibility) fn(); },
    elapsed(ms) { clock += ms; for (const timer of [...intervals.values()]) if (timer.ms === 500) timer.fn(); },
    listeners: () => visibility.size };
}

test('continuity producer: a suspended page does not spend a pass deadline and lose its remaining blocks', async () => {
  const r = suspendedProducer();
  await until(() => r.p.calls.length === 2);
  assert.equal(r.p.posts.length, 1);
  r.visibility(false); r.elapsed(10 * 60 * 1000); r.visibility(true);
  r.release();
  const reply = await r.job.promise;
  assert.equal(reply.item.complete, true);
  assert.equal(r.p.posts.length, r.p.calls.length, 'every pass is saved exactly once');
  assert.equal(r.p.posts[1].segment, 1, 'continuation keeps the same producer rather than restarting segment zero');
  assert.equal(r.listeners(), 0);
});

test('continuity producer: time elapsed while a pass is in flight never stops it', async () => {
  const r = suspendedProducer();
  await until(() => r.p.calls.length === 2);
  r.elapsed(181000); r.release();
  const reply = await r.job.promise;
  assert.equal(reply.item.complete, true);
  assert.equal(r.p.posts.length, r.p.calls.length, 'every pass is saved exactly once');
  assert.equal(r.listeners(), 0);
});

test('continuity producer: explicit Cancel while hidden still aborts instead of resuming the job', async () => {
  const r = suspendedProducer();
  await until(() => r.p.calls.length === 2);
  r.visibility(false); r.elapsed(600000); r.job.controller.abort(); r.visibility(true); r.release();
  await assert.rejects(r.job.promise, /Cancelled/);
  assert.equal(r.job.controller.signal.aborted, true);
  assert.equal(r.p.posts.length, 1);
  assert.equal(r.listeners(), 0);
});

test('pass seams keep one active heading hierarchy without repeating or deleting prose', () => {
  const { api } = boot();
  const before = '## The plan\n\nOld plan.\n\n### The tests\n\nFirst tests.';
  assert.equal(api.continueHeadings('## The plan\n\n### The tests\n\nMore tests.', before), 'More tests.');
  assert.equal(api.continueHeadings('### The tests\n\nMore tests.', before), 'More tests.');
  assert.equal(api.continueHeadings('## The plan\n\n### Activation\n\nReload.', before), '### Activation\n\nReload.');
  assert.equal(api.continueHeadings('## A new topic\n\n### The tests\n\nNew tests.', before), '## A new topic\n\n### The tests\n\nNew tests.');
  assert.equal(api.continueHeadings('Continuing prose.\n\n## The plan\n\nA return.', before), 'Continuing prose.\n\n## The plan\n\nA return.');
  assert.equal(api.continueHeadings('## The plan\n\nFirst.', ''), '## The plan\n\nFirst.');
});

test('blocks show semantic headings safely and support tap and keyboard without hijacking scroll or selection', async () => {
  const page = fakePage(), fetched = [];
  const texts = ['## The plan\n\nFirst paragraph.', '### Tests\n\nSecond paragraph.', '## <img onerror=bad()>\n\nLast paragraph.'];
  const item = { id: 'item-blocks', text: texts.join('\n\n'), sourceHash: 'x',
    chunks: texts.map(text => ({ text, chars: text.length, cached: false, seconds: 3 })) };
  const fetch = async (url, init = {}) => {
    if (String(url).startsWith('/api/read-aloud/item?')) return { ok: true, json: async () => ({ found: true, item, config: { configured: true } }) };
    fetched.push(JSON.parse(init.body).chunk);
    return { ok: true, blob: async () => new Blob(['audio']), headers: { get: () => '3' } };
  };
  const f = bootWith(fetch, page);
  f.api.open({ doc: page.doc, ...SPEC, text: item.text });
  try {
    await settle();
    const blocks = page.body.querySelectorAll('.ra-chunk');
    assert.equal(blocks.length, 3);
    assert.deepEqual(blocks[0].children.map(n => [n.tagName, n.textContent]), [['H2', 'The plan'], ['P', 'First paragraph.']]);
    assert.equal(blocks[1].children[0].tagName, 'H3');
    assert.equal(blocks[2].children[0].textContent, '<img onerror=bad()>'); // safe text, no Markdown renderer/HTML
    assert.equal(blocks[2].getAttribute('role'), 'button');
    assert.equal(blocks[2].getAttribute('tabindex'), '0');
    const click = (b, extra = {}) => b.listeners.click[0]({ button: 0, ...extra });
    const down = b => b.listeners.pointerdown[0]({ button: 0, clientX: 10, clientY: 10 });
    down(blocks[2]); blocks[2].listeners.pointermove[0]({ clientX: 10, clientY: 60 }); click(blocks[2]); await settle();
    assert.equal(f.api.current.player.index, 0);           // a swipe is never a play command
    down(blocks[2]); blocks[2].listeners.pointercancel[0](); click(blocks[2]); await settle();
    assert.equal(f.api.current.player.index, 0);
    page.win.getSelection = () => 'selected text'; click(blocks[2]); await settle();
    assert.equal(f.api.current.player.index, 0);
    page.win.getSelection = () => ''; click(blocks[2], { ctrlKey: true }); await settle();
    assert.equal(f.api.current.player.index, 0);
    down(blocks[2]); click(blocks[2]); await settle();
    assert.equal(f.api.current.player.index, 2);
    let prevented = false, stopped = false;
    blocks[1].listeners.keydown[0]({ key: 'Enter', preventDefault() { prevented = true; }, stopPropagation() { stopped = true; } }); await settle();
    assert.ok(prevented && stopped);
    assert.equal(f.api.current.player.index, 1);
  } finally { f.api.close(); }
});

test('a long message is rewritten pass by pass: each pass saved and handed on as it lands, with the spoken text so far', async () => {
  const p = pipeline(), f = bootWith(p.fetch);
  const passes = f.api.splitPasses(LONG);
  assert.ok(passes.length >= 3, passes.map(x => x.length).join(' + '));
  const job = f.api.rewrite(SPEC), seen = [];
  job.replies.add(reply => seen.push([reply.item.chunks.length, reply.item.complete]));
  const final = await job.promise;
  assert.equal(p.calls.length, passes.length);
  p.calls.forEach((user, k) => {
    assert.equal(block(user, 'message'), passes[k]);
    assert.equal(block(user, 'spoken-before'), k ? Array.from({ length: k }, (_, i) => 'SPOKEN ' + i + '.').join('\n\n') : null);
    assert.equal(block(user, 'message-after'), k < passes.length - 1 ? passes.slice(k + 1).join('\n\n') : null);
  });
  assert.deepEqual(p.posts.map(x => [x.segment, x.done, x.text]), plain(passes.map((_, k) => [k, k === passes.length - 1, 'SPOKEN ' + k + '.'])));
  assert.equal(new Set(p.posts.map(x => x.run)).size, 1);
  assert.match(p.posts[0].run, /^[A-Za-z0-9_-]{8,64}$/);
  assert.equal(new Set(p.posts.map(x => x.sourceHash)).size, 1);
  assert.deepEqual(plain(seen), plain(passes.map((_, k) => [k + 1, k === passes.length - 1])));
  assert.equal(final.item.complete, true);
  const meta = p.posts.at(-1).meta;
  assert.equal(meta.passes, passes.length);
  assert.ok(meta.firstMs <= meta.ms);
  assert.equal(meta.cost.toFixed(2), (0.01 * passes.length).toFixed(2));
});

test('restoring the prompt mid-reading changes the next rewrite, not later passes of the current run', async () => {
  const p = pipeline(), release = p.hold(1), f = bootWith(p.fetch);
  f.store.setItem('refine_read_aloud_system_prompt', 'One consistent prompt for this run.');
  const job = f.api.rewrite(SPEC);
  await until(() => p.calls.length === 2);
  f.store.removeItem('refine_read_aloud_system_prompt');
  release(); await job.promise;
  assert.ok(p.calls.length >= 3);
  assert.ok(p.systems.every(s => s === 'One consistent prompt for this run.'));
  assert.match(f.api.parts().read_aloud_system, /SECTION HEADINGS/);
});

test('a short message is still one rewrite and one whole save, exactly as before', async () => {
  const p = pipeline(), f = bootWith(p.fetch);
  await f.api.rewrite({ ...SPEC, text: 'Hello there.' }).promise;
  assert.equal(p.calls.length, 1);
  assert.equal(block(p.calls[0], 'message'), 'Hello there.');
  assert.doesNotMatch(p.calls[0], /SPOKEN SO FAR|REST OF THE MESSAGE/);
  assert.deepEqual(Object.keys(p.posts[0]).sort(), ['key', 'meta', 'schemaVersion', 'sourceHash', 'text']);
  assert.equal(p.posts[0].meta.passes, undefined);
});

const sourceOfSize = size => {
  const unit = 'Raw words remain in order for the listener.\n\n';
  return unit.repeat(Math.ceil(size / unit.length)).slice(0, size);
};
const copiedText = (page, view) => {
  const copied = [];
  page.win.navigator = { clipboard: { writeText: async text => copied.push(text) } };
  page.body.querySelector('.ra-copy').onclick();
  assert.equal(copied[0], view.item.text);
  return copied[0];
};

test('U58 S1: full-source 16000 stays exact; 16001 and 90000 bound frames but retain full heading seams, history and saved words', async () => {
  const h = historyOf(['[USER]\nA cached question.', '[ASSISTANT]\nA cached answer.']);
  const first = '## An old section\n\n### An old subsection\n\n' + 'Earlier spoken words. '.repeat(1000);
  for (const size of [16000, 16001, 90000]) {
    const p = pipeline({ context: { text: h.history, historyBoundaries: h.boundaries, bytes: h.history.length, turns: 2 },
      spoken: k => k ? '## An old section\n\n### An old subsection\n\nLater spoken pass ' + k + '.' : first });
    const f = bootWith(p.fetch), text = sourceOfSize(size), job = f.api.rewrite({ ...SPEC, text, contextQuery: { backend: 'claude', targetRef: 'fixture' } });
    const final = await job.promise, passes = f.api.splitPasses(text);
    const spoken = [first.trim(), ...passes.slice(1).map((_, j) => 'Later spoken pass ' + (j + 1) + '.')];
    assert.ok(passes.length >= 3);
    for (let k = 0; k < passes.length; k++) {
      const user = p.calls[k], before = spoken.slice(0, k).join('\n\n'), after = passes.slice(k + 1).join('\n\n');
      assert.equal(block(user, 'message'), passes[k]);
      assert.equal(block(user, 'chat-history'), h.history);
      const cached = p.requests[k].messages[1].content;
      assert.deepEqual(cached.slice(0, 2), p.requests[0].messages[1].content.slice(0, 2));
      assert.deepEqual(cached[1].cache_control, { type: 'ephemeral', ttl: '1h' });
      if (size === 16000) {
        // Compare every provider field to the old fixed-wrapper assembly, including output larger than the source threshold.
        const old = boot().api.request({ text: passes[k], history: h.history, historyBoundaries: h.boundaries,
          spokenBefore: before, messageAfter: after });
        assert.equal(user, old.user);
        assert.deepEqual(cached, plain(old.anthropicUser));
      } else {
        assert.equal(block(user, 'message-after'), after ? after.slice(0, 2000) : null);
        if (k) {
          const frame = block(user, 'spoken-before');
          assert.ok(frame.startsWith('Active headings (already read):\n## An old section\n### An old subsection\n\n'));
          assert.equal(frame.split('Recent spoken text (tail only):\n')[1], before.slice(-3000));
          assert.doesNotMatch(frame, /Earlier spoken words\. Earlier spoken words\.[\s\S]{3500}/);
        } else assert.equal(block(user, 'spoken-before'), null);
      }
    }
    assert.equal(final.item.text, spoken.join('\n\n'));
    assert.equal(final.item.text, p.item.text);
    assert.equal((final.item.text.match(/## An old section/g) || []).length, 1);
    assert.doesNotMatch(final.item.text, /Active headings \(already read\)|Recent spoken text \(tail only\)/);
  }
});

test('U58 S2: real absolute-index save deltas reach subscribers, blocks and Copy only as complete exact items', async () => {
  const p = pipeline({ spoken: k => '## Section ' + k + '\n\nExact **display** words ' + k + '.\nA line break.' });
  const release = p.hold(1), page = fakePage(), f = bootWith(p.fetch, page);
  const view = f.api.open({ doc: page.doc, ...SPEC });
  try {
    await until(() => view.player && p.calls.length === 2);
    const firstBlock = page.body.querySelector('.ra-chunk');
    const seen = [];
    view.job.replies.add(reply => {
      assert.equal(typeof reply.item.text, 'string');
      seen.push(plain(reply.item));
    });
    assert.equal(copiedText(page, view), '## Section 0\n\nExact **display** words 0.\nA line break.');
    release(); await view.job.promise; await settle();
    assert.deepEqual(p.posts.map(post => post.since), p.posts.map((_, i) => i));
    assert.ok(p.wires.every(wire => !Object.hasOwn(wire.item, 'text')));
    assert.deepEqual(p.wires.map(wire => wire.item.chunks.map(chunk => chunk.index)), p.posts.map((_, i) => [i]));
    assert.equal(seen.at(-1).text, p.item.text);
    assert.deepEqual(seen.at(-1).chunks.map(chunk => chunk.index), p.posts.map((_, i) => i));
    assert.equal(copiedText(page, view), p.item.text);
    assert.equal(page.body.querySelector('.ra-chunk'), firstBlock);
    assert.deepEqual(page.body.querySelectorAll('.ra-chunk').map(block => Number(block.dataset.index)), p.posts.map((_, i) => i));
    assert.match(page.body.querySelector('.ra-info').textContent, new RegExp(p.item.text.length.toLocaleString('en-US') + ' characters'));
  } finally { f.api.close(); }
});

test('U58 S1: frozen short and 16000 request goldens preserve all fields, overrides, wrappers and cache boundaries byte for byte', () => {
  // Generated from git show 6cc2eb160da13b662625017fe7a96b8222de7993:transcription-pane/static/read-aloud.js.
  const f = boot({ refine_read_aloud_system_prompt: 'A frozen custom system.',
    refine_read_aloud_message_preamble: 'FROM {{speaker}}\n<message>\n{{message}}\n</message>' });
  const history = '[USER]\nBefore.\n\n---\n\n[ASSISTANT]\nEarlier reply.';
  for (const [size, golden] of [[1200, '0234eae3ca37ed34f577081616fee110037fb3d3ff86431dc106eb5c1c7b1750'],
    [16000, 'dd1ce228245af07ab52cb391dc0077673217ce447fcdf8a55b799265e51bdc1e']]) {
    const req = f.api.request({ text: 'Current words.', sourceChars: size, speaker: 'the Manager', history,
      historyBoundaries: [{ id: 'one', end: 14 }, { id: 'two', end: history.length }],
      spokenBefore: size === 1200 ? '' : '## Existing section\n\n' + 'Prior words. '.repeat(400),
      messageAfter: size === 1200 ? '' : 'Raw future. '.repeat(400) });
    assert.equal(createHash('sha256').update(JSON.stringify(req)).digest('hex'), golden);
  }
});

test('U58 S2: an equal-to-total empty delta publishes completion and metadata without duplicating blocks or losing full Copy', async () => {
  // Inject a metadata-only envelope at the save boundary: A1 GET can return this shape even though ordinary saves append.
  const p = pipeline({ envelope(reply, { body }) {
    if (body.done) { reply.item.chunks = []; reply.item.since = body.since; reply.item.chunkCount = body.since; reply.item.meta.title = 'Completion metadata'; }
    return reply;
  } });
  const f = bootWith(p.fetch), job = f.api.rewrite(SPEC), seen = [];
  job.replies.add(reply => seen.push(plain(reply.item)));
  await job.promise;
  const final = seen.at(-1), before = seen.at(-2);
  assert.equal(final.complete, true);
  assert.equal(final.meta.title, 'Completion metadata');
  assert.deepEqual(final.chunks, before.chunks);
  assert.equal(final.text, p.item.text); // exact job joins, never reconstructed from the sparse wire chunks
});

for (const change of ['createdAt', 'sourceHash']) test('U58 S3: changed ' + change + ' with the same item id recovers a full snapshot with no since and replaces the UI generation', async () => {
  const p = pipeline({ envelope(reply, { body, item, snapshot }) {
    if (body.done) {
      Object.assign(item, { text: 'Replacement words, not the held prefix.', chunks: [{ index: 0, text: 'Replacement words, not the held prefix.', chars: 39 }],
        [change]: change === 'createdAt' ? item.createdAt + 1 : 'a'.repeat(64) });
      return snapshot(body.since); // out-of-range count resets to zero
    }
    return reply;
  } });
  const release = p.hold(1), page = fakePage(), f = bootWith(p.fetch, page), view = f.api.open({ doc: page.doc, ...SPEC });
  try {
    await until(() => view.player && p.calls.length === 2);
    const oldPlayer = view.player, oldBlock = page.body.querySelector('.ra-chunk');
    release(); await view.job.promise; await settle();
    assert.equal(p.gets.length, 2); // initial full lookup and recovery, neither uses since=0
    assert.ok(p.gets.every(url => !new URLSearchParams(url.split('?')[1]).has('since')));
    assert.equal(view.item.id, 'item-1');
    assert.equal(view.item.text, 'Replacement words, not the held prefix.');
    assert.equal(copiedText(page, view), p.item.text);
    assert.equal(page.body.querySelectorAll('.ra-chunk').length, 1);
    assert.notEqual(view.player, oldPlayer);
    assert.notEqual(page.body.querySelector('.ra-chunk'), oldBlock);
  } finally { f.api.close(); }
});

test('U58 S3: a zero reset of the established local generation replaces its chunks instead of appending them twice', async () => {
  const p = pipeline({ envelope(reply, { body, snapshot }) { return body.segment ? snapshot(0) : reply; } });
  const f = bootWith(p.fetch), result = await f.api.rewrite(SPEC).promise;
  assert.equal(p.gets.length, 0);
  assert.equal(result.item.text, p.item.text);
  assert.deepEqual(plain(result.item.chunks.map(chunk => chunk.index)), p.posts.map((_, i) => i));
});

for (const fault of ['missing-prefix', 'gapped-index', 'out-of-range']) test('U58 S4: ' + fault + ' obtains a full snapshot, never a since=0 pseudo-full item', async () => {
  const p = pipeline({ envelope(reply, { body }) {
    if ((fault === 'missing-prefix' && !body.segment) || (fault !== 'missing-prefix' && body.segment === 1)) {
      if (fault === 'gapped-index') reply.item.chunks[0].index++;
      else { reply.item.since = reply.item.chunkCount + 1; reply.item.chunks = []; }
    }
    return reply;
  } });
  const f = bootWith(p.fetch), result = await f.api.rewrite(SPEC).promise;
  assert.ok(p.gets.length >= 1);
  assert.ok(p.gets.every(url => !new URLSearchParams(url.split('?')[1]).has('since')));
  assert.equal(result.item.text, p.item.text);
  assert.deepEqual(plain(result.item.chunks.map(chunk => chunk.index)), p.posts.map((_, i) => i));
});

test('U58 S4: compatible older full save replies remain consumable without a recovery fetch', async () => {
  const p = pipeline({ fullReplies: true }), f = bootWith(p.fetch), result = await f.api.rewrite(SPEC).promise;
  assert.ok(p.posts.some(post => Object.hasOwn(post, 'since')));
  assert.ok(p.wires.every(wire => typeof wire.item.text === 'string'));
  assert.equal(p.gets.length, 0);
  assert.equal(result.item.text, p.item.text);
});

test('U58 S4: a held append superseded by another tab gets 409 and cannot replace the last-good player prefix', async () => {
  const p = pipeline(), release = p.holdSave(1), page = fakePage(), f = bootWith(p.fetch, page);
  const view = f.api.open({ doc: page.doc, ...SPEC });
  try {
    await until(() => p.posts.length === 2);
    const job = view.job, prefix = view.item.text;
    p.replace(); release();
    await assert.rejects(job.promise, error => error.httpCode === 409);
    await settle();
    assert.equal(view.item.text, prefix);
    assert.equal(job.reply.item.text, prefix);
    assert.equal(copiedText(page, view), prefix);
    assert.match(page.body.querySelector('.ra-job').textContent, /restarted meanwhile/);
    assert.equal(view.player.more, false);
    assert.equal(page.body.querySelectorAll('.ra-chunk').length, 1);
  } finally { f.api.close(); }
});

test('U58 S4: failed full recovery leaves the exact last-good prefix and reports failure, not empty success', async () => {
  const p = pipeline({ envelope(reply, { body }) { if (body.segment === 1) reply.item.chunks[0].index++; return reply; } });
  const fetch = (url, init) => String(url).startsWith('/api/read-aloud/item?') ?
    Promise.resolve({ ok: false, status: 503, json: async () => ({ error: 'Full snapshot unavailable' }) }) : p.fetch(url, init);
  const f = bootWith(fetch), job = f.api.rewrite(SPEC);
  await assert.rejects(job.promise, /Full snapshot unavailable/);
  assert.equal(job.reply.item.text, 'SPOKEN 0.');
  assert.equal(job.reply.item.chunks.length, 1);
});

test('U58 S8: closing detaches without cancelling; reopening attaches to the same continuing full-item job', async () => {
  const p = pipeline(), release = p.hold(1), page = fakePage(), f = bootWith(p.fetch, page);
  const first = f.api.open({ doc: page.doc, ...SPEC });
  await until(() => first.player && p.calls.length === 2);
  const job = first.job, prefix = first.item.text;
  f.api.close();
  assert.equal(job.controller.signal.aborted, false);
  assert.equal(job.replies.size, 0);
  const second = f.api.open({ doc: page.doc, ...SPEC });
  try {
    await until(() => second.player);
    assert.equal(second.job, job);
    assert.equal(second.item.text, prefix);
    release(); await job.promise; await settle();
    assert.equal(second.item.text, p.item.text);
    assert.equal(first.overlay.querySelectorAll('.ra-chunk').length, 1);
    assert.equal(first.audio.src, '');
    assert.equal(copiedText(page, second), p.item.text);
  } finally { f.api.close(); }
});

test('U58 S8: cancelling a held save keeps the last-good published prefix and cannot turn a playing hold into genuine completion', async () => {
  const p = pipeline(), release = p.holdSave(1), page = fakePage(), f = bootWith(p.fetch, page);
  const view = f.api.open({ doc: page.doc, ...SPEC });
  try {
    await until(() => p.posts.length === 2 && view.player);
    const job = view.job, prefix = view.item.text;
    let playedEnd = 0; view.ended = () => playedEnd++;
    view.audio.onended(); // the first saved part played out while the next save is still in flight
    assert.equal(view.player.playing, true);
    job.controller.abort(); release();
    await assert.rejects(job.promise, /Cancelled/); await settle();
    assert.equal(job.reply.item.text, prefix);
    assert.equal(view.item.text, prefix);
    assert.equal(copiedText(page, view), prefix);
    assert.equal(view.player.more, false);
    assert.equal(playedEnd, 0);
    assert.deepEqual(p.posts.map(post => post.segment), [0, 1]); // no additional rewrite/save after cancellation
  } finally { release(); f.api.close(); }
});

// Drive the real outer Auto-play handler, including its no-next immediate mark and its next-available countdown.
// Only time and the page's marks/next operations are inert; view.ended is deliberately never replaced.
function autoPolicyRig(fetch, page, hasNext, overrides = {}) {
  const intervals = new Map(), marks = [];
  let serial = 0;
  const f = bootWith(fetch, page, {
    setInterval(fn, ms) { const id = ++serial; intervals.set(id, { fn, ms }); return id; },
    clearInterval(id) { intervals.delete(id); },
    ...overrides,
  });
  f.store.setItem('pane_read_aloud_autoplay_v1', 'on');
  const next = { state: () => ({ next: hasNext, more: hasNext ? 1 : 0 }),
    go: async ({ markCurrent }) => { marks.push(markCurrent); return hasNext ? 'Next reply opened' : 'All read'; } };
  const countdown = () => page.body.querySelector('.ra-countdown');
  const advance = async () => {
    for (let second = 0; second < 6; second++) {
      for (const [id, timer] of [...intervals]) if (intervals.has(id)) timer.fn();
      await settle();
    }
  };
  return { ...f, next, marks, countdown, advance, intervals };
}
function endPageAudio(audio) {
  audio.currentTime = audio.duration; audio.paused = true; audio.ended = true; audio.onended();
}

for (const hasNext of [false, true]) for (const outcome of ['failure', 'cancel']) {
  for (const schedule of ['before-end', 'pending-switch', 'resumed-hold', 'end-hold']) {
    test('U58 W1: ' + outcome + ' ' + schedule + ' preserves partial playback without Auto-play ' + (hasNext ? 'countdown/advance' : 'immediate mark'), async () => {
      const segment = ['pending-switch', 'resumed-hold'].includes(schedule) ? 2 : 1;
      const p = pipeline({ saveError: outcome === 'failure' ? { segment, status: 503, message: 'Saved pass unavailable' } : null });
      const releaseSave = p.holdSave(segment), releasePass = schedule === 'resumed-hold' ? p.hold(1) : null;
      let releaseAudio;
      const fetch = (url, init) => {
        if (String(url) === '/api/read-aloud/audio' && JSON.parse(init.body).chunk === 1 && schedule === 'pending-switch')
          return new Promise(resolve => { releaseAudio = () => resolve(p.fetch(url, init)); });
        return p.fetch(url, init);
      };
      const page = fakePage(), f = autoPolicyRig(fetch, page, hasNext);
      const view = f.api.open({ doc: page.doc, ...SPEC, next: f.next });
      try {
        await until(() => view.player?.playing);
        const seen = []; view.job.replies.add(reply => seen.push(reply.item.text));
        if (schedule === 'resumed-hold') {
          endPageAudio(view.audio); assert.equal(view.player.playing, true, 'a playing hold');
          releasePass();
        }
        await until(() => p.posts.length === segment + 1 && (schedule !== 'resumed-hold' || view.player.index === 1));
        const prefix = view.item.text, player = view.player, source = view.audio.src, publications = seen.length;
        if (schedule === 'pending-switch') { view.player.jump(1); await until(() => !!releaseAudio); }
        if (schedule === 'end-hold') { endPageAudio(view.audio); assert.equal(view.player.playing, true, 'end before failure is held'); }
        if (outcome === 'cancel') page.body.querySelector('.ra-cancel').onclick();
        releaseSave();
        await assert.rejects(view.job.promise, outcome === 'cancel' ? /Cancelled/ : /Saved pass unavailable/);
        await settle();
        assert.equal(view.player, player);
        assert.equal(view.audio.src, source, 'failure does not discard the available audio');
        if (['before-end', 'resumed-hold'].includes(schedule)) {
          assert.equal(view.audio.paused, false, 'already playing audio is not silenced');
          assert.equal(view.player.playing, true);
        }
        if (schedule === 'pending-switch') { releaseAudio(); await settle(); assert.equal(view.player.index, 1); }
        if (schedule !== 'end-hold') endPageAudio(view.audio);
        await settle();
        assert.deepEqual(f.marks, [], 'a later partial end cannot reach go({markCurrent:true})');
        assert.equal(f.countdown().hidden, true, 'a partial end cannot even become countdown-eligible');
        await f.advance();
        assert.deepEqual(f.marks, []);
        assert.equal(view.item.text, prefix); assert.equal(view.job.reply.item.text, prefix);
        assert.equal(copiedText(page, view), prefix);
        assert.equal(seen.length, publications, 'no later publication after failure');
        assert.equal(view.player.more, false);
        const jobStatus = page.body.querySelector('.ra-job').textContent;
        assert.match(jobStatus, outcome === 'cancel' ? /Cancelled/ : /Saved pass unavailable/);
        view.player.restart(); await settle();
        assert.equal(view.audio.paused, false, 'available partial audio can be replayed');
        for (let i = 0; i < view.player.chunks; i++) { endPageAudio(view.audio); await settle(); }
        assert.deepEqual(f.marks, []); assert.equal(f.countdown().hidden, true);
        assert.match(page.body.querySelector('.ra-state').textContent, /part|available/i, 'partial end is not labelled successful completion');
        assert.equal(page.body.querySelector('.ra-job').textContent, jobStatus);
        assert.equal(copiedText(page, view), prefix);
        // Explicit commands keep their own authority, even on the same failed partial reading.
        page.body.querySelector('.ra-next-unread').onclick(); await settle();
        assert.deepEqual(f.marks, [false]);
        page.body.querySelector('.ra-read-next').onclick(); await settle();
        assert.deepEqual(f.marks, [false, true]);
      } finally { releasePass?.(); releaseSave(); releaseAudio?.(); f.api.close(); }
    });
  }
}

for (const hasNext of [false, true]) for (const held of [false, true]) {
  test('U58 W1 control: successful ' + (held ? 'coherent hold' : 'saved complete playback') + ' retains Auto-play ' + (hasNext ? 'countdown' : 'immediate mark'), async () => {
    const p = pipeline(), page = fakePage(), release = held ? p.hold(1) : null;
    if (!held) { p.replace({ text: 'Complete saved words.', sourceHash: 'a'.repeat(64) }); }
    const f = autoPolicyRig(p.fetch, page, hasNext), view = f.api.open({ doc: page.doc, ...SPEC, next: f.next });
    try {
      await until(() => view.player?.playing);
      if (held) {
        endPageAudio(view.audio); assert.equal(f.countdown().hidden, true); assert.deepEqual(f.marks, []);
        release(); await view.job.promise; await settle();
        for (let i = view.player.index; i < view.player.chunks; i++) { endPageAudio(view.audio); await settle(); }
      } else endPageAudio(view.audio);
      await settle();
      assert.equal(f.countdown().hidden, !hasNext);
      if (hasNext) { assert.deepEqual(f.marks, []); await f.advance(); }
      assert.deepEqual(f.marks, [true]);
    } finally { release?.(); f.api.close(); }
  });
}

for (const hasNext of [false, true]) test('U58 W2: captured open player rejects an evicted replacement and cannot Auto-play ' + (hasNext ? 'countdown/advance' : 'mark'), async () => {
  const chunks = Array.from({ length: 14 }, (_, index) => ({ index, text: 'Captured words ' + index + '.', chars: 18, seconds: 20 }));
  const item = { id: 'captured-item', createdAt: 100, sourceHash: 'a'.repeat(64), text: chunks.map(c => c.text).join('\n\n'), chunks, complete: true };
  let serverCreatedAt = 100;
  const requests = [], created = [], revoked = [], gets = [];
  const fetch = async (url, init = {}) => {
    if (String(url).startsWith('/api/read-aloud/item?')) { gets.push(String(url)); return { ok: true, json: async () => ({ found: true, item: plain(item), config: { configured: true } }) }; }
    assert.equal(String(url), '/api/read-aloud/audio', 'no replacement lookup, save or automatic regeneration');
    const body = JSON.parse(init.body); requests.push(body);
    if (body.generation && body.generation.createdAt !== serverCreatedAt)
      return { ok: false, status: 409, json: async () => ({ status: 'replaced', error: 'This result was regenerated meanwhile; what was already loaded stays in this player' }) };
    return { ok: true, blob: async () => ({ chunk: body.chunk, generation: serverCreatedAt }), headers: { get: () => serverCreatedAt === 100 ? '20' : '5' } };
  };
  const page = fakePage({ duration: 60 }), f = autoPolicyRig(fetch, page, hasNext, {
    URL: { createObjectURL(blob) { const url = 'blob:captured-' + created.length; created.push({ url, ...blob }); return url; },
      revokeObjectURL(url) { revoked.push(url); } },
  });
  const view = f.api.open({ doc: page.doc, ...SPEC, next: f.next });
  try {
    await until(() => view.player?.playing);
    for (let i = 1; i < 14; i++) { endPageAudio(view.audio); await settle(); assert.equal(view.player.index, i); }
    assert.ok(revoked.includes(created[0].url), 'part zero was evicted beyond eight earlier parts');
    assert.equal(view.player.startOf(1), 60); const timeline = view.player.startOf(13);
    const before = created.length, text = copiedText(page, view);
    serverCreatedAt = 101; // same sourceHash and id, replacement committed on the other device before seeking
    view.player.seek(50); await settle();
    assert.equal(created.length, before, 'no replacement URL under captured words');
    assert.ok(created.every(entry => entry.generation === 100));
    assert.match(page.body.querySelector('.ra-state').textContent, /regenerated meanwhile/);
    assert.equal(view.item.text, text); assert.equal(copiedText(page, view), text);
    assert.equal(view.player.startOf(1), 60); assert.equal(view.player.startOf(13), timeline);
    assert.deepEqual(requests.at(-1).generation, { createdAt: 100, sourceHash: 'a'.repeat(64) });
    assert.equal(view.audio.paused, true); assert.deepEqual(f.marks, []); assert.equal(f.countdown().hidden, true);
    view.player.jump(13); await settle(); assert.equal(view.audio.paused, false, 'last-good retained audio remains usable');
    endPageAudio(view.audio); await settle(); await f.advance();
    assert.deepEqual(f.marks, []); assert.equal(f.countdown().hidden, true);
    assert.equal(copiedText(page, view), text); assert.equal(gets.length, 1, 'no GET precheck or silent adoption');
  } finally { f.api.close(); }
});

test('U58 W2 compatibility: preparation remains unpinned and Auto-play cues use the current-voice cache route', async () => {
  const p = pipeline(), requests = [], cues = [], page = fakePage();
  p.replace({ sourceHash: 'a'.repeat(64) });
  const fetch = (url, init) => {
    if (String(url) === '/api/read-aloud/audio') requests.push(JSON.parse(init.body));
    if (String(url) === '/api/read-aloud/cue') {
      cues.push(JSON.parse(init.body));
      return Promise.resolve({ ok: true, blob: async () => new Blob(['inert cue']) });
    }
    return p.fetch(url, init);
  };
  const f = autoPolicyRig(fetch, page, true), prepared = f.api.prepare({ ...SPEC, text: 'A saved reply.' });
  await prepared.done;
  assert.deepEqual(requests, [{ schemaVersion: 1, id: 'item-1', chunk: 0 }], 'preparation only warms the existing server cache');
  const view = f.api.open({ doc: page.doc, ...SPEC, next: f.next });
  try {
    await until(() => view.player?.playing);
    assert.deepEqual(requests[1].generation, { createdAt: view.item.createdAt, sourceHash: view.item.sourceHash });
    endPageAudio(view.audio); await settle();
    assert.equal(f.countdown().hidden, false);
    assert.deepEqual(cues.at(-1), { schemaVersion: 1, text: 'Next unread in five seconds.' }, 'the server chooses the current synthesis voice');
    assert.equal(p.posts.length, 0, 'no save or rewrite was needed');
    assert.deepEqual(f.marks, [], 'warming and the cue do not mark');
  } finally { prepared.cancel(); f.api.close(); }
});

test('U58 S8: a newer open fences an older held save; regeneration replaces the same sheet without late old audio', async () => {
  const p = pipeline(), release = p.holdSave(1), page = fakePage();
  const fetch = (url, init) => String(url).startsWith('/api/read-aloud/item?') && String(url).includes('conversation=different-conversation') ?
    Promise.resolve({ ok: true, json: async () => ({ found: true, config: { configured: true }, item: { id: 'independent-item', sourceHash: 'x',
      createdAt: 500, text: 'An independent saved reading.', chunks: [{ index: 0, text: 'An independent saved reading.', chars: 29, seconds: 3 }] } }) }) : p.fetch(url, init);
  const f = bootWith(fetch, page);
  const old = f.api.open({ doc: page.doc, ...SPEC });
  await until(() => p.posts.length === 2);
  const oldJob = old.job, prefix = old.item.text;
  const newer = f.api.open({ doc: page.doc, ...SPEC, conversation: 'different-conversation', text: 'A short other reading.' });
  try {
    await until(() => newer.player);
    const newText = newer.item.text, audio = newer.audio.src;
    release(); await oldJob.promise; await settle();
    assert.equal(f.api.current, newer);
    assert.equal(newer.item.text, newText);
    assert.equal(newer.audio.src, audio);
    assert.equal(old.item.text, prefix);
    await newer.start({ regenerate: true }); await settle();
    assert.notEqual(newer.audio.src, audio);
    assert.equal(newer.item.createdAt, p.item.createdAt);
    assert.equal(newer.item.text, p.item.text);
  } finally { f.api.close(); }
});

test('U58 S8: preparation uses full keys; done warms only first readiness while hand-over or an attached player keeps the rewrite alive', async () => {
  for (const handover of ['handle', 'player', 'drop']) {
    const p = pipeline(), release = p.hold(1), page = fakePage(), f = bootWith(p.fetch, page);
    const prepared = f.api.prepare(SPEC);
    await prepared.done;
    assert.equal(prepared.key, JSON.stringify(['claude', 'c1', 'm1', 'text']));
    assert.equal(p.posts.length, 1);
    assert.deepEqual(p.audio, [0]);
    const job = [...f.api.jobs.values()][0];
    assert.equal(job.reply.item.text, 'SPOKEN 0.');
    if (handover === 'handle') prepared.handOver();
    if (handover === 'player') { f.api.open({ doc: page.doc, ...SPEC }); await until(() => f.api.current.player); }
    prepared.cancel();
    const aborted = job.controller.signal.aborted;
    release();
    if (aborted) await assert.rejects(job.promise, /Cancelled/); else await job.promise;
    f.api.close();
    assert.equal(aborted, handover === 'drop'); // Assert after releasing/closing so the pre-fix red leaves no live UI timer.
    assert.equal(job.reply.item.text, handover === 'drop' ? 'SPOKEN 0.' : p.item.text);
  }
});

test('U58 S8: late preparation from another conversation with the same message id is not warmed or opened', async () => {
  const page = fakePage(), p = pipeline({ fullReplies: true });
  let release, preparing = false;
  const next = { state: () => ({ read: false, next: true, upcoming: 'same-id', more: 1 }), prepare: () => {
    preparing = true; return new Promise(resolve => { release = resolve; });
  } };
  const f = bootWith(p.fetch, page), view = f.api.open({ doc: page.doc, ...SPEC, text: 'Short.', next });
  try {
    await until(() => view.player);
    // The existing UI timer is the actual prepareAhead entry point.
    await new Promise(resolve => setTimeout(resolve, 280));
    assert.equal(preparing, true);
    const reads = p.gets.length;
    release({ ...SPEC, conversation: 'wrong-conversation', message: 'same-id', text: 'Wrong thread.' });
    await settle();
    assert.equal(p.gets.length, reads);
    assert.equal(f.api.current, view);
  } finally { f.api.close(); }
});

test('U58 S9: missing voice setup keeps all rewritten words and Copy without starting synthesis', async () => {
  const p = pipeline({ config: { configured: false, error: 'Set up ElevenLabs.' } }), page = fakePage(), f = bootWith(p.fetch, page);
  const view = f.api.open({ doc: page.doc, ...SPEC });
  try {
    await until(() => view.job && view.job.reply);
    await view.job.promise; await settle();
    assert.equal(view.item.text, p.item.text);
    assert.equal(copiedText(page, view), p.item.text);
    assert.equal(view.player, null);
    assert.equal(p.audio.length, 0);
    assert.match(page.body.querySelector('.ra-state').textContent, /Set up ElevenLabs/);
  } finally { f.api.close(); }
});

for (const failure of ['provider', 'save-limit', 'output-limit']) test('U58 S9: ' + failure + ' failure retains exact full saved words and no fabricated completion', async () => {
  const p = pipeline(failure === 'provider' ? { fail: 1 } : failure === 'output-limit' ? { finishReason: k => k === 1 ? 'length' : 'stop' } :
    { saveError: { segment: 1, status: 413, message: 'the rewritten text is too long to save' } });
  const page = fakePage(), f = bootWith(p.fetch, page), view = f.api.open({ doc: page.doc, ...SPEC });
  try {
    await until(() => view.job && view.job.reply);
    await assert.rejects(view.job.promise); await settle();
    assert.equal(view.item.text, 'SPOKEN 0.');
    assert.equal(copiedText(page, view), 'SPOKEN 0.');
    assert.equal(view.player.more, false);
    assert.match(page.body.querySelector('.ra-job').textContent, failure === 'provider' ? /bad pass/ : failure === 'output-limit' ? /finish_reason length/ : /too long to save/);
  } finally { f.api.close(); }
});

test('U58 S9: synthesis failure reports the current error while the exact full rewrite and Copy remain available', async () => {
  const p = pipeline(), page = fakePage();
  const fetch = (url, init) => String(url) === '/api/read-aloud/audio' ? Promise.resolve({ ok: false, status: 502,
    json: async () => ({ error: 'Synthesis unavailable.' }) }) : p.fetch(url, init);
  const f = bootWith(fetch, page), view = f.api.open({ doc: page.doc, ...SPEC });
  try {
    await until(() => view.job);
    await view.job.promise; await settle();
    assert.equal(view.item.text, p.item.text);
    assert.equal(copiedText(page, view), p.item.text);
    assert.equal(view.player.playing, false);
    assert.match(page.body.querySelector('.ra-state').textContent, /Synthesis unavailable/);
  } finally { f.api.close(); }
});

test('Cancel during a later pass stops the passes left and keeps what was saved', async () => {
  const p = pipeline(), open = p.hold(1), f = bootWith(p.fetch);
  const job = f.api.rewrite(SPEC);
  await until(() => p.calls.length === 2);
  job.controller.abort(); open();
  await assert.rejects(job.promise, /Cancelled · the rest of the message was not rewritten\./);
  assert.equal(p.calls.length, 2);
  assert.deepEqual(p.posts.map(x => x.segment), [0]);
  assert.equal(f.api.jobs.size, 0);
});

test('a failed pass says which one, and the passes before it stay saved', async () => {
  const p = pipeline({ fail: 1 }), f = bootWith(p.fetch);
  const passes = f.api.splitPasses(LONG);
  await assert.rejects(f.api.rewrite(SPEC).promise, new RegExp('Pass 2 of ' + passes.length + ': The rewrite failed: bad pass'));
  assert.deepEqual(p.posts.map(x => [x.segment, x.done]), [[0, false]]);
});

test('the player starts on the first pass, holds at the end of what is ready, and carries on when the next pass lands', async () => {
  const p = pipeline(), open = p.hold(1), page = fakePage(), f = bootWith(p.fetch, page);
  const state = () => page.body.querySelector('.ra-state').textContent, audio = () => page.audios[0];
  f.api.open({ doc: page.doc, ...SPEC });
  try {
    await until(() => /^blob:/.test(audio().src));
    assert.match(state(), /^Playing part 1 of 1\+$/);                  // the voice starts after the first pass
    assert.equal(page.body.querySelectorAll('.ra-chunk').length, 1);
    assert.match(page.body.querySelector('.ra-job').textContent, /pass 2 of \d+/);
    assert.equal(page.body.querySelector('.ra-cancel').hidden, false);
    const first = audio().src;
    audio().ended = true; audio().onended();                           // the first pass played out before the second landed
    assert.equal(state(), 'Waiting for the next part of the rewrite…');
    assert.equal(page.body.querySelector('.ra-play').textContent, '⏸');
    open();
    await until(() => audio().src !== first);
    assert.match(state(), /^Playing part 2 of /);                      // carried on by itself
    await until(() => page.body.querySelector('.ra-job').textContent === '');
    const total = f.api.splitPasses(LONG).length;
    assert.equal(page.body.querySelectorAll('.ra-chunk').length, total);
    for (let i = 1; i < total; i++) { const src = audio().src; audio().ended = true; audio().onended(); if (i + 1 < total) await until(() => audio().src !== src); }
    assert.equal(state(), 'Finished · ⏮ or ▶ to hear it again');
    assert.equal(page.body.querySelector('.ra-regenerate').disabled, false);
  } finally { f.api.close(); }
});

test('through OpenRouter a Claude rewrite caches like Anthropic direct (Read Aloud only); router cache counts are read', async () => {
  const f = boot();
  const core = f.context.opcRefineCore;
  const { history, boundaries } = historyOf(['[USER]\nOne.', '[ASSISTANT]\nTwo.']);
  const req = f.api.request({ text: 'Read this.', history, historyBoundaries: boundaries, messageAfter: 'The rest.' });
  const run = async (provider, model, routerCache) => {
    let body = null;
    const fetch = async (url, init) => { body = JSON.parse(init.body); return { ok: true, status: 200, json: async () => ({
      choices: [{ finish_reason: 'stop', message: { content: 'Spoken.' } }],
      usage: { cost: 0.002, prompt_tokens_details: { cached_tokens: 1200, cache_write_tokens: 30 } } }) }; };
    const out = await core.callOnce({ provider, model, apiKey: 'k', system: req.system, user: req.user, anthropicUser: req.anthropicUser,
      routerCache, fetch, setInterval, clearInterval, controller: new AbortController() });
    return { body, out: plain(out) };
  };
  const claude = await run('openrouter', 'anthropic/claude-opus-5.5', true);
  const [system, user] = claude.body.messages;
  assert.deepEqual(plain(system.content), [{ type: 'text', text: req.system, cache_control: { type: 'ephemeral', ttl: '1h' } }]);
  assert.deepEqual(user.content.map(part => part.cache_control ? 'cached' : 'plain'), ['plain', 'cached', 'plain']);  // the history end
  assert.equal(user.content.map(part => part.text).join(''), req.user);          // the same words as the string prompt
  assert.deepEqual(claude.out.cache, { read: 1200, write: 30 });
  const refine = await run('openrouter', 'anthropic/claude-opus-5.5', false);    // Refine's own call: unchanged
  assert.deepEqual(refine.body.messages.map(m => typeof m.content), ['string', 'string']);
  assert.equal(refine.out.cache, undefined);
  const other = await run('openrouter', 'x-ai/grok-5', true);                    // not Claude: the string prompt, counts read
  assert.deepEqual(other.body.messages.map(m => typeof m.content), ['string', 'string']);
  assert.deepEqual(other.out.cache, { read: 1200, write: 30 });
  const deepinfra = await run('deepinfra', 'zai-org/GLM-5.2', true);             // DeepInfra caches a prefix by itself
  assert.equal(deepinfra.body.messages[1].content, req.user);
  assert.deepEqual(deepinfra.out.cache, { read: 1200, write: 30 });
});

// ---- U59 Contents and playlists: C1 message topics, C2 full-key preparation, C3 the one playlist/legacy adapter ----
// These exercise the actual open/player and its returned view: view.contents is the topic projection, view.playlist the
// one normalized navigation owner. Lead-ins are switched off in this fixture so no optional spoken cue is requested.
const leadInsOff = { pane_read_aloud_lead_ins_v1: 'off' };

function textOf(node) {
  return node ? [node, ...node.all()].map(n => n.textContent).filter(Boolean).join(' ') : '';
}
function visible(node) {
  if (!node) return false;
  for (let n = node; n; n = n.parent) if (n.hidden) return false;
  return true;
}
// Buttons are wired with onclick today and rows may use a click listener: fire whichever the page gave the control.
function press(node, extra = {}) {
  assert.ok(node, 'the control exists in the player');
  const event = { button: 0, preventDefault() {}, stopPropagation() {}, ...extra };
  if (typeof node.onclick === 'function') node.onclick(event);
  else for (const fn of node.listeners.click || []) fn(event);
}
function contentsRows(page) { return page.body.querySelectorAll('.ra-contents-row'); }
function rowFor(page, index, title) {
  return contentsRows(page).find(row => Number(row.dataset.index) === index && textOf(row).includes(title));
}
// A Contents row tap closes the sheet (the design), so reopen it before the next tap.
async function openContents(page) {
  if (!contentsRows(page).some(row => visible(row))) { press(page.body.querySelector('.ra-contents-toggle')); await settle(); }
}
// A complete saved reading with one tap block per supplied display text.
function savedReading(p, texts) {
  const chunks = texts.map((text, index) => ({ index, text, chars: text.length, seconds: 3, cached: true }));
  p.replace({ text: chunks.map(chunk => chunk.text).join('\n\n'), chunks, sourceHash: 'a'.repeat(64) });
  return chunks;
}
// The player's 250 ms tick (and Auto-play's one-second countdown) fired only when a test asks, so a held prepare is
// the one the test controls rather than a wall-clock race.
function manualPage(fetch, saved = {}) {
  const page = fakePage(), intervals = new Map();
  let serial = 0;
  const f = bootWith(fetch, page, {
    setInterval(fn, ms) { const id = ++serial; intervals.set(id, { fn, ms }); return id; },
    clearInterval(id) { intervals.delete(id); },
  }, saved);
  const tick = async (times = 1) => {
    for (let n = 0; n < times; n++) { for (const [id, timer] of [...intervals]) if (intervals.has(id)) timer.fn(); await settle(); }
  };
  return { ...f, page, intervals, tick };
}
const label = text => String(text).replace(/\s+/g, ' ').trim();

test('U59 C1: saved ## topics and ### subsections keep exact indexed Contents rows; a tap jumps, rewrites nothing and marks nothing', async () => {
  const p = pipeline(), page = fakePage(), marks = [];
  savedReading(p, ['## The plan\n\nFirst paragraph of the plan.', '### The tests\n\nSecond paragraph about tests.',
    '## The plan\n\nA repeated title carries its own words.', 'Closing prose.\n\n## A late topic\n\nLate words.', 'Final plain paragraph.']);
  const next = { state: () => null, prepare: () => null, go: ({ markCurrent }) => { marks.push(markCurrent); return null; } };
  const f = bootWith(p.fetch, page, {}, leadInsOff);
  const view = f.api.open({ doc: page.doc, ...SPEC, text: p.item.text, next });
  try {
    await until(() => view.player);
    assert.deepEqual(plain(view.contents.map(entry => [entry.index, entry.title, entry.level])),
      [[0, 'The plan', 2], [1, 'The tests', 3], [2, 'The plan', 2], [3, 'A late topic', 2]]);
    const bar = page.body.querySelector('.ra-contents-bar');
    assert.ok(bar && visible(bar), 'four topics show the Contents bar');
    assert.ok(page.body.querySelector('.ra-contents-toggle'), 'the bar opens the Contents sheet');
    await openContents(page);
    assert.ok(page.body.querySelector('.ra-contents-close'), 'the sheet has its close control');
    for (const [index, title] of [[0, 'The plan'], [1, 'The tests'], [2, 'The plan'], [3, 'A late topic']])
      assert.ok(rowFor(page, index, title), 'row ' + index + ' carries ' + JSON.stringify(title));
    await openContents(page);
    press(rowFor(page, 1, 'The tests')); await settle();
    assert.deepEqual([view.player.index, view.player.playing], [1, true]);
    await openContents(page);
    press(rowFor(page, 2, 'The plan')); await settle();       // the repeated title keeps its own absolute index
    assert.equal(view.player.index, 2);
    assert.ok(p.audio.includes(2), 'the exact block’s own audio is requested');
    await openContents(page);
    press(rowFor(page, 3, 'A late topic')); await settle();
    assert.equal(view.player.index, 3);
    assert.equal(p.posts.length, 0, 'a Contents tap starts no rewrite or save');
    assert.equal(p.calls.length, 0, 'and no rewrite model call happens');
    assert.deepEqual(marks, [], 'and nothing is marked read');
    await openContents(page);
    press(page.body.querySelector('.ra-contents-close')); await settle();
    assert.equal(f.api.current, view, 'closing the sheet leaves the reading and its player');
    assert.ok(contentsRows(page).every(row => !visible(row)), 'the sheet is closed');
  } finally { f.api.close(); }
});

test('U59 C1: growing passes append Contents in place without moving earlier blocks, entries or a live selection', async () => {
  const p = pipeline({ spoken: k => k === 0 ? '## First topic\n\nFirst spoken words.'
    : k === 1 ? '## Second topic\n\nSecond spoken words.' : 'Later spoken words for pass ' + k + '.' });
  const release = p.hold(1), page = fakePage();
  const f = bootWith(p.fetch, page, {}, leadInsOff);
  const view = f.api.open({ doc: page.doc, ...SPEC });
  try {
    await until(() => view.player && p.calls.length === 2);
    await settle();
    const firstBlock = page.body.querySelector('.ra-chunk');
    const first = plain(view.contents.map(entry => [entry.index, entry.title, entry.level]));
    assert.deepEqual(first, [[0, 'First topic', 2]]);
    assert.ok(!visible(page.body.querySelector('.ra-contents-bar')), 'one topic alone has no Contents bar');
    assert.match(page.body.querySelector('.ra-contents-status').textContent, /more topics are coming/i,
      'a growing Contents says more is coming');
    page.win.getSelection = () => 'selected text';            // live selected text while the next pass lands
    release(); await view.job.promise; await settle();
    assert.deepEqual(plain(view.contents.map(entry => [entry.index, entry.title, entry.level])),
      [[0, 'First topic', 2], [1, 'Second topic', 2]]);
    assert.doesNotMatch(page.body.querySelector('.ra-contents-status').textContent, /more topics are coming/i,
      'a complete reading no longer claims more is coming');
    assert.equal(page.body.querySelector('.ra-chunk'), firstBlock, 'the earlier block is the same DOM node');
    assert.deepEqual(plain(view.contents.map(entry => [entry.index, entry.title, entry.level])).slice(0, 1), first,
      'the earlier entry keeps its exact index, title and level');
    const bar = page.body.querySelector('.ra-contents-bar');
    assert.ok(bar && visible(bar), 'the second topic brings the bar');
    await openContents(page);
    assert.ok(rowFor(page, 0, 'First topic'));
    const second = rowFor(page, 1, 'Second topic');
    assert.ok(second, 'the grown entry has its own row');
    page.win.getSelection = () => '';
    press(second); await settle();
    assert.equal(view.player.index, 1);
    const total = f.api.splitPasses(LONG).length;
    assert.equal(p.posts.length, total, 'exactly the passes are saved');
    assert.equal(p.calls.length, total, 'and each pass was rewritten once');
  } finally { release(); f.api.close(); }
});

test('U59 C1: an old saved reading with no headings has no topic bar and keeps its blocks as the tap surface', async () => {
  const p = pipeline();
  savedReading(p, ['Plain first words.', 'Plain second words.', 'Plain third words.']);
  const page = fakePage(), f = bootWith(p.fetch, page, {}, leadInsOff);
  const view = f.api.open({ doc: page.doc, ...SPEC, text: p.item.text });
  try {
    await until(() => view.player);
    assert.equal(view.contents.length, 0);
    assert.ok(!visible(page.body.querySelector('.ra-contents-bar')), 'no headings, no topic bar');
    assert.equal(contentsRows(page).length, 0);
    const blocks = page.body.querySelectorAll('.ra-chunk');
    assert.equal(blocks.length, 3);
    press(blocks[2]); await settle();
    assert.equal(view.player.index, 2, 'the block list stays the tap surface');
    assert.equal(p.posts.length, 0);
  } finally { f.api.close(); }
});

test('U59 C2: a playlist prepare held across an upcoming change is dropped; only the newest full key is warmed', async () => {
  const p = pipeline();
  const A = { backend: 'claude', conversation: 'c1', message: 'm-next', part: 'text' };
  const B = { backend: 'claude', conversation: 'c2', message: 'm-next', part: 'text' };  // same id, another conversation
  let upcoming = A, prepareCalls = 0, releaseA = null, releaseB = null, navigated = 0;
  const playlist = { kind: 'sections',
    state: () => ({ position: 1, count: 2, previous: false, next: true, more: null, upcoming,
      labels: { previous: null, next: 'Next section', markNext: null } }),
    prepare() {
      prepareCalls++;
      return new Promise(resolve => { if (prepareCalls === 1) releaseA = resolve; else releaseB = resolve; });
    },
    go: async () => { navigated++; return null; }, leadIn: () => null };
  const rig = manualPage(p.fetch, leadInsOff);
  const view = rig.api.open({ doc: rig.page.doc, ...SPEC, text: 'Short.', playlist });
  try {
    await until(() => view.player?.playing);
    await rig.tick();
    assert.equal(prepareCalls, 1, 'the playlist is asked for its next reading');
    assert.deepEqual(plain(upcoming), A);
    upcoming = B;                                            // the owner’s next reading changed while prepare awaited
    releaseA({ ...SPEC, ...A, text: 'The same message id in the old conversation.' });
    await settle();
    assert.equal(p.gets.filter(url => url.includes('message=m-next')).length, 0,
      'the superseded four-field key is never warmed');
    for (let tries = 0; tries < 4 && prepareCalls < 2; tries++) await rig.tick();
    assert.equal(prepareCalls, 2, 'the newest target is the one prepared');
    releaseB({ ...SPEC, ...B, text: 'The same message id in the new conversation.' });
    await settle();
    const warmed = p.gets.filter(url => url.includes('message=m-next'));
    assert.equal(warmed.length, 1, 'exactly one warm lookup, for the newest key');
    assert.match(warmed[0], /conversation=c2/);
    assert.equal(navigated, 0, 'preparation never navigates');
    assert.equal(rig.api.current, view, 'preparation opens nothing');
    assert.equal(view.player.index, 0);
  } finally { rig.api.close(); }
});

for (const field of ['backend', 'conversation', 'part']) {
  test('U59 C2: a prepared spec for the same message id in another ' + field + ' is not warmed; the exact full key is', async () => {
    const p = pipeline();
    const target = { backend: 'claude', conversation: 'c1', message: 'm-next', part: 'text' };
    const other = { backend: 'opencode', conversation: 'c-other', part: 'thinking:2' }[field];
    let upcoming = target, prepareCalls = 0;
    const answers = [{ ...SPEC, ...target, [field]: other, text: 'Wrong ' + field + ' reading.' },
      { ...SPEC, ...target, message: 'm-exact', text: 'The exact next reading.' }];
    const playlist = { kind: 'rounds',
      state: () => ({ position: null, count: null, previous: false, next: true, more: 1, upcoming,
        labels: { previous: null, next: 'Next reply', markNext: 'Read & next' } }),
      prepare() { prepareCalls++; return Promise.resolve(answers.shift()); },
      go: async () => null, leadIn: () => null };
    const rig = manualPage(p.fetch, leadInsOff);
    const view = rig.api.open({ doc: rig.page.doc, ...SPEC, text: 'Short.', playlist });
    try {
      await until(() => view.player?.playing);
      await rig.tick();
      assert.equal(prepareCalls, 1);
      await settle();
      assert.equal(p.gets.filter(url => url.includes('message=m-next')).length, 0,
        'the mismatched four-field key is never warmed');
      assert.equal(rig.api.current, view);
      upcoming = { ...target, message: 'm-exact' };
      for (let tries = 0; tries < 4 && prepareCalls < 2; tries++) await rig.tick();
      assert.equal(prepareCalls, 2);
      await settle();
      assert.equal(p.gets.filter(url => url.includes('message=m-exact')).length, 1, 'the exact four-field key is warmed');
    } finally { rig.api.close(); }
  });
}

test('U59 C3: the legacy next becomes one rounds adapter with the qualified upcoming key and markCurrent delegation', async () => {
  const p = pipeline(), page = fakePage(), calls = [];
  const next = { state: () => ({ read: false, next: true, more: 2, upcoming: 'm-next' }), prepare: () => null,
    go: opts => { calls.push({ keys: Object.keys(opts).sort(), markCurrent: opts.markCurrent, open: typeof opts.open }); return Promise.resolve('Next reply opened'); } };
  const f = bootWith(p.fetch, page, {}, leadInsOff);
  const view = f.api.open({ doc: page.doc, ...SPEC, text: 'Short.', next });
  try {
    await until(() => view.player);
    const state = view.playlist.state();
    assert.equal(view.playlist.kind, 'rounds');
    assert.equal(state.position, null);
    assert.equal(state.count, null);
    assert.equal(state.previous, false);
    assert.equal(state.next, true);
    assert.equal(state.more, 2);
    assert.deepEqual(plain(state.upcoming), { backend: 'claude', conversation: 'c1', message: 'm-next', part: 'text' });
    assert.equal(state.labels.previous, null);
    assert.equal(typeof state.labels.next, 'string');
    assert.equal(typeof state.labels.markNext, 'string');
    const skip = page.body.querySelector('.ra-next-unread'), read = page.body.querySelector('.ra-read-next');
    assert.equal(label(skip.textContent), label(state.labels.next), 'the old Next unread label is the playlist’s label');
    assert.equal(label(read.textContent), label(state.labels.markNext));
    assert.ok(!visible(page.body.querySelector('.ra-previous')), 'rounds have no Previous');
    press(read); await settle();
    assert.deepEqual(calls[0], { keys: ['markCurrent', 'open'], markCurrent: true, open: 'function' });
    press(skip); await settle();
    assert.deepEqual(calls[1], { keys: ['markCurrent', 'open'], markCurrent: false, open: 'function' });
    assert.equal(calls.length, 2, 'one path, one command per tap');
  } finally { f.api.close(); }
});

test('U59 C3: a null legacy next state stays null and offers no playlist buttons', async () => {
  const p = pipeline(), page = fakePage();
  const next = { state: () => null, prepare: () => null, go: async () => null };
  const f = bootWith(p.fetch, page, {}, leadInsOff);
  const view = f.api.open({ doc: page.doc, ...SPEC, text: 'Short.', next });
  try {
    await until(() => view.player);
    assert.equal(view.playlist.kind, 'rounds');
    assert.equal(view.playlist.state(), null);
    assert.ok(!visible(page.body.querySelector('.ra-next')), 'no buttons without a next state');
    assert.ok(!visible(page.body.querySelector('.ra-previous')));
  } finally { f.api.close(); }
});

test('U59 C3: a supplied sections playlist wins over the legacy next; Previous/Next pass direction and mark false', async () => {
  const p = pipeline(), page = fakePage(), goCalls = [], legacy = { states: 0, preps: 0, gos: 0 };
  legacy.state = () => { legacy.states++; return { next: true, more: 1 }; };
  legacy.prepare = () => { legacy.preps++; return null; };
  legacy.go = () => { legacy.gos++; return Promise.resolve(null); };
  const playlist = { kind: 'sections',
    state: () => ({ position: 2, count: 5, previous: true, next: true, more: null, upcoming: null,
      labels: { previous: '◂ Previous section', next: 'Next section ▸ · 2 of 5', markNext: null } }),
    prepare: () => null,
    go: opts => { goCalls.push({ keys: Object.keys(opts).sort(), direction: opts.direction, mark: opts.mark, open: typeof opts.open }); return Promise.resolve(null); },
    leadIn: () => null };
  const f = bootWith(p.fetch, page, {}, leadInsOff);
  const view = f.api.open({ doc: page.doc, ...SPEC, text: 'Short.', next: legacy, playlist });
  try {
    await until(() => view.player);
    assert.equal(view.playlist.kind, 'sections');
    assert.equal(legacy.states, 0, 'the legacy state is never consulted');
    const skip = page.body.querySelector('.ra-next-unread'), read = page.body.querySelector('.ra-read-next');
    assert.ok(visible(page.body.querySelector('.ra-next')), 'the one Next row is shown');
    assert.equal(label(skip.textContent), label('Next section ▸ · 2 of 5'));
    assert.ok(visible(page.body.querySelector('.ra-previous')), 'labels.previous shows Previous');
    assert.ok(!visible(read), 'labels.markNext null hides the explicit mark action');
    press(page.body.querySelector('.ra-previous')); await settle();
    assert.deepEqual(goCalls[0], { keys: ['direction', 'mark', 'open'], direction: 'previous', mark: false, open: 'function' });
    press(skip); await settle();
    assert.deepEqual(goCalls[1], { keys: ['direction', 'mark', 'open'], direction: 'next', mark: false, open: 'function' });
    assert.equal(goCalls.length, 2, 'one command per tap');
    assert.equal(legacy.gos, 0, 'the legacy next is never a second path or a second mark');
    assert.equal(legacy.preps, 0);
  } finally { f.api.close(); }
});

test('U59 C3: a supplied rounds playlist maps the explicit Read & next to mark true and hides a null Previous', async () => {
  const p = pipeline(), page = fakePage(), goCalls = [], legacy = { states: 0, gos: 0 };
  const legacyNext = { state: () => { legacy.states++; return { next: true, more: 1 }; }, prepare: () => null,
    go: () => { legacy.gos++; return Promise.resolve(null); } };
  const playlist = { kind: 'rounds',
    state: () => ({ position: null, count: null, previous: false, next: true, more: 2, upcoming: null,
      labels: { previous: null, next: 'Next unread · 2 more', markNext: '✓ Read & next' } }),
    prepare: () => null,
    go: opts => { goCalls.push({ keys: Object.keys(opts).sort(), direction: opts.direction, mark: opts.mark, open: typeof opts.open }); return Promise.resolve(null); },
    leadIn: () => null };
  const f = bootWith(p.fetch, page, {}, leadInsOff);
  const view = f.api.open({ doc: page.doc, ...SPEC, text: 'Short.', next: legacyNext, playlist });
  try {
    await until(() => view.player);
    assert.equal(view.playlist.kind, 'rounds');
    const skip = page.body.querySelector('.ra-next-unread'), read = page.body.querySelector('.ra-read-next');
    assert.equal(label(skip.textContent), label('Next unread · 2 more'));
    assert.equal(label(read.textContent), label('✓ Read & next'));
    assert.ok(!visible(page.body.querySelector('.ra-previous')), 'labels.previous null hides Previous');
    assert.ok(visible(read), 'the explicit round action remains');
    press(read); await settle();
    assert.deepEqual(goCalls[0], { keys: ['direction', 'mark', 'open'], direction: 'next', mark: true, open: 'function' });
    press(skip); await settle();
    assert.deepEqual(goCalls[1], { keys: ['direction', 'mark', 'open'], direction: 'next', mark: false, open: 'function' });
    assert.equal(goCalls.length, 2, 'no duplicate command');
    assert.equal(legacy.states, 0);
    assert.equal(legacy.gos, 0);
  } finally { f.api.close(); }
});

// Actual A4 + actual open/prepare/player, with a keyed in-memory wire fixture and manually scheduled transport.
// It has no alternative player/planner. All provider/title/cue/audio routes terminate here, never at a real origin.
const docSource = fs.readFileSync(path.join(staticDir, 'read-aloud-doc.js'), 'utf8');
const docFixtures = require('./fixtures/read-aloud-doc/reconstruct.cjs');
const hashText = text => createHash('sha256').update(text).digest('hex');
const readingKey = spec => JSON.stringify([spec.backend, spec.conversation, spec.message, spec.part || 'text']);
function held() { let resolve; const promise = new Promise(r => { resolve = r; }); return { promise, resolve }; }
function documentText(count = 4, chars = 23000) {
  return Array.from({ length: count }, (_, i) => '# Topic ' + (i + 1) + '\n\n' + ('Topic ' + (i + 1) + ' has exact words. ').repeat(Math.ceil(chars / 25)).slice(0, chars) + '\n\n').join('');
}
function documentRig(options = {}) {
  const urls = new Map(), revoked = [], requests = [], intervals = new Map();
  const page = fakePage({ duration: options.seconds || 1800, phone: options.phone,
    sourceDuration: url => options.voiceSeconds?.[urls.get(url)?.request?.voiceId || 'voice-a'] }), items = options.items || new Map();
  let voiceSettings = options.settingsView;
  const titleWaits = [], cueWaits = [], audioWaits = [], providerWaits = [], posts = [], warms = [];
  let api, context, serial = 0, interval = 0, providers = 0;
  const json = data => ({ ok: true, status: 200, json: async () => plain(data) });
  const bad = (message = 'fixture audio failed', status = 503) => ({ ok: false, status, json: async () => ({ error: message, status: status === 409 ? 'replaced' : 'failure' }) });
  function save(spec, text = '## Saved topic\n\nExact saved words.', chunks = null) {
    const key = { backend: spec.backend, conversation: spec.conversation, message: spec.message, part: spec.part || 'text' };
    const item = { id: readingKey(key), key, sourceHash: hashText(spec.text || ''), createdAt: ++serial, text,
      chunks: chunks || [{ index: 0, text, chars: text.length, seconds: options.seconds || 1800, cached: true }], complete: true, meta: {}, voice: null };
    items.set(readingKey(key), item); return item;
  }
  const audioReply = body => {
    const item = [...items.values()].find(i => i.id === body.id);
    if (body.generation && (!item || body.generation.createdAt !== item.createdAt || body.generation.sourceHash !== item.sourceHash)) return bad('The saved reading was replaced.', 409);
    if (options.failAudio?.(body)) return bad();
    const blob = new Blob(['inert audio']); blob.role = 'reading'; blob.request = body;
    return { ok: true, status: 200, blob: async () => blob, headers: { get: () => String(options.seconds || 1800) } };
  };
  const fetch = async (url, init = {}) => {
    const path = String(url), body = init.body ? JSON.parse(init.body) : null;
    requests.push({ path, body });
    if (path === '/api/note-writer') {
      if (options.holdTitles) { const gate = held(); titleWaits.push(gate); return gate.promise; }
      return json({ text: options.titles || 'No optional model titles.' });
    }
    if (path === '/api/read-aloud/cue') {
      const make = () => {
        if (options.failCue) return bad('optional cue failed');
        const blob = new Blob(['inert cue']); blob.role = 'cue'; blob.selectedVoice = options.cueVoice?.();
        return { ok: true, blob: async () => blob };
      };
      if (options.holdCue) { const gate = held(); cueWaits.push({ ...gate, release: () => gate.resolve(make()) }); return gate.promise; }
      return make();
    }
    if (path === '/api/read-aloud/settings') {
      if (body?.voiceId && options.failSettings) return bad('Preference save failed.');
      if (body && voiceSettings) voiceSettings = { ...voiceSettings, ...body };
      return json(voiceSettings || { rewrite: null, configured: true });
    }
    if (path === '/api/read-aloud/settings/catalog') return options.failCatalog ? bad('Account list is offline.') : json(voiceSettings);
    if (path.startsWith('/api/read-aloud/context?')) return json({ text: '[USER]\nEarlier native context.', bytes: 29, turns: 1, historyBoundaries: [] });
    if (path.startsWith('https://openrouter.ai/')) {
      const number = providers++, content = '## Spoken topic ' + number + '\n\nExact spoken words ' + number + '.';
      const result = () => json({ choices: [{ finish_reason: 'stop', message: { content } }] });
      if (options.holdProvider === number) { const gate = held(); providerWaits.push({ ...gate, release: () => gate.resolve(result()) }); return gate.promise; }
      return result();
    }
    if (path.startsWith('/api/read-aloud/item?')) {
      const key = Object.fromEntries(new URLSearchParams(path.split('?')[1])), id = readingKey(key);
      if (!items.has(id) && key.backend === 'view' && options.savedSections !== false) {
        const section = api?.current?.plan?.sections.find(s => readingKey(s.key) === id);
        save({ ...key, text: section?.text || '' }, undefined, options.sectionChunks?.());
      }
      return json({ found: items.has(id), item: items.get(id), config: { configured: true, playbackRate: 1.35 } });
    }
    if (path === '/api/read-aloud/item' && body) {
      posts.push(body);
      const id = readingKey(body.key), old = items.get(id), append = body.segment > 0 && old;
      const chunk = { index: append ? old.chunks.length : 0, text: body.text, chars: body.text.length, seconds: options.seconds || 1800 };
      const chunks = append ? old.chunks.concat(chunk) : [chunk];
      const item = { id, key: body.key, text: append ? old.text + '\n\n' + body.text : body.text, chunks,
        sourceHash: body.sourceHash, createdAt: append ? old.createdAt : (old?.createdAt || serial) + 1, complete: body.run ? !!body.done : true, meta: body.meta };
      items.set(id, item);
      if (body.since !== undefined) { const { text, ...delta } = item; return json({ found: true, config: { configured: true }, item: { ...delta, chunks: chunks.slice(body.since), since: body.since, chunkCount: chunks.length } }); }
      return json({ found: true, config: { configured: true }, item });
    }
    if (path === '/api/read-aloud/audio') {
      if (!body.generation) warms.push(body);
      if (options.holdAudio?.(body)) { const gate = held(); audioWaits.push({ ...gate, body, release: () => gate.resolve(audioReply(body)) }); return gate.promise; }
      return audioReply(body);
    }
    throw new Error('No real transport permitted: ' + path);
  };
  const values = storage({ refine_provider: 'openrouter', refine_openrouter_api_key: 'inert fixture', pane_read_aloud_lead_ins_v1: 'off', ...options.saved });
  context = { btoa, fetch, Blob, TextEncoder, crypto: globalThis.crypto, AbortController, URLSearchParams,
    localStorage: options.storage || values, setTimeout, clearTimeout,
    setInterval(fn, ms) { const id = ++interval; intervals.set(id, { fn, ms }); return id; }, clearInterval(id) { intervals.delete(id); },
    URL: { createObjectURL(blob) { const url = 'blob:fixture-' + (++serial); urls.set(url, blob); return url; }, revokeObjectURL(url) { revoked.push(url); } },
    ...(options.globals || {}) };
  vm.createContext(context); vm.runInContext(defaults + '\n' + core + '\n' + settings + '\n' + contextService + '\n' + docSource + '\n' + readAloud, context);
  api = context.opcReadAloud;
  const tick = async () => { for (const [id, timer] of [...intervals]) if (intervals.has(id) && timer.ms === 250) timer.fn(); await settle(); };
  const countdownTick = async () => { for (const [id, timer] of [...intervals]) if (intervals.has(id) && timer.ms === 1000) timer.fn(); await settle(); };
  const close = () => {
    api.close(); for (const job of api.jobs.values()) job.controller.abort();
    for (const gate of titleWaits) gate.resolve(json({ text: '' }));
    for (const gate of [...cueWaits, ...audioWaits, ...providerWaits]) gate.release();
  };
  return { api, doc: context.opcReadAloudDoc, context, page, items, requests, posts, warms, urls, revoked, titleWaits, cueWaits, audioWaits, providerWaits,
    save, options, tick, countdownTick, close, json, get providers() { return providers; } };
}
const NATIVE = { backend: 'claude', conversation: 'native-conversation', message: 'native-message', part: 'thinking:2',
  itemKey: 'item:server-stamped@native', readKey: 'round:server-stamped@native', time: 1794050100,
  contextQuery: { backend: 'claude', targetRef: 'captured-native-target', before: 'native-before-cut' } };

const LIVE_VOICES = { ...VIEW, voiceId: 'voice-b', voiceName: 'Beta',
  voices: [{ id: 'voice-a', name: 'Alpha' }, { id: 'voice-b', name: 'Beta' }, { id: 'voice-c', name: 'Gamma' }] };
for (const phone of [false, true]) test('player voice: direct picker shares the preference but identifies a saved reading’s captured voice on ' + (phone ? 'phone' : 'desktop'), async () => {
  const rig = documentRig({ phone, settingsView: LIVE_VOICES }), spec = { ...NATIVE, text: 'Exact saved source.' };
  const item = rig.save(spec); item.voice = { voiceId: 'voice-a', voiceName: 'Alpha' };
  const view = rig.api.open({ ...spec, doc: rig.page.doc });
  try {
    await until(() => view.player?.playing); await settle();
    const select = rig.page.body.querySelector('.ra-voice'), status = rig.page.body.querySelector('.ra-voice-status');
    assert.equal(select.value, 'voice-a', 'the saved preference does not impersonate the audible voice');
    assert.match(status.textContent, /Playing: Alpha.*Saved for future readings: Beta/);
    if (phone) {
      const row = rig.page.body.querySelector('.ra-route');
      assert.equal(row.children[1], select.parent);
      assert.equal(row.children[2].tagName, 'DETAILS');
      assert.match(row.querySelector('.ra-route-note').textContent, /browser|iOS/);
    } else assert.equal(rig.page.body.querySelector('.ra-route'), null);
    const host = new rig.page.Node('div'); rig.page.body.append(host);
    const panel = rig.api.settingsPanel(host, { doc: rig.page.doc, open: true }); await settle();
    assert.equal(host.querySelector('.ra-set-voice').value, 'voice-b');
    select.value = 'voice-c'; select.onchange(); await settle();
    assert.equal(panel.view.voiceId, 'voice-c');
    assert.equal(host.querySelector('.ra-set-voice').value, 'voice-c');
    assert.equal(rig.posts.length, 0, 'no rewrite or save of the reading');
    assert.deepEqual(plain(rig.requests.filter(r => r.path === '/api/read-aloud/settings' && r.body).at(-1).body),
      { schemaVersion: 1, voiceId: 'voice-c', voiceName: 'Gamma' });
  } finally { rig.close(); }
});

test('player voice: account refresh and preference save failures retain named choices and report inline', async () => {
  const rig = documentRig({ settingsView: LIVE_VOICES, failSettings: true, failCatalog: true });
  const spec = { ...NATIVE, text: 'Saved source.' }; rig.save(spec).voice = { voiceId: 'voice-a', voiceName: 'Alpha' };
  const view = rig.api.open({ ...spec, doc: rig.page.doc });
  try {
    await until(() => view.player?.playing); await settle();
    const select = rig.page.body.querySelector('.ra-voice');
    rig.page.body.querySelector('.ra-voice-refresh').onclick(); await settle();
    assert.equal(select.children.length, 3);
    assert.equal(select.value, 'voice-a');
    assert.match(rig.page.body.querySelector('.ra-voice-status').textContent, /list unavailable.*kept/);
    select.value = 'voice-b'; select.onchange(); await settle();
    assert.match(rig.page.body.querySelector('.ra-voice-status').textContent, /Preference was not saved/);
  } finally { rig.close(); }
});

function choosePlayerVoice(rig, id) {
  const select = rig.page.body.querySelector('.ra-voice'); select.value = id; select.onchange();
}
test('player voice: an already mounted settings panel in another frame reads the shared saved preference without re-voicing its own reading', async () => {
  const channels = new Set(), notices = [];
  class Channel {
    constructor(name) { this.name = name; channels.add(this); }
    postMessage(data) { notices.push(data); for (const other of channels) if (other !== this && other.name === this.name) queueMicrotask(() => other.onmessage?.({ data })); }
  }
  const globals = { BroadcastChannel: Channel };
  const first = documentRig({ settingsView: LIVE_VOICES, globals }), second = documentRig({ settingsView: LIVE_VOICES, globals });
  const server = first.context.fetch, local = second.context.fetch;
  second.context.fetch = (url, init) => url === '/api/read-aloud/settings' ? server(url, init) : local(url, init);
  const spec = { ...NATIVE, text: 'Captured voice in two independent frames.' };
  for (const rig of [first, second]) rig.save(spec).voice = { voiceId: 'voice-a', voiceName: 'Alpha' };
  const one = first.api.open({ ...spec, doc: first.page.doc }), two = second.api.open({ ...spec, doc: second.page.doc });
  const host = new second.page.Node('div'); second.page.body.append(host);
  second.api.settingsPanel(host, { doc: second.page.doc, open: true });
  try {
    await until(() => one.player?.playing && two.player?.playing); await settle();
    const source = two.audio.src;
    choosePlayerVoice(first, 'voice-c'); await settle();
    assert.equal(host.querySelector('.ra-set-voice').value, 'voice-c');
    assert.equal(two.player.voice.voiceId, 'voice-a'); assert.equal(two.audio.src, source);
    assert.match(second.page.body.querySelector('.ra-voice-status').textContent, /Saved for future readings: Gamma/);
    assert.deepEqual(notices, [null], 'only an invalidation notice crosses frames, never private settings');
  } finally { first.close(); second.close(); }
});

function voiceFixture(options = {}) {
  const rig = documentRig({ seconds: 100, voiceSeconds: { 'voice-a': 100, 'voice-b': 200, 'voice-c': 50 },
    settingsView: LIVE_VOICES, ...options });
  const spec = { ...NATIVE, text: 'Exact source, unchanged by a voice audition.' };
  const item = rig.save(spec, 'First saved block.\n\nSecond saved block.', [
    { index: 0, text: 'First saved block.', chars: 100, seconds: 100, cached: true },
    { index: 1, text: 'Second saved block.', chars: 100, seconds: 100, cached: true } ]);
  item.voice = { voiceId: 'voice-a', voiceName: 'Alpha' };
  const view = rig.api.open({ ...spec, doc: rig.page.doc });
  return { rig, view, spec, item };
}

test('live voice: saved speech switches at the same block and fractional position using new durations, without a rewrite', async () => {
  const { rig, view } = voiceFixture();
  try {
    await until(() => view.player?.playing); view.player.jump(1); await settle();
    view.audio.currentTime = 50;
    const identity = { createdAt: view.item.createdAt, sourceHash: view.item.sourceHash, text: view.item.text };
    choosePlayerVoice(rig, 'voice-b'); await settle();
    assert.equal(view.player.index, 1);
    assert.equal(view.audio.currentTime, 100, 'half of the new 200 second block, not the old 50 seconds');
    assert.equal(view.player.voice.voiceId, 'voice-b'); assert.equal(view.audio.paused, false);
    assert.equal(view.item.chunks[1].seconds, 200); assert.equal(view.item.chunks[1].measured, true);
    assert.equal(view.item.chunks[0].seconds, undefined, 'old-voice measurements do not drive the new timeline');
    assert.deepEqual({ createdAt: view.item.createdAt, sourceHash: view.item.sourceHash, text: view.item.text }, identity);
    assert.equal(view.item.voice.voiceId, 'voice-a', 'the captured voice is not rewritten');
    assert.equal(rig.posts.length, 0); assert.equal(rig.providers, 0);
    assert.match(rig.page.body.querySelector('.ra-voice-status').textContent, /Playing: Beta/);
    assert.ok(rig.requests.some(r => r.path === '/api/read-aloud/audio' && r.body.voiceId === 'voice-b' && r.body.chunk === 1 && r.body.generation.createdAt === identity.createdAt));
  } finally { rig.close(); }
});

test('live voice: newest quick choice wins late synthesis and serialized preference saves', async () => {
  const { rig, view } = voiceFixture({ holdAudio: body => !!body.voiceId && body.chunk === 0 });
  const fetch = rig.context.fetch, saves = [];
  rig.context.fetch = (url, init) => {
    if (url === '/api/read-aloud/settings' && init?.method === 'POST') {
      const gate = held(); saves.push({ ...gate, body: JSON.parse(init.body), release: () => gate.resolve(fetch(url, init)) }); return gate.promise;
    }
    return fetch(url, init);
  };
  try {
    await until(() => view.player?.playing); view.audio.currentTime = 40;
    choosePlayerVoice(rig, 'voice-b'); await settle();
    choosePlayerVoice(rig, 'voice-c'); await settle();
    assert.equal(saves.length, 1, 'the second preference write waits for the first, without delaying synthesis');
    assert.match(rig.page.body.querySelector('.ra-voice-status').textContent, /Switching to Gamma/);
    const older = rig.audioWaits.find(g => g.body.voiceId === 'voice-b'), newest = rig.audioWaits.find(g => g.body.voiceId === 'voice-c');
    newest.release(); await settle();
    const source = view.audio.src, plays = view.audio.plays.length;
    assert.equal(rig.urls.get(source).request.voiceId, 'voice-c'); assert.equal(view.audio.currentTime, 20);
    older.release(); saves[0].release(); await settle();
    assert.equal(saves.length, 2); saves[1].release(); await settle();
    assert.equal(view.audio.src, source); assert.equal(view.audio.plays.length, plays);
    assert.equal(rig.page.body.querySelector('.ra-voice').value, 'voice-c');
    assert.equal(rig.requests.filter(r => r.path === '/api/read-aloud/settings' && r.body).at(-1).body.voiceId, 'voice-c');
    assert.ok(![...rig.urls.values()].some(blob => blob.request?.voiceId === 'voice-b'), 'late obsolete bytes never acquire a player URL');
  } finally { rig.close(); }
});

test('live voice: a failed synthesis restores the previous voice and place paused, while a failed preference save still permits audition', async () => {
  const { rig, view } = voiceFixture({ failAudio: body => body.voiceId === 'voice-b', failSettings: true });
  try {
    await until(() => view.player?.playing); view.audio.currentTime = 37;
    const source = view.audio.src;
    choosePlayerVoice(rig, 'voice-b'); await settle();
    assert.equal(view.player.voice.voiceId, 'voice-a'); assert.equal(view.audio.src, source);
    assert.equal(view.audio.currentTime, 37); assert.equal(view.audio.paused, true);
    assert.equal(rig.page.body.querySelector('.ra-voice').value, 'voice-a');
    assert.match(rig.page.body.querySelector('.ra-voice-status').textContent, /Could not switch to Beta.*previous voice is paused.*Preference was not saved/);
    choosePlayerVoice(rig, 'voice-c'); await settle();
    assert.equal(view.player.voice.voiceId, 'voice-c');
    assert.equal(view.audio.paused, true, 'failure and an explicit paused state do not silently resume');
    assert.match(rig.page.body.querySelector('.ra-voice-status').textContent, /Preference was not saved/);
    view.player.resume(); await settle(); assert.equal(view.audio.paused, false);
  } finally { rig.close(); }
});

for (const action of ['pause before', 'pause during', 'stop', 'close']) test('live voice: ' + action + ' wins an in-flight switch', async () => {
  const actions = {};
  const { rig, view } = voiceFixture({ holdAudio: body => body.voiceId === 'voice-b' && body.chunk === 0,
    globals: { navigator: { mediaSession: { setActionHandler(name, fn) { actions[name] = fn; } } } } });
  try {
    await until(() => view.player?.playing);
    if (action === 'pause before') view.player.pause();
    choosePlayerVoice(rig, 'voice-b'); await settle();
    if (action === 'pause during') actions.pause();
    if (action === 'stop') actions.stop();
    if (action === 'close') rig.api.close();
    const plays = view.audio.plays.length;
    rig.audioWaits.find(g => g.body.voiceId === 'voice-b').release(); await settle();
    assert.equal(view.audio.paused, true); assert.equal(view.audio.plays.length, plays);
    if (action.startsWith('pause')) {
      assert.equal(view.player.voice.voiceId, 'voice-b'); assert.equal(view.player.playing, false);
      view.player.resume(); await settle(); assert.equal(view.audio.paused, false);
    } else assert.equal(rig.api.current, null);
  } finally { rig.close(); }
});

for (const kind of ['rounds', 'items']) for (const automatic of [false, true]) test('live voice: explicit audition carries through ' + kind + (automatic ? ' Auto-play' : ' navigation') + ' and warm audio, but not a fresh opening', async () => {
  const rig = documentRig({ seconds: 100, settingsView: LIVE_VOICES });
  const first = { ...NATIVE, text: 'First exact source.', message: kind + '-first' };
  const next = { ...first, text: 'Second exact source.', message: kind + '-second' };
  for (const spec of [first, next]) rig.save(spec).voice = { voiceId: 'voice-a', voiceName: 'Alpha' };
  const commands = [], playlist = { kind,
    state: () => ({ position: 1, count: 2, next: true, more: 1, upcoming: rig.api.itemKey(next), labels: { next: 'Next', markNext: kind === 'rounds' ? 'Read & next' : null } }),
    prepare: () => next, leadIn: () => null,
    go: ({ open, mark }) => { commands.push(mark); open(next); } };
  const view = rig.api.open({ ...first, playlist, doc: rig.page.doc });
  try {
    await until(() => view.player?.playing); await rig.tick();
    choosePlayerVoice(rig, 'voice-b'); await settle(); await rig.tick();
    assert.ok(rig.warms.some(body => body.voiceId === 'voice-b'), 'one-ahead preparation is voice-pinned after the audition');
    if (automatic) {
      press(rig.page.body.querySelector('.ra-auto')); view.audio.paused = true; view.audio.ended = true; view.audio.onended(); await settle();
      for (let i = 0; i < 5; i++) await rig.countdownTick();
    } else press(rig.page.body.querySelector(kind === 'rounds' ? '.ra-read-next' : '.ra-next-unread'));
    await settle();
    const continued = rig.api.current;
    assert.notEqual(continued, view); assert.equal(continued.audio, view.audio);
    assert.equal(continued.player.voice.voiceId, 'voice-b');
    assert.deepEqual(commands, [kind === 'rounds']);
    rig.api.close();
    const fresh = rig.api.open({ ...next, doc: rig.page.doc }); await settle();
    assert.equal(fresh.player.voice.voiceId, 'voice-a', 'opening a saved reading does not authorize re-voicing');
    assert.equal(rig.posts.length, 0);
  } finally { rig.close(); }
});

test('live voice: network failure is explicit and a late older error cannot replace a newer audition', async () => {
  const { rig, view } = voiceFixture({ holdAudio: body => body.voiceId === 'voice-b' && body.chunk === 0 });
  try {
    await until(() => view.player?.playing); view.audio.currentTime = 30;
    choosePlayerVoice(rig, 'voice-b'); await settle();
    choosePlayerVoice(rig, 'voice-c'); await settle();
    const source = view.audio.src;
    rig.audioWaits[0].resolve({ ok: false, status: 502, json: async () => ({ error: 'Late obsolete synthesis failed.' }) }); await settle();
    assert.equal(view.audio.src, source); assert.equal(view.player.voice.voiceId, 'voice-c');
    assert.doesNotMatch(rig.page.body.querySelector('.ra-voice-status').textContent, /failed/i);
    const fetch = rig.context.fetch;
    rig.context.fetch = (url, init) => url === '/api/read-aloud/audio' && JSON.parse(init.body).voiceId === 'voice-b'
      ? Promise.reject(new TypeError('Inert network failure.')) : fetch(url, init);
    choosePlayerVoice(rig, 'voice-b'); await settle();
    assert.equal(view.audio.src, source); assert.equal(view.audio.paused, true);
    assert.match(rig.page.body.querySelector('.ra-voice-status').textContent, /Could not switch.*network failure/);
  } finally { rig.close(); }
});

test('live voice: new rewrite parts and internal document sections use the explicit session voice without old duration estimates', async () => {
  const { rig, view } = voiceFixture();
  try {
    await until(() => view.player?.playing);
    choosePlayerVoice(rig, 'voice-b'); await settle();
    const next = { ...view.item, complete: false, chunks: [...view.item.chunks, { index: 2, text: 'New pass.', chars: 100, seconds: 999, measured: true, cached: true }] };
    view.player.grow(next);
    assert.equal(view.item.chunks[2].seconds, undefined); assert.equal(view.item.chunks[2].measured, undefined);
    view.player.jump(2); await settle();
    assert.equal(rig.urls.get(view.audio.src).request.voiceId, 'voice-b');
  } finally { rig.close(); }
  const sections = documentRig({ settingsView: LIVE_VOICES, seconds: 30 });
  const sectionView = sections.api.open({ ...NATIVE, text: documentText(3), doc: sections.page.doc });
  try {
    await until(() => sectionView.player?.playing);
    choosePlayerVoice(sections, 'voice-c'); await settle();
    press(sections.page.body.querySelector('.ra-section-next')); await settle();
    assert.equal(sectionView.section, 1);
    assert.equal(sectionView.player.voice.voiceId, 'voice-c');
    assert.equal(sections.urls.get(sectionView.audio.src).request.voiceId, 'voice-c');
  } finally { sections.close(); }
});

test('U59 C4/C11: oversized native admission freezes native cut/keys/time and separates internal section movement from outer marks', async () => {
  const rig = documentRig({ savedSections: false }), source = documentText(3), commands = [];
  const next = { state: () => ({ next: true, more: 7, upcoming: 'outer-next' }), prepare: () => { throw new Error('Outer preparation must wait for the last section'); },
    go: payload => { commands.push(payload.markCurrent); return 'outer notice'; } };
  const view = rig.api.open({ ...NATIVE, text: source, next, doc: rig.page.doc });
  try {
    await until(() => view.plan && view.player?.playing); await view.job.promise; await settle();
    const plan = view.plan, section = plan.sections[0];
    assert.ok(plan.sections.length > 1);
    assert.equal(view.spec.backend, 'view'); assert.equal(view.spec.message, section.key.message);
    assert.deepEqual(plain(view.spec.native), { key: plain(rig.api.itemKey(NATIVE)), itemKey: NATIVE.itemKey, readKey: NATIVE.readKey, time: NATIVE.time, contextQuery: NATIVE.contextQuery });
    const identity = 'native:' + JSON.stringify([NATIVE.backend, NATIVE.conversation, NATIVE.message, NATIVE.part]);
    assert.equal(section.key.conversation, 'doc-' + hashText(identity).slice(0, 16));
    assert.equal(section.sourceHash, hashText(section.text));
    assert.equal(rig.posts[0].sourceHash, section.sourceHash);
    assert.equal(rig.posts[0].meta.sourceChars, section.text.length);
    const cuts = rig.requests.filter(r => r.path.startsWith('/api/read-aloud/context?')).map(r => new URLSearchParams(r.path.split('?')[1]).get('before'));
    assert.deepEqual(cuts, [NATIVE.contextQuery.before]);
    assert.ok(!cuts.some(c => c.startsWith('sec-')));
    const element = view.audio;
    press(rig.page.body.querySelector('.ra-section-next'));
    await until(() => view.section === 1 && view.job); await view.job.promise; await settle();
    assert.equal(view.audio, element); assert.equal(rig.page.audios.length, 1);
    assert.deepEqual(commands, []);
    press(rig.page.body.querySelector('.ra-section-previous')); await until(() => view.section === 0 && view.player?.playing);
    assert.deepEqual(commands, []);
    press(rig.page.body.querySelector('.ra-read-next')); await settle();
    assert.deepEqual(commands, [true], 'only the explicit captured outer command gets a read mark');
    assert.equal(rig.page.body.querySelector('.ra-next-unread').textContent, 'Next unread · 7 more');
    assert.equal(view.plan, plan);
  } finally { rig.close(); }
});

for (const file of Object.keys(docFixtures.FILES)) test('U59 C5: immediate actual-player fixed Contents consumes stripped fixture ' + file, async () => {
  const rig = documentRig({ holdTitles: true }), text = docFixtures.loadText(file);
  const view = rig.api.open({ text, title: file, document: { identity: 'fixture:' + file, modifiedAt: null, gatheredTags: false }, doc: rig.page.doc });
  try {
    assert.equal(rig.page.audios.length, 1, 'the unlocked element and sheet exist synchronously');
    assert.ok(rig.page.body.querySelector('.ra-overlay'));
    await until(() => view.plan);
    const plan = view.plan, rows = rig.page.body.querySelectorAll('.ra-section-row');
    assert.equal(rows.length, plan.sections.length); assert.equal(plan.text, text.replace(/\r\n?/g, '\n'));
    assert.equal(plan.sections.map(s => s.text).join(''), plan.text);
    assert.equal(plan.titlesStatus, 'pending');
    const fixed = plain(plan.sections.map(s => [s.index, s.start, s.end, s.key, s.sourceHash]));
    if (plan.sections.length >= 2) {
      assert.equal(view.item, null); assert.equal(rig.posts.length, 0); assert.equal(rig.providers, 0);
      assert.equal(rig.requests.filter(r => r.path.startsWith('/api/read-aloud/item')).length, 0);
      press(rows[0]);
    } else {
      // Piece (b): a 1-section document (<= DOC_ONE, e.g. skyview) starts section 0 immediately instead of stopping on Contents.
      assert.equal(rig.page.body.querySelector('.ra-contents-sheet').hidden, true);
    }
    await until(() => view.player?.playing);
    const block = rig.page.body.querySelector('.ra-chunk'), key = view.spec.message;
    rig.titleWaits[0].resolve(rig.json({ text: plan.sections.map((s, i) => (i + 1) + ' | Refined whole title | Covers the entire section.').join('\n') }));
    await plan.titled; await settle();
    assert.equal(view.plan, plan); assert.equal(view.spec.message, key); assert.equal(view.section, 0);
    assert.equal(rig.page.body.querySelector('.ra-chunk'), block, 'title arrival never rebuilds selected words');
    assert.deepEqual(plain(plan.sections.map(s => [s.index, s.start, s.end, s.key, s.sourceHash])), fixed);
    assert.match(textOf(rows[0]), /Refined whole title/);
  } finally { rig.close(); }
});

test('U59 C5: a delayed title reply after replacement is inert; failure keeps usable deterministic rows', async () => {
  const rig = documentRig({ holdTitles: true }), text = documentText(2);
  const old = rig.api.open({ text, document: { identity: 'old document' }, doc: rig.page.doc });
  try {
    await until(() => old.plan);
    const plan = old.plan;
    const next = rig.api.open({ text: text.replace('Topic 1', 'Other 1'), document: { identity: 'new document' }, doc: rig.page.doc });
    await until(() => next.plan);
    const rows = rig.page.body.querySelectorAll('.ra-section-row'), before = rows.map(textOf);
    rig.titleWaits[0].resolve(rig.json({ text: '1 | Obsolete title arrives | Must not publish.' }));
    await plan.titled; await settle();
    assert.equal(rig.api.current, next); assert.deepEqual(rows.map(textOf), before);
    rig.titleWaits[1].resolve({ ok: false }); await next.plan.titled; await settle();
    assert.equal(next.plan.titlesStatus, 'error');
    assert.match(next.plan.titlesError, /note writer answered HTTP/);
    assert.deepEqual(rows.map(textOf), before);
    press(rows[0]); await until(() => next.player?.playing);
  } finally { rig.close(); }
});

test('U59 C5: identity is not content; editing reuses only unchanged section keys in the actual admission path', async () => {
  const rig = documentRig(), text = documentText(3);
  try {
    const first = rig.api.open({ text, document: { identity: 'stable identity' }, doc: rig.page.doc }); await until(() => first.plan);
    const plan = first.plan;
    const edit = rig.api.open({ text: text.replace('Topic 3 has exact words.', 'Topic 3 has other words.'), document: { identity: 'stable identity' }, doc: rig.page.doc }); await until(() => edit.plan);
    assert.equal(edit.plan.sections[0].key.message, plan.sections[0].key.message);
    assert.equal(edit.plan.sections[0].key.conversation, plan.sections[0].key.conversation);
    assert.notEqual(edit.plan.hash, plan.hash);
    const other = rig.api.open({ text, document: { identity: 'another identity' }, doc: rig.page.doc }); await until(() => other.plan);
    assert.equal(other.plan.hash, plan.hash); assert.equal(other.plan.sections[0].key.message, plan.sections[0].key.message);
    assert.notEqual(other.plan.sections[0].key.conversation, plan.sections[0].key.conversation);
  } finally { rig.close(); }
});

for (const [name, text, gatheredTags, empty] of [
  ['empty', ' \n ', false, true], ['image-only', '![An image](image.png)', false, true], ['gathered vocabulary', '#a #b #c', true, true],
  ['numeric prose', '12345\n\n2026-11-07', false, false], ['raw prose', 'A short raw document.', false, false],
  ['rendered tag slice', '# Tag results\n\nA real result about #a.', false, false],
  ['indivisible oversized', '```\n' + 'x'.repeat(60000) + '\n```', false, false],
]) test('U59 C6: document admission for ' + name + ' is empty honestly or passes through A4 once without recursion', async () => {
  const rig = documentRig({ savedSections: false }), view = rig.api.open({ text, document: { identity: name, gatheredTags }, doc: rig.page.doc });
  try {
    await until(() => view.plan);
    if (empty) {
      assert.equal(view.plan.empty, true); assert.equal(view.plan.sections.length, 0);
      assert.equal(rig.page.body.querySelector('.ra-state').textContent, 'Nothing to read aloud here');
      assert.equal(rig.posts.length, 0); assert.equal(rig.providers, 0);
    } else {
      const plan = view.plan;
      assert.equal(plan.sections.length, 1); assert.equal(rig.page.body.querySelector('.ra-contents-bar').hidden, true);
      assert.equal(rig.page.body.querySelector('.ra-contents-sheet').hidden, true, 'Piece (b): 1-section document starts immediately without opening Contents');
      await until(() => view.job); await view.job.promise; await settle();
      assert.equal(view.plan, plan); assert.equal(view.spec.text, plan.sections[0].text);
      assert.equal(rig.posts[0].sourceHash, hashText(plan.sections[0].text));
      assert.equal(rig.posts[0].key.message, plan.sections[0].key.message);
      assert.equal(rig.requests.filter(r => r.path === '/api/note-writer').length, 1);
      if (name === 'indivisible oversized') { assert.equal(plan.sections[0].oversized, true); assert.equal(rig.providers, 1); }
      assert.equal(view.player.more, false);
    }
  } finally { rig.close(); }
});

test('U59 C6: complete old long native readings replay unchanged; only explicit Regenerate admits sections', async () => {
  const rig = documentRig(), text = documentText(3), oldWords = 'Exact old long saved words.';
  rig.save({ ...NATIVE, text }, oldWords);
  const view = rig.api.open({ ...NATIVE, text, doc: rig.page.doc });
  try {
    await until(() => view.player?.playing);
    assert.equal(view.item.text, oldWords); assert.equal(view.plan, null); assert.equal(view.spec.backend, 'claude');
    assert.equal(rig.requests.filter(r => r.path === '/api/note-writer').length, 0);
    press(rig.page.body.querySelector('.ra-regenerate')); await until(() => view.plan && view.section === 0 && view.player?.playing);
    assert.equal(view.spec.native.key.message, NATIVE.message); assert.equal(view.spec.backend, 'view');
  } finally { rig.close(); }
});

for (const [rate, threshold] of [[0.75, 900], [1, 900], [2, 600]]) test('U59 C7: sections prepare at half or ten listening minutes left at rate ' + rate, async () => {
  const rig = documentRig({ seconds: 1800, saved: { pane_read_aloud_rate_v1: String(rate) } });
  const here = { ...NATIVE, text: 'Current bounded reading.' }, next = { ...NATIVE, message: 'next-section', text: 'Next bounded reading.' };
  rig.save(here); const future = rig.save(next, 'Future words.', [{ index: 0, text: 'First future part.', chars: 18, seconds: 900 }, { index: 1, text: 'Second future part.', chars: 19, seconds: 900 }]);
  let prepares = 0;
  const playlist = { kind: 'sections', state: () => ({ position: 1, count: 3, previous: false, next: true, more: null, upcoming: rig.api.itemKey(next),
    labels: { previous: null, next: 'Next section', markNext: null } }), prepare: () => { prepares++; return next; }, go() {}, leadIn: () => null };
  const view = rig.api.open({ ...here, playlist, doc: rig.page.doc });
  try {
    await until(() => view.player?.playing); await rig.tick(); assert.equal(prepares, 0);
    view.audio.currentTime = threshold - 0.1; await rig.tick(); assert.equal(prepares, 0);
    view.audio.currentTime = threshold; await rig.tick(); await settle();
    assert.equal(prepares, 1); assert.equal(rig.warms.filter(b => b.id === future.id).length, 1);
    assert.deepEqual(rig.warms.filter(b => b.id === future.id).map(b => b.chunk), [0], 'only the first future audio part is warmed');
    for (let i = 0; i < 4; i++) await rig.tick();
    assert.equal(prepares, 1, 'the rest of the playlist is not prepared');
  } finally { rig.close(); }
});

test('U59 C7: an unfinished first pass is not the whole section duration; the single future rewrite continues beyond readiness', async () => {
  const rig = documentRig({ savedSections: false, holdProvider: 1 });
  const here = { ...NATIVE, text: 'Current section source. '.repeat(1400) }, future = { ...NATIVE, message: 'future-bounded', text: 'Future section source. '.repeat(1300) };
  let prepares = 0;
  const playlist = { kind: 'sections', state: () => ({ position: 1, count: 4, previous: false, next: true, more: null, upcoming: rig.api.itemKey(future),
    labels: { previous: null, next: 'Next section', markNext: null } }), prepare: () => { prepares++; return future; }, go() {}, leadIn: () => null };
  const view = rig.api.open({ ...here, playlist, doc: rig.page.doc });
  try {
    await until(() => view.player?.playing && rig.providerWaits.length === 1);
    await rig.tick(); assert.equal(prepares, 0, 'source-duration estimate prevents a short first pass triggering a long section early');
    rig.providerWaits[0].release(); await view.job.promise; await settle();
    const halfway = view.player.total() / 2; view.audio.currentTime = halfway;
    await rig.tick(); await until(() => rig.warms.some(b => b.id.includes('future-bounded')));
    await until(() => !rig.api.jobs.size);
    assert.equal(prepares, 1);
    const futurePosts = rig.posts.filter(p => p.key.message === future.message);
    assert.equal(futurePosts.length, rig.api.splitPasses(future.text).length);
    assert.ok(futurePosts.length > 1, 'first readiness did not suspend the remaining rewrite passes');
    assert.ok(rig.warms.filter(b => b.id.includes('future-bounded')).every(b => b.chunk === 0));
  } finally { rig.close(); }
});

test('U59 C7/C11: internal sections exclude the outer future round until the logical last section', async () => {
  const rig = documentRig({ seconds: 1800 }), text = documentText(2, 26000), outer = { ...NATIVE, message: 'outer-future', text: 'Outer future words.' };
  rig.save(outer); let outerPrepares = 0;
  const next = { state: () => ({ next: true, upcoming: outer.message, more: 2 }), prepare: () => { outerPrepares++; return { ...outer, part: 'text' }; }, go() {} };
  const view = rig.api.open({ ...NATIVE, part: 'text', text, next, doc: rig.page.doc });
  try {
    await until(() => view.player?.playing && view.plan);
    view.audio.currentTime = 900; await rig.tick();
    assert.equal(outerPrepares, 0);
    assert.equal(rig.warms.length, 1);
    assert.equal(rig.warms[0].id, readingKey(view.plan.sections[1].key));
    press(rig.page.body.querySelector('.ra-section-next')); await until(() => view.section === 1 && view.player?.playing);
    view.audio.currentTime = 900; await rig.tick();
    assert.equal(outerPrepares, 1);
    assert.equal(view.section, 1, 'obtaining a future spec never mutates the section position');
  } finally { rig.close(); }
});

for (const order of ['cue first', 'reading first']) test('U59 C8: held ' + order + ' readiness sequences one element; cue end is never reading end', async () => {
  const rig = documentRig({ holdCue: true, holdAudio: () => true, saved: { pane_read_aloud_lead_ins_v1: 'on', pane_read_aloud_autoplay_v1: 'on' } });
  const spec = { ...NATIVE, text: 'Exact source words.' }, words = '## Topic\n\nExact **saved** words.', marks = [];
  rig.save(spec, words);
  const view = rig.api.open({ ...spec, next: { state: () => ({ next: false }), go: p => marks.push(p.markCurrent) }, doc: rig.page.doc });
  try {
    await until(() => rig.cueWaits.length && rig.audioWaits.length);
    const audio = view.audio;
    if (order === 'cue first') rig.cueWaits[0].release(); else rig.audioWaits[0].release();
    await settle(); assert.equal(rig.urls.get(audio.src)?.role, undefined, 'one readiness alone cannot claim the element');
    if (order === 'cue first') rig.audioWaits[0].release(); else rig.cueWaits[0].release();
    await until(() => rig.urls.get(audio.src)?.role === 'cue');
    rig.page.win.getSelection = () => 'selected saved words';
    endPageAudio(audio); await settle();
    assert.equal(rig.urls.get(audio.src)?.role, 'reading'); assert.equal(rig.page.audios.length, 1);
    assert.equal(view.player.playing, true); assert.equal(view.item.text, words); assert.equal(rig.page.win.getSelection(), 'selected saved words');
    assert.deepEqual(marks, []); assert.equal(rig.page.body.querySelector('.ra-countdown').hidden, true);
    assert.equal(rig.posts.length, 0, 'the metadata cue is never saved as body words');
    assert.equal(copiedText(rig.page, view), words);
    const cue = rig.requests.find(r => r.path === '/api/read-aloud/cue').body;
    assert.deepEqual(Object.keys(cue).sort(), ['schemaVersion', 'text']); assert.equal(cue.schemaVersion, 1);
    assert.ok(cue.text.length > 0 && cue.text.length <= 240); assert.doesNotMatch(cue.text, /Exact|saved|Topic/);
  } finally { rig.close(); }
});

test('U59 C8: optional cue failure falls through to the exact usable saved reading and Copy', async () => {
  const rig = documentRig({ failCue: true, saved: { pane_read_aloud_lead_ins_v1: 'on' } }), spec = { ...NATIVE, text: 'Source.' };
  rig.save(spec, 'Exact retained body words.');
  const view = rig.api.open({ ...spec, doc: rig.page.doc });
  try {
    await until(() => view.player?.playing);
    assert.equal(rig.urls.get(view.audio.src)?.role, 'reading'); assert.equal(view.item.text, 'Exact retained body words.');
    assert.equal(copiedText(rig.page, view), view.item.text); assert.equal(rig.page.audios.length, 1);
    assert.equal(rig.requests.filter(r => r.path === '/api/read-aloud/cue').length, 1);
  } finally { rig.close(); }
});

for (const action of ['tap', 'pause', 'restart', 'close', 'regenerate', 'switch']) test('U59 C8: a late held cue cannot take over after ' + action, async () => {
  const rig = documentRig({ holdCue: true, saved: { pane_read_aloud_lead_ins_v1: 'on' } }), spec = { ...NATIVE, text: 'Current source.' };
  const words = 'Exact saved words.';
  rig.save(spec, words, [{ index: 0, text: words, chars: words.length, seconds: 1800 }, { index: 1, text: 'Second words.', chars: 13, seconds: 1800 }]);
  const view = rig.api.open({ ...spec, doc: rig.page.doc });
  try {
    await until(() => view.player && rig.cueWaits.length);
    rig.options.holdCue = false; rig.options.failCue = true; // any newer optional lead-in fails independently, never the body
    if (action === 'tap') view.player.jump(1);
    else if (action === 'pause') view.player.toggle();
    else if (action === 'restart') view.player.restart();
    else if (action === 'close') rig.api.close();
    else if (action === 'regenerate') press(rig.page.body.querySelector('.ra-regenerate'));
    else {
      const other = { ...NATIVE, message: 'other-reading', text: 'Other source.', time: null }; rig.save(other, 'Other exact words.');
      rig.api.open({ ...other, audio: view.audio, doc: rig.page.doc });
    }
    if (action === 'regenerate') {
      await until(() => view.job); await view.job.promise;
      await until(() => rig.urls.get(view.audio.src)?.role === 'reading');
    }
    await settle(); const current = rig.api.current, source = view.audio.src;
    rig.cueWaits[0].release(); await settle();
    assert.equal(view.audio.src, source, 'late cue cannot change the newer source');
    assert.notEqual(rig.urls.get(view.audio.src)?.role, 'cue'); assert.equal(rig.page.audios.length, 1);
    if (action === 'pause') assert.equal(view.player.playing, false);
    if (action === 'tap') assert.equal(view.player.index, 1);
    if (action === 'switch') assert.equal(current.item.text, 'Other exact words.');
    if (action === 'regenerate') assert.equal(rig.urls.get(view.audio.src).request.generation.createdAt, view.item.createdAt);
    if (action !== 'close' && action !== 'regenerate' && action !== 'switch') assert.equal(view.item.text, words);
    const cueURLs = [...rig.urls].filter(([, blob]) => blob.role === 'cue').map(([url]) => url);
    assert.ok(cueURLs.every(url => rig.revoked.filter(x => x === url).length === 1), 'every obsolete cue URL is released once');
  } finally { rig.close(); }
});

test('U59 C8: pausing an already speaking lead-in restores reading handlers and keeps the pending body paused', async () => {
  const rig = documentRig({ saved: { pane_read_aloud_lead_ins_v1: 'on' } }), spec = { ...NATIVE, text: 'Source.' };
  rig.save(spec);
  const view = rig.api.open({ ...spec, doc: rig.page.doc });
  try {
    await until(() => rig.urls.get(view.audio.src)?.role === 'cue');
    view.player.toggle(); await settle();
    assert.equal(rig.urls.get(view.audio.src)?.role, 'reading'); assert.equal(view.player.playing, false);
    view.player.toggle(); await settle(); assert.equal(view.player.playing, true);
    assert.equal(rig.requests.filter(r => r.path === '/api/read-aloud/cue').length, 1);
  } finally { rig.close(); }
});

test('U59 C2/C4: a long prepared native keeps its requested four-field key through first-section handover', async () => {
  const rig = documentRig({ savedSections: false }), next = { ...NATIVE, text: documentText(3) };
  const handle = rig.api.prepare(next);
  try {
    await handle.done;
    assert.equal(handle.key, readingKey(next));
    const saved = rig.posts[0], identity = 'native:' + JSON.stringify([next.backend, next.conversation, next.message, next.part]);
    assert.equal(saved.key.backend, 'view'); assert.equal(saved.key.conversation, 'doc-' + hashText(identity).slice(0, 16));
    handle.handOver(); handle.cancel();
    // An ordinary independent open takes over this same prepared actual section through the existing keyed job/cache.
    const view = rig.api.open({ ...next, doc: rig.page.doc }); await until(() => view.plan && view.player?.playing);
    assert.equal(view.spec.message, saved.key.message); assert.equal(view.spec.native.key.message, next.message);
    assert.ok(rig.requests.filter(r => r.path.startsWith('/api/read-aloud/context?')).every(r => new URLSearchParams(r.path.split('?')[1]).get('before') === next.contextQuery.before));
  } finally { handle.cancel(); rig.close(); }
});

test('U59 C2: upcoming changes while a saved lookup awaits prevent the obsolete first audio warm even without a UI tick', async () => {
  const p = pipeline(), page = fakePage(), target = { ...SPEC, message: 'future', text: 'future source' }, gate = held();
  let upcoming = 'future', lookup = false;
  const warmed = [], fetch = async (url, init = {}) => {
    if (String(url) === '/api/read-aloud/audio') warmed.push(JSON.parse(init.body));
    if (String(url).includes('message=future')) { lookup = true; return gate.promise; }
    return p.fetch(url, init);
  };
  const rig = manualPage(fetch, leadInsOff), next = { state: () => ({ next: true, more: 1, upcoming }), prepare: () => target, go() {} };
  const view = rig.api.open({ doc: rig.page.doc, ...SPEC, next });
  try {
    await until(() => view.player?.playing); await rig.tick(); await until(() => lookup);
    upcoming = 'new future';
    gate.resolve({ ok: true, json: async () => ({ found: true, item: { id: 'obsolete-future', text: 'old future words', chunks: [{ text: 'old future words', chars: 16 }], complete: true }, config: { configured: true } }) });
    await settle();
    assert.ok(!warmed.some(body => body.id === 'obsolete-future'), 'no obsolete cache warm before the next tick');
  } finally { rig.api.close(); }
});

for (const [name, query, expected] of [['explicit cut', { backend: 'claude', before: 'exact original cut' }, 'exact original cut'],
  ['legacy fallback', { backend: 'claude' }, NATIVE.message], ['explicit no-context', null, null]]) {
  test('U59 C4: native context capture preserves ' + name + ' before awaits', async () => {
    const rig = documentRig(), spec = { ...NATIVE, contextQuery: query && { ...query }, text: 'Short source to rewrite.' };
    const view = rig.api.open({ ...spec, doc: rig.page.doc });
    if (spec.contextQuery) spec.contextQuery.before = 'mutated after open';
    try {
      await until(() => view.job); await view.job.promise; await settle();
      const contexts = rig.requests.filter(r => r.path.startsWith('/api/read-aloud/context?'));
      if (expected === null) assert.equal(contexts.length, 0);
      else { assert.equal(contexts.length, 1); assert.equal(new URLSearchParams(contexts[0].path.split('?')[1]).get('before'), expected); }
      assert.equal(view.spec.time, NATIVE.time); assert.equal(view.spec.native.time, NATIVE.time);
    } finally { rig.close(); }
  });
}

for (const [name, prefs, shouldCue] of [['missing', {}, true], ['on', { pane_read_aloud_lead_ins_v1: 'on' }, true], ['off', { pane_read_aloud_lead_ins_v1: 'off' }, false],
  ['unavailable storage', {}, true]]) test('U59 C9: spoken lead-ins ' + name + ' defaults independently of rate and Auto-play', async () => {
  const saved = { pane_read_aloud_lead_ins_v1: 'on', ...prefs }, spec = { ...NATIVE, text: 'Saved source.' };
  if (name === 'missing') delete saved.pane_read_aloud_lead_ins_v1;
  const rig = documentRig({ saved, failCue: true,
    ...(name === 'unavailable storage' ? { storage: { getItem() { throw new Error('storage unavailable'); }, setItem() { throw new Error('storage unavailable'); } } } : {}) });
  if (name === 'missing') rig.context.localStorage.removeItem('pane_read_aloud_lead_ins_v1');
  rig.save(spec);
  const view = rig.api.open({ ...spec, doc: rig.page.doc });
  try {
    await until(() => view.player?.playing);
    assert.equal(rig.requests.filter(r => r.path === '/api/read-aloud/cue').length, shouldCue ? 1 : 0);
    assert.equal(rig.page.body.querySelector('.ra-auto').textContent, 'Auto-play — marks each round read as it finishes · Off');
    assert.equal(view.rate, 1.35);
    rig.api.settingsPanel(rig.page.body, { doc: rig.page.doc });
    const toggle = rig.page.body.querySelector('.ra-set-lead-ins');
    assert.equal(toggle.getAttribute('aria-pressed'), String(shouldCue));
    if (name !== 'unavailable storage') {
      press(toggle); assert.equal(rig.context.localStorage.getItem('pane_read_aloud_lead_ins_v1'), shouldCue ? 'off' : 'on');
      assert.equal(view.rate, 1.35); assert.equal(rig.context.localStorage.getItem('pane_read_aloud_autoplay_v1'), null);
      assert.equal(rig.posts.length, 0);
    }
  } finally { rig.close(); }
});

test('U59 C9: spoken off leaves the opted-in visual countdown and explicit mark policy on', async () => {
  const rig = documentRig({ saved: { pane_read_aloud_autoplay_v1: 'on', pane_read_aloud_lead_ins_v1: 'off', pane_read_aloud_rate_v1: '1.75' } });
  const spec = { ...NATIVE, text: 'Source.' }, marks = [];
  rig.save(spec);
  const view = rig.api.open({ ...spec, doc: rig.page.doc, next: { state: () => ({ next: true, upcoming: null, more: 2 }), go: p => { marks.push(p.markCurrent); return 'notice'; } } });
  try {
    await until(() => view.player?.playing); endPageAudio(view.audio); await settle();
    assert.equal(rig.page.body.querySelector('.ra-countdown').hidden, false);
    assert.deepEqual(marks, []); assert.equal(view.rate, 1.75);
    assert.equal(rig.requests.filter(r => r.path === '/api/read-aloud/cue' || r.path.includes('read-aloud-cue')).length, 0);
    press(rig.page.body.querySelector('.ra-read-next')); await settle();
    assert.deepEqual(marks, [true]); assert.equal(rig.page.body.querySelector('.ra-countdown').hidden, true);
  } finally { rig.close(); }
});

test('U59 C9: structured local calendar, unknown dates and long optional labels stay within the cue route budget without body words', async () => {
  const now = new Date(2026, 10, 7, 15, 30), FixedDate = class extends Date { constructor(...args) { super(...(args.length ? args : [now.getTime()])); } static now() { return now.getTime(); } };
  for (const [days, year, pattern] of [[0, 2026, /Today at/], [1, 2026, /Yesterday at/], [3, 2026, /Wednesday at/], [40, 2026, /September/], [0, 2024, /2024/]]) {
    const date = new Date(now); date.setFullYear(year); date.setDate(date.getDate() - days);
    const rig = documentRig({ failCue: true, saved: { pane_read_aloud_lead_ins_v1: 'on' }, globals: { Date: FixedDate } });
    const spec = { ...NATIVE, text: 'BODY WORDS MUST NOT BECOME A CUE', time: date.getTime() / 1000 };
    rig.save(spec);
    const view = rig.api.open({ ...spec, doc: rig.page.doc });
    try { await until(() => view.player?.playing); const cue = rig.requests.find(r => r.path === '/api/read-aloud/cue'); assert.match(cue.body.text, pattern); assert.doesNotMatch(cue.body.text, /BODY WORDS/); }
    finally { rig.close(); }
  }
  const rig = documentRig({ failCue: true, saved: { pane_read_aloud_lead_ins_v1: 'on' } }), spec = { ...NATIVE, time: null, title: 'Yesterday at 9 pm is only a caption', text: 'No known native time.' };
  rig.save(spec);
  try {
    let view = rig.api.open({ ...spec, doc: rig.page.doc }); await until(() => view.player?.playing);
    assert.equal(rig.requests.filter(r => r.path === '/api/read-aloud/cue').length, 0, 'unknown raw time never parses the caption');
    const facts = { time: null, conversation: 'Conversation '.repeat(90), document: 'Document '.repeat(90), modifiedAt: NATIVE.time,
      section: { position: 2, count: 9, title: 'Section label '.repeat(90) }, transition: 'wrapped', below: 13 };
    view = rig.api.open({ ...spec, playlist: { kind: 'items', state: () => null, leadIn: () => facts }, doc: rig.page.doc }); await until(() => view.player?.playing);
    const cue = rig.requests.find(r => r.path === '/api/read-aloud/cue').body.text;
    assert.ok(cue.length > 0 && cue.length <= 240); assert.match(cue, /Back to the oldest unread/); assert.match(cue, /Section 2 of 9/); assert.match(cue, /13 more unread below\./);
    assert.match(cue, /Last changed/); assert.doesNotMatch(cue, /No known native time|Yesterday at 9/);
  } finally { rig.close(); }
});

test('U59 C10: slow and failed next-section preparation retains current words and offers Retry, then continues in the same element', async () => {
  const rig = documentRig({ seconds: 1800 }), text = documentText(2, 26000), view = rig.api.open({ text, document: { identity: 'slow next' }, doc: rig.page.doc });
  try {
    await until(() => view.plan); press(rig.page.body.querySelector('.ra-section-row')); await until(() => view.player?.playing);
    const first = view.item.text, element = view.audio, future = readingKey(view.plan.sections[1].key);
    rig.options.holdAudio = b => b.id === future && !b.generation;
    rig.options.failAudio = b => b.id === future;
    endPageAudio(element); await until(() => rig.audioWaits.length);
    assert.equal(view.section, 0); assert.equal(view.item.text, first); assert.match(rig.page.body.querySelector('.ra-next-note').textContent, /Preparing the next section/);
    rig.audioWaits[0].release(); await until(() => !rig.page.body.querySelector('.ra-section-retry').hidden);
    assert.equal(view.section, 0); assert.equal(copiedText(rig.page, view), first);
    rig.options.holdAudio = null; rig.options.failAudio = null;
    press(rig.page.body.querySelector('.ra-section-retry')); await until(() => view.section === 1 && view.player?.playing);
    assert.equal(view.audio, element); assert.equal(rig.page.audios.length, 1);
  } finally { rig.close(); }
});

test('U59 C10/C11: two hosts share section cache keys but never adopt another generation under captured words or mark its native round', async () => {
  const items = new Map(), makeChunks = () => Array.from({ length: 20 }, (_, index) => ({ index, text: 'Captured part ' + index, chars: 20, seconds: 60 }));
  const one = documentRig({ items, seconds: 60, sectionChunks: makeChunks, saved: { pane_read_aloud_autoplay_v1: 'on' } });
  const two = documentRig({ items, seconds: 60, sectionChunks: makeChunks }), text = documentText(2, 26000), marks = [];
  const spec = { ...NATIVE, text, next: { state: () => ({ next: false }), go: p => marks.push(p.markCurrent) } };
  const first = one.api.open({ ...spec, doc: one.page.doc });
  try {
    await until(() => first.plan && first.player?.playing); const words = first.item.text, key = first.spec.message;
    const second = two.api.open({ ...spec, doc: two.page.doc }); await until(() => second.plan && second.player?.playing);
    assert.equal(second.spec.message, key); assert.equal(second.spec.native.key.message, NATIVE.message);
    press(two.page.body.querySelector('.ra-regenerate')); await until(() => second.job); await second.job.promise; await settle();
    assert.notEqual(second.item.createdAt, first.item.createdAt);
    first.player.jump(19); await settle();
    assert.match(one.page.body.querySelector('.ra-state').textContent, /replaced/i);
    assert.equal(first.item.text, words); assert.equal(copiedText(one.page, first), words);
    first.player.jump(0); await settle(); assert.equal(first.player.playing, true, 'retained matching audio remains available');
    first.player.jump(1); await settle(); // this matching one-ahead URL is retained too
    assert.deepEqual(marks, []); assert.equal(first.spec.native.key.message, NATIVE.message);
    assert.equal(one.page.audios.length, 1); assert.equal(two.page.audios.length, 1);
  } finally { one.close(); two.close(); }
});

test('U59 C8 legacy mechanism: a body tap during the fixed countdown cue restores body end handlers immediately', async () => {
  const rig = documentRig({ seconds: 60, saved: { pane_read_aloud_autoplay_v1: 'on', pane_read_aloud_lead_ins_v1: 'off' } });
  const spec = { ...NATIVE, time: null, text: 'Source.' }, marks = [];
  rig.save(spec, 'Exact words.', [0, 1, 2].map(index => ({ index, text: 'Exact words ' + index, chars: 13, seconds: 60 })));
  const view = rig.api.open({ ...spec, doc: rig.page.doc, next: { state: () => ({ next: true, more: 1 }), go: p => marks.push(p.markCurrent) } });
  try {
    await until(() => /^Playing part/.test(rig.page.body.querySelector('.ra-state').textContent));
    rig.context.localStorage.setItem('pane_read_aloud_lead_ins_v1', 'on');
    view.player.jump(2); await settle(); endPageAudio(view.audio);
    await until(() => rig.urls.get(view.audio.src)?.role === 'cue');
    assert.equal(rig.page.body.querySelector('.ra-countdown').hidden, false);
    view.player.jump(0); await settle();
    endPageAudio(view.audio); await settle();
    assert.equal(view.player.index, 1, 'body end is a body advance, not the old cue completion handler');
    assert.equal(rig.page.body.querySelector('.ra-countdown').hidden, true);
    assert.deepEqual(marks, []); assert.equal(rig.page.audios.length, 1);
  } finally { rig.close(); }
});

for (const action of ['automatic part end', 'newer tap', 'close']) test('U59 C3/C8: pending legacy navigation versus ' + action + ' respects user intent, not incidental audio progress', async () => {
  const rig = documentRig({ seconds: 60 }), spec = { ...NATIVE, time: null, text: 'Current source.' }, next = { ...NATIVE, time: null, message: 'future-reading', text: 'Future source.', doc: rig.page.doc };
  rig.save(spec, 'Current exact words.', [0, 1, 2].map(index => ({ index, text: 'Current part ' + index, chars: 14, seconds: 60 })));
  rig.save(next, 'Future exact words.');
  const wait = held(); let callback, accepted;
  const view = rig.api.open({ ...spec, doc: rig.page.doc, next: { state: () => ({ next: true, more: 1 }),
    async go({ open }) { callback = open; await wait.promise; accepted = open(next); return null; } } });
  try {
    await until(() => /^Playing part/.test(rig.page.body.querySelector('.ra-state').textContent));
    press(rig.page.body.querySelector('.ra-next-unread')); await until(() => callback);
    if (action === 'automatic part end') { endPageAudio(view.audio); await until(() => view.player.index === 1); }
    else if (action === 'newer tap') view.player.jump(2);
    else rig.api.close();
    wait.resolve(); await settle();
    assert.equal(accepted, action === 'automatic part end');
    if (accepted) { assert.equal(rig.api.current.item.text, 'Future exact words.'); assert.equal(rig.api.current.audio, view.audio); }
    else if (action === 'newer tap') { assert.equal(rig.api.current, view); assert.equal(view.player.index, 2); }
  } finally { wait.resolve(); rig.close(); }
});

test('U59 C2/C4: the actual one-ahead handover reuses one first-section plan without losing requested native identity or wrapped facts', async () => {
  const rig = documentRig({ savedSections: false, failCue: true, saved: { pane_read_aloud_lead_ins_v1: 'on' } });
  const current = { ...NATIVE, time: null, message: 'current', text: 'Current source.' }, future = { ...NATIVE, text: documentText(3) };
  rig.save(current);
  const foundation = rig.context.opcReadAloudDoc; let plans = 0;
  rig.context.opcReadAloudDoc = { ...foundation, prepare(input) { plans++; return foundation.prepare(input); } };
  const facts = { time: future.time, conversation: 'Captured conversation', document: null, modifiedAt: null, section: null, transition: 'wrapped', below: 4 };
  let obtains = 0;
  const playlist = { kind: 'rounds', state: () => ({ position: null, count: null, previous: false, next: true, more: 4, upcoming: rig.api.itemKey(future),
    labels: { previous: null, next: 'Next unread', markNext: 'Read & next' } }), prepare: () => { obtains++; return future; },
    go: ({ open }) => { open(future); return null; }, leadIn: spec => spec.message === future.message ? facts : null };
  const view = rig.api.open({ ...current, playlist, doc: rig.page.doc });
  try {
    await until(() => /^Playing part/.test(rig.page.body.querySelector('.ra-state').textContent));
    await rig.tick(); await until(() => rig.warms.length > 0);
    assert.equal(obtains, 1); assert.equal(plans, 1);
    press(rig.page.body.querySelector('.ra-next-unread'));
    await until(() => rig.api.current !== view && rig.api.current?.plan && rig.api.current?.player?.playing);
    const opened = rig.api.current;
    assert.equal(plans, 1, 'the opened native reading consumes the prepared fixed plan, not a second admission');
    assert.equal(opened.spec.native.key.message, future.message); assert.equal(opened.spec.part, 'text');
    assert.equal(opened.spec.native.key.part, future.part); assert.equal(opened.audio, view.audio);
    const cue = rig.requests.filter(r => r.path === '/api/read-aloud/cue').at(-1).body.text;
    assert.match(cue, /Back to the oldest unread/); assert.match(cue, /Section 1 of/); assert.match(cue, /Four more unread below\./);
    assert.equal(rig.page.audios.length, 1);
  } finally { rig.close(); }
});

test('U59 C4 baseline mechanism: an oversized native rewrite saves a bounded section source, not the whole native source under its message key', async () => {
  const rig = documentRig({ savedSections: false }), source = documentText(3), view = rig.api.open({ ...NATIVE, text: source, doc: rig.page.doc });
  try {
    await until(() => rig.posts.length > 0);
    assert.equal(rig.posts[0].key.backend, 'view', 'the first actual save is a section cache key');
    assert.match(rig.posts[0].key.message, /^sec-[0-9a-f]{24}$/);
    assert.ok(rig.posts[0].meta.sourceChars < source.length, 'the rewrite job owns only this bounded section');
    assert.equal(new URLSearchParams(rig.requests.find(r => r.path.startsWith('/api/read-aloud/context?')).path.split('?')[1]).get('before'), NATIVE.contextQuery.before);
    assert.equal(view.spec.native.key.message, NATIVE.message);
  } finally { rig.close(); }
});

test('U59 C3/C9: legacy lead-in count belongs to the returned reading and its winning adapter, not the previous reply', async () => {
  const rig = documentRig(), spec = { ...NATIVE, text: 'Current source.' };
  rig.save(spec);
  const legacy = { state: () => ({ next: true, upcoming: 'future', more: 9, below: 5 }), go() {} };
  const view = rig.api.open({ ...spec, next: legacy, doc: rig.page.doc });
  try {
    await until(() => view.player?.playing);
    let nextCalls = 0;
    const next = { ...NATIVE, message: 'future', text: 'Future source.', next: { state() { nextCalls++; return { more: 2, below: 1 }; } } };
    assert.equal(view.playlist.leadIn(next).below, 1);
    assert.equal(view.playlist.leadIn(next).time, NATIVE.time);
    const calls = nextCalls;
    assert.equal(view.playlist.leadIn({ ...next, playlist: { state: () => ({ more: 3, below: 0 }) } }).below, 0);
    assert.equal(nextCalls, calls, 'playlist wins; the legacy state is not also read');
    assert.equal(view.playlist.leadIn({ ...next, next: null }).below, null, 'unsupported future counts stay unknown');
    assert.equal(view.playlist.leadIn({ ...next, next: { state: () => ({ more: 7 }) } }).below, null, 'the button\'s every-other-unread count is never the lead-in\'s');
    assert.equal(view.playlist.leadIn(view.spec).below, 5, 'the initial reading still uses its own count');
    assert.equal(rig.page.body.querySelector('.ra-next-unread').textContent, 'Next unread · 9 more', 'the button label keeps its own count');
  } finally { rig.close(); }
});

for (const [below, expected] of [[0, null], [null, null], [1, 'One more unread below.'], [2, 'Two more unread below.'], [12, 'Twelve more unread below.'], [13, '13 more unread below.']])
  test('Lead-in: the unread below the reading only, ' + below + ' → ' + (expected || 'no count sentence'), async () => {
    const rig = documentRig({ failCue: true, saved: { pane_read_aloud_lead_ins_v1: 'on' } }), spec = { ...NATIVE, text: 'Source.' };
    rig.save(spec);
    const facts = { time: NATIVE.time, conversation: null, document: null, modifiedAt: null, section: null, transition: 'start', below, more: 9 };
    const view = rig.api.open({ ...spec, playlist: { kind: 'items', state: () => null, leadIn: () => facts }, doc: rig.page.doc });
    try {
      await until(() => view.player?.playing);
      const cue = rig.requests.find(r => r.path === '/api/read-aloud/cue').body.text;
      assert.match(cue, / at /, 'the date still leads');
      assert.doesNotMatch(cue, /replies|9 more/, 'never the count of every other unread reply');
      if (expected) assert.ok(cue.endsWith('. ' + expected), cue); else assert.doesNotMatch(cue, /unread/);
    } finally { rig.close(); }
  });

for (const which of ['first lead-in', 'Auto-play countdown cue']) test('Lead-in: the ' + which + ' plays at the current playback speed, as the reading does', async () => {
  const rig = documentRig({ saved: { pane_read_aloud_lead_ins_v1: 'on', pane_read_aloud_rate_v1: '1.75', pane_read_aloud_autoplay_v1: which === 'first lead-in' ? 'off' : 'on' } });
  const spec = { ...NATIVE, text: 'Source.' };
  rig.save(spec);
  const view = rig.api.open({ ...spec, doc: rig.page.doc, next: { state: () => ({ next: true, upcoming: null, more: 1, below: 1 }), go() { return null; } } });
  try {
    const audio = view.audio;
    await until(() => rig.urls.get(audio.src)?.role === 'cue');
    if (which !== 'first lead-in') {
      endPageAudio(audio); // the opening lead-in ends; the reading plays
      await until(() => rig.urls.get(audio.src)?.role === 'reading' && view.player?.playing);
      audio.defaultPlaybackRate = audio.playbackRate = 1; // whatever the element held before (a new src resets it on Safari)
      endPageAudio(audio); await until(() => rig.urls.get(audio.src)?.role === 'cue');
    }
    assert.equal(view.rate, 1.75);
    assert.equal(audio.playbackRate, 1.75); assert.equal(audio.defaultPlaybackRate, 1.75);
  } finally { rig.close(); }
});

test('U59 C9: changing Spoken lead-ins during a speaking countdown stops only speech, not its visual countdown or opted-in mark', async () => {
  const rig = documentRig({ saved: { pane_read_aloud_autoplay_v1: 'on', pane_read_aloud_lead_ins_v1: 'off', pane_read_aloud_rate_v1: '1.75' } });
  const spec = { ...NATIVE, time: null, text: 'Source.' }, marks = [];
  rig.save(spec, 'Exact retained countdown words.');
  const view = rig.api.open({ ...spec, doc: rig.page.doc, next: { state: () => ({ next: true, more: 1 }), go: p => { marks.push(p.markCurrent); return 'notice'; } } });
  try {
    await until(() => /^Playing part/.test(rig.page.body.querySelector('.ra-state').textContent));
    rig.context.localStorage.setItem('pane_read_aloud_lead_ins_v1', 'on');
    endPageAudio(view.audio); await until(() => rig.urls.get(view.audio.src)?.role === 'cue');
    rig.api.settingsPanel(rig.page.body, { doc: rig.page.doc });
    press(rig.page.body.querySelector('.ra-set-lead-ins'));
    assert.equal(rig.page.body.querySelector('.ra-countdown').hidden, false, 'speech off is not countdown Cancel');
    assert.equal(view.audio.paused, true); assert.equal(view.rate, 1.75); assert.equal(view.item.text, 'Exact retained countdown words.');
    assert.equal(rig.page.body.querySelector('.ra-auto').textContent, 'Auto-play — marks each round read as it finishes · On');
    assert.deepEqual(marks, []);
    for (let second = 0; second < 5; second++) await rig.countdownTick();
    assert.deepEqual(marks, [true], 'the existing explicit Auto-play opt-in still owns the eventual mark');
  } finally { rig.close(); }
});

// U60 uses the existing actual-module rig. These helpers schedule inert transport and page events only:
// no replacement rewrite, player, playlist normalization or preference resolver is installed.
const U60_LEAD_KEY = 'pane_read_aloud_lead_ins_v1';
const U60_AUTO_KEY = 'pane_read_aloud_autoplay_v1';
const U60_ITEMS_CUE = 'Next starred item in five seconds.';
const u60Native = (message, text = 'An exact source message.') =>
  ({ ...NATIVE, message, part: 'text', time: null, contextQuery: null, text });
const u60Playing = (rig, view = rig.api.current) => !!view?.player?.playing &&
  rig.urls.get(view.audio.src)?.role === 'reading' &&
  /^Playing part/.test(rig.page.body.querySelector('.ra-state')?.textContent || '');
async function u60Body(rig, view = rig.api.current) {
  await until(() => u60Playing(rig, view) || rig.urls.get(view.audio.src)?.role === 'cue');
  if (rig.urls.get(view.audio.src)?.role === 'cue') { endPageAudio(view.audio); await settle(); }
  await until(() => u60Playing(rig, view));
}
async function u60Close(rig, gates = [], jobs = []) {
  const pending = new Set([...rig.api.jobs.values(), ...jobs].filter(Boolean).map(job => job.promise));
  rig.close();
  for (const gate of gates) gate.resolve();
  await Promise.allSettled([...pending]);
  await settle();
}
function u60Playlist(rig, here, next, commands, { kind = 'items', prepare = true, publish = true } = {}) {
  return {
    kind,
    state: () => ({ position: 1, count: next ? 2 : 1, previous: false, next: !!next,
      more: kind === 'rounds' ? (next ? 1 : 0) : null, upcoming: next ? rig.api.itemKey(next) : null,
      labels: { previous: kind === 'items' ? '◂ Previous' : null,
        next: kind === 'items' ? (next ? 'Next ▸' : 'End of the list') : (next ? 'Next unread · 1 more' : 'Next unread'),
        markNext: kind === 'rounds' ? '✓ Read & next' : null } }),
    ...(prepare ? { prepare: () => next } : {}),
    go({ direction, mark, open }) {
      const command = { direction, mark, accepted: null };
      commands.push(command);
      if (publish && next) command.accepted = open(next, '');
      return next ? '' : kind === 'items' ? 'End of the list' : 'All read';
    },
    leadIn: () => null,
  };
}

test('Next unread stays tappable for rounds when the captured list has none, because the tap asks the server', async () => {
  const rig = documentRig({ seconds: 30 }), here = u60Native('rounds-last'), commands = [];
  try {
    rig.api.open({ doc: rig.page.doc, ...here, playlist: u60Playlist(rig, here, null, commands, { kind: 'rounds', prepare: false }) });
    await u60Body(rig);
    const next = rig.page.body.querySelector('.ra-next-unread');
    assert.equal(next.disabled, false);
    next.onclick(); await settle();
    assert.deepEqual(commands.map(c => [c.direction, c.mark]), [['next', false]]);  // asked, and marked nothing read
  } finally { await u60Close(rig); }
});

test('U60 P1 withChoice uses the saved Refine model, not the catalogue head', () => {
  const f = boot({ refine_provider: 'anthropic', refine_openrouter_api_key: ' inert fixture ',
    refine_openrouter_models_list: '["fixture/catalogue-head","fixture/saved-model"]',
    refine_openrouter_model: 'fixture/saved-model', refine_think_level: 'high' });
  const chosen = f.api.withChoice(f.api.ownSettings(), { provider: 'openrouter', model: null });
  assert.equal(chosen.model, 'fixture/saved-model', 'a provider-only choice uses the saved Refine model');
  assert.deepEqual([chosen.provider, chosen.apiKey, chosen.thinking], ['openrouter', 'inert fixture', 'high']);
});

test('U60 P1 the settings panel shows the resolver model for a provider-only choice', async () => {
  const rig = documentRig({ saved: {
    refine_openrouter_models_list: '["fixture/catalogue-head","fixture/saved-model"]',
    refine_openrouter_model: 'fixture/saved-model',
  } });
  const wire = rig.context.fetch;
  rig.context.fetch = (url, init) => String(url) === '/api/read-aloud/settings' ?
    Promise.resolve(rig.json({ ...VIEW, rewrite: { provider: 'openrouter', model: null } })) : wire(url, init);
  try {
    const panel = rig.api.settingsPanel(rig.page.body, { doc: rig.page.doc, open: true });
    await settle();
    assert.equal(panel.box.querySelector('.ra-set-rewrite').value, 'openrouter|fixture/saved-model',
      'the selected option is the resolver model, not the catalogue head');
  } finally { await u60Close(rig); }
});

test('U60 P2 a reopened item never reattaches an aborted job', async () => {
  const rig = documentRig({ seconds: 30 }), oldSave = held(), newSave = held(), jobs = [];
  const current = u60Native('u60-current'), target = u60Native('u60-aborted-preparation', LONG);
  const key = readingKey(target), wire = rig.context.fetch, commands = [];
  let oldRun = null, oldPending = false, newPending = false, retry = null;
  rig.context.fetch = async (url, init = {}) => {
    const body = init.body ? JSON.parse(init.body) : null;
    if (String(url) === '/api/read-aloud/item' && body?.key.message === target.message) {
      if (body.segment === 0 && oldRun === null) oldRun = body.run;
      const response = await wire(url, init);
      if (body.segment === 1 && body.run === oldRun) {
        assert.equal(body.done, false, 'the held save is not the final pass');
        oldPending = true; await oldSave.promise;
      } else if (body.segment === 1) { newPending = true; await newSave.promise; }
      return response;
    }
    return wire(url, init);
  };
  rig.save(current);
  try {
    assert.ok(rig.api.splitPasses(target.text).length > 2, 'the fixture has a pending non-final save');
    const owner = rig.api.open({ ...current, doc: rig.page.doc,
      playlist: u60Playlist(rig, current, target, commands) });
    await u60Body(rig, owner); await rig.tick();
    await until(() => oldPending);
    const old = rig.api.jobs.get(key); jobs.push(old);
    assert.ok(old && !old.handed, 'the next reading belongs to unhanded preparation');
    rig.api.close();
    assert.equal(old.controller.signal.aborted, true, 'closing the owner cancels its preparation');
    const reopened = rig.api.open({ ...target, doc: rig.page.doc });
    await until(() => reopened.job);
    assert.notEqual(reopened.job, old, 'reopening must not attach the still-mapped aborted job');
    jobs.push(reopened.job);
    assert.equal(reopened.job.controller.signal.aborted, false);
    await until(() => newPending);
    assert.equal(rig.api.jobs.get(key), reopened.job);
    retry = rig.api.prepare(target); await retry.done;
    assert.equal(rig.api.jobs.get(key), reopened.job, 'another preparation reuses the live replacement');
    assert.deepEqual(commands, [], 'preparation and reopening do not advance the old playlist');
  } finally {
    retry?.cancel();
    await u60Close(rig, [oldSave, newSave], jobs);
  }
  await u60AbortedPrepare(LONG, 'u60-aborted-native-prepare');
  await u60AbortedPrepare(documentText(2, 26000), 'u60-aborted-section-prepare');
});

// Recheck both prepare guards without first opening the replacement: the raw key, and an admitted native
// source whose actual section job has a different key. These use real unhanded preparation handles.
async function u60AbortedPrepare(text, message) {
  const rig = documentRig({ seconds: 30, holdProvider: 1, savedSections: false }), gate = held(), wire = rig.context.fetch, jobs = [];
  const spec = u60Native(message, text);
  let providerCalls = 0, first = null, second = null;
  rig.context.fetch = async (url, init = {}) => {
    if (String(url).startsWith('https://openrouter.ai/') && ++providerCalls === 4) await gate.promise;
    return wire(url, init);
  };
  try {
    first = rig.api.prepare(spec);
    await first.done;
    await until(() => rig.providerWaits.length === 1);
    const old = [...rig.api.jobs.values()][0]; jobs.push(old);
    assert.ok(old && old.reply && !old.handed);
    first.cancel();
    assert.equal(old.controller.signal.aborted, true);
    second = rig.api.prepare(spec);
    await second.done;
    const replacement = rig.api.jobs.get(old.key); jobs.push(replacement);
    assert.ok(replacement && replacement !== old, 'prepare ignores the aborted job at its actual full key');
    assert.equal(replacement.controller.signal.aborted, false);
    assert.equal(rig.page.audios.length, 0, 'preparation alone creates no player audio element');
  } finally {
    first?.cancel(); second?.cancel();
    await u60Close(rig, [gate], jobs);
  }
}

// First-pass synthesis fails while the real rewrite's later pass is held. Regenerate is therefore an enabled
// supported action, not a call forced through a disabled button. A second gate keeps its replacement observable.
async function u60RunningReplacement() {
  const rig = documentRig({ seconds: 30, holdProvider: 1, failAudio: () => true,
    saved: { refine_openrouter_model: 'fixture/original-model' } });
  const replacementGate = held(), providerRequests = [], wire = rig.context.fetch;
  rig.context.fetch = async (url, init = {}) => {
    if (String(url).startsWith('https://openrouter.ai/')) {
      providerRequests.push(JSON.parse(init.body));
      if (providerRequests.length === 3) await replacementGate.promise;
    }
    return wire(url, init);
  };
  const spec = u60Native('u60-running-replacement', LONG);
  const view = rig.api.open({ ...spec, doc: rig.page.doc });
  try {
    await until(() => rig.providerWaits.length === 1 && view.player &&
      !rig.page.body.querySelector('.ra-regenerate').disabled);
    const old = rig.api.jobs.get(readingKey(spec));
    assert.ok(old && old === view.job && !old.controller.signal.aborted);
    return { rig, view, spec, old, replacementGate, providerRequests };
  } catch (error) { await u60Close(rig, [replacementGate]); throw error; }
}

test('U60 P2 Regenerate replaces the running job', async () => {
  const f = await u60RunningReplacement(), { rig, view, spec, old, replacementGate, providerRequests } = f;
  const controller = old.controller, key = readingKey(spec);
  try {
    rig.context.localStorage.setItem('refine_openrouter_model', 'fixture/replacement-model');
    rig.options.failAudio = null;
    press(rig.page.body.querySelector('.ra-regenerate'));
    assert.equal(controller.signal.aborted, true, 'Regenerate aborts the old controller before replacement');
    const replacement = rig.api.jobs.get(key);
    assert.ok(replacement && replacement !== old, 'a different job must hold the same full key');
    assert.equal(view.job, replacement);
    assert.equal(replacement.controller.signal.aborted, false);
    await until(() => providerRequests.length === 3);
    assert.equal(providerRequests[2].model, 'fixture/replacement-model',
      'the replacement request captures the setting changed before Regenerate');
    assert.equal(rig.page.audios.length, 1);
  } finally { await u60Close(rig, [replacementGate], [old]); }
});

test("U60 P2 an old job's late finally keeps its replacement", async () => {
  const f = await u60RunningReplacement(), { rig, spec, old, replacementGate, providerRequests } = f;
  try {
    rig.options.failAudio = null;
    press(rig.page.body.querySelector('.ra-regenerate'));
    const replacement = rig.api.jobs.get(readingKey(spec));
    assert.ok(replacement && replacement !== old, 'a live replacement must exist before the old finally');
    await until(() => providerRequests.length === 3);
    rig.providerWaits[0].release();
    await assert.rejects(old.promise, /Cancelled/);
    await settle();
    assert.equal(rig.api.jobs.get(readingKey(spec)), replacement,
      'the old finally must not remove its pending replacement');
    assert.equal(replacement.controller.signal.aborted, false);
  } finally { await u60Close(rig, [replacementGate], [old]); }
});

async function u60EarnedCountdown({ pending = false } = {}) {
  const rig = documentRig({ seconds: 30, ...(pending ? { holdProvider: 0 } : {}),
    saved: { pane_read_aloud_autoplay_v1: 'on', pane_read_aloud_lead_ins_v1: 'off' } });
  const spec = u60Native('u60-countdown-regenerate', LONG), commands = [];
  rig.save(spec, 'The complete old saved reading.');
  const next = u60Native('u60-next-round');
  const view = rig.api.open({ ...spec, doc: rig.page.doc,
    playlist: u60Playlist(rig, spec, next, commands, { kind: 'rounds', prepare: false, publish: false }) });
  try {
    await u60Body(rig, view);
    rig.context.localStorage.setItem(U60_LEAD_KEY, 'on');
    endPageAudio(view.audio);
    await until(() => !rig.page.body.querySelector('.ra-countdown').hidden &&
      rig.urls.get(view.audio.src)?.role === 'cue');
    return { rig, view, commands, audio: view.audio };
  } catch (error) { await u60Close(rig); throw error; }
}

test('U60 P3 Regenerate during the countdown with a pending pass advances nothing', async () => {
  const { rig, view, commands, audio } = await u60EarnedCountdown({ pending: true });
  try {
    press(rig.page.body.querySelector('.ra-regenerate'));
    await until(() => rig.providerWaits.length === 1);
    for (let second = 0; second < 6; second++) await rig.countdownTick();
    await rig.tick();
    assert.equal(rig.page.body.querySelector('.ra-countdown').hidden, true);
    assert.deepEqual(commands, [], 'the earned old countdown neither marks nor advances during the pending pass');
    assert.equal(rig.api.current, view); assert.equal(view.audio, audio);
    assert.equal(rig.page.audios.length, 1);
    assert.ok(rig.urls.get(audio.src)?.role !== 'cue',
      'the old cue no longer owns the element');
  } finally { await u60Close(rig); }
});

test('U60 P3 Regenerate during the countdown leaves no held cue handler', async () => {
  const { rig, view, commands, audio } = await u60EarnedCountdown();
  try {
    const oldGeneration = view.item.createdAt;
    press(rig.page.body.querySelector('.ra-regenerate'));
    await until(() => view.item && view.item.createdAt !== oldGeneration && view.item.complete);
    await u60Body(rig, view);
    assert.ok(view.item.chunks.length > 1, 'the new reading has a real following part');
    await rig.tick(); // The old cue must not restore a destroyed player's handlers on this later UI tick.
    endPageAudio(audio);
    await until(() => view.player.index === 1 && u60Playing(rig, view));
    for (let second = 0; second < 6; second++) await rig.countdownTick();
    assert.equal(rig.page.body.querySelector('.ra-countdown').hidden, true);
    assert.deepEqual(commands, []);
    assert.equal(view.audio, audio); assert.equal(rig.page.audios.length, 1);
  } finally { await u60Close(rig); }
});

test('U60 P3 Cancel before Regenerate', async () => {
  const { rig, view, commands, audio } = await u60EarnedCountdown();
  try {
    press(rig.page.body.querySelector('.ra-countdown-cancel'));
    assert.equal(rig.page.body.querySelector('.ra-countdown').hidden, true);
    const oldGeneration = view.item.createdAt;
    press(rig.page.body.querySelector('.ra-regenerate'));
    await until(() => view.item && view.item.createdAt !== oldGeneration && view.item.complete);
    await u60Body(rig, view); await rig.tick();
    endPageAudio(audio);
    await until(() => view.player.index === 1 && u60Playing(rig, view));
    for (let second = 0; second < 6; second++) await rig.countdownTick();
    assert.deepEqual(commands, []);
    assert.equal(rig.page.body.querySelector('.ra-countdown').hidden, true);
    assert.equal(view.audio, audio); assert.equal(rig.page.audios.length, 1);
  } finally { await u60Close(rig); }
});

test('U60 P4 a lead-ins change repaints every mount in the document', async () => {
  const rig = documentRig({ saved: { pane_read_aloud_lead_ins_v1: 'on',
    pane_read_aloud_rate_v1: '1.75', pane_read_aloud_autoplay_v1: 'off' } });
  try {
    const panels = Array.from({ length: 3 }, () => rig.api.settingsPanel(rig.page.body, { doc: rig.page.doc }));
    const toggles = panels.map(panel => panel.box.querySelector('.ra-set-lead-ins'));
    assert.ok(toggles.every(toggle => toggle.textContent === 'Spoken lead-ins: On' &&
      toggle.getAttribute('aria-pressed') === 'true'));
    press(toggles[1]);
    assert.equal(rig.context.localStorage.getItem(U60_LEAD_KEY), 'off');
    assert.deepEqual(toggles.map(toggle => [toggle.textContent, toggle.getAttribute('aria-pressed')]),
      Array.from({ length: 3 }, () => ['Spoken lead-ins: Off', 'false']));
    assert.equal(rig.context.localStorage.getItem('pane_read_aloud_rate_v1'), '1.75');
    assert.equal(rig.context.localStorage.getItem(U60_AUTO_KEY), 'off');
    assert.equal(rig.requests.length, 0, 'closed settings mounts and their local toggle make no server request');
  } finally { await u60Close(rig); }
});

test('U60 P4 a storage event repaints the lead-ins toggle', async () => {
  const shared = storage({ refine_provider: 'openrouter', refine_openrouter_api_key: 'inert fixture',
    pane_read_aloud_lead_ins_v1: 'on' }), seenOne = [], seenTwo = [];
  const one = documentRig({ storage: shared, globals: { addEventListener: (type, fn) => seenOne.push([type, fn]) } });
  const two = documentRig({ storage: shared, globals: { addEventListener: (type, fn) => seenTwo.push([type, fn]) } });
  try {
    const a = one.api.settingsPanel(one.page.body, { doc: one.page.doc }).box.querySelector('.ra-set-lead-ins');
    const b = two.api.settingsPanel(two.page.body, { doc: two.page.doc }).box.querySelector('.ra-set-lead-ins');
    press(a);
    for (const [type, fn] of seenTwo) if (type === 'storage') fn({
      key: U60_LEAD_KEY, oldValue: 'on', newValue: 'off', storageArea: shared,
    });
    assert.equal(b.textContent, 'Spoken lead-ins: Off', 'the receiving document paints the shared Off preference');
    assert.equal(b.getAttribute('aria-pressed'), 'false');
    assert.equal(seenOne.filter(([type]) => type === 'storage').length, 1);
    assert.equal(seenTwo.filter(([type]) => type === 'storage').length, 1);
  } finally { await u60Close(one); await u60Close(two); }
});

test('U60 P4 a stale mount cannot turn Off back On', async () => {
  const rig = documentRig({ saved: { pane_read_aloud_lead_ins_v1: 'on' } });
  try {
    const A = rig.api.settingsPanel(rig.page.body, { doc: rig.page.doc });
    const B = rig.api.settingsPanel(rig.page.body, { doc: rig.page.doc });
    const a = A.box.querySelector('.ra-set-lead-ins'), b = B.box.querySelector('.ra-set-lead-ins');
    for (const toggle of [a, b]) {
      assert.equal(toggle.textContent, 'Spoken lead-ins: On');
      assert.equal(toggle.getAttribute('aria-pressed'), 'true');
    }
    press(a);
    assert.equal(rig.context.localStorage.getItem(U60_LEAD_KEY), 'off');
    assert.equal(b.textContent, 'Spoken lead-ins: Off', 'B must repaint before it is pressed');
    assert.equal(b.getAttribute('aria-pressed'), 'false');
    press(b);
    assert.equal(rig.context.localStorage.getItem(U60_LEAD_KEY), 'on', 'B deliberately toggles the Off it showed');
    for (const toggle of [a, b]) {
      assert.equal(toggle.textContent, 'Spoken lead-ins: On');
      assert.equal(toggle.getAttribute('aria-pressed'), 'true');
    }
  } finally { await u60Close(rig); }
});

test('U60 P5 a direct oversized native open keeps the outer conversation label', async () => {
  const rig = documentRig({ seconds: 30, saved: { pane_read_aloud_lead_ins_v1: 'on' } }), commands = [];
  const spec = { ...u60Native('u60-direct-native', documentText(2, 26000)), time: NATIVE.time };
  const next = u60Native('u60-outer-next');
  const outer = u60Playlist(rig, spec, next, commands, { kind: 'rounds', prepare: false, publish: false });
  outer.leadIn = () => ({ time: spec.time, conversation: 'Manager-Session-256', document: null,
    modifiedAt: null, section: null, transition: 'wrapped', below: 4 });
  const view = rig.api.open({ ...spec, playlist: outer, doc: rig.page.doc });
  try {
    await until(() => view.plan && view.player && rig.requests.some(request => request.path === '/api/read-aloud/cue'));
    assert.ok(view.plan.sections.length > 1);
    const cue = rig.requests.find(request => request.path === '/api/read-aloud/cue').body.text;
    assert.match(cue, /Manager-Session-256/, 'direct admission retains the supplied outer conversation label');
    assert.match(cue, /Back to the oldest unread/, 'direct admission retains the supplied outer transition');
    assert.match(cue, /Four more unread below\./);
    await u60Body(rig, view);
    const audio = view.audio;
    while (view.player.index < view.item.chunks.length - 1) { endPageAudio(audio); await u60Body(rig, view); }
    endPageAudio(audio);
    await until(() => view.section === 1 && view.player);
    await u60Body(rig, view);
    assert.equal(rig.api.current, view); assert.equal(view.audio, audio);
    assert.equal(rig.page.audios.length, 1);
    assert.deepEqual(commands, [], 'a genuine internal section end calls no outer go or mark');
  } finally { await u60Close(rig); }
});

test('U60 P5 a successful next section clears the preparing notice', async () => {
  const rig = documentRig({ seconds: 30 }), text = documentText(2, 26000);
  const view = rig.api.open({ text, document: { identity: 'U60 successful section transition' }, doc: rig.page.doc });
  try {
    await until(() => view.plan);
    press(rig.page.body.querySelector('.ra-section-row'));
    await u60Body(rig, view);
    const audio = view.audio, future = readingKey(view.plan.sections[1].key);
    rig.options.holdAudio = body => body.id === future && !body.generation;
    endPageAudio(audio);
    await until(() => rig.audioWaits.length === 1);
    assert.match(rig.page.body.querySelector('.ra-next-note').textContent, /Preparing the next section/);
    rig.audioWaits[0].release();
    await until(() => view.section === 1 && u60Playing(rig, view));
    assert.equal(rig.page.body.querySelector('.ra-next-note').textContent, '',
      'successful same-view publication clears the preparing notice');
    assert.equal(rig.api.current, view); assert.equal(view.audio, audio);
    assert.equal(rig.page.audios.length, 1);
    assert.ok(!rig.requests.some(request => request.path.startsWith('/api/marks/')));
  } finally { await u60Close(rig); }
});

test('U60 P6 topic rows show minutes and state', async () => {
  const texts = ['## First topic\n\nFirst exact words.', '### A subsection\n\nSubsection words.',
    'More subsection words.', 'Still the same subsection.', 'The subsection ends here.',
    '## Last topic\n\nLast topic words.', 'The final exact paragraph.'];
  const chunks = texts.map((text, index) => ({ index, text, chars: text.length, seconds: 20, cached: true }));
  const spec = u60Native('u60-topic-detail', texts.join('\n\n'));
  const rig = documentRig({ seconds: 20 });
  rig.save(spec, texts.join('\n\n'), chunks);
  const view = rig.api.open({ ...spec, doc: rig.page.doc });
  try {
    await u60Body(rig, view);
    const rows = contentsRows(rig.page), details = rows.map(row => row.children.find(node => node.tagName === 'SPAN'));
    assert.equal(rows.length, 3);
    assert.ok(details.every(Boolean), 'every saved topic row has its detail span, not just its title');
    assert.ok(details.every(node => node.className === ''), 'topic detail uses the same plain span as a section row');
    assert.deepEqual(plain(view.contents.map(entry => entry.index)), [0, 1, 5]);
    assert.deepEqual(details.map(node => node.textContent), [
      '1 min · Playing', '2 min · Not started', '1 min · Not started',
    ], 'flat topic spans are 20, 80 and 40 seconds, including the final topic');
    await openContents(rig.page); press(rows[2]); await u60Body(rig, view);
    assert.deepEqual(details.map(node => node.textContent), ['1 min · Heard', '2 min · Heard', '1 min · Playing']);
    await openContents(rig.page); press(rows[1]); await u60Body(rig, view);
    assert.deepEqual(details.map(node => node.textContent), ['1 min · Heard', '2 min · Playing', '1 min · Not started']);
    await openContents(rig.page); press(rows[0]); await u60Body(rig, view);
    assert.deepEqual(details.map(node => node.textContent), ['1 min · Playing', '2 min · Not started', '1 min · Not started']);
    assert.equal(rig.page.audios.length, 1);
    assert.equal(rig.posts.length, 0, 'topic navigation creates no rewritten item or timing store');
  } finally { await u60Close(rig); }

  const waiting = documentRig({ seconds: 20 }), wire = waiting.context.fetch;
  waiting.save(spec, texts.join('\n\n'), chunks);
  waiting.context.fetch = async (url, init) => {
    const response = await wire(url, init);
    if (!String(url).startsWith('/api/read-aloud/item?')) return response;
    const data = await response.json(); data.config = { configured: false, error: 'Inert voice setup is absent.' };
    return waiting.json(data);
  };
  const noPlayer = waiting.api.open({ ...spec, doc: waiting.page.doc });
  try {
    await until(() => noPlayer.item);
    assert.equal(noPlayer.player, null);
    assert.ok(contentsRows(waiting.page).every(row =>
      row.children.find(node => node.tagName === 'SPAN')?.textContent === ''), 'no detail is painted before a player exists');
  } finally { await u60Close(waiting); }
});

test('U60 P7 items readings show Auto-play and advance on a genuine end without a mark', async () => {
  for (const leadIns of ['off', 'on']) {
    const rig = documentRig({ seconds: 30, saved: {
      pane_read_aloud_autoplay_v1: 'on', pane_read_aloud_lead_ins_v1: leadIns,
    } }), commands = [];
    const here = u60Native('u60-items-current'), next = u60Native('u60-items-next');
    rig.save(here); rig.save(next);
    const view = rig.api.open({ ...here, doc: rig.page.doc, playlist: u60Playlist(rig, here, next, commands) });
    try {
      await u60Body(rig, view);
      const auto = rig.page.body.querySelector('.ra-auto');
      assert.equal(visible(auto), true, 'items expose the existing Auto-play switch');
      assert.equal(auto.getAttribute('aria-pressed'), 'true');
      assert.equal(visible(rig.page.body.querySelector('.ra-read-next')), false, 'items offer no read-mark action');
      const audio = view.audio;
      view.player.toggle(); endPageAudio(audio); await settle();
      assert.deepEqual(commands, [], 'a paused audio end is not a genuine played end');
      assert.equal(rig.page.body.querySelector('.ra-countdown').hidden, true);
      view.player.toggle(); await u60Body(rig, view);
      endPageAudio(audio); await settle();
      assert.equal(rig.page.body.querySelector('.ra-countdown').hidden, false);
      assert.equal(rig.page.body.querySelector('.ra-countdown-text').textContent, 'Next starred item plays in 5 s');
      if (leadIns === 'on') {
        await until(() => rig.urls.get(audio.src)?.role === 'cue');
        endPageAudio(audio); await settle();
        assert.deepEqual(commands, [], 'ending the cue never advances an item');
      }
      for (let second = 0; second < 4; second++) await rig.countdownTick();
      assert.deepEqual(commands, [], 'the advance waits for the full existing countdown');
      await rig.countdownTick();
      await until(() => rig.api.current !== view && u60Playing(rig));
      assert.deepEqual(commands, [{ direction: 'next', mark: false, accepted: true }]);
      assert.equal(rig.api.current.spec.message, next.message);
      assert.equal(rig.api.current.audio, audio); assert.equal(rig.page.audios.length, 1);
      assert.ok(!rig.requests.some(request => request.path.startsWith('/api/marks/')));
    } finally { await u60Close(rig); }
  }
  const off = documentRig(), commands = [], here = u60Native('u60-auto-off'), next = u60Native('u60-auto-off-next');
  off.save(here); off.save(next);
  const view = off.api.open({ ...here, doc: off.page.doc, playlist: u60Playlist(off, here, next, commands) });
  try {
    await u60Body(off, view);
    assert.equal(off.page.body.querySelector('.ra-auto').getAttribute('aria-pressed'), 'false');
    endPageAudio(view.audio); await settle();
    for (let second = 0; second < 6; second++) await off.countdownTick();
    assert.equal(off.page.body.querySelector('.ra-countdown').hidden, true, 'items keep the default-off Auto-play opt-in');
    assert.deepEqual(commands, []);
    assert.equal(off.page.audios.length, 1);
  } finally { await u60Close(off); }
});

test('U60 P7 the items countdown speaks the starred cue', async () => {
  const rig = documentRig({ seconds: 30, saved: {
    pane_read_aloud_autoplay_v1: 'on', pane_read_aloud_lead_ins_v1: 'on',
  } }), commands = [];
  const here = u60Native('u60-items-cue-current'), next = u60Native('u60-items-cue-next');
  rig.save(here); rig.save(next);
  const view = rig.api.open({ ...here, doc: rig.page.doc, playlist: u60Playlist(rig, here, next, commands) });
  try {
    await u60Body(rig, view); await rig.tick(); await settle();
    const beforeEnd = rig.requests.length;
    endPageAudio(view.audio); await settle();
    const cue = rig.requests.slice(beforeEnd).find(request =>
      request.path === '/api/read-aloud/cue' && request.body?.text === U60_ITEMS_CUE);
    assert.ok(cue, 'a genuine items end posts the starred countdown cue after any prefetch');
    assert.deepEqual(plain(cue.body), { schemaVersion: 1, text: U60_ITEMS_CUE });
    assert.equal(rig.page.body.querySelector('.ra-countdown-text').textContent, 'Next starred item plays in 5 s');
    await rig.countdownTick();
    assert.equal(rig.page.body.querySelector('.ra-countdown-text').textContent, 'Next starred item plays in 4 s');
    assert.ok(!rig.requests.some(request => request.path.includes('conversation=read-aloud-cue')),
      'the items speech does not use the fixed rounds cue item');
    assert.equal(rig.page.audios.length, 1); assert.deepEqual(commands, []);
  } finally { await u60Close(rig); }
});

test('U60 P7 rounds Auto-play, marks and cue wording are unchanged with voice-aware cue caching', async () => {
  const rig = documentRig({ seconds: 30, saved: {
    pane_read_aloud_autoplay_v1: 'on', pane_read_aloud_lead_ins_v1: 'on',
  } }), commands = [];
  const here = u60Native('u60-rounds-current'), next = u60Native('u60-rounds-next');
  rig.save(here); rig.save(next);
  const cueKey = { backend: 'claude', conversation: 'read-aloud-cue', message: 'next-unread-v1', part: 'text' };
  const cueItem = rig.save({ ...cueKey, text: 'Next unread in five seconds.' }, 'Next unread in five seconds.');
  const view = rig.api.open({ ...here, doc: rig.page.doc,
    playlist: u60Playlist(rig, here, next, commands, { kind: 'rounds', prepare: false, publish: false }) });
  try {
    await u60Body(rig, view);
    assert.equal(rig.page.body.querySelector('.ra-next-unread').textContent, 'Next unread · 1 more');
    assert.equal(rig.page.body.querySelector('.ra-read-next').textContent, '✓ Read & next');
    assert.equal(visible(rig.page.body.querySelector('.ra-auto')), true);
    press(rig.page.body.querySelector('.ra-next-unread')); await settle();
    press(rig.page.body.querySelector('.ra-read-next')); await settle();
    assert.deepEqual(commands.map(command => command.mark), [false, true]);
    commands.length = 0;
    endPageAudio(view.audio);
    await until(() => rig.urls.get(view.audio.src)?.role === 'cue');
    assert.equal(rig.page.body.querySelector('.ra-countdown-text').textContent, 'Next unread plays in 5 s');
    assert.ok(rig.requests.some(request => request.path === '/api/read-aloud/cue' &&
      request.body?.text === 'Next unread in five seconds.'));
    assert.ok(!rig.requests.some(request => request.path.startsWith('/api/read-aloud/item?') &&
      new URLSearchParams(request.path.split('?')[1]).get('message') === 'next-unread-v1'));
    assert.equal(cueItem.text, 'Next unread in five seconds.');
    assert.ok(!rig.requests.some(request => request.path === '/api/read-aloud/cue' && request.body?.text === U60_ITEMS_CUE));
    endPageAudio(view.audio); await settle();
    assert.deepEqual(commands, [], 'fixed cue end is not a second round end');
    for (let second = 0; second < 5; second++) await rig.countdownTick();
    assert.deepEqual(commands, [{ direction: 'next', mark: true, accepted: null }]);
    assert.equal(rig.page.audios.length, 1);
  } finally { await u60Close(rig); }
});

test('U60 P7 the items cue releases its blob URLs', async () => {
  for (const schedule of ['played', 'interrupted', 'late after Cancel']) {
    const rig = documentRig({ seconds: 30, holdCue: true, saved: {
      pane_read_aloud_autoplay_v1: 'on', pane_read_aloud_lead_ins_v1: 'on',
    } }), commands = [];
    const here = u60Native('u60-url-current'), next = u60Native('u60-url-next');
    rig.save(here); rig.save(next);
    const view = rig.api.open({ ...here, doc: rig.page.doc, playlist: u60Playlist(rig, here, next, commands) });
    try {
      await u60Body(rig, view); await rig.tick(); await settle();
      assert.equal(rig.cueWaits.length, 1, 'items preparation requests one disposable starred cue clip');
      rig.cueWaits[0].release(); await settle();
      const cueURLs = () => [...rig.urls].filter(([, blob]) => blob.role === 'cue').map(([url]) => url);
      const prefetch = cueURLs()[0];
      assert.ok(prefetch);
      assert.equal(rig.revoked.filter(url => url === prefetch).length, 1, 'the prefetch URL is revoked immediately');
      const beforeEnd = rig.requests.length;
      endPageAudio(view.audio);
      await until(() => rig.cueWaits.length === 2);
      assert.ok(rig.requests.slice(beforeEnd).some(request => request.body?.text === U60_ITEMS_CUE));
      const source = view.audio.src;
      if (schedule === 'late after Cancel') press(rig.page.body.querySelector('.ra-countdown-cancel'));
      rig.cueWaits[1].release(); await settle();
      const countdownURL = cueURLs().find(url => url !== prefetch);
      assert.ok(countdownURL, 'the countdown response created its own URL');
      if (schedule === 'late after Cancel') {
        assert.equal(view.audio.src, source, 'a dropped late cue cannot take the element');
      } else {
        await until(() => view.audio.src === countdownURL);
        assert.equal(rig.revoked.includes(countdownURL), false, 'an active owned cue remains usable');
        if (schedule === 'played') endPageAudio(view.audio);
        else press(rig.page.body.querySelector('.ra-countdown-cancel'));
        await settle();
      }
      assert.ok(cueURLs().every(url => rig.revoked.filter(value => value === url).length === 1),
        'every prefetch, played, interrupted or dropped items cue URL is released exactly once');
      assert.deepEqual(commands, []); assert.equal(rig.page.audios.length, 1);
    } finally { await u60Close(rig); }
  }
});

test("U60 P7 the items Auto-play switch's title names no mark", async () => {
  const rig = documentRig(), commands = [], here = u60Native('u60-title-items'), next = u60Native('u60-title-next');
  // The minimal DOM rig does not reflect title properties by default; real HTMLElement does.
  // Supply that platform reflection on this rig only, so either property or attribute writes are observed faithfully.
  Object.defineProperty(rig.page.Node.prototype, 'title', {
    configurable: true,
    get() { return this.getAttribute('title') || ''; },
    set(value) { this.setAttribute('title', value); },
  });
  rig.save(here); rig.save(next);
  const view = rig.api.open({ ...here, doc: rig.page.doc, playlist: u60Playlist(rig, here, next, commands) });
  try {
    await u60Body(rig, view);
    assert.equal(rig.page.body.querySelector('.ra-auto').title,
      'When an item plays to its end, play the next one as the list shows it; nothing is marked (kept in this browser)');
    const rounds = rig.api.open({ ...here, audio: view.audio, doc: rig.page.doc,
      playlist: u60Playlist(rig, here, next, commands, { kind: 'rounds' }) });
    await u60Body(rig, rounds);
    assert.equal(rig.page.body.querySelector('.ra-auto').title,
      'When a reply plays to its end, mark it read and play the next unread one (kept in this browser)');
    assert.equal(rounds.audio, view.audio); assert.equal(rig.page.audios.length, 1);
  } finally { await u60Close(rig); }
});

// --------------------------------------------------------------------------- Piece (a) tests

test('Piece (a): conversationKey canonicalizes Claude, subagent, Neon and OpenCode to match disk and starReadingKey', () => {
  const f = boot();
  assert.equal(typeof f.api.conversationKey, 'function');
  assert.equal(f.api.conversationKey('claude', 'cc-4251fe6b-a1ac-402e-8ed2-8f6108da1c67'), '4251fe6b-a1ac-402e-8ed2-8f6108da1c67');
  assert.equal(f.api.conversationKey('claude', 'cc-4251fe6b-a1ac-402e-8ed2-8f6108da1c67/agent-a12b'), '4251fe6b-a1ac-402e-8ed2-8f6108da1c67:agent-a12b');
  assert.equal(f.api.conversationKey('antigravity', 'agy-286296d3-1111-4222-8333-444455556666'), '286296d3-1111-4222-8333-444455556666');
  assert.equal(f.api.conversationKey('opencode', 'ses_manager0001'), 'ses_manager0001');
});

test('Piece (a): buildV2TurnSpec is pure, enforces explicit sourceKind, normalizes all 3 engines, shares key, never falls back to excerpt', async () => {
  const rig = documentRig();
  const calls = [];
  const marksClient = {
    async fetchJson(path, init = {}) {
      calls.push({ path, aborted: init.signal?.aborted ?? null, hasSignal: !!init.signal });
      if (path.startsWith('/api/v2/sessions/')) return { ok: true, turn: { text: 'Full turn body from server.' } };
      if (path.startsWith('/api/v2/notes/turn/')) return { ok: true, note: { captured_body: { text: 'Full starred body from note.' } } };
      throw new Error('unexpected ' + path);
    },
  };
  const host = {
    doc: rig.page.doc,
    settings: () => ({ provider: 'anthropic' }),
    marksClient,
    activeSessionId: 'cc-4251fe6b-a1ac-402e-8ed2-8f6108da1c67',
    engineFor: () => null,
    titleFor: (it, sid) => it.session_name || sid,
  };
  try {
    // Missing or invalid sourceKind fails loudly (both buildV2TurnSpec and openV2Turn)
    const sampleTurn = { session_id: 'cc-4251fe6b-a1ac-402e-8ed2-8f6108da1c67', runtime: 'claude', subject: 'turn:cc-4251fe6b-a1ac-402e-8ed2-8f6108da1c67@msg_1', text: 'Hello.', ts: 1794050100123 };
    for (const badOpts of [undefined, {}, { sourceKind: '' }, { sourceKind: 'rounds' }]) {
      assert.throws(() => rig.api.buildV2TurnSpec(sampleTurn, host, badOpts), /sourceKind/);
      assert.throws(() => rig.api.openV2Turn(sampleTurn, host, badOpts), /sourceKind/);
    }
    // Missing engine refuses loudly (never guessed from cc-/agy-/ses_ prefix)
    assert.throws(() => rig.api.buildV2TurnSpec(
      { session_id: 'cc-4251fe6b-a1ac-402e-8ed2-8f6108da1c67', subject: 'turn:cc-4251fe6b-a1ac-402e-8ed2-8f6108da1c67@msg_1', text: 'Hi' },
      host, { sourceKind: 'conversation' }
    ), /engine not known/);

    // Pure: zero opening side effects (no audio, no overlay, no requests)
    const audiosBefore = rig.page.audios.length;
    const reqsBefore = rig.requests.length;

    // 1. Claude conversation turn
    const claudeSpec = rig.api.buildV2TurnSpec(sampleTurn, host, { sourceKind: 'conversation', part: 'thinking:0' });
    assert.equal(rig.page.audios.length, audiosBefore, 'buildV2TurnSpec opens nothing');
    assert.equal(rig.requests.length, reqsBefore);
    assert.equal(rig.api.current, null);
    assert.equal(claudeSpec.backend, 'claude');
    assert.equal(claudeSpec.conversation, '4251fe6b-a1ac-402e-8ed2-8f6108da1c67');
    assert.equal(claudeSpec.message, 'msg_1');
    assert.equal(claudeSpec.part, 'thinking:0');
    assert.equal(claudeSpec.time, 1794050100);
    assert.equal(typeof claudeSpec.time, 'number');
    assert.deepEqual(plain(claudeSpec.contextQuery), { session: 'cc-4251fe6b-a1ac-402e-8ed2-8f6108da1c67' });
    assert.equal(claudeSpec.text, 'Hello.');

    // 2. Neon ('neon' normalized to 'antigravity') & OpenCode
    const neonSpec = rig.api.buildV2TurnSpec(
      { session_id: 'agy-286296d3-1111-4222-8333-444455556666', runtime: 'neon', subject: 'turn:agy-286296d3-1111-4222-8333-444455556666@step-2', excerpt: 'truncated only', ts: 1794050200999 },
      host, { sourceKind: 'conversation' }
    );
    assert.equal(neonSpec.backend, 'antigravity');
    assert.equal(neonSpec.conversation, '286296d3-1111-4222-8333-444455556666');
    assert.equal(neonSpec.message, 'step-2');
    assert.equal(neonSpec.time, 1794050200);
    assert.deepEqual(plain(neonSpec.contextQuery), { session: 'agy-286296d3-1111-4222-8333-444455556666' });
    assert.equal(neonSpec.text, '', 'excerpt is NEVER used as text');
    assert.equal(typeof neonSpec.loadText, 'function');
    const ac = new AbortController();
    assert.equal(await neonSpec.loadText(ac.signal), 'Full turn body from server.');
    assert.equal(calls.at(-1).path, '/api/v2/sessions/agy-286296d3-1111-4222-8333-444455556666/turns/step-2');
    assert.equal(calls.at(-1).hasSignal, true);

    // 3. OpenCode & Starred sourceKind -> note_payload with captured_body.text, null contextQuery
    const ocStarSpec = rig.api.buildV2TurnSpec(
      { session_id: 'ses_abc12345', runtime: 'opencode', subject: 'turn:ses_abc12345@msg_9', excerpt: 'short excerpt', ts: 0 },
      host, { sourceKind: 'starred' }
    );
    assert.equal(ocStarSpec.backend, 'opencode');
    assert.equal(ocStarSpec.conversation, 'ses_abc12345');
    assert.equal(ocStarSpec.message, 'msg_9');
    assert.equal(ocStarSpec.time, null, 'ts=0 produces null time, not epoch 0');
    assert.equal(ocStarSpec.contextQuery, null);
    assert.equal(ocStarSpec.contextNote, 'without the conversation (a starred item)');
    assert.equal(ocStarSpec.text, '', 'starred item never falls back to excerpt');
    assert.equal(await ocStarSpec.loadText(ac.signal), 'Full starred body from note.');
    assert.equal(calls.at(-1).path, '/api/v2/notes/turn/ses_abc12345%40msg_9?include_captured=1');
  } finally { rig.close(); }
});

test('Piece (a): real phoneV2ReadAloud (m.js) and desktopV2ReadAloud (sessions.js) share openV2Turn, conversationKey, epoch time and {session}', () => {
  const mSource = fs.readFileSync(path.join(staticDir, 'm.js'), 'utf8');
  const sSource = fs.readFileSync(path.join(staticDir, 'sessions.js'), 'utf8');
  const convSource = fs.readFileSync(path.join(__dirname, '../../manager-v2/static/v2-conversation-core.js'), 'utf8');
  const roundsSource = fs.readFileSync(path.join(__dirname, '../../manager-v2/static/v2-rounds-pane.js'), 'utf8');

  // Verify V2 callers explicitly pass sourceKind at point of call
  assert.match(convSource, /onReadAloud\([^)]*sourceKind:\s*'conversation'/);
  assert.match(roundsSource, /sourceKind:\s*state\.scope\s*===\s*'all'\s*\?\s*'starred'\s*:\s*'conversation'/);
  // Verify retired shims are deleted from m.js and sessions.js
  assert.doesNotMatch(sSource, /sameHostManager/);
  assert.doesNotMatch(sSource, /toISOString\(\)[\s\S]{0,120}contextQuery/);
  assert.doesNotMatch(mSource, /turnOrItem\.text\s*\|\|\s*turnOrItem\.excerpt/);
  assert.doesNotMatch(sSource, /turnOrItem\.text\s*\|\|\s*turnOrItem\.excerpt/);

  // Extract and execute the real phoneV2ReadAloud and desktopV2ReadAloud functions against real opcReadAloud.buildV2TurnSpec
  const extractFn = (src, name) => {
    const start = src.indexOf('function ' + name + '(');
    assert.ok(start >= 0, 'found ' + name);
    let paren = 0, p = src.indexOf('(', start);
    for (; p < src.length; p++) {
      if (src[p] === '(') paren++;
      else if (src[p] === ')') { paren--; if (paren === 0) break; }
    }
    let depth = 0, i = src.indexOf('{', p);
    for (; i < src.length; i++) {
      if (src[i] === '{') depth++;
      else if (src[i] === '}') { depth--; if (depth === 0) return src.slice(start, i + 1); }
    }
    throw new Error('unterminated ' + name);
  };
  const phoneSettingsSrc = extractFn(mSource, 'phoneReadAloudSettings');
  const phoneFnSrc = extractFn(mSource, 'phoneV2ReadAloud');
  const desktopFnSrc = extractFn(sSource, 'desktopV2ReadAloud');

  const f = boot();
  const opened = [];
  const fakeOpc = {
    conversationKey: f.api.conversationKey,
    buildV2TurnSpec: f.api.buildV2TurnSpec,
    openV2Turn(turnOrItem, host, opts) {
      const spec = f.api.buildV2TurnSpec(turnOrItem, host, opts);
      opened.push(spec);
      return !!spec;
    },
    open: () => true,
  };
  const phoneCtx = {
    globalThis: null, opcReadAloud: fakeOpc, document: { id: 'phone-doc' },
    v2MarksClient: { fetchJson: async () => ({}) },
    activeV2SessionId: () => 'cc-4251fe6b-a1ac-402e-8ed2-8f6108da1c67',
    state: { target: { id: 'cc-4251fe6b-a1ac-402e-8ed2-8f6108da1c67', engine: 'claude', title: 'Mgr-1' }, viewing: null },
    mid: r => r?.id, v2CanonicalId: r => r?.id, engineOf: r => r?.engine || r?.runtime || null,
    phoneResolved: () => ({ provider: 'anthropic', model: 'm', thinking: 'low', historyMode: 'whole', budget: 50 }),
    setting: () => '', notice: () => {},
  };
  phoneCtx.globalThis = phoneCtx;
  vm.createContext(phoneCtx);
  vm.runInContext(phoneSettingsSrc + '\n' + phoneFnSrc, phoneCtx);

  const desktopCtx = {
    globalThis: null, opcReadAloud: fakeOpc, readAloudOwner: () => fakeOpc, doc: { id: 'desktop-doc' },
    v2MarksClient: { fetchJson: async () => ({}) },
    state: { v2SelectedId: 'cc-4251fe6b-a1ac-402e-8ed2-8f6108da1c67', session: { id: 'cc-other', engine: 'claude', title: 'Other' } },
    v2CanonicalId: r => r?.id || '', engineOf: r => r?.engine || r?.runtime || null,
    sessionName: r => r?.title || '', readAloudSettings: () => ({ provider: 'anthropic' }), notice: () => {},
  };
  desktopCtx.globalThis = desktopCtx;
  vm.createContext(desktopCtx);
  vm.runInContext(desktopFnSrc, desktopCtx);

  for (const turn of [
    { session_id: 'cc-4251fe6b-a1ac-402e-8ed2-8f6108da1c67', runtime: 'claude', subject: 'turn:cc-4251fe6b-a1ac-402e-8ed2-8f6108da1c67@msg_1', text: 'Body', ts: 1794050100000, session_name: 'Mgr-1' },
    { session_id: 'agy-286296d3-1111-4222-8333-444455556666', runtime: 'antigravity', subject: 'turn:agy-286296d3-1111-4222-8333-444455556666@step-1', text: 'Body', ts: 1794050100000, session_name: 'Neon-1' },
    { session_id: 'ses_opencode0001', runtime: 'opencode', subject: 'turn:ses_opencode0001@msg_2', text: 'Body', ts: 1794050100000, session_name: 'OC-1' },
  ]) {
    opened.length = 0;
    assert.equal(phoneCtx.phoneV2ReadAloud(turn, { sourceKind: 'conversation' }), true);
    assert.equal(desktopCtx.desktopV2ReadAloud(turn, { sourceKind: 'conversation' }), true);
    assert.equal(opened.length, 2);
    const [pSpec, dSpec] = opened;
    assert.deepEqual(plain(f.api.itemKey(pSpec)), plain(f.api.itemKey(dSpec)), 'phone and desktop share exact cache key for ' + turn.runtime);
    assert.deepEqual(plain(pSpec.contextQuery), { session: turn.session_id });
    assert.deepEqual(plain(dSpec.contextQuery), { session: turn.session_id }, 'desktop sends {session} even for non-selected session');
    assert.equal(pSpec.time, 1794050100);
    assert.equal(dSpec.time, 1794050100, 'desktop sends epoch seconds, not ISO string');
  }
});

test('Piece (a): resolveText(signal) aborts on close/supersede/cancel and discards late stale text in start() and prepare()', async () => {
  const rig = documentRig();
  try {
    // 1. start(): abort on close() + post-await stale discard when custom loader ignores signal
    let capturedSignal = null, resolveLate = null;
    const spec1 = {
      backend: 'claude', conversation: 'c-load-1', message: 'm-load-1', part: 'text',
      text: '', doc: rig.page.doc,
      loadText: signal => {
        capturedSignal = signal;
        return new Promise(resolve => { resolveLate = resolve; });
      },
    };
    const view = rig.api.open(spec1);
    await settle();
    assert.ok(capturedSignal, 'loadText received AbortSignal');
    assert.equal(capturedSignal.aborted, false);
    assert.equal(rig.page.body.querySelector('.ra-state').textContent, 'Loading message text…');
    assert.equal(rig.requests.filter(r => r.path.startsWith('/api/read-aloud/item')).length, 0);

    // Close player while loadText is pending -> aborts signal
    rig.api.close();
    assert.equal(capturedSignal.aborted, true, 'close() aborts loadText signal');
    // Loader ignores signal and resolves late -> stale text must be discarded without calling /item or mutating spec
    resolveLate('Stale late text that must never start.');
    await settle();
    assert.equal(rig.requests.filter(r => r.path.startsWith('/api/read-aloud/item')).length, 0, 'stale text never triggers /item');
    assert.equal(spec1.text, '', 'original spec.text not mutated after close');

    // 2. prepare(): abort on cancel() + post-await stale discard
    let prepSignal = null, resolvePrepLate = null;
    const spec2 = {
      backend: 'claude', conversation: 'c-load-2', message: 'm-load-2', part: 'text',
      text: '',
      loadText: signal => {
        prepSignal = signal;
        return new Promise(resolve => { resolvePrepLate = resolve; });
      },
    };
    const handle = rig.api.prepare(spec2, () => true);
    await settle();
    assert.ok(prepSignal && prepSignal.aborted === false);
    handle.cancel();
    assert.equal(prepSignal.aborted, true, 'prepare.cancel() aborts loadText signal');
    resolvePrepLate('Late prepared text.');
    const res = await handle.done;
    assert.equal(res, null);
    assert.equal(rig.requests.filter(r => r.path.includes('m-load-2')).length, 0, 'cancelled prepare never hits /item or rewrite');
  } finally { rig.close(); }
});

test('Piece (a): beginLead() is deferred so /context HTTP 400 bills zero /api/read-aloud/cue requests', async () => {
  const rig = documentRig({ saved: { pane_read_aloud_lead_ins_v1: 'on' } });
  const origFetch = rig.context.fetch;
  rig.context.fetch = async (url, init) => {
    if (String(url).startsWith('/api/read-aloud/context?')) {
      rig.requests.push({ path: String(url), body: null });
      return { ok: false, status: 400, json: async () => ({ error: 'context failed 400' }) };
    }
    return origFetch(url, init);
  };
  try {
    rig.api.open({
      doc: rig.page.doc, backend: 'claude', conversation: 'c-400', message: 'm-400', part: 'text',
      text: 'Some text.', time: 1794050100, contextQuery: { session: 'cc-c-400' },
    });
    await settle();
    assert.equal(rig.requests.filter(r => r.path === '/api/read-aloud/cue').length, 0, 'failed /context bills ZERO /cue requests');
    assert.match(rig.page.body.querySelector('.ra-state').textContent, /context failed 400/);
  } finally { rig.close(); }
});

test('Piece (a): pageshow/recoverPlayback preserves an actively playing lead-in cue', async () => {
  const rig = documentRig({ saved: { pane_read_aloud_lead_ins_v1: 'on' }, seconds: 30 });
  const spec = { ...NATIVE, text: 'Body words.', part: 'text' };
  rig.save(spec);
  const view = rig.api.open({ ...spec, doc: rig.page.doc });
  try {
    await until(() => rig.urls.get(view.audio.src)?.role === 'cue');
    assert.equal(view.audio.paused, false, 'lead-in cue is actively playing');
    const cueSrc = view.audio.src;
    // Fire pageshow while cue is actively playing (NOT paused!)
    rig.page.win.fire('pageshow');
    await settle();
    assert.equal(view.audio.src, cueSrc, 'pageshow must NOT kill an actively playing lead-in cue');
    assert.equal(view.audio.paused, false);
  } finally { rig.close(); await settle(); }
});

test('Piece (a): playerVoiceControl diffs option signature so 250ms tick does not churn <select> DOM', async () => {
  const rig = documentRig({ settingsView: LIVE_VOICES });
  const spec = { ...NATIVE, text: 'Voice diffing check.', part: 'text' };
  const item = rig.save(spec);
  item.voice = { voiceId: 'voice-a', voiceName: 'Alpha' };
  const view = rig.api.open({ ...spec, doc: rig.page.doc });
  try {
    await settle();
    const select = rig.page.body.querySelector('.ra-voice');
    assert.ok(select);
    let replaceCalls = 0;
    const origReplace = select.replaceChildren.bind(select);
    select.replaceChildren = (...args) => { replaceCalls++; return origReplace(...args); };
    await rig.tick();
    await rig.tick();
    await rig.tick();
    assert.equal(replaceCalls, 0, '250ms tick with unchanged voice list must NOT call select.replaceChildren');
  } finally { rig.close(); }
});

test('Piece (a): view.paint() clamps negative audio.currentTime to 0:00 and seek value 0.0', async () => {
  const rig = documentRig({ seconds: 20 });
  const spec = { ...NATIVE, text: 'Clamp test.', part: 'text' };
  rig.save(spec);
  const view = rig.api.open({ ...spec, doc: rig.page.doc });
  try {
    await settle();
    view.audio.currentTime = -2.5;
    view.paint();
    assert.equal(rig.page.body.querySelector('.ra-seek').value, '0.0');
    assert.match(rig.page.body.querySelector('.ra-time').textContent, /^0:00 \//);
    assert.equal(view.player.position(), 0);
  } finally { rig.close(); }
});

test('Piece (b): openViewDocument + admit starts 1-section Anchor Point immediately with zero /context and view key', async () => {
  const rig = documentRig({ savedSections: true });
  let settingsCalls = 0;
  const hostSettings = () => { settingsCalls++; return { provider: 'anthropic', model: 'claude-opus-5-6', apiKey: '', thinking: 'medium', historyMode: 'whole', budgetKb: 50 }; };
  const text = '# Single Anchor Point\n\nShort enough for one section.';
  try {
    assert.equal(typeof rig.api.openViewDocument, 'function', 'opcReadAloud.openViewDocument must be exported');
    const view = rig.api.openViewDocument(
      { identity: 'wf:node:11112222-3333-4444-5555-666677778888', title: 'Single Anchor Point', text, modifiedAt: 1794050000 },
      { doc: rig.page.doc, settings: hostSettings },
    );
    assert.ok(view, 'openViewDocument returns the opened view');
    assert.equal(rig.page.audios.length, 1, 'audio unlocked synchronously inside openViewDocument');
    await until(() => view.player?.playing);
    assert.equal(view.plan.sections.length, 1, 'short document fits in 1 section');
    assert.equal(rig.page.body.querySelector('.ra-contents-sheet').hidden, true, '1-section View document does not stop on Contents sheet');
    assert.equal(rig.page.body.querySelector('.ra-contents-bar').hidden, true, '1-section View document hides Contents bar');
    assert.equal(view.section, 0);
    assert.equal(view.spec.backend, 'view');
    assert.match(view.spec.conversation, /^doc-[0-9a-f]{16}$/);
    assert.match(view.spec.message, /^sec-[0-9a-f]{24}$/);
    assert.equal(view.spec.part, 'text');
    assert.equal(view.spec.contextQuery, null);
    assert.equal(view.spec.contextNote, 'View document (no conversation context)');
    assert.equal(rig.requests.filter(r => r.path.startsWith('/api/read-aloud/context')).length, 0, 'View document makes zero /context requests');
    const itemReqs = rig.requests.filter(r => r.path.startsWith('/api/read-aloud/item?'));
    assert.ok(itemReqs.length >= 1, 'fetched /api/read-aloud/item for the section');
    const q = new URL(itemReqs[0].path, 'http://localhost').searchParams;
    assert.equal(q.get('backend'), 'view');
    assert.equal(q.get('conversation'), view.spec.conversation);
    assert.equal(q.get('message'), view.spec.message);
    assert.equal(q.get('part'), 'text');
    assert.equal(view.spec.document.modifiedAt, 1794050000);
  } finally { rig.close(); }
});

test('Piece (b): openViewDocument opens Contents sheet for >= 2 sections and makes zero /context calls', async () => {
  const rig = documentRig({ savedSections: true, holdTitles: true });
  const text = documentText(3);
  try {
    assert.equal(typeof rig.api.openViewDocument, 'function', 'opcReadAloud.openViewDocument must be exported');
    const view = rig.api.openViewDocument(
      { identity: 'wf:node:aaaa1111-2222-3333-4444-555566667777', title: 'Long Anchor Point', text, modifiedAt: null },
      { doc: rig.page.doc },
    );
    await until(() => view.plan);
    assert.ok(view.plan.sections.length >= 2, 'long document splits into >= 2 sections');
    assert.equal(rig.page.body.querySelector('.ra-contents-sheet').hidden, false, '>= 2 sections opens on the Contents sheet');
    assert.equal(rig.page.body.querySelector('.ra-contents-bar').hidden, false, '>= 2 sections shows Contents bar');
    assert.equal(rig.page.body.querySelector('.ra-state').textContent, 'Choose a section to read aloud');
    assert.equal(view.item, null);
    assert.equal(view.player, null);
    assert.equal(rig.requests.filter(r => r.path.startsWith('/api/read-aloud/item')).length, 0);
    assert.equal(rig.requests.filter(r => r.path.startsWith('/api/read-aloud/context')).length, 0);
    press(rig.page.body.querySelector('.ra-section-row'));
    await until(() => view.player?.playing);
    assert.equal(view.spec.backend, 'view');
    assert.match(view.spec.conversation, /^doc-[0-9a-f]{16}$/);
    assert.match(view.spec.message, /^sec-[0-9a-f]{24}$/);
    assert.equal(rig.requests.filter(r => r.path.startsWith('/api/read-aloud/context')).length, 0);
  } finally { rig.close(); }
});
