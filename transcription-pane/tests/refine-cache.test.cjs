// Production Refine core, offline /api/note-writer JSON only; no credentials or paid inference.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { contentText } = require('./pane-fixture.cjs');
const defaults = fs.readFileSync(path.join(__dirname, '../static/refine-defaults.js'), 'utf8');
const source = fs.readFileSync(path.join(__dirname, '../static/refine-core.js'), 'utf8');
const resolver = fs.readFileSync(path.join(__dirname, '../static/refine-settings.js'), 'utf8');
const catalog = JSON.parse(fs.readFileSync(path.join(__dirname, '../../config/models.json'), 'utf8'));
const goodJSON = text => ({ choices: [{ finish_reason: 'stop', message: { content: text } }], usage: { cost: .012 } });
function standalone() {
  const ctx = { TextEncoder, TextDecoder, AbortController, DOMException };
  vm.createContext(ctx); vm.runInContext(defaults + '\n' + source + '\n' + resolver, ctx);
  ctx.opcModelDescriptors.hydrate({ schema_version: 1, models: catalog });
  const parts = vm.runInContext('({system:REFINE_DEFAULT_SYSTEM_PROMPT,context:REFINE_DEFAULT_CONTEXT_PREAMBLE,transcription:REFINE_DEFAULT_TRANSCRIPTION_PREAMBLE,finalfence:REFINE_DEFAULT_FINAL_FENCE})', ctx);
  return { ctx, core: ctx.opcRefineCore, parts };
}
function settings(extra = {}) {
  return { provider: 'anthropic', model: 'claude-opus-5-5', apiKey: 'offline-not-a-key', system: 'system', user: 'user', ...extra };
}
function historyFixture(count = 2) {
  const turns = Array.from({ length: count }, (_, i) => (i % 2 ? '[ASSISTANT]' : '[USER]') + '\nTurn ' + i + ' 😀');
  let end = 0;
  const historyBoundaries = turns.map((text, i) => ({ id: 'message-' + i, end: end += (i ? 7 : 0) + text.length }));
  return { history: turns.join('\n\n---\n\n'), historyBoundaries };
}
function anthropicHarness() {
  const f = standalone(), bodies = [];
  const send = async (count, extra = {}) => {
    const { request: requestExtra, response = { schemaVersion: 1, text: 'clean', usage: {
      cache_read_input_tokens: 0, cache_creation_input_tokens: 1000 } }, transport, ...options } = extra;
    const request = f.core.buildRequest({ parts: f.parts, transcription: 'NewTerm um please check it',
      ...historyFixture(count), ...requestExtra });
    const result = await f.core.callOnce(settings({ ...request, now: () => 1000, ...options,
      fetch: async (_url, opts) => {
        const body = JSON.parse(opts.body); bodies.push(body);
        return transport ? transport(body, opts) : { ok: true, status: 200, json: async () => response };
      } }));
    return { result, body: bodies.at(-1), request };
  };
  return { ...f, send, bodies };
}

test('Anthropic assembly preserves text and Unicode with real boundaries, overrides and repeated placeholders', () => {
  const f = standalone();
  for (const context of [f.parts.context, 'CUSTOM[{{context}}]END', '{{context}} then {{context}}', 'fixed context', ' \n']) {
    const parts = { ...f.parts, context };
    const first = '[USER]\nFirst 😀\n\n---\n\n[USER]\nthis label is quoted prose, not a new message';
    const second = '[ASSISTANT]\nSecond 🦊', history = first + '\n\n---\n\n' + second;
    const request = f.core.buildRequest({ transcription: 'TargetTerm {{context}}', parts, history,
      historyBoundaries: [{ id: 'one', end: first.length }, { id: 'two', end: history.length }],
      draftBefore: 'before', draftAfter: 'after' });
    assert.equal(contentText(request.anthropicUser), request.user);
    const marked = request.anthropicUser.filter(block => block.cache_control);
    assert.equal(marked.length, context.trim() ? 1 : 0);
    assert.equal(request.anthropicUser.at(-1).cache_control, undefined);
    assert.match(request.anthropicUser.at(-1).text, /<draft-before>[\s\S]*<transcription>[\s\S]*<draft-after>[\s\S]*FINAL INSTRUCTION/);
    if (context.includes('{{context}}')) assert.equal(request.anthropicUser.length, 3, 'real boundaries win over quoted labels');
  }
  for (const history of ['', ' \n']) {
    const request = f.core.buildRequest({ transcription: 'dictation', parts: f.parts, history });
    assert.equal(request.anthropicUser.length, 1); assert.equal(request.anthropicUser[0].text, request.user);
    assert.equal(request.anthropicUser[0].cache_control, undefined);
  }
});

test('legacy or malformed optional boundaries never lose text, crop it or split a surrogate pair', () => {
  const f = standalone(), history = '[USER]\nEmoji 😀', emojiMiddle = history.indexOf('😀') + 1;
  for (const historyBoundaries of [undefined, [], [{ end: -1 }], [{ end: 2 }, { end: 1 }], [{ end: emojiMiddle }, { end: history.length }]]) {
    const request = f.core.buildRequest({ parts: f.parts, transcription: 'raw', history, historyBoundaries });
    assert.equal(contentText(request.anthropicUser), request.user);
    assert.equal(request.anthropicUser.length, 2); assert.equal(request.anthropicUser[0].text.endsWith('😀'), true);
  }
});

test('the subscription route carries semantic user blocks in the single typed user field, with <=1 cache mark and zero TTL policy', async () => {
  const f = anthropicHarness();
  const { result, body, request } = await f.send(2);
  assert.deepEqual(Object.keys(body).sort(), ['effort', 'model', 'outputTokens', 'schemaVersion', 'system', 'user']);
  assert.equal(body.schemaVersion, 1);
  assert.equal(body.system, request.system);
  assert.equal(Array.isArray(body.user), true);
  assert.equal(contentText(body.user), request.user);
  assert.deepEqual(body.user.map(b => b.cache === true), [false, true, false]);
  assert.equal(body.user.every(b => !Object.hasOwn(b, 'cache_control') && !Object.hasOwn(b, 'type')), true);
  assert.equal(body.model, 'claude-opus-5-5'); assert.equal(body.effort, 'medium'); assert.equal(body.outputTokens, 128000);
  assert.equal(result.text, 'clean');
  assert.deepEqual(JSON.parse(JSON.stringify(result.cache)), { read: 0, write: 1000 }, 'measured provider cache counts are kept');
  assert.equal(Object.hasOwn(body, 'messages'), false, 'no Anthropic message blocks leave the browser');
  assert.equal(Object.hasOwn(body, 'userBlocks'), false, 'never send a duplicate sibling userBlocks field');
});

test('routers retain exact string bodies and do not invent a cache result', async () => {
  const f = standalone(), request = f.core.buildRequest({ transcription: 'draft', parts: f.parts, ...historyFixture() });
  for (const provider of ['openrouter', 'deepinfra']) {
    let body;
    const result = await f.core.callOnce(settings({ ...request, provider, model: 'offline-model', fetch: async (_url, opts) => {
      body = JSON.parse(opts.body); return { ok: true, json: async () => goodJSON('clean') };
    } }));
    assert.deepEqual(body, { model: 'offline-model', max_tokens: 8192,
      messages: [{ role: 'system', content: request.system }, { role: 'user', content: request.user }], usage: { include: true },
      ...(provider === 'openrouter' ? { reasoning: { effort: 'medium' } } : { reasoning_effort: 'medium' }) });
    assert.equal(result.cache, undefined);
  }
});

test('cache summary uses measured counts including zero and keeps omitted counters unknown', async () => {
  const f = anthropicHarness();
  const hit = await f.send(2, { response: { schemaVersion: 1, text: 'clean', usage: { cache_read_input_tokens: 31000,
    cache_creation_input_tokens: 1400 } } });
  assert.equal(f.core.cacheSummary(hit.result.cache), 'cache: read 31K · wrote 1.4K');
  assert.equal(f.core.cacheSummary({ read: 0, write: 0 }), 'cache: read 0 · wrote 0');
  assert.equal(f.core.cacheSummary({ read: null, write: null }), 'cache: read — · wrote —');
  assert.equal(f.core.cacheSummary(), '');
  const unknown = await f.send(2, { response: { schemaVersion: 1, text: 'clean' } });
  assert.equal(f.core.cacheSummary(unknown.result.cache), 'cache: read — · wrote —');
});
