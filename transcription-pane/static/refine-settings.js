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
 * The one provider/model table lives here: the catalogue each provider offers when no
 * `refine_‹p›_models_list` override is saved, and the shared default model (Opus 5.5 on
 * Anthropic — the audit's default, not the first catalogue entry — with the phone's
 * OpenRouter id `anthropic/claude-opus-5.5` now in that catalogue too). The one
 * import/export codec (`importCompatible`/`exportCompatible`, `isImportable`) accepts
 * the existing key names minus the deprecated `refine_dictionary`, which an old export
 * may still carry: it is quietly ignored, never a refusal.
 *
 * Storage is injected (Web Storage shape: getItem/setItem/removeItem). `surface` only
 * selects which existing no-context namespace is read ('m' the phone's own key, every
 * other surface the desktop editor's); it never changes a default, a validity rule or a
 * fallback. Nothing here reads a page, a DOM or the network; it is loaded after
 * refine-defaults.js and refine-core.js and before every consumer.
 */
(() => {
  'use strict';

  // The one provider catalogue and default table. Labels are what the settings UIs show;
  // models are what a fresh origin offers before any `refine_‹p›_models_list` override.
  // The default model is NOT the first entry: a fresh origin takes Opus 5.5 everywhere.
  const PROVIDERS = Object.freeze({
    anthropic: Object.freeze({ label: 'Anthropic (Claude)', models: Object.freeze(['claude-opus-4-8', 'claude-sonnet-5', 'claude-opus-4-7', 'claude-haiku-4-5', 'claude-opus-5-5']) }),
    openrouter: Object.freeze({ label: 'OpenRouter', models: Object.freeze(['anthropic/claude-opus-4.8', 'anthropic/claude-sonnet-5', 'anthropic/claude-haiku-4.5', 'anthropic/claude-opus-5.5']) }),
    deepinfra: Object.freeze({ label: 'DeepInfra', models: Object.freeze(['zai-org/GLM-5.2']) }),
  });
  const DEFAULT_MODELS = Object.freeze({ anthropic: 'claude-opus-5-5', openrouter: 'anthropic/claude-opus-5.5', deepinfra: 'zai-org/GLM-5.2' });

  // The persisted key names, unchanged from the TypingMind-widget-compatible set.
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
  const WRITER_MODEL_OPTIONS = Object.freeze([
    Object.freeze(['claude-opus-5-5', 'Opus 5.5']), Object.freeze(['claude-fable-5-1', 'Fable 5.1']),
    Object.freeze(['claude-fable-5-2', 'Fable 5.2']),
    Object.freeze(['claude-sonnet-5-5', 'Sonnet 5.5']), Object.freeze(['claude-haiku-5-5', 'Haiku 5.5'])]);
  const WRITER_THINKING_OPTIONS = Object.freeze([
    Object.freeze(['low', 'low']), Object.freeze(['medium', 'medium']), Object.freeze(['high', 'high']),
    Object.freeze(['xhigh', 'extra high']), Object.freeze(['max', 'max'])]);
  const WRITER_KEYS = Object.freeze({ model: 'refine_note_writer_model', thinking: 'refine_note_writer_thinking' });
  const WRITER_DEFAULTS = Object.freeze({ model: 'claude-opus-5-5', thinking: 'medium' });

  // The one import/export codec key set: the existing names minus the deprecated
  // `refine_dictionary` (Dan's ruling 2026-11-01: the protected-terms list goes; an old
  // export that still carries it is quietly ignored, not refused).
  const IMPORTABLE_SOURCE = 'refine_(provider|think_level|history_mode|total_cost|system_prompt|context_preamble|transcription_preamble|final_fence|read_aloud_(system_prompt|context_preamble|message_preamble|final_fence)|(anthropic|openrouter|deepinfra)_(api_key|model|models_list))';
  const IMPORTABLE = new RegExp('^' + IMPORTABLE_SOURCE + '$');
  const isImportable = (key) => IMPORTABLE.test(String(key));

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
    if (savedList === null) return { catalogue: PROVIDERS[provider].models.slice(), provenance: 'catalogue', invalid };
    let parsed = null; try { parsed = JSON.parse(savedList); } catch (_) {}
    const list = Array.isArray(parsed) ? parsed.filter((m) => typeof m === 'string' && m.trim()) : [];
    if (list.length) return { catalogue: list, provenance: 'saved-list', invalid };
    return { catalogue: PROVIDERS[provider].models.slice(), provenance: 'catalogue',
      invalid: 'saved model list is empty or unreadable; using the built-in catalogue' };
  }
  function modelFor(storage, provider) {
    const saved = readSaved(storage, KEYS.model(provider));
    if (typeof saved === 'string' && saved.trim()) return { model: saved, provenance: 'override', invalid: null };
    return { model: DEFAULT_MODELS[provider], provenance: 'default',
      invalid: saved !== null ? 'saved model id is empty; using the default ' + DEFAULT_MODELS[provider] : null };
  }
  function thinkingFor(storage) {
    const levels = globalThis.opcRefineCore?.THINK_LEVELS || ['low', 'medium', 'high', 'xhigh', 'max'];
    const saved = readSaved(storage, KEYS.think);
    if (levels.includes(saved)) return { thinking: saved, provenance: 'saved', invalid: null };
    return { thinking: 'medium', provenance: 'default',
      invalid: saved !== null ? 'unknown thinking level "' + saved + '"; using medium' : null };
  }
  function outputTokensFor(storage, provider, model) {
    const policy = globalThis.opcRefineCore?.refineOutputPolicy?.(provider, model) || { defaultTokens: 8192, maxTokens: 65536 };
    const saved = readSaved(storage, KEYS.outputTokens);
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
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The one Refine settings resolution every surface delegates to (desktop main, phone, note, Reply, Read Aloud's rewrite): provider/model/thinking/output cap/history mode/budget/no-context/four parts from injected storage, one catalogue with Opus 5.5 defaults, explicit saved overrides honored, every invalid supplied value marked and run with its shared default — never a refusal, throw or clamp. The per-field pieces (catalogueFor/modelFor/thinkingFor/outputTokensFor/budgetFor) serve a surface's exact-question delegates.,
  // ]
  function resolveRefineSettings(storage, surface = 'app') {
    const invalidFields = {}, provenance = {};
    const mark = { storage: false };
    const read = (key) => readSaved(storage, key, mark);

    // Provider: an unknown stored provider reads as Anthropic (the shared default).
    const savedProvider = read(KEYS.provider);
    const provider = Object.hasOwn(DEFAULT_MODELS, savedProvider) ? savedProvider : 'anthropic';
    provenance.provider = Object.hasOwn(DEFAULT_MODELS, savedProvider) && savedProvider !== null ? 'saved' : 'default';
    if (savedProvider !== null && provider !== savedProvider)
      invalidFields.provider = 'unknown provider "' + savedProvider + '"; using ' + PROVIDERS.anthropic.label;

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
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The note/reply block writer's own model and thinking (the sealed subscription route, separate from Refine's browser API settings): saved choices validated against the one writer table, an invalid value marked and run with the writer default (Opus 5.5 at medium).,
  // ]
  function resolveWriterSettings(storage) {
    const invalidFields = {}, provenance = {};
    const read = (key) => { try { return storage?.getItem?.(key) ?? null; } catch (_) { return null; } };
    const pick = (options, key) => {
      const saved = read(WRITER_KEYS[key]);
      const valid = options.some(([v]) => v === saved);
      provenance[key] = valid && saved !== null ? 'saved' : 'default';
      if (saved !== null && !valid)
        invalidFields[key] = 'saved writer ' + key + ' "' + saved + '" is not one of the writer choices; using ' + WRITER_DEFAULTS[key];
      return valid ? saved : WRITER_DEFAULTS[key];
    };
    return { model: pick(WRITER_MODEL_OPTIONS, 'model'), thinking: pick(WRITER_THINKING_OPTIONS, 'thinking'),
      provenance, invalidFields };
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
    return notes.length ? 'invalid saved settings ignored: ' + notes.join(' · ') : '';
  }

  // @beacon[
  //   id=opc-pane@importCompatible,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The one settings import/export codec every surface shares: exports every stored key the IMPORTABLE set matches; imports string values for those keys (a failed write is reported, the rest still land) and quietly ignores the deprecated refine_dictionary an old export carries — never a refusal, no confirmation, no rewriting of keys not in the pasted object.,
  // ]
  function importCompatible(storage, object) {
    const result = { imported: 0, keys: [], ignored: [], stored: true };
    for (const [key, value] of Object.entries(object || {})) {
      if (!isImportable(key)) { if (key === 'refine_dictionary') result.ignored.push(key); continue; }
      if (typeof value !== 'string') continue;
      try { storage?.setItem?.(key, value); } catch (e) { result.stored = false; continue; }
      result.imported++; result.keys.push(key);
    }
    return result;
  }
  function exportCompatible(storage) {
    const out = {};
    try {
      const n = Number(storage?.length);
      for (let i = 0; Number.isInteger(n) && i < n; i++) {
        const key = storage.key(i);
        if (isImportable(key)) out[key] = storage.getItem(key);
      }
    } catch (_) { /* unavailable storage exports nothing, never throws */ }
    return out;
  }

  globalThis.opcRefineResolver = Object.freeze({
    resolveRefineSettings, resolveWriterSettings, substitutionNote,
    catalogueFor, modelFor, thinkingFor, outputTokensFor, budgetFor,
    readPart, savePart, restorePart, importCompatible, exportCompatible, isImportable,
    PROVIDERS, DEFAULT_MODELS, PARTS, KEYS,
    WRITER_MODEL_OPTIONS, WRITER_THINKING_OPTIONS, WRITER_KEYS, WRITER_DEFAULTS,
    IMPORTABLE, IMPORTABLE_SOURCE,
  });
})();
