// Shared request assembly and measured subscription counters; no live inference.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { contentText } = require('./pane-fixture.cjs');
function standalone() {
  const ctx = { TextEncoder, AbortController, DOMException };
  vm.createContext(ctx);
  for (const name of ['refine-defaults.js', 'refine-settings.js', 'refine-core.js'])
    vm.runInContext(fs.readFileSync(path.join(__dirname, '../static', name), 'utf8'), ctx);
  ctx.opcModelDescriptors.hydrate({ schema_version: 1, models: JSON.parse(fs.readFileSync(path.join(__dirname, '../../config/models.json'))) });
  const parts = vm.runInContext('({system:REFINE_DEFAULT_SYSTEM_PROMPT,context:REFINE_DEFAULT_CONTEXT_PREAMBLE,transcription:REFINE_DEFAULT_TRANSCRIPTION_PREAMBLE,finalfence:REFINE_DEFAULT_FINAL_FENCE})', ctx);
  return { core: ctx.opcRefineCore, parts };
}
test('whole conversation, Unicode, overrides and draft surroundings reach the subscription unchanged', async () => {
  const { core, parts } = standalone();
  const history = '[USER]\nFirst 😀\n\n---\n\n[ASSISTANT]\nSecond 🦊';
  for (const context of [parts.context, 'CUSTOM[{{context}}]END', '{{context}} then {{context}}', 'fixed context', ' \n']) {
    const request = core.buildRequest({ transcription: 'TargetTerm {{context}}', parts: { ...parts, context }, history,
      historyBoundaries: [{ id: 'one', end: 15 }, { id: 'two', end: history.length }],
      draftBefore: 'before', draftAfter: 'after' });
    assert.equal(contentText(request.anthropicUser), request.user);
    let body;
    const result = await core.callOnce({ provider: 'anthropic', model: 'claude-opus-5-5', thinking: 'medium',
      ...request, fetch: async (url, options) => {
        assert.equal(url, '/api/note-writer'); body = JSON.parse(options.body);
        return { ok: true, json: async () => ({ schemaVersion: 1, text: 'clean' }) };
      } });
    assert.equal(body.system, request.system); assert.equal(body.user, request.user);
    assert.equal(result.cost, null); assert.equal(result.estimated, false);
    assert.equal(Object.hasOwn(body, 'messages'), false);
    assert.equal(Object.hasOwn(body, 'apiKey'), false);
  }
});
test('malformed optional boundaries never lose text or split a surrogate pair', () => {
  const { core, parts } = standalone(), history = '[USER]\nEmoji 😀', middle = history.indexOf('😀') + 1;
  for (const historyBoundaries of [undefined, [], [{ end: -1 }], [{ end: 2 }, { end: 1 }], [{ end: middle }, { end: history.length }]]) {
    const request = core.buildRequest({ parts, transcription: 'raw', history, historyBoundaries });
    assert.equal(contentText(request.anthropicUser), request.user);
    assert.equal(request.anthropicUser[0].text.endsWith('😀'), true);
  }
});
test('routers retain their exact string bodies and do not invent cache counters', async () => {
  const { core, parts } = standalone(), request = core.buildRequest({ parts, transcription: 'draft', history: '[USER]\nhistory' });
  for (const provider of ['openrouter', 'deepinfra']) {
    let body;
    const result = await core.callOnce({ ...request, provider, model: 'offline-model', apiKey: 'offline-only', thinking: 'medium',
      fetch: async (_url, options) => {
        body = JSON.parse(options.body);
        return { ok: true, json: async () => ({ choices: [{ finish_reason: 'stop', message: { content: 'clean' } }], usage: { cost: .012 } }) };
      } });
    assert.deepEqual(body, { model: 'offline-model', max_tokens: 8192,
      messages: [{ role: 'system', content: request.system }, { role: 'user', content: request.user }], usage: { include: true },
      ...(provider === 'openrouter' ? { reasoning: { effort: 'medium' } } : { reasoning_effort: 'medium' }) });
    assert.equal(result.cache, undefined); assert.equal(result.cost, .012);
  }
});
test('native cache counts include zero, absent stays unknown, and subscription usage adds no API charge', async () => {
  const { core } = standalone();
  for (const usage of [undefined, { cache_read_input_tokens: 0, cache_creation_input_tokens: 0 },
    { cache_read_input_tokens: 31000, cache_creation_input_tokens: 1400 }]) {
    const result = await core.callOnce({ provider: 'anthropic', model: 'claude-opus-5-5', thinking: 'medium', system: 'S', user: 'U',
      fetch: async () => ({ ok: true, json: async () => ({ schemaVersion: 1, text: 'clean', usage }) }) });
    assert.equal(result.cost, null);
    assert.equal(core.cacheSummary(result.cache), usage === undefined ? 'cache: read — · wrote —'
      : usage.cache_read_input_tokens === 0 ? 'cache: read 0 · wrote 0' : 'cache: read 31K · wrote 1.4K');
  }
});
