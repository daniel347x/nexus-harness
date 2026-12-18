const test = require('node:test');
const assert = require('node:assert/strict');
const {page} = require('./dictation-scopes-fixture.cjs');
const source = require('./fixtures/reply-brain-dump.cjs');
const {settle} = require('./dictation-scopes-fixture.cjs');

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
    assert.equal(f.q(selector).dataset.refineWarning, 'orange', 'writers share Refine thinking, not the obsolete max preference');
    assert.equal(f.q(selector).disabled, false);
  }
  for (const row of f.q('.opc-note-ras-menu').children.filter(n => n.classList.contains('opc-reply-rab-row')))
    for (const choice of row.children) assert.equal(choice.dataset.refineWarning, 'orange');
  f.ctx.opcRefineSettings = () => ({...settings, thinking: 'medium'});
  f.ctx.localStorage.setItem('refine_note_writer_thinking', 'medium');
  f.ctx.opcReply.refreshDestination();
  assert.equal(f.q('.opc-note-refine').dataset.refineWarning, undefined);
  assert.equal(f.q('.opc-note-save').dataset.refineWarning, undefined);
});

test('Reply completion still discloses the measured cache counts and accounts for the actual provider call once', async () => {
  const f = open(), paid = [], originalFetch = f.ctx.fetch;
  f.ctx.opcRefineTotal = {add: cost => paid.push(cost)};
  f.ctx.fetch = (url, init) => String(url) === '/api/note-writer' && /"outputTokens"/.test(String(init?.body || ''))
    ? Promise.resolve({ok: true, status: 200, json: async () => ({schemaVersion: 1, text: 'Clean billed words.',
      usage: {input_tokens: 100, output_tokens: 20, cache_read_input_tokens: 900, cache_creation_input_tokens: 0}})})
    : originalFetch(url, init);
  input(f, 'raw billed words');
  f.q('.opc-note-refine').click();
  await f.core.settled();
  assert.equal(paid.length, 0, 'a Max subscription call invents no API charge');
  assert.equal(f.q('textarea').value, 'Clean billed words.');
  assert.match(f.q('.opc-note-status').textContent, /Refined the whole/);
  assert.match(f.q('.opc-note-status').textContent, /· cache: read 900 · wrote 0\./);
  assert.doesNotMatch(f.q('.opc-note-status').textContent, /~\$|last: \$/);
  assert.equal(f.state.sends.length, 0);
});

for (const mode of ['short', 'full']) {
  test('Reply ' + mode + ' writer preserves its existing in-flight and completion disclosures without acknowledging Send', async () => {
    let release;
    const f = open({writerText: source.output, beforeWriter: () => new Promise(resolve => {release = resolve;})});
    input(f, source.source);
    f.q(mode === 'short' ? '.opc-note-save' : '.opc-reply-full').click();
    await settle();
    assert.equal(f.state.writers.length, 1);
    assert.match(f.q('.opc-note-status').textContent, new RegExp('^Writing ' + mode + ' blocks'));
    assert.match(f.q('.opc-note-status').textContent, /anthropic · claude-opus-5-5 · medium/);
    assert.equal(f.state.sends.length, 0);
    release(); await f.core.settled();
    assert.match(f.q('.opc-note-status').textContent, new RegExp('^Wrote 2 ' + mode + ' blocks in \\d+ s'));
    assert.equal(f.state.sends.length, 0);
    assert.ok(Object.values(f.core.state().pills).some(p => p.role === 'instruction' && p.text === source.source));
  });
}

test('Reply keeps the retained action descriptions on its current core controls', () => {
  const f = open();
  assert.match(f.q('.opc-note-refine').title, /instruction you will give the block writer/);
  assert.match(f.q('.opc-note-after').title, /after the last break line \(---, \.\.\. or …\) or the selection/);
  assert.match(f.q('.opc-note-ras').title, /Refine and Blocks in one tap/);
  assert.match(f.q('.opc-note-save').title, /SHORT summary blocks/);
  assert.match(f.q('.opc-reply-full').title, /FULL summary blocks/);
});

test('Reply Undo and Redo remain correctly labelled swaps of the one core text, not another words owner', async () => {
  const f = open({refineText: 'Clean words.'});
  input(f, 'raw words'); f.q('.opc-note-refine').click(); await f.core.settled();
  f.q('.opc-note-undo').click();
  assert.equal(f.q('textarea').value, 'raw words');
  assert.equal(f.q('.opc-note-undo').textContent, 'Redo');
  f.q('.opc-note-undo').click();
  assert.equal(f.q('textarea').value, 'Clean words.');
  assert.equal(f.q('.opc-note-undo').textContent, 'Undo');
});

test('Reply direct Delete follows only its shown pill and stays disabled while that pill is Sending', async () => {
  let release;
  const f = open({writerText: source.output, beforeSend: () => new Promise(resolve => {release = resolve;})});
  input(f, source.source); f.q('.opc-reply-full').click(); await f.core.settled();
  for (const row of f.q('.opc-note-picker-list').children) row.querySelector('input').checked = true;
  f.q('.opc-note-picker-ok').click(); f.q('.opc-note-save').click(); await settle();
  const sent = Object.values(f.core.state().pills).find(p => p.phase === 'sending');
  f.ctx.opcReply.open({star: {key}}); f.core.tapPill(sent.id);
  try {
    assert.equal(f.q('.opc-reply-delete').disabled, true);
    assert.ok(f.core.delete(sent.id).refused);
  } finally {
    release({acknowledged: false, reason: 'Declared inert refusal'}); await f.core.settled();
  }
  assert.equal(f.q('.opc-reply-delete').disabled, false);
  assert.equal(f.core.state().pills[sent.id].text, sent.text);
});

test('Reply keeps each current pill selection when ordinary pill taps move the one textarea', () => {
  const f = open(), box = input(f, 'First current pill words.'), first = f.core.state().shown['reply:' + key];
  box.focus(); box.setSelectionRange(2, 7);
  f.core.plus('reply:' + key);
  const second = f.core.state().shown['reply:' + key];
  input(f, 'Second current pill words.'); box.setSelectionRange(1, 5);
  f.core.tapPill(first);
  assert.equal(box.value, 'First current pill words.');
  assert.equal(box.selectionStart, 2);
  assert.equal(box.selectionEnd, 7);
  f.core.tapPill(second);
  assert.equal(box.value, 'Second current pill words.');
  assert.equal(box.selectionStart, 1);
  assert.equal(box.selectionEnd, 5);
});

test('Reply a selected Refine completed on a background pill is selected when that pill is shown again', async () => {
  let release;
  const f = open({refineText: 'CHOSEN', beforeRefine: () => new Promise(resolve => {release = resolve;})});
  const box = input(f, 'Before SELECTED after.'), first = f.core.state().shown['reply:' + key], start = 7;
  box.focus(); box.setSelectionRange(start, start + 8);
  f.q('.opc-note-refine').click(); await settle();
  f.core.plus('reply:' + key); input(f, 'Later pill words stay in front.');
  release(); await f.core.settled();
  assert.equal(box.value, 'Later pill words stay in front.');
  f.core.tapPill(first);
  assert.equal(box.value, 'Before CHOSEN after.');
  assert.equal(box.selectionStart, start);
  assert.equal(box.selectionEnd, start + 6);
  assert.equal(f.state.sends.length, 0);
});
