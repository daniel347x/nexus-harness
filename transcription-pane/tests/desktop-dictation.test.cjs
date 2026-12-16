// The additive desktop forDraft seam, through the real Refine and draft owners with inert provider output.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { pane } = require('./pane-fixture.cjs');
const read = name => fs.readFileSync(path.join(__dirname, '../static', name), 'utf8');
const answer = text => ({ ok: true, status: 200, json: async () => ({ schemaVersion: 1, text }) });
function fixture({ output = 'Clean words.', hold = false } = {}) {
  let release;
  const f = pane({ coreHook: ctx => vm.runInContext(read('dictation-flow.js'), ctx),
    responseHook: async () => { if (hold) await new Promise(done => { release = done; }); return answer(output); } });
  f.storage.set('pane_claude_no_context_v1', 'true');  // the explicit no-context choice: these cases exercise the draft seam alone
  f.run = code => vm.runInContext(code, f.ctx);
  vm.runInContext(read('edit-records.js') + '\n' + read('drafts.js'), f.ctx);
  f.box.style.setProperty = () => {};
  f.run("drafts = opcDrafts.create({prefix:'pane_drafts_v1',page:state.pageEpoch}); shownDraft = drafts.load('').id;");
  f.type = text => { f.box.value = text; f.api.draftChanged(); };
  f.id = () => f.run('drafts.activeId()');
  f.draft = id => f.run(`drafts.get(${JSON.stringify(id)})`);
  f.provider = () => f.requests.find(([url]) => url === '/api/note-writer' || url.startsWith('https://'))?.[1];
  f.release = () => release?.();
  return f;
}
const until = async check => {
  for (let i = 0; i < 200; i++) { if (check()) return; await new Promise(setImmediate); }
  throw new Error('The inert provider was not reached.');
};

test('desktop: omitting forDraft is byte-identical to an explicit null argument for ordinary typed or Wispr input', async () => {
  const a = fixture(), b = fixture();
  for (const f of [a, b]) { f.type('Wispr and typed words, unchanged request.'); f.box.setSelectionRange(0, 0); }
  assert.equal(await a.api.refine(), 'applied');
  assert.equal(await b.api.refine(undefined, undefined, undefined, null), 'applied');
  assert.deepEqual(a.provider(), b.provider());
  assert.doesNotMatch(JSON.stringify(a.provider()), /DOUBTED WORDS/);
});

test('desktop: the captured draft region refines off screen without changing the later draft', async () => {
  const f = fixture(), full = 'Earlier clean words.\n\nraw dictated words', id = f.id(), start = full.indexOf('raw');
  f.type(full); f.run('switchDraft(null)'); f.type('A separate normal message.');
  const other = f.id();
  assert.equal(await f.api.refine(undefined, undefined, undefined, { id, value: full, start, end: full.length }), 'applied');
  assert.equal(f.draft(id).text, 'Earlier clean words.\n\nClean words.');
  assert.equal(f.box.value, 'A separate normal message.');
  assert.equal(f.id(), other);
  assert.match(JSON.stringify(f.provider()), /draft-before/);
});

test('desktop: only a dictated region carries Scribe doubt and removes its echoed markers', async () => {
  const f = fixture({ output: 'Use DeepSeek, please. ⟦No marks⟧' }), raw = 'Use Deep Sick, please.';
  f.type(raw);
  assert.equal(await f.api.refine(undefined, undefined, undefined, {
    id: f.id(), value: raw, start: 0, end: raw.length, doubted: [{ start: 4, end: 13, text: 'Deep Sick' }],
  }), 'applied');
  assert.match(JSON.stringify(f.provider()), /WORDS THE SPEECH RECOGNISER DOUBTED/);
  assert.equal(f.box.value, 'Use DeepSeek, please. No marks');
});

test('desktop: an edited dictated region uses the existing park path and retains both full versions', async () => {
  const f = fixture({ hold: true }), raw = 'raw chunk', id = f.id();
  f.type(raw);
  const pending = f.api.refine(undefined, undefined, undefined, { id, value: raw, start: 0, end: raw.length });
  await until(() => f.provider());
  f.type('Later words replace the chunk deliberately.'); f.release();
  assert.equal(await pending, 'discarded');
  assert.equal(f.draft(id).text, 'Later words replace the chunk deliberately.');
  assert.equal(f.draft(id).alt.text, 'Clean words.');
});
