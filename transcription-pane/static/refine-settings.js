/* One Refine settings resolver — every surface's single authority for what a saved
 * configuration means. Desktop main (app.js), the phone (m.js), the Edit Note window
 * (note-editor.js), Reply (reply.js) and Read Aloud's rewrite (read-aloud.js) all ask
 * this module the same question — `resolveRefineSettings(storage, surface)` — and get
 * the same answer for the same persisted values: provider, model, thinking, output cap,
 * history mode, history budget, explicit no-context, and the four prompt parts.
 *
 * The one invalid-value policy (MasterSpec §4.11): a supplied invalid model, output cap,
 * budget or prompt-part override never blocks, delays, silently clamps or refuses
 * anything. It is marked in `invalidFields` (for where it is edited and for *What Refine
 * sends*), the job runs with that field's shared default, and `substitutionNote()`
 * words the substitution for the outcome line. Storage that cannot be read resolves to
 * the shared defaults with `provenance.storage: 'unavailable'`, never a refusal.
 *
 * Models, efforts and model-specific policies come only from GET /api/app/metadata.
 * During loading or failure, explicit saved selections remain available without
 * unverified substitutions or upper output clamps; absent defaults stay absent.
 *
 * Storage is injected (Web Storage shape: getItem/setItem/removeItem). `surface` only
 * selects which existing no-context namespace is read ('m' the phone's own key, every
 * other surface the desktop editor's); it never changes a default, a validity rule or a
 * fallback. The shared descriptor owner fetches once at browser boot, never in an
 * offline VM; all settings resolution remains synchronous over injected storage.
 */
(() => {
  'use strict';

  const emptyObject = Object.freeze({}), emptyArray = Object.freeze([]);
  const listeners = new Set();
  let settle, inFlight = null;
  const state = { status: 'loading', models: null, error: null,
    promise: new Promise(resolve => { settle = resolve; }), retry };
  let views = null;
  function freeze(value) {
    if (value && typeof value === 'object') { Object.values(value).forEach(freeze); Object.freeze(value); }
    return value;
  }
  function validate(payload) {
    const fail = field => { throw new Error('Malformed /api/app/metadata payload (' + field + ')'); };
    const object = (v, field) => {
      if (!v || typeof v !== 'object' || Array.isArray(v)) fail(field);
      return v;
    };
    const text = (v, field) => { if (typeof v !== 'string' || !v.trim()) fail(field); };
    const strings = (v, field) => {
      if (!Array.isArray(v) || !v.length) fail(field);
      v.forEach(item => text(item, field));
    };
    const positive = (v, field) => { if (!Number.isInteger(v) || v <= 0) fail(field); };
    const choice = (v, field, levels) => {
      object(v, field); text(v.model, field + '.model');
      if (!levels.includes(v.effort)) fail(field + '.effort');
    };
    const labelled = (v, field, label = 'label') => {
      if (!Array.isArray(v) || !v.length) fail(field);
      v.forEach(row => { object(row, field); text(row.id, field + '.id'); text(row[label], field + '.' + label); });
    };
    const policy = (v, field) => {
      object(v, field); positive(v.default_tokens, field); positive(v.max_tokens, field);
      if (v.default_tokens > v.max_tokens) fail(field);
    };
    const rates = (v, field) => {
      if (!Array.isArray(v) || v.length !== 3 || !v.every(n => typeof n === 'number' && Number.isFinite(n))) fail(field);
    };
    try {
      object(payload, 'root');
      if (payload.schema_version !== 1) fail('schema_version');
      const m = object(payload.models, 'models');
      const efforts = object(m.efforts, 'models.efforts');
      strings(efforts.canonical, 'efforts.canonical');
      const labels = object(efforts.labels, 'efforts.labels');
      efforts.canonical.forEach(level => text(labels[level], 'efforts.labels.' + level));
      const reminders = object(efforts.costly_reminder, 'efforts.costly_reminder');
      for (const [level, label] of Object.entries(reminders)) {
        if (!efforts.canonical.includes(level)) fail('efforts.costly_reminder.' + level);
        text(label, 'efforts.costly_reminder.' + level);
      }
      const claude = object(m.claude_max, 'models.claude_max');
      choice(claude.launch_default, 'claude_max.launch_default', efforts.canonical);
      labelled(claude.launch_suggestions, 'claude_max.launch_suggestions');
      const writer = object(claude.note_writer, 'claude_max.note_writer');
      choice(writer.default, 'claude_max.note_writer.default', efforts.canonical);
      labelled(writer.options, 'claude_max.note_writer.options');
      const agy = object(m.antigravity, 'models.antigravity');
      const agyModels = object(agy.models, 'antigravity.models');
      if (!Object.keys(agyModels).length) fail('antigravity.models');
      choice(agy.launch_default, 'antigravity.launch_default', efforts.canonical);
      for (const row of Object.values(agyModels)) {
        object(row, 'antigravity.models'); text(row.label, 'antigravity.models.label');
        strings(row.efforts, 'antigravity.models.efforts');
        if (!row.efforts.every(level => efforts.canonical.includes(level))) fail('antigravity.models.efforts');
      }
      if (!Object.hasOwn(agyModels, agy.launch_default.model) ||
          !agyModels[agy.launch_default.model].efforts.includes(agy.launch_default.effort)) fail('antigravity.launch_default');
      const refine = object(m.refine, 'models.refine');
      const providers = object(refine.providers, 'refine.providers');
      if (!Object.keys(providers).length || !Object.hasOwn(providers, refine.default_provider)) fail('refine.default_provider');
      for (const row of Object.values(providers)) {
        object(row, 'refine.providers'); text(row.label, 'refine.providers.label');
        text(row.default_model, 'refine.providers.default_model'); strings(row.models, 'refine.providers.models');
      }
      const policies = object(refine.output_policies, 'refine.output_policies');
      policy(policies.default, 'refine.output_policies.default');
      if (!Array.isArray(policies.overrides)) fail('refine.output_policies.overrides');
      policies.overrides.forEach(row => {
        policy(row, 'refine.output_policies.overrides');
        if (!Object.hasOwn(providers, row.provider)) fail('refine.output_policies.overrides.provider');
        text(row.model || row.model_prefix, 'refine.output_policies.overrides.model');
      });
      if (!Array.isArray(refine.think_clamps)) fail('refine.think_clamps');
      refine.think_clamps.forEach(row => {
        object(row, 'refine.think_clamps'); strings(row.tokens, 'refine.think_clamps.tokens');
        if (!['substring', 'family_or_prefix'].includes(row.match_kind) ||
            !efforts.canonical.includes(row.from) || !efforts.canonical.includes(row.to)) fail('refine.think_clamps');
      });
      const pricing = object(refine.anthropic_display_pricing, 'refine.anthropic_display_pricing');
      Object.values(object(pricing.exact, 'refine.anthropic_display_pricing.exact')).forEach(row => rates(row, 'pricing.exact'));
      Object.values(object(pricing.tiered, 'refine.anthropic_display_pricing.tiered')).forEach(row => {
        object(row, 'pricing.tiered'); positive(row.threshold_tokens, 'pricing.tiered.threshold_tokens');
        rates(row.base, 'pricing.tiered.base'); rates(row.over, 'pricing.tiered.over');
      });
      const ra = object(m.read_aloud, 'models.read_aloud');
      strings(ra.rewrite_providers, 'read_aloud.rewrite_providers');
      strings(ra.rewrite_thinking, 'read_aloud.rewrite_thinking');
      if (!ra.rewrite_providers.every(p => Object.hasOwn(providers, p)) ||
          !ra.rewrite_thinking.every(level => efforts.canonical.includes(level))) fail('read_aloud.rewrite');
      object(ra.defaults, 'read_aloud.defaults');
      object(ra.defaults.voice_settings, 'read_aloud.defaults.voice_settings');
      object(ra.mp3_bitrate, 'read_aloud.mp3_bitrate');
      labelled(ra.fallback_tts_models, 'read_aloud.fallback_tts_models', 'name');
      return { ok: true, models: m };
    } catch (error) { return { ok: false, error: error.message || String(error) }; }
  }
  function notify() {
    for (const fn of [...listeners]) {
      try { fn(state); } catch (error) { globalThis.console?.error?.('Model catalog subscriber failed', error); }
    }
  }
  function complete(status, models, error) {
    state.status = status; state.models = models; state.error = error;
    views = models ? {
      providers: models.refine.providers,
      defaults: freeze(Object.fromEntries(Object.entries(models.refine.providers).map(([p, row]) => [p, row.default_model]))),
      writerModels: freeze(models.claude_max.note_writer.options.map(row => [row.id, row.label])),
      writerThinking: freeze(models.efforts.canonical.map(level => [level, models.efforts.labels[level]])),
      writerDefaults: freeze({ model: models.claude_max.note_writer.default.model, thinking: models.claude_max.note_writer.default.effort }),
    } : null;
    settle?.(state); settle = null;
    notify();
    return state;
  }
  function hydrate(payload) {
    const result = validate(payload);
    if (!result.ok) return complete('invalid', null, result.error);
    try { return complete('ready', freeze(JSON.parse(JSON.stringify(result.models))), null); }
    catch (error) { return complete('invalid', null, 'Malformed /api/app/metadata payload (' + error.message + ')'); }
  }
  function setFailure(reason, status = 'unavailable') {
    return complete(status === 'invalid' ? 'invalid' : 'unavailable', null, String(reason?.message || reason || 'GET /api/app/metadata unavailable'));
  }
  function ready() { return state.status === 'loading' ? state.promise : Promise.resolve(state); }
  function subscribe(fn) { listeners.add(fn); return () => listeners.delete(fn); }
  // @beacon[
  //   id=opc-pane@retry,
  //   slice_labels=opc-pane,opc-agents-prompts,
  //   kind=ast,
  //   comment=The shared browser metadata fetch owner: deduplicates boot and Retry, bounds headers and body reads, validates atomically, and settles loading into ready unavailable or invalid while notifying live controls without blocking unrelated UI.,
  // ]
  function retry() {
    if (inFlight) return inFlight;
    if (typeof globalThis.fetch !== 'function') {
      setFailure('GET /api/app/metadata unavailable; Retry when connected');
      return Promise.resolve(state);
    }
    state.status = 'loading'; state.models = null; state.error = null; views = null;
    if (!settle) state.promise = new Promise(resolve => { settle = resolve; });
    notify();
    const controller = typeof AbortController === 'function' ? new AbortController() : null;
    let timer;
    const timeout = new Promise((_, reject) => {
      timer = globalThis.setTimeout(() => { controller?.abort(); reject(new Error('GET /api/app/metadata timed out')); }, 10000);
    });
    // Race the complete read, not only the headers: a stalled JSON body must settle too.
    inFlight = Promise.race([(async () => {
      const response = await globalThis.fetch('/api/app/metadata', { cache: 'no-store', ...(controller ? { signal: controller.signal } : {}) });
      if (!response.ok) throw new Error('GET /api/app/metadata HTTP ' + response.status);
      let payload;
      try { payload = await response.json(); }
      catch (error) { return { invalid: 'Malformed /api/app/metadata payload (invalid JSON)' }; }
      return { payload };
    })(), timeout]).then(result => {
      inFlight = null;
      return result.invalid ? setFailure(result.invalid, 'invalid') : hydrate(result.payload);
    }, error => { inFlight = null; return setFailure(error); }).finally(() => { globalThis.clearTimeout(timer); });
    return state.promise;
  }
  const descriptors = Object.freeze({ state, get models() { return state.models; }, ready, subscribe, retry, validate, hydrate, setFailure });
  globalThis.opcModelDescriptors = descriptors;
  const models = () => state.models;

  // The persisted key names.
  const KEYS = Object.freeze({
    provider: 'refine_provider',
    think: 'refine_think_level',
    historyMode: 'refine_history_mode',
    outputTokens: 'pane_refine_output_tokens',
    budgetKb: 'pane_context_kb',
    // The explicit no-context choice keeps its two existing origin-local namespaces.
    noContextApp: 'pane_claude_no_context_v1',
    noContextPhone: 'pane_m_v1:no_context',
    model: (p) => 'refine_' + p + '_model',
    models: (p) => 'refine_' + p + '_models_list',
  });

  // Refine's four editable prompt parts as this resolver reads them: the same storage
  // keys, defaults and required placeholders as every surface used before, now in one
  // place. (Read Aloud's four listening parts are resolved by the same readPart with
  // refine-defaults.js's READ_ALOUD_PARTS descriptors.)
  const PARTS = Object.freeze([
    Object.freeze({ id: 'system', storage: 'refine_system_prompt', def: REFINE_DEFAULT_SYSTEM_PROMPT, requires: Object.freeze([]) }),
    Object.freeze({ id: 'context', storage: 'refine_context_preamble', def: REFINE_DEFAULT_CONTEXT_PREAMBLE, requires: Object.freeze(['{{context}}']) }),
    Object.freeze({ id: 'transcription', storage: 'refine_transcription_preamble', def: REFINE_DEFAULT_TRANSCRIPTION_PREAMBLE, requires: Object.freeze(['{{transcription}}']) }),
    Object.freeze({ id: 'finalfence', storage: 'refine_final_fence', def: REFINE_DEFAULT_FINAL_FENCE, requires: Object.freeze([]) }),
  ]);

  // Claude writes the note / the reply's blocks: the writer's own model and thinking
  // (the sealed subscription route, never the browser API route). One table, one policy.
  const WRITER_KEYS = Object.freeze({ model: 'refine_note_writer_model', thinking: 'refine_note_writer_thinking' });

  const BUDGET_MIN_KB = 5, BUDGET_MAX_KB = 400, BUDGET_DEFAULT_KB = 50, OUTPUT_MIN_TOKENS = 1024;

  // Every read tolerates unavailable/throwing storage (private mode, quota, a stub in
  // tests): a failed read is an absent value, never an exception out of this module.
  function readKey(storage, key) {
    try { return storage?.getItem?.(key) ?? null; } catch (_) { return null; }
  }

  // @beacon[
  //   id=opc-pane@readPart,
  //   slice_labels=opc-pane,
  //   kind=span,
  //   comment=One prompt-part policy for Refine's four parts and Read Aloud's four: a saved override is used byte-exact when it keeps its required placeholders; one that lost them is marked invalid and the default runs. savePart stores an override (deleting it when it equals the default); restorePart removes it.,
  // ]
  function readPart(storage, part) {
    const saved = readKey(storage, part.storage);
    if (saved !== null) {
      const missing = part.requires.filter((r) => !saved.includes(r));
      if (missing.length) return { text: part.def, source: 'default', invalid: true, missing };
      return { text: saved, source: 'override', invalid: false, missing: [] };
    }
    return { text: part.def, source: 'default', invalid: false, missing: [] };
  }
  function savePart(storage, part, text) {
    try {
      if (text === part.def) storage.removeItem(part.storage);
      else storage.setItem(part.storage, text);
      return { ok: true, saved: text !== part.def };
    } catch (e) { return { ok: false, saved: false, error: e?.message || String(e) }; }
  }
  function restorePart(storage, part) {
    try { storage.removeItem(part.storage); return { ok: true }; }
    catch (e) { return { ok: false, error: e?.message || String(e) }; }
  }
  // @beacon-close[
  //   id=opc-pane@readPart,
  // ]

  // The per-field resolvers the surface delegates need, composed by
  // resolveRefineSettings. Each reads injected storage, applies the one policy and
  // reports what it substituted; none of them ever throws.
  function readSaved(storage, key, mark) {
    try { return storage?.getItem?.(key) ?? null; } catch (_) { if (mark) mark.storage = true; return null; }
  }
  function catalogueFor(storage, provider) {
    const invalid = null;
    const savedList = readSaved(storage, KEYS.models(provider));
    const catalogue = models()?.refine.providers[provider]?.models.slice() || [];
    if (savedList === null) return { catalogue, provenance: models() ? 'catalogue' : 'unavailable', invalid };
    let parsed = null; try { parsed = JSON.parse(savedList); } catch (_) {}
    const list = Array.isArray(parsed) ? parsed.filter((m) => typeof m === 'string' && m.trim()) : [];
    if (list.length) return { catalogue: list, provenance: 'saved-list', invalid };
    return { catalogue, provenance: models() ? 'catalogue' : 'unavailable',
      invalid: 'saved model list is empty or unreadable; ' + (models() ? 'using the model catalog' : 'GET /api/app/metadata unavailable; Retry') };
  }
  function modelFor(storage, provider) {
    const saved = readSaved(storage, KEYS.model(provider));
    if (typeof saved === 'string' && saved.trim()) return { model: saved, provenance: 'override', invalid: null };
    const model = models()?.refine.providers[provider]?.default_model ?? null;
    return { model, provenance: model ? 'default' : 'unavailable',
      invalid: saved !== null ? 'saved model id is empty; ' + (model ? 'using the default ' + model : 'GET /api/app/metadata unavailable; Retry') : null };
  }
  function thinkingFor(storage) {
    const levels = models()?.efforts.canonical || emptyArray;
    const saved = readSaved(storage, KEYS.think);
    if (!models()) {
      const thinking = typeof saved === 'string' && saved.trim() ? saved.trim() : null;
      return { thinking, provenance: thinking ? 'saved-unvalidated' : 'unavailable', invalid: null };
    }
    if (levels.includes(saved)) return { thinking: saved, provenance: 'saved', invalid: null };
    const thinking = models().claude_max.note_writer.default.effort;
    return { thinking, provenance: 'default',
      invalid: saved !== null ? 'unknown thinking level "' + saved + '"; using ' + thinking : null };
  }
  function outputTokensFor(storage, provider, model) {
    const policy = globalThis.opcRefineCore?.refineOutputPolicy?.(provider, model) ?? null;
    const saved = readSaved(storage, KEYS.outputTokens);
    if (!policy) {
      const n = Number(saved);
      if (saved !== null && String(saved).trim() && Number.isInteger(n) && n >= OUTPUT_MIN_TOKENS)
        return { outputTokens: n, provenance: 'saved-unvalidated', invalid: null };
      return { outputTokens: null, provenance: 'unavailable',
        invalid: saved === null ? null : 'saved output cap "' + saved + '" must be an integer >= 1024; GET /api/app/metadata unavailable; Retry' };
    }
    if (saved === null) return { outputTokens: policy.defaultTokens, provenance: 'model-default', invalid: null };
    const n = Number(saved);
    if (Number.isInteger(n) && n >= OUTPUT_MIN_TOKENS && n <= policy.maxTokens) return { outputTokens: n, provenance: 'override', invalid: null };
    return { outputTokens: policy.defaultTokens, provenance: 'model-default',
      invalid: 'saved output cap "' + saved + '" is outside 1024–' + policy.maxTokens
        + ' tokens for this provider/model; using the model default ' + policy.defaultTokens };
  }
  function budgetFor(storage) {
    const saved = readSaved(storage, KEYS.budgetKb);
    if (saved === null) return { budget: BUDGET_DEFAULT_KB, provenance: 'default', invalid: null };
    const n = Number(saved);
    if (Number.isInteger(n) && n >= BUDGET_MIN_KB && n <= BUDGET_MAX_KB) return { budget: n, provenance: 'saved', invalid: null };
    return { budget: BUDGET_DEFAULT_KB, provenance: 'default',
      invalid: 'saved history budget "' + saved + '" is outside ' + BUDGET_MIN_KB + '–' + BUDGET_MAX_KB
        + ' KiB; using ' + BUDGET_DEFAULT_KB + ' KiB' };
  }

  // @beacon[
  //   id=opc-pane@resolveRefineSettings,
  //   slice_labels=opc-pane,opc-agents-prompts,
  //   kind=ast,
  //   comment=Resolves every surface through the shared live models descriptor and injected storage; healthy stale values use marked catalog defaults while loading or failed metadata preserves explicit selections without fabricated model thinking or cap defaults, with descriptor provenance on every result.,
  // ]
  function resolveRefineSettings(storage, surface = 'app') {
    const invalidFields = {}, provenance = {};
    const mark = { storage: false };
    const read = (key) => readSaved(storage, key, mark);

    // Healthy stale providers use the catalog default; degraded transport choices stay explicit.
    const savedProvider = read(KEYS.provider);
    const known = models() ? Object.hasOwn(models().refine.providers, savedProvider)
      : globalThis.opcRefineCore?.isTransportProvider(savedProvider);
    const provider = known ? savedProvider : models()?.refine.default_provider ?? null;
    provenance.provider = known ? 'saved' : models() ? 'default' : 'unavailable';
    provenance.descriptor = state.status;
    if (savedProvider !== null && provider !== savedProvider)
      invalidFields.provider = 'unknown provider "' + savedProvider + '"; ' + (provider
        ? 'using ' + models().refine.providers[provider].label : 'GET /api/app/metadata unavailable; Retry');

    // The model catalogue and the model (composed from the per-field resolvers).
    const catalogue = catalogueFor(storage, provider);
    if (catalogue.invalid) invalidFields.models = catalogue.invalid;
    provenance.models = catalogue.provenance;
    const model = modelFor(storage, provider);
    if (model.invalid) invalidFields.model = model.invalid;
    provenance.model = model.provenance;

    // Thinking, output cap, history mode, budget: the one policy per field.
    const think = thinkingFor(storage);
    if (think.invalid) invalidFields.thinking = think.invalid;
    provenance.thinking = think.provenance;
    const output = outputTokensFor(storage, provider, model.model);
    if (output.invalid) invalidFields.outputTokens = output.invalid;
    provenance.outputTokens = output.provenance;
    const savedMode = read(KEYS.historyMode);
    const historyMode = savedMode === 'budgeted' ? 'budgeted' : 'whole';
    provenance.historyMode = savedMode === 'budgeted' ? 'saved' : 'default';
    const budget = budgetFor(storage);
    if (budget.invalid) invalidFields.budget = budget.invalid;
    provenance.budget = budget.provenance;

    // The explicit no-context choice keeps its two existing per-surface namespaces.
    const noContext = read(surface === 'm' ? KEYS.noContextPhone : KEYS.noContextApp) === 'true';
    provenance.noContext = noContext ? 'explicit' : 'default';

    // The four prompt parts: saved overrides byte-exact, a broken one (a required
    // placeholder lost) invalid and replaced by its default.
    const parts = {};
    for (const part of PARTS) {
      const got = readPart(storage, part);
      parts[part.id] = got.text;
      if (got.invalid) {
        (invalidFields.parts ||= {})[part.id] = 'saved ' + part.id + ' override lost ' + got.missing.join(', ')
          + '; using the default (Restore default adopts the current wording)';
      }
    }

    if (mark.storage) provenance.storage = 'unavailable';
    return { provider, model: model.model, thinking: think.thinking, outputTokens: output.outputTokens,
      historyMode, budget: budget.budget, noContext, parts, provenance, invalidFields,
      catalogue: catalogue.catalogue };
  }

  // @beacon[
  //   id=opc-pane@resolveWriterSettings,
  //   slice_labels=opc-pane,opc-agents-prompts,
  //   kind=ast,
  //   comment=Resolves the sealed note and reply writer against live catalog choices; healthy invalid values are marked and substituted, while unavailable metadata requires both saved model and thinking and reports readiness without inventing defaults.,
  // ]
  function resolveWriterSettings(storage) {
    const invalidFields = {}, provenance = {};
    const read = (key) => { try { return storage?.getItem?.(key) ?? null; } catch (_) { return null; } };
    provenance.descriptor = state.status;
    if (!models()) {
      const model = String(read(WRITER_KEYS.model) || '').trim() || null;
      const thinking = String(read(WRITER_KEYS.thinking) || '').trim() || null;
      return { model, thinking, provenance: { model: model ? 'saved' : 'unavailable',
        thinking: thinking ? 'saved' : 'unavailable', descriptor: state.status }, invalidFields, ready: !!(model && thinking) };
    }
    const pick = (options, key) => {
      const saved = read(WRITER_KEYS[key]);
      const valid = options.some(([v]) => v === saved);
      provenance[key] = valid && saved !== null ? 'saved' : 'default';
      if (saved !== null && !valid)
        invalidFields[key] = 'saved writer ' + key + ' "' + saved + '" is not one of the writer choices; using ' + views.writerDefaults[key];
      return valid ? saved : views.writerDefaults[key];
    };
    return { model: pick(views.writerModels, 'model'), thinking: pick(views.writerThinking, 'thinking'),
      provenance, invalidFields, ready: true };
  }

  // The substitutions an outcome or *What Refine sends* states: one short phrase per
  // invalid supplied field, in a stable order; '' when nothing was substituted.
  function substitutionNote(resolved) {
    const invalid = resolved?.invalidFields || {};
    const notes = [];
    for (const field of ['provider', 'models', 'model', 'thinking', 'outputTokens', 'historyMode', 'budget']) {
      const note = invalid[field];
      if (typeof note === 'string') notes.push(note);
    }
    for (const part of PARTS) {
      const note = invalid.parts?.[part.id];
      if (typeof note === 'string') notes.push(note);
    }
    const substituted = notes.length ? 'invalid saved settings ignored: ' + notes.join(' · ') : '';
    const descriptor = resolved?.provenance?.descriptor;
    const degraded = descriptor && descriptor !== 'ready'
      ? (descriptor === 'loading' ? 'Loading model catalog…' : 'Model catalog unavailable; using saved selection · cost & thinking-reminder metadata unavailable · GET /api/app/metadata · Retry') : '';
    return [substituted, degraded].filter(Boolean).join(' · ');
  }

  globalThis.opcRefineResolver = Object.freeze({
    resolveRefineSettings, resolveWriterSettings, substitutionNote,
    catalogueFor, modelFor, thinkingFor, outputTokensFor, budgetFor,
    readPart, savePart, restorePart,
    get PROVIDERS() { return views?.providers ?? emptyObject; },
    get DEFAULT_MODELS() { return views?.defaults ?? emptyObject; },
    get WRITER_MODEL_OPTIONS() { return views?.writerModels ?? emptyArray; },
    get WRITER_THINKING_OPTIONS() { return views?.writerThinking ?? emptyArray; },
    get WRITER_DEFAULTS() { return views?.writerDefaults ?? null; },
    PARTS, KEYS, WRITER_KEYS,
  });
  if (typeof globalThis.document !== 'undefined' && typeof globalThis.fetch === 'function') {
    let inherited = null;
    try {
      if (globalThis.parent !== globalThis && globalThis.parent?.opcModelDescriptors?.state.status === 'ready')
        inherited = globalThis.parent.opcModelDescriptors.state.models;
    } catch (_) { /* cross-origin parents have no shared descriptor */ }
    if (inherited) hydrate({ schema_version: 1, models: inherited });
    else retry();
  }
})();
