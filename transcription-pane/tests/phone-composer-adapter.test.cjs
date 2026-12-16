'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function fixture() {
  const ctx = vm.createContext({});
  for (const file of ['refine-defaults.js', 'refine-core.js', 'structure-pass.js', 'composer-core.js', 'phone-composer.js']) {
    vm.runInContext(fs.readFileSync(path.join(__dirname, '../static', file), 'utf8'), ctx, { filename: file });
  }
  const log = { selectedReads: 0, contexts: [], pins: [], requests: [], structures: [], completed: [], keys: [] };
  let target = { backend: 'claude', source: 'host', executionId: 'cc-fixture-a', title: 'Manager A' };
  let omit = false, answer = { text: 'Clean words.' }, provider = null;
  const settings = { provider: 'anthropic', model: 'fixture-model', thinking: 'medium', outputTokens: 8192 };
  const parts = { system: 'ordinary cleanup', context: '<history>{{context}}</history>',
    transcription: '<transcription>{{transcription}}</transcription>', finalfence: 'Return only the cleaned passage.' };
  const host = {
    resolve: () => ({ ...settings }),
    target: () => { log.selectedReads++; return target; },
    noContext: () => omit,
    key: name => { log.keys.push(name); return 'inert provider key'; },
    context: async (target, resolved, context) => {
      log.contexts.push({ target, resolved, context });
      return { text: 'Earlier user and assistant prose.', boundaries: [] };
    },
    validatePin: async (target, history) => { log.pins.push({ target, history }); },
    parts: () => parts,
    boundaries: history => history?.boundaries || [],
    refineRequest: (passage, history, historyBoundaries, parts, doubt) => ctx.opcRefineCore.buildRequest({
      transcription: passage.transcription, draftBefore: passage.original.slice(0, passage.start),
      draftAfter: passage.original.slice(passage.end), history, historyBoundaries, parts,
      between: doubt ? [{ text: doubt }] : [],
    }),
    call: async request => { log.requests.push(request); return provider ? provider(request) : answer; },
    structureRequest: async (id, text, signal, binding) => {
      log.structures.push({ id, text, signal, binding });
      const request = ctx.opcStructure.request({ core: ctx.opcRefineCore, parts, history: 'Earlier user and assistant prose.',
        historyBoundaries: [], draft: text });
      log.requests.push(request);
      return provider ? provider(request) : answer;
    },
    completed: (result, resolved, kind) => log.completed.push({ result, resolved, kind }),
  };
  const adapter = ctx.opcPhoneComposer.create(host);
  function context(text = 'before\n\nrough words\n\nafter') {
    const start = text.indexOf('rough'), end = start + 'rough words'.length;
    const region = ctx.opcRefineCore.passage(text, start, end);
    return { pill: 'p1', box: { id: 'main', kind: 'main' }, text, to: null,
      job: { id: 'j1', kind: 'refine', stage: 'running', base: text, region, passage: region.transcription }, doubted: null };
  }
  return { ctx, host, adapter, log, settings, parts, context,
    select: next => { target = next; }, omit: value => { omit = value; },
    answer: next => { answer = next; }, provider: fn => { provider = fn; } };
}
const plain = value => JSON.parse(JSON.stringify(value));

test('the phone adapter returns a passage result without writing DOM, words, storage or Send', async () => {
  const f = fixture(), context = f.context(), original = JSON.stringify(context);
  assert.equal(await f.adapter.refine(context), 'Clean words.');
  assert.equal(JSON.stringify(context), original);
  assert.deepEqual(Object.keys(f.adapter).sort(), ['refine', 'structure']);
  assert.equal(f.log.selectedReads, 1);
  assert.match(f.log.requests[0].user, /rough words/);
  assert.match(f.log.requests[0].user, /before/); assert.match(f.log.requests[0].user, /after/);
  assert.deepEqual(f.log.keys, ['anthropic']);
});

test('a captured Send target is used without reading the later selected Manager', async () => {
  const f = fixture(), context = f.context();
  context.to = { source: 'host', backend: 'claude', executionId: 'cc-captured', title: 'Captured Manager' };
  f.select({ source: 'host', backend: 'claude', executionId: 'cc-later' });
  await f.adapter.refine(context);
  assert.equal(f.log.selectedReads, 0);
  assert.equal(f.log.contexts[0].target.executionId, 'cc-captured');
  assert.ok(f.log.pins.every(item => item.target.executionId === 'cc-captured'));
  assert.equal(Object.hasOwn(f.log.requests[0], 'cacheKey'), false, 'no browser cache key: the native route owns placement');
});

test('settings and target are captured once before context awaits; later selection and settings do not follow', async () => {
  const f = fixture(), context = f.context(); let release;
  f.host.context = async (target, resolved) => {
    await new Promise(resolve => { release = resolve; });
    assert.equal(target.executionId, 'cc-fixture-a'); assert.equal(resolved.model, 'fixture-model');
    return { text: 'captured context', boundaries: [] };
  };
  const pending = f.adapter.refine(context);
  f.select({ backend: 'opencode', sessionId: 'ses_later' }); f.settings.model = 'later-model';
  release(); await pending;
  assert.equal(f.log.selectedReads, 1);
  assert.equal(f.log.requests[0].model, 'fixture-model');
  assert.equal(Object.hasOwn(f.log.requests[0], 'cacheKey'), false, 'no browser cache key: the native route owns placement');
});

test('Claude context uses the existing pin port before and after inference', async () => {
  const f = fixture(), order = [];
  f.host.validatePin = async () => { order.push('pin'); };
  f.provider(async () => { order.push('provider'); return { text: 'Clean.' }; });
  await f.adapter.refine(f.context());
  assert.deepEqual(order, ['pin', 'provider', 'pin']);
});

test('explicit no-context makes no history or pin reads, but keeps draft-before and draft-after context', async () => {
  const f = fixture(); f.omit(true);
  await f.adapter.refine(f.context());
  assert.equal(f.log.contexts.length, 0); assert.equal(f.log.pins.length, 0);
  assert.doesNotMatch(f.log.requests[0].user, /Earlier user and assistant/);
  assert.match(f.log.requests[0].user, /before/); assert.match(f.log.requests[0].user, /after/);
  assert.equal(Object.hasOwn(f.log.requests[0], 'cacheKey'), false, 'an omitted context needs no cache hint');
});

test('OpenCode context follows its own owner without taking a Claude pin read', async () => {
  const f = fixture(); f.select({ backend: 'opencode', sessionId: 'ses_fixture', witness: 'fixture witness' });
  await f.adapter.refine(f.context());
  assert.equal(f.log.contexts.length, 1); assert.equal(f.log.pins.length, 0);
  assert.equal(Object.hasOwn(f.log.requests[0], 'cacheKey'), false, 'OpenCode history needs no browser cache hint');
});

test('a chunk uses the real Scribe doubt block and removes only marks absent from its original passage', async () => {
  const f = fixture(), context = f.context();
  context.doubted = [{ start: 0, end: 5, text: 'rough' }];
  f.answer({ text: '⟦Clean⟧ words.  ' });
  assert.equal(await f.adapter.refine(context), 'Clean words.');
  assert.match(f.log.requests[0].user, /⟦rough⟧/);
  const typed = f.context(); f.answer({ text: '⟦A literal mark⟧' });
  assert.equal(await f.adapter.refine(typed), '⟦A literal mark⟧');
});

test('final structure uses the actual structure request and returns operations to the core', async () => {
  const f = fixture(), context = f.context('one two three four rough words');
  const ops = [{ op: 'heading', find: 'one two three four', replace: '### Heading\n\none two three four' }];
  f.answer({ text: JSON.stringify(ops) });
  const result = await f.adapter.structure(context);
  assert.deepEqual(plain(result), ops);
  assert.match(f.log.requests[0].user, /STRUCTURE MODE/i);
  const planned = f.ctx.opcStructure.plan(context.text, result);
  assert.equal(f.ctx.opcStructure.apply(context.text, planned.edits).text, '### Heading\n\none two three four rough words');
  assert.equal(f.log.structures[0].id, 'p1');
  assert.equal(f.log.structures[0].text, context.text);
  assert.equal(f.log.structures[0].binding.target.executionId, 'cc-fixture-a');
  assert.equal(f.log.pins.length, 0, 'the adapter adds no ordinary Refine pin gate to the existing structure owner');
});

test('an unavailable or stale required pin rejects without changing the core pill words', async () => {
  const f = fixture(); let state = f.ctx.ComposerCore.initial();
  state = f.ctx.ComposerCore.reduce(state, { type: 'type', pill: 'p1', text: 'rough words' }).state;
  state = f.ctx.ComposerCore.reduce(state, { type: 'refine', pill: 'p1' }).state;
  f.host.validatePin = async () => { throw new Error('existing pin owner says stale'); };
  const job = state.pills.p1.work[0], context = { ...f.context('rough words'), job, text: state.pills.p1.text };
  await assert.rejects(f.adapter.refine(context), /existing pin owner says stale/);
  assert.equal(f.log.requests.length, 0);
  state = f.ctx.ComposerCore.reduce(state, { type: 'jobFailed', pill: 'p1', jobId: job.id, reason: 'stale' }).state;
  assert.equal(state.pills.p1.text, 'rough words'); assert.equal(state.pills.p1.work.length, 0);
});

test('a malformed structure result is not converted to text or silently accepted as edits', async () => {
  const f = fixture(), context = f.context();
  f.answer({ text: 'This is not an edit list.' });
  await assert.rejects(f.adapter.structure(context), /not a list of edits/);
  assert.equal(context.text, 'before\n\nrough words\n\nafter');
});
