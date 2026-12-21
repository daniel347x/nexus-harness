// Revision 2 browser transport contract for Claude subscription Refine caching (/api/note-writer).
// Offline VM checks only; no credentials, host process, or network calls.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { contentText } = require('./pane-fixture.cjs');

const defaults = fs.readFileSync(path.join(__dirname, '../static/refine-defaults.js'), 'utf8');
const source = fs.readFileSync(path.join(__dirname, '../static/refine-core.js'), 'utf8');
const resolver = fs.readFileSync(path.join(__dirname, '../static/refine-settings.js'), 'utf8');
const structure = fs.readFileSync(path.join(__dirname, '../static/structure-pass.js'), 'utf8');
const catalog = JSON.parse(fs.readFileSync(path.join(__dirname, '../../config/models.json'), 'utf8'));

function standalone() {
  const ctx = { TextEncoder, TextDecoder, AbortController, DOMException };
  vm.createContext(ctx);
  vm.runInContext(defaults + '\n' + source + '\n' + resolver + '\n' + structure, ctx);
  ctx.opcModelDescriptors.hydrate({ schema_version: 1, models: catalog });
  const parts = vm.runInContext(
    '({system:REFINE_DEFAULT_SYSTEM_PROMPT,context:REFINE_DEFAULT_CONTEXT_PREAMBLE,transcription:REFINE_DEFAULT_TRANSCRIPTION_PREAMBLE,finalfence:REFINE_DEFAULT_FINAL_FENCE})',
    ctx,
  );
  return { ctx, core: ctx.opcRefineCore, structure: ctx.opcStructure, parts };
}

function historyFixture(count = 2) {
  const turns = Array.from({ length: count }, (_, i) => (i % 2 ? '[ASSISTANT]' : '[USER]') + '\nTurn ' + i + ' 😀');
  let end = 0;
  const historyBoundaries = turns.map((text, i) => ({ id: 'message-' + i, end: end += (i ? 7 : 0) + text.length }));
  return { history: turns.join('\n\n---\n\n'), historyBoundaries };
}

async function postNoteWriter(core, options) {
  let capturedUrl = null;
  let capturedBody = null;
  const result = await core.callOnce({
    provider: 'anthropic',
    model: 'claude-opus-5-5',
    thinking: 'medium',
    apiKey: 'offline-not-a-key',
    ...options,
    fetch: async (url, init) => {
      capturedUrl = url;
      capturedBody = JSON.parse(init.body);
      return {
        ok: true,
        status: 200,
        json: async () => ({
          schemaVersion: 1,
          text: 'cleaned',
          usage: { cache_read_input_tokens: 12000, cache_creation_input_tokens: 400 },
        }),
      };
    },
  });
  return { url: capturedUrl, body: capturedBody, result };
}

test('Claude subscription Refine sends one typed semantic user block list with <=1 cache mark and zero TTL policy', async () => {
  const { core, parts } = standalone();
  const request = core.buildRequest({ parts, transcription: 'raw draft', ...historyFixture(3) });
  const { url, body, result } = await postNoteWriter(core, request);

  assert.equal(url, '/api/note-writer');
  assert.deepEqual(Object.keys(body).sort(), ['effort', 'model', 'outputTokens', 'schemaVersion', 'system', 'user']);
  assert.equal(Object.hasOwn(body, 'userBlocks'), false, 'never send a duplicate sibling userBlocks field');
  assert.equal(Array.isArray(body.user), true, 'structured Refine calls send user as a semantic block array');
  assert.equal(body.user.length, 4, '3 history turns + 1 volatile tail');
  assert.equal(contentText(body.user), request.user, 'concatenation equals the exact flat prompt text');

  for (const block of body.user) {
    const keys = Object.keys(block).sort();
    assert.ok(
      keys.length === 1 && keys[0] === 'text' || keys.length === 2 && keys[0] === 'cache' && keys[1] === 'text',
      'semantic blocks carry only text and optional cache: true: ' + JSON.stringify(block),
    );
    assert.equal(typeof block.text, 'string');
    assert.ok(block.text.length > 0);
    assert.equal(Object.hasOwn(block, 'type'), false, 'browser owns zero Anthropic wire type field');
    assert.equal(Object.hasOwn(block, 'cache_control'), false, 'browser owns zero Claude CLI TTL policy');
  }
  assert.deepEqual(body.user.map(b => b.cache === true), [false, false, true, false]);
  assert.deepEqual(JSON.parse(JSON.stringify(result.cache)), { read: 12000, write: 400 });
});

test('cross-turn history growth keeps prior turn blocks byte-identical and shifts cache: true to the new last turn', async () => {
  const { core, parts } = standalone();
  const call1 = await postNoteWriter(core, core.buildRequest({ parts, transcription: 'draft one', ...historyFixture(2) }));
  const call2 = await postNoteWriter(core, core.buildRequest({ parts, transcription: 'draft two', ...historyFixture(3) }));

  assert.equal(call1.body.user.length, 3);
  assert.equal(call2.body.user.length, 4);
  assert.equal(call2.body.user[0].text, call1.body.user[0].text);
  assert.equal(call2.body.user[1].text, call1.body.user[1].text);
  assert.deepEqual(call1.body.user.map(b => !!b.cache), [false, true, false]);
  assert.deepEqual(call2.body.user.map(b => !!b.cache), [false, false, true, false]);
});

test('stable between blocks (Edit Note, Reply, Structure) move the single cache mark to the stable prefix end', async () => {
  const { core, structure: S, parts } = standalone();
  const hist = historyFixture(2);

  const noteReq = core.buildRequest({
    parts,
    transcription: 'note words',
    ...hist,
    ...core.noteContext({ item: 'Noted item body', after: 'Later turn', kind: 'item' }),
  });
  const noteCall = await postNoteWriter(core, noteReq);
  assert.equal(Array.isArray(noteCall.body.user), true);
  assert.equal(noteCall.body.user.filter(b => b.cache === true).length, 1);
  assert.equal(noteCall.body.user.at(-1).cache, undefined);
  assert.ok(noteCall.body.user.at(-2).cache === true && noteCall.body.user.at(-2).text.includes('Noted item body'));
  assert.equal(contentText(noteCall.body.user), noteReq.user);

  const structReq = S.request({ core, parts, history: hist.history, historyBoundaries: hist.historyBoundaries, draft: 'draft' });
  const structCall = await postNoteWriter(core, structReq);
  assert.equal(Array.isArray(structCall.body.user), true);
  assert.equal(structCall.body.user.filter(b => b.cache === true).length, 1);
  assert.equal(structCall.body.user.at(-1).cache, undefined);
  assert.equal(contentText(structCall.body.user), structReq.user);
});

test('no-history Refine sends one uncached semantic block and plain non-block callers keep a plain string user', async () => {
  const { core, parts } = standalone();
  const noHistReq = core.buildRequest({ parts, transcription: 'standalone dictation', history: '' });
  const noHistCall = await postNoteWriter(core, noHistReq);
  assert.deepEqual(noHistCall.body.user, [{ text: noHistReq.user }]);

  const writerCall = await postNoteWriter(core, {
    system: 'Writer system prompt',
    user: 'Plain string prompt body',
    responseKind: 'writer',
  });
  assert.equal(typeof writerCall.body.user, 'string');
  assert.equal(writerCall.body.user, 'Plain string prompt body');
});
