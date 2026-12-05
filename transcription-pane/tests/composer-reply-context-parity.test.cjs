const test = require('node:test');
const assert = require('node:assert/strict');
const {page} = require('./dictation-scopes-fixture.cjs');
const {streamResponse, messageEvents} = require('./pane-fixture.cjs');

const key = 'item:claude:sess1@reply-context-parity';
function open(options = {}) {
  const f = page(options);
  f.ctx.opcReply.open({star: {key, ref: 'r.context'}, who: 'assistant', text: 'The source turn.'});
  return {...f, core: f.ctx.opcComposer.get()};
}
function input(f, text) { const box = f.q('textarea'); box.value = text; box.fire('input'); return box; }

test('Reply After-break keeps the exact unrefined prefix in both the captured request and the actual provider body', async () => {
  const f = open({refineText: 'Clean tail.'});
  input(f, 'Keep the first paragraph.\n\n---\n\nraw tail');
  f.q('.opc-note-after').click();
  await f.core.settled();
  const request = f.ctx.opcReply.request(), body = f.bodies('refine')[0].text;
  assert.equal(request.transcription, 'raw tail');
  assert.equal(request.draftBefore, 'Keep the first paragraph.\n\n---\n\n');
  assert.equal(request.draftAfter, '');
  assert.ok(body.includes('<draft-before>\nKeep the first paragraph.\n\n---\n\n\n</draft-before>'));
  assert.equal(f.q('textarea').value, 'Keep the first paragraph.\n\n---\n\nClean tail.');
  assert.equal(f.state.sends.length, 0);
});

test('Reply selected passage retains exact surrounding text and applies only that passage with the whole original as Undo', async () => {
  const f = open({refineText: 'CHOSEN'});
  const original = 'Before SELECTED after\n\n---\n\nTail words.';
  const box = input(f, original), start = original.indexOf('SELECTED');
  box.focus(); box.setSelectionRange(start, start + 8);
  f.q('.opc-note-refine').click();
  await f.core.settled();
  const request = f.ctx.opcReply.request();
  assert.equal(request.transcription, 'SELECTED');
  assert.equal(request.draftBefore, 'Before ');
  assert.equal(request.draftAfter, ' after\n\n---\n\nTail words.');
  assert.equal(box.value, original.replace('SELECTED', 'CHOSEN'));
  assert.equal(f.core.state().pills[f.core.state().shown['reply:' + key]].undo, original);
  assert.equal(f.state.sends.length, 0);
});

test('Reply keeps the existing pre-click thinking disclosures on Refine writers and all RA&B choices without disabling work', () => {
  const f = open(), settings = f.ctx.opcRefineSettings();
  f.ctx.opcRefineSettings = () => ({...settings, thinking: 'xhigh'});
  f.ctx.localStorage.setItem('refine_note_writer_thinking', 'max');
  f.ctx.opcReply.refreshDestination();
  assert.equal(f.q('.opc-note-refine').dataset.refineWarning, 'orange');
  assert.equal(f.q('.opc-note-after').dataset.refineWarning, 'orange');
  for (const selector of ['.opc-note-save', '.opc-reply-full', '.opc-note-ras']) {
    assert.equal(f.q(selector).dataset.refineWarning, 'red');
    assert.equal(f.q(selector).disabled, false);
  }
  for (const row of f.q('.opc-note-ras-menu').children.filter(n => n.classList.contains('opc-reply-rab-row')))
    for (const choice of row.children) assert.equal(choice.dataset.refineWarning, 'red');
  f.ctx.opcRefineSettings = () => ({...settings, thinking: 'medium'});
  f.ctx.localStorage.setItem('refine_note_writer_thinking', 'medium');
  f.ctx.opcReply.refreshDestination();
  assert.equal(f.q('.opc-note-refine').dataset.refineWarning, undefined);
  assert.equal(f.q('.opc-note-save').dataset.refineWarning, undefined);
});

test('Reply completion still discloses the billed cost and cache counts and accounts for the actual provider call once', async () => {
  const f = open(), paid = [], originalFetch = f.ctx.fetch;
  f.ctx.opcRefineTotal = {add: cost => paid.push(cost)};
  f.ctx.fetch = (url, init) => /anthropic\.com/.test(String(url))
    ? Promise.resolve(streamResponse(messageEvents({
      stop_reason: 'end_turn', content: [{type: 'text', text: 'Clean billed words.'}],
      usage: {input_tokens: 100, output_tokens: 20, cache_read_input_tokens: 900, cache_creation_input_tokens: 0},
    })))
    : originalFetch(url, init);
  input(f, 'raw billed words');
  f.q('.opc-note-refine').click();
  await f.core.settled();
  assert.equal(paid.length, 1);
  assert.ok(paid[0] > 0);
  assert.equal(f.q('textarea').value, 'Clean billed words.');
  assert.match(f.q('.opc-note-status').textContent, /Refined the whole/);
  assert.match(f.q('.opc-note-status').textContent, /~\$\d+\.\d+ · cache: read 900 · wrote 0\./);
  assert.equal(f.state.sends.length, 0);
});
