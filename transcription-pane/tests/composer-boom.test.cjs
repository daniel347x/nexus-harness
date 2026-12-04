const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { page, settle } = require('./dictation-scopes-fixture.cjs');
const input = (f, text) => { const box = f.q('textarea'); box.value = text; box.fire('input'); };
function setup(options = {}) {
  const f = page(options);
  vm.runInContext(fs.readFileSync(path.join(__dirname, '../static/boom-question.js'), 'utf8'), f.ctx);
  const c = f.ctx.opcComposer.get(), handle = '[ap:BOOMFIX]';
  const open = submit => f.ctx.opcBoomQuestion.open({ handle, title: 'Fixture program', submit });
  return { ...f, c, handle, open };
}
const shown = f => f.c.state().pills[f.c.state().shown['boom:' + f.handle]];

test('Boom Answer captures program and cast into the core Send, and only the existing bridge acknowledges it', async () => {
  let acknowledge;
  const f = setup(), calls = [];
  f.ctx.opcBoomQuestion.open({ handle: f.handle, submit: (text, id, cast) => {
    calls.push({ text, id, cast }); return new Promise(resolve => { acknowledge = resolve; });
  }, cast: { entries: [{ model: 'Fixture', level: 'low', agent: 'answer-agent' }] } });
  input(f, 'Ask this exact question.');
  f.q('.boom-question-cast-select').value = 'answer-agent';
  const id = shown(f).id; f.q('.boom-question-send').click();
  assert.equal(f.ctx.opcBoomQuestion.isOpen(), false);
  await settle(); assert.equal(calls.length, 1);
  assert.equal(calls[0].cast.answerAgent, 'answer-agent');
  assert.equal(calls[0].text, 'Ask this exact question.');
  assert.equal(calls[0].id, f.c.state().pills[id].sendId);
  assert.equal(f.state.sends.length, 0, 'no Manager Send');
  acknowledge({ ok: true }); await f.c.settled();
  assert.equal(f.c.state().pills[id], undefined);
  assert.equal([...Array(f.ctx.localStorage.length)].map((_, i) => f.ctx.localStorage.key(i)).some(k => k.startsWith('pane_boom_question_v1:')), false);
});

test('failed Boom Answer keeps words and retained cast/id; explicit retry never follows later choices', async () => {
  const f = setup(), calls = [];
  f.open(async (text, id, cast) => { calls.push({ text, id, cast }); throw new Error('bridge reply lost'); });
  input(f, 'Keep the question.'); const id = shown(f).id;
  f.q('.boom-question-send').click(); await f.c.settled();
  assert.equal(f.c.state().pills[id].phase, 'failed');
  f.open(async (text, id, cast) => { calls.push({ text, id, cast }); return true; });
  assert.equal(f.q('textarea').value, 'Keep the question.');
  f.q('.boom-question-send').click(); await f.c.settled();
  assert.equal(calls[1].id, calls[0].id);
  assert.deepEqual(calls[1].cast, calls[0].cast);
  assert.equal(f.c.state().pills[id], undefined);
});

test('Boom Close and reload keep the new snapshot words, start nothing, and leave old buffers untouched', async () => {
  const storage = new Map([['pane_boom_question_v1:old', 'old buffer']]), first = setup({ storage });
  first.open(async () => { throw new Error('should not send'); });
  input(first, 'Unsent program question.'); const id = shown(first).id;
  first.ctx.opcBoomQuestion.close(); await first.c.destroy();
  const next = setup({ storage }), calls = [];
  next.open(async (...args) => { calls.push(args); return true; });
  assert.equal(next.q('textarea').value, 'Unsent program question.');
  assert.equal(shown(next).id, id); assert.equal(calls.length, 0);
  assert.equal(next.ctx.localStorage.getItem('pane_boom_question_v1:old'), 'old buffer');
});

test('the one page Send slot holds a Boom answer behind a note without staging either text in main', async () => {
  const f = setup(), calls = []; let finishNote;
  f.ctx.opcNoteEditor.open({ key: 'slot-note', text: 'Note first.', save: () => new Promise(resolve => { finishNote = resolve; }) });
  f.q('.opc-note-save').click(); await settle();
  f.open(async text => { calls.push(text); return true; }); input(f, 'Boom second.');
  const id = shown(f).id; f.q('.boom-question-send').click(); await settle();
  assert.equal(f.c.state().pills[id].phase, 'waiting'); assert.equal(calls.length, 0);
  finishNote(true); await f.c.settled();
  assert.deepEqual(calls, ['Boom second.']); assert.equal(f.c.state().pills[f.c.state().shown.main].text, '');
});
