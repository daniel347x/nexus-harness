// Real settings, composer ports and inference owner; only HTTP answers are inert.
const test = require('node:test');
const assert = require('node:assert/strict');
const {page, settle} = require('./dictation-scopes-fixture.cjs');
const source = require('./fixtures/reply-brain-dump.cjs');

const providers = [
  ['openrouter', 'anthropic/claude-sonnet-5', 'https://openrouter.ai/api/v1/chat/completions'],
  ['deepinfra', 'zai-org/GLM-5.2', 'https://api.deepinfra.com/v1/openai/chat/completions'],
  ['anthropic', 'claude-opus-5-5', '/api/note-writer'],
];
function mount(surface, provider, model, sheet = false, answer) {
  const storage = new Map(Object.entries({
    refine_provider: provider, ['refine_' + provider + '_model']: model,
    ['refine_' + provider + '_api_key']: 'offline-not-a-key',
    refine_think_level: 'high', pane_refine_output_tokens: '4096',
    // These obsolete private settings must have no effect.
    refine_note_writer_model: 'claude-fable-5-1', refine_note_writer_thinking: 'low',
  }));
  const f = page({storage}), calls = [], saves = [], costs = [];
  delete f.ctx.opcRefineSettings; // Exercise the real resolver, not the fixture's default settings port.
  f.ctx.opcRefineTotal = {add: cost => costs.push(cost)};
  const previousFetch = f.ctx.fetch;
  f.ctx.fetch = async (url, init = {}) => {
    if (url !== '/api/note-writer' && !String(url).startsWith('https://')) return previousFetch(url, init);
    const call = {url, init, body: JSON.parse(init.body)};
    calls.push(call);
    if (answer) return answer(call);
    const text = surface === 'reply' ? source.output : 'Written note words.';
    return {ok: true, status: 200, json: async () => url === '/api/note-writer'
      ? {schemaVersion: 1, text}
      : {choices: [{finish_reason: 'stop', message: {content: text}}], usage: {cost: 0.0123}}};
  };
  const c = f.ctx.opcComposer.get(), key = 'item:claude:sess1@global-writer-' + surface;
  f.ctx.opcNoteEditor.configure({sheet});
  f.ctx.opcReply.configure({sheet});
  if (surface === 'reply') f.ctx.opcReply.open({star: {key}, who: 'assistant', text: 'The source turn.'});
  else f.ctx.opcNoteEditor.open({key, title: 'A note', text: '', context: {item: key},
    save: (text, capture) => {saves.push({text, capture}); return true;}});
  const box = (surface === 'reply' ? 'reply:' : 'note:') + key, id = c.state().shown[box];
  c.type(id, surface === 'reply' ? source.source : 'Original note words.');
  return {f, c, calls, saves, costs, id, box, write: () => c.write(id, {mode: 'short', through: true})};
}

for (const sheet of [false, true]) for (const surface of ['reply', 'note']) {
  for (const [provider, model, url] of providers) {
    test(`${sheet ? 'phone' : 'desktop'} ${surface} writer follows the global ${provider} selection`, async () => {
      const {f, c, calls, saves, costs, id, write} = mount(surface, provider, model, sheet);
      write(); await c.settled();
      assert.equal(calls.length, 1);
      assert.equal(calls[0].url, url, 'the selected provider, never the private Claude route');
      const {body, init} = calls[0];
      assert.equal(body.model, model);
      assert.equal(provider === 'anthropic' ? body.effort : provider === 'openrouter' ? body.reasoning.effort : body.reasoning_effort, 'high');
      assert.equal(provider === 'anthropic' ? body.outputTokens : body.max_tokens, 4096);
      if (provider !== 'anthropic') {
        assert.equal(init.headers.Authorization, 'Bearer offline-not-a-key');
        assert.deepEqual(costs, [0.0123], 'the existing billing owner accounts for the writer');
      }
      assert.equal(f.q('.opc-note-writer-chip'), null, 'no private writer settings control');
      if (surface === 'note') {
        assert.equal(saves[0]?.text, 'Written note words.');
        assert.equal(c.state().pills[id], undefined, 'the ordinary Save acknowledged the result');
      } else {
        assert.equal(f.state.sends.length, 1);
        assert.ok(f.state.sends[0].includes(source.related));
        assert.ok(f.state.sends[0].endsWith(source.words), 'source accounting survives routing');
      }
      await c.destroy();
    });
  }
}

test('the shared Claude transport preserves explicit typed note parts through the ordinary Save', async () => {
  const parts = [{kind: 'summary', authorship_source: 'writer_structured', text: 'Exact typed note.\n', source_refs: []}];
  const {c, saves, write} = mount('note', 'anthropic', 'claude-opus-5-5', false, async () => ({
    ok: true, status: 200, json: async () => ({schemaVersion: 1, text: 'Not the typed note.', note_parts: parts}),
  }));
  write(); await c.settled();
  assert.equal(saves[0]?.text, parts[0].text);
  assert.deepEqual(JSON.parse(JSON.stringify(saves[0]?.capture.parts)), parts);
  await c.destroy();
});

for (const surface of ['reply', 'note']) {
  test(`${surface} writer failure stays on the selected router with words kept and no Claude fallback`, async () => {
    const {c, calls, saves, id, write, f} = mount(surface, 'openrouter', 'anthropic/claude-sonnet-5', false, async () => ({
      ok: false, status: 400, json: async () => ({error: {message: 'The selected router refused this request.'}}),
    }));
    const original = c.state().pills[id].text;
    write(); await c.settled();
    assert.deepEqual(calls.map(call => call.url), [providers[0][2]]);
    assert.equal(c.state().pills[id].text, original);
    assert.match(c.state().pills[id].note, /The selected router refused/);
    assert.equal(saves.length + f.state.sends.length, 0);
    await c.destroy();
  });

  test(`${surface} writer Cancel reaches the shared transport and keeps the original words`, async () => {
    const {c, calls, id, write} = mount(surface, 'openrouter', 'anthropic/claude-sonnet-5', false, ({init}) =>
      new Promise((resolve, reject) => init.signal.addEventListener('abort', () => reject(new DOMException('Aborted', 'AbortError')), {once: true})));
    const original = c.state().pills[id].text;
    write(); await settle(10);
    assert.equal(calls.length, 1);
    c.cancelSend(id); await c.settled();
    assert.equal(calls[0].init.signal.aborted, true);
    assert.equal(c.state().pills[id].text, original);
    await c.destroy();
  });
}

test('the settings owner exposes no private writer resolver, keys or choice tables', () => {
  const {ctx} = page();
  for (const key of ['resolveWriterSettings', 'WRITER_KEYS', 'WRITER_MODEL_OPTIONS', 'WRITER_THINKING_OPTIONS', 'WRITER_DEFAULTS'])
    assert.equal(Object.hasOwn(ctx.opcRefineResolver, key), false, key);
});
