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
  const open = (submit, cast = null) => f.ctx.opcBoomQuestion.open({ handle, title: 'Fixture program', submit, cast });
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

test('Boom keeps the id for unchanged cast retry and mints a new id for an explicitly changed agent', async () => {
  const f = setup(), calls = [], cast = { entries: [{ model: 'Fixture', level: 'low', agent: 'answer-a' }, { model: 'Fixture', level: 'high', agent: 'answer-b' }] };
  const submit = async (text, id, choices) => { calls.push({ text, id, choices }); throw new Error('inert refusal'); };
  f.open(submit, cast); input(f, 'The same question.');
  f.q('.boom-question-cast-select').value = 'answer-a'; f.q('.boom-question-send').click(); await f.c.settled();
  f.open(submit, cast); f.q('.boom-question-cast-select').value = 'answer-a'; f.q('.boom-question-send').click(); await f.c.settled();
  assert.equal(calls[1].id, calls[0].id); assert.equal(calls[1].choices.answerAgent, 'answer-a');
  f.open(submit, cast); f.q('.boom-question-cast-select').value = 'answer-b'; f.q('.boom-question-send').click(); await f.c.settled();
  assert.notEqual(calls[2].id, calls[1].id); assert.equal(calls[2].choices.answerAgent, 'answer-b');
  assert.equal(calls[2].text, calls[0].text);
});

test('an earlier Boom failure remains reachable after reopening and typing later question words', async () => {
  const f = setup(); let reject;
  f.open(() => new Promise((resolve, fail) => { reject = fail; })); input(f, 'Earlier question.');
  const id = shown(f).id; f.q('.boom-question-send').click(); await settle();
  f.open(async () => true); input(f, 'Later question.'); const later = shown(f).id;
  reject(new Error('bridge refused')); await f.c.settled();
  f.q('.opc-note-retained').children.find(b => b.dataset.pill === id).click();
  assert.equal(f.q('textarea').value, 'Earlier question.');
  assert.equal(f.c.state().pills[later].text, 'Later question.');
});

test('Boom Refine reads only its program context and applies selection and Undo on the same pill without an idle pass', async () => {
  const f = setup({ refineText: 'Clean question.' }), baseFetch = f.ctx.fetch;
  f.ctx.fetch = async (url, init) => {
    if (url === '/api/boom') return { ok: true, json: async () => ({ schemaVersion: 1, entries: [{ handle: f.handle,
      detail: { summary: { status: 'ready', text: 'Only this program context.' } } }] }) };
    return baseFetch(url, init);
  };
  f.open(async () => true); input(f, 'Before.\nRaw question.\nAfter.');
  f.q('textarea').setSelectionRange(8, 21); f.q('.boom-question-refine').click(); await f.c.settled();
  assert.equal(f.q('textarea').value, 'Before.\nClean question.\nAfter.');
  assert.ok(f.ctx.opcBoomQuestion.request().user.includes('Only this program context.'));
  assert.equal(f.ctx.opcBoomQuestion.request().user.includes('The keyboard button'), false);
  assert.equal(f.bodies('structure').length, 0);
  f.q('.boom-question-undo').click(); assert.equal(f.q('textarea').value, 'Before.\nRaw question.\nAfter.');
});

for (const reload of [false, true]) {
  test('Boom no-gesture ' + (reload ? 'reload' : 'reopen') + ' keeps both captured agents and the retained operation id', async () => {
    const storage = new Map(), calls = [];
    const cast = { entries: [{ model: 'Fixture', level: 'low', agent: 'answer-a' }, { model: 'Fixture', level: 'high', agent: 'research-a' }] };
    const submit = async (text, id, choices) => { calls.push({ text, id, choices }); throw new Error('inert refused answer'); };
    let f = setup({ storage }); f.open(submit, cast); input(f, 'Exact failed question.');
    let selects = f.document.body.querySelectorAll('.boom-question-cast-select');
    selects[0].value = 'answer-a'; selects[1].value = 'research-a';
    f.q('.boom-question-send').click(); await f.c.settled();
    if (reload) { await f.c.destroy(); f = setup({ storage }); }
    f.open(submit, cast);
    selects = f.document.body.querySelectorAll('.boom-question-cast-select');
    assert.equal(selects[0].value, 'answer-a'); assert.equal(selects[1].value, 'research-a');
    f.q('.boom-question-send').click(); await f.c.settled();
    assert.equal(calls[1].choices.answerAgent, calls[0].choices.answerAgent);
    assert.equal(calls[1].choices.researchAgent, calls[0].choices.researchAgent);
    assert.deepEqual(Object.keys(calls[1].choices).sort(), ['answerAgent', 'researchAgent']);
    assert.equal(calls[1].id, calls[0].id);
    assert.equal(calls[1].text, calls[0].text);
  });
}

test('selecting a retained Boom pill restores its captured cast without erasing another pill’s later words', async () => {
  let refuse;
  const f = setup(), cast = { entries: [{ model: 'Fixture', level: 'low', agent: 'answer-a' }] };
  f.open(() => new Promise((resolve, reject) => { refuse = reject; }), cast);
  input(f, 'Earlier question.'); const original = shown(f).id;
  f.q('.boom-question-cast-select').value = 'answer-a';
  f.q('.boom-question-send').click(); await settle();
  f.open(async () => true, cast); input(f, 'Later question.'); const later = shown(f).id;
  refuse(new Error('inert refusal')); await f.c.settled();
  f.q('.opc-note-retained').children.find(b => b.dataset.pill === original).click();
  assert.equal(f.q('.boom-question-cast-select').value, 'answer-a');
  assert.equal(f.q('textarea').value, 'Earlier question.');
  assert.equal(f.c.state().pills[later].text, 'Later question.');
});

test('Boom microphone tooltip suffixes ElevenLabs Scribe once from remembered base title, never by word matching', () => {
  const f = setup();
  f.ctx.opcBoomQuestion.open({ handle: '[ap:ELFIX1]', title: 'ElevenLabs setup', submit: async () => true });
  const mic = f.q('.opc-dictation-mic');
  const baseTitle = f.c.recorderLine();
  assert.ok(baseTitle.includes('ElevenLabs'), 'base title itself mentions ElevenLabs');
  assert.equal(mic.title, baseTitle + ' · ElevenLabs Scribe');
  input(f, 'trigger repaint');
  assert.equal(mic.title, baseTitle + ' · ElevenLabs Scribe');
  input(f, 'trigger repaint 2');
  assert.equal(mic.title, baseTitle + ' · ElevenLabs Scribe');
});
