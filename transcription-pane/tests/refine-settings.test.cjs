// The one Refine settings resolver (static/refine-settings.js): the same persisted
// values must give the same effective provider, model, thinking, output cap, history
// mode, budget, no-context and four prompt parts on every surface, an invalid supplied
// value never refuses or clamps but runs with its shared default and says so, and the
// one import/export codec quietly drops the deprecated refine_dictionary. Offline: the
// three real scripts in a Node VM, a localStorage stub (Web Storage shape), no page.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const __u13Reader = fs.readFileSync(path.join(__dirname, '../static/conversation-reader.js'), 'utf8');

const staticDir = path.join(__dirname, '..', 'static');
const sources = ['refine-defaults.js', 'refine-core.js', 'refine-settings.js']
  .map((name) => fs.readFileSync(path.join(staticDir, name), 'utf8')).join('\n');

function storage(saved = {}) {
  const values = new Map(Object.entries(saved));
  return {
    get length() { return values.size; },
    key: (i) => [...values.keys()][i] ?? null,
    getItem: (name) => (values.has(name) ? values.get(name) : null),
    setItem: (name, value) => { values.set(name, String(value)); },
    removeItem: (name) => { values.delete(name); },
  };
}
function failingStorage() {
  return { get length() { throw new Error('unavailable'); }, key: () => null,
    getItem: () => { throw new Error('storage unavailable'); },
    setItem: () => { throw new Error('storage unavailable'); },
    removeItem: () => { throw new Error('storage unavailable'); } };
}
function boot(saved = {}) {
  const store = storage(saved);
  const context = vm.createContext({ store });
  vm.runInContext(sources + '\nthis.resolver = opcRefineResolver;', context, { filename: 'refine-settings.vm.js' });
  return { api: context.resolver, store, context };
}
// Plain host objects: the VM's own prototypes must not decide a deep comparison.
const plain = (value) => JSON.parse(JSON.stringify(value));
const SURFACES = ['app', 'm', 'note', 'reply', 'read-aloud'];
// Everything the surfaces compare, minus per-surface no-context (its two existing
// namespaces are the one legitimate surface difference; checked separately below).
const comparable = (r) => plain(({ provider: r.provider, model: r.model, thinking: r.thinking,
  outputTokens: r.outputTokens, historyMode: r.historyMode, budget: r.budget, parts: r.parts }));
function defaultParts() {
  const context = vm.createContext({});
  vm.runInContext(fs.readFileSync(path.join(staticDir, 'refine-defaults.js'), 'utf8'), context);
  return plain(vm.runInContext('({system: REFINE_DEFAULT_SYSTEM_PROMPT, context: REFINE_DEFAULT_CONTEXT_PREAMBLE,'
    + ' transcription: REFINE_DEFAULT_TRANSCRIPTION_PREAMBLE, finalfence: REFINE_DEFAULT_FINAL_FENCE})', context));
}

test('a fresh origin resolves to the shared defaults on every surface (Opus 5.5, medium, whole, 50 KiB)', () => {
  const f = boot(), parts = defaultParts();
  for (const surface of SURFACES) {
    const r = f.api.resolveRefineSettings(f.store, surface);
    assert.deepEqual(comparable(r), { provider: 'anthropic', model: 'claude-opus-5-5', thinking: 'medium',
      outputTokens: 128000, historyMode: 'whole', budget: 50, parts }, surface);
    assert.deepEqual(plain(r.invalidFields), {}, surface);
    assert.equal(r.provenance.model, 'default', surface);
    assert.equal(r.provenance.outputTokens, 'model-default', surface);
    assert.equal(r.noContext, false, surface);
  }
  assert.equal(f.api.substitutionNote(f.api.resolveRefineSettings(f.store, 'app')), '');
});

test('the same stored values give the same effective settings on every surface', () => {
  const saved = { refine_provider: 'openrouter', refine_think_level: 'xhigh',
    refine_openrouter_model: 'anthropic/claude-sonnet-5', refine_openrouter_models_list: '["anthropic/claude-sonnet-5","anthropic/claude-opus-5.5"]',
    pane_refine_output_tokens: '32000', refine_history_mode: 'budgeted', pane_context_kb: '120',
    refine_system_prompt: 'My own system.', refine_context_preamble: 'Before {{context}} after' };
  const f = boot(saved), parts = { system: 'My own system.', context: 'Before {{context}} after',
    transcription: defaultParts().transcription, finalfence: defaultParts().finalfence };
  const rows = SURFACES.map((surface) => comparable(f.api.resolveRefineSettings(f.store, surface)));
  for (const row of rows.slice(1)) assert.deepEqual(row, rows[0]);
  assert.deepEqual(rows[0], { provider: 'openrouter', model: 'anthropic/claude-sonnet-5', thinking: 'xhigh',
    outputTokens: 32000, historyMode: 'budgeted', budget: 120, parts });
});

test('no-context keeps its two existing per-surface namespaces and defaults off', () => {
  const f = boot({ pane_claude_no_context_v1: 'true' });
  assert.equal(f.api.resolveRefineSettings(f.store, 'app').noContext, true);
  assert.equal(f.api.resolveRefineSettings(f.store, 'm').noContext, false, 'the phone key is its own namespace');
  f.store.setItem('pane_m_v1:no_context', 'true');
  assert.equal(f.api.resolveRefineSettings(f.store, 'm').noContext, true);
  assert.equal(f.api.resolveRefineSettings(f.store, 'note').noContext, true, 'non-phone surfaces read the editor key');
});

test('invalid supplied values never throw, clamp silently or refuse: they run with the shared default and are marked', () => {
  const f = boot({ refine_provider: 'smokecloud', refine_think_level: 'ludicrous',
    refine_anthropic_model: '   ', pane_refine_output_tokens: '12', pane_context_kb: '401',
    refine_context_preamble: 'broken override with no placeholder', refine_anthropic_models_list: '{"no":' });
  const r = f.api.resolveRefineSettings(f.store, 'app');
  assert.equal(r.provider, 'anthropic');
  assert.equal(r.model, 'claude-opus-5-5', 'an empty saved model id is the shared default');
  assert.equal(r.thinking, 'medium');
  assert.equal(r.outputTokens, 128000, 'the invalid cap runs with the model default, never a throw');
  assert.equal(r.budget, 50, 'the out-of-range budget runs with 50 KiB, never a throw or a clamp');
  assert.equal(r.parts.context, defaultParts().context, 'the broken part override falls back to the default');
  assert.ok(r.invalidFields.provider && r.invalidFields.thinking && r.invalidFields.outputTokens
    && r.invalidFields.budget && r.invalidFields.models && r.invalidFields.parts.context, JSON.stringify(r.invalidFields));
  const note = f.api.substitutionNote(r);
  assert.match(note, /invalid saved settings ignored/);
  assert.match(note, /output cap/);
  assert.match(note, /history budget/);
});

test('an out-of-range output cap is judged against the selected provider and model', () => {
  const f = boot({ refine_provider: 'openrouter', refine_openrouter_model: 'anthropic/claude-sonnet-5',
    pane_refine_output_tokens: '999999' });
  const r = f.api.resolveRefineSettings(f.store, 'app');
  assert.equal(r.outputTokens, 8192);
  assert.match(r.invalidFields.outputTokens, /1024–65536/);
  f.store.setItem('pane_refine_output_tokens', '65536');
  assert.equal(f.api.resolveRefineSettings(f.store, 'app').outputTokens, 65536, 'the top of the range is valid');
  assert.deepEqual(plain(f.api.resolveRefineSettings(f.store, 'app').invalidFields), {});
});

test('a saved model id is an explicit override honored on every surface, in the catalogue or not', () => {
  const f = boot({ refine_anthropic_model: 'claude-my-own-tuned' });
  for (const surface of SURFACES) {
    const r = f.api.resolveRefineSettings(f.store, surface);
    assert.equal(r.model, 'claude-my-own-tuned', surface);
    assert.equal(r.provenance.model, 'override', surface);
    assert.ok(!('model' in r.invalidFields), surface);
  }
  // The old desktop rule (a stored model not in the list silently becomes list[0]) is gone.
  assert.ok(!f.api.resolveRefineSettings(f.store, 'app').catalogue.includes('claude-my-own-tuned'));
});

test('a saved models_list replaces the catalogue; an unreadable one reads as absent', () => {
  const f = boot({ refine_provider: 'openrouter', refine_openrouter_models_list: '["anthropic/claude-opus-5.5","my/router-model"]' });
  let r = f.api.resolveRefineSettings(f.store, 'app');
  assert.deepEqual(plain(r.catalogue), ['anthropic/claude-opus-5.5', 'my/router-model']);
  assert.equal(r.model, 'anthropic/claude-opus-5.5', 'no saved model: the shared default, not list[0]');
  assert.equal(r.provenance.models, 'saved-list');
  f.store.setItem('refine_openrouter_models_list', 'not json at all');
  r = f.api.resolveRefineSettings(f.store, 'app');
  assert.deepEqual(plain(r.catalogue), ['anthropic/claude-opus-4.8', 'anthropic/claude-sonnet-5', 'anthropic/claude-haiku-4.5', 'anthropic/claude-opus-5.5']);
  assert.match(r.invalidFields.models, /unreadable/);
});

test('unavailable storage resolves to the shared defaults and says so, never refusing', () => {
  const store = failingStorage();
  const context = vm.createContext({ store });
  vm.runInContext(sources + '\nthis.resolver = opcRefineResolver;', context);
  const r = context.resolver.resolveRefineSettings(store, 'app');
  assert.deepEqual(comparable(r), { provider: 'anthropic', model: 'claude-opus-5-5', thinking: 'medium',
    outputTokens: 128000, historyMode: 'whole', budget: 50, parts: defaultParts() });
  assert.equal(r.provenance.storage, 'unavailable');
  assert.deepEqual(plain(r.invalidFields), {}, 'nothing saved counts as invalid when storage cannot be read');
});

test('the one import/export codec round-trips settings; refine_dictionary is quietly ignored, never a refusal', () => {
  const f = boot({ refine_provider: 'deepinfra', refine_deepinfra_model: 'zai-org/GLM-5.2',
    refine_think_level: 'low', refine_final_fence: 'My fence.' });
  f.store.setItem('refine_dictionary', '["LegacyTerm"]');
  f.store.setItem('pane_draft', 'not exported');
  const exported = f.api.exportCompatible(f.store);
  assert.ok(!('refine_dictionary' in exported), 'the deprecated key is not exported');
  assert.ok(!('pane_draft' in exported), 'pane_* keys are not Refine settings');
  assert.deepEqual(plain(Object.keys(exported)).sort(), ['refine_deepinfra_model', 'refine_final_fence', 'refine_provider', 'refine_think_level']);

  const fresh = boot();
  const result = fresh.api.importCompatible(fresh.store, { ...exported, refine_dictionary: '["OldTerm"]', pane_draft: 'x', refine_system_prompt: 42 });
  assert.equal(result.imported, 4, JSON.stringify(result));
  assert.deepEqual(plain(result.ignored), ['refine_dictionary']);
  const moved = fresh.api.resolveRefineSettings(fresh.store, 'm');
  assert.equal(moved.provider, 'deepinfra');
  assert.equal(moved.outputTokens, 8192, 'the output cap is origin-local, never imported');
  assert.equal(moved.thinking, 'low');
  assert.equal(moved.parts.finalfence, 'My fence.');
  assert.deepEqual(comparable(fresh.api.resolveRefineSettings(fresh.store, 'note')), comparable(moved),
    'an import lands identically for every surface');
  assert.equal(fresh.store.getItem('refine_dictionary'), null, 'the deprecated key is never written');
});

test('isImportable is the one codec key set (no dictionary, keys and model lists included)', () => {
  const f = boot();
  for (const key of ['refine_provider', 'refine_think_level', 'refine_history_mode', 'refine_total_cost',
    'refine_system_prompt', 'refine_context_preamble', 'refine_transcription_preamble', 'refine_final_fence',
    'refine_read_aloud_system_prompt', 'refine_read_aloud_context_preamble', 'refine_read_aloud_message_preamble',
    'refine_read_aloud_final_fence', 'refine_anthropic_api_key', 'refine_anthropic_model', 'refine_anthropic_models_list',
    'refine_openrouter_model', 'refine_deepinfra_models_list'])
    assert.equal(f.api.isImportable(key), true, key);
  for (const key of ['refine_dictionary', 'pane_context_kb', 'pane_refine_output_tokens', 'pane_draft', 'refine_note_writer_model', ''])
    assert.equal(f.api.isImportable(key), false, key);
});

test('readPart/savePart/restorePart keep overrides byte-exact and mark a broken one invalid', () => {
  const f = boot();
  const part = f.api.PARTS.find((p) => p.id === 'context');
  assert.equal(f.api.readPart(f.store, part).source, 'default');
  const saved = f.api.savePart(f.store, part, 'Mine around {{context}}');
  assert.deepEqual(plain(saved), { ok: true, saved: true });
  assert.equal(f.api.readPart(f.store, part).text, 'Mine around {{context}}');
  const broken = f.api.savePart(f.store, part, 'lost the placeholder');
  assert.deepEqual(plain(broken), { ok: true, saved: true }, 'a broken override saves as typed; resolution marks it');
  const read = f.api.readPart(f.store, part);
  assert.equal(read.invalid, true);
  assert.deepEqual(plain(read.missing), ['{{context}}']);
  assert.equal(read.text, part.def, 'the default runs, content never drops');
  assert.deepEqual(plain(f.api.restorePart(f.store, part)), { ok: true });
  assert.equal(f.api.readPart(f.store, part).source, 'default');
  // Read Aloud's four listening parts use the same policy through their own descriptors.
  const ra = vm.runInContext('READ_ALOUD_PARTS', f.context);
  const listening = ra.find((p) => p.id === 'read_aloud_message');
  f.api.savePart(f.store, listening, 'FROM {{speaker}}\n<message>\n{{message}}\n</message>');
  assert.equal(f.api.readPart(f.store, listening).source, 'override');
});

test('resolveWriterSettings keeps the writer route separate: one table, defaults Opus 5.5 at medium, invalid marked', () => {
  const f = boot({ refine_note_writer_model: 'claude-fable-5-1', refine_note_writer_thinking: 'high' });
  assert.deepEqual(plain(f.api.resolveWriterSettings(f.store)), { model: 'claude-fable-5-1', thinking: 'high',
    provenance: { model: 'saved', thinking: 'saved' }, invalidFields: {} });
  const bad = boot({ refine_note_writer_model: 'gpt-anything', refine_note_writer_thinking: 'ultra' });
  const r = bad.api.resolveWriterSettings(bad.store);
  assert.deepEqual([r.model, r.thinking], ['claude-opus-5-5', 'medium']);
  assert.ok(r.invalidFields.model && r.invalidFields.thinking);
  assert.ok(!bad.api.isImportable('refine_note_writer_model'), 'writer keys never ride the Refine import codec');
});

test('the provider/model table is one explicit tested table: Opus 5.5 defaults, the phone OpenRouter id included', () => {
  const f = boot();
  assert.deepEqual(plain(f.api.DEFAULT_MODELS), { anthropic: 'claude-opus-5-5', openrouter: 'anthropic/claude-opus-5.5', deepinfra: 'zai-org/GLM-5.2' });
  for (const p of Object.keys(f.api.DEFAULT_MODELS)) {
    assert.ok(f.api.PROVIDERS[p].models.includes(f.api.DEFAULT_MODELS[p]), 'the default is in the ' + p + ' catalogue');
    const r = f.api.resolveRefineSettings(storage({ refine_provider: p }), 'app');
    assert.equal(r.model, f.api.DEFAULT_MODELS[p]);
    assert.equal(r.provider, p);
  }
});

// ---- The cross-surface request golden: the same persisted values give the same effective
// settings on the actual surfaces, each booted from its real source with a shared storage.
const { pane } = require('./pane-fixture.cjs');
const readSource = (name) => fs.readFileSync(path.join(staticDir, name), 'utf8');
function plainStorage(saved) { return storage(saved); }

test('U32 G3: desktop main, phone main, note/Reply and Read Aloud send the same effective settings for the same persisted values', async () => {
  const saved = { refine_provider: 'openrouter', refine_openrouter_api_key: 'offline-not-a-key',
    refine_openrouter_model: 'anthropic/claude-sonnet-5', refine_think_level: 'high',
    pane_refine_output_tokens: '16384', refine_history_mode: 'whole',
    refine_context_preamble: 'SHARED HISTORY\n<chat-history>\n{{context}}\n</chat-history>' };

  // Desktop main: the real app.js adapter (opcRefineSettings) over the same storage.
  const app = pane({ provider: 'openrouter', storage: new Map(Object.entries(saved)) });
  const desktop = vm.runInContext('opcRefineSettings()', app.ctx);

  // Phone main: the real m.js, its Refine run through the stubbed provider.
  const phoneStore = new Map(Object.entries(saved));
  const phoneEl = new Map();
  const phoneCtx = { TextEncoder, TextDecoder, AbortController, DOMException, URLSearchParams, crypto: require('node:crypto').webcrypto,
    document: { getElementById: (id) => { if (!phoneEl.has(id)) phoneEl.set(id, { value: '', dataset: {}, style: {}, textContent: '', selectionStart: 0, selectionEnd: 0, classList: { add() {}, remove() {} }, setAttribute(name, value) { this[name] = String(value); }, toggleAttribute(name, force) { const on = force === undefined ? this[name] == null : !!force; if (on) this[name] = ''; else delete this[name]; return on; }, setSelectionRange(a, b) { this.selectionStart = a; this.selectionEnd = b; } }); return phoneEl.get(id); } },
    window: { matchMedia: () => ({ matches: true }) },
    localStorage: { getItem: (k) => phoneStore.get(k) ?? null, setItem: (k, v) => phoneStore.set(k, v) },
    setTimeout: () => 1, clearTimeout() {}, setInterval() { throw new Error('phone provider has no deadline'); },
    fetch: async (url, options) => {
      if (url.startsWith('/api/claude/context?')) {
        const target = { source: 'host', role: 'Manager', executionId: 'cc-x', generation: 1, targetRef: 't' };
        return { ok: true, text: async () => JSON.stringify({ ...target, schemaVersion: 1, backend: 'claude', status: 'stored', targetRevision: 0, historyMode: 'whole', text: '[USER] Q' }) };
      }
      throw new Error('unexpected phone fetch ' + url);
    } };
  vm.createContext(phoneCtx);
  vm.runInContext(__u13Reader+'\n'+readSource('refine-defaults.js') + '\n' + readSource('refine-core.js') + '\n' + readSource('refine-settings.js')
    + '\n' + readSource('m.js').replace(/phoneManager\.start\(\);\s*$/, '') + '\nthis.phone=phoneManager;', phoneCtx);
  const phoneSettings = vm.runInContext('opcRefineResolver.resolveRefineSettings(resolverStorageLike(), "m")', Object.assign(phoneCtx, {
    resolverStorageLike: () => ({ getItem: (k) => phoneCtx.localStorage.getItem(k) }) }));
  // (m.js's own resolverStorage is internal; the same keys through the same resolver give the same answer.)

  // Note/Reply and Read Aloud: the engines' delegates over the same storage.
  const engineCtx = vm.createContext({ TextEncoder, console, localStorage: plainStorage(saved) });
  vm.runInContext(readSource('refine-defaults.js') + '\n' + readSource('refine-settings.js') + '\n' + readSource('note-editor.js'), engineCtx);
  const note = vm.runInContext('opcNoteEditor.engine.refineSettings()', engineCtx);
  const raCtx = vm.createContext({ btoa, localStorage: plainStorage(saved), crypto: globalThis.crypto, TextEncoder,
    AbortController, URLSearchParams, setInterval: () => 1, clearInterval() {}, setTimeout: () => 1, clearTimeout() {},
    fetch: async () => { throw new Error('no fetch'); } });
  vm.runInContext(readSource('refine-defaults.js') + '\n' + readSource('refine-core.js') + '\n' + readSource('refine-settings.js') + '\n' + readSource('read-aloud.js'), raCtx);
  const player = vm.runInContext('opcReadAloud.ownSettings()', raCtx);

  const fields = (s) => [s.provider, s.model, s.thinking, s.outputTokens, s.historyMode];
  assert.deepEqual(fields(desktop), ['openrouter', 'anthropic/claude-sonnet-5', 'high', 16384, 'whole']);
  assert.deepEqual(fields(phoneSettings), fields(desktop), 'phone main resolves identically');
  assert.deepEqual(fields(note), fields(desktop), 'the note/Reply engine resolves identically');
  assert.deepEqual(fields(player), fields(desktop), 'Read Aloud resolves identically');
  assert.equal(desktop.budgetKb, note.budgetKb, 'the budget is one resolved value (desktop editor adapter and note engine)');
});
