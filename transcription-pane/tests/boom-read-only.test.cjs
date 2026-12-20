'use strict';
// T18: the retained read model, its exact wire modes and late saved-answer ordering. Actual DOM is in boom-view.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const file = path.join(__dirname, '../static/boom.js');
const source = fs.readFileSync(file, 'utf8');
const load = () => { const win = {console}; win.globalThis = win; vm.createContext(win); vm.runInContext(source, win); return win.opcBoom; };
const copy = value => JSON.parse(JSON.stringify(value));

test('the model has only read methods and no command, operation or cast state', () => {
  const m = load().createModel({transport: async () => ({status: 503})});
  for (const method of ['command', 'pollOperation', 'cast', 'loadCast']) assert.equal(m[method], undefined, method);
  for (const state of ['operations', 'choiceVersion']) assert.equal(m.state[state], undefined, state);
  for (const text of ['opcBoomQuestion', 'operationId', 'rebuild-program', 'ask-question', 'Run a new standing account'])
    assert.equal(source.includes(text), false, text);
});

test('list, All, program refresh, saved questions and exact answer use only the four read modes', async () => {
  const bodies = [], m = load().createModel({transport: async body => {
    bodies.push(copy(body));
    return {status: 200, data: {schemaVersion: 1, status: 'ok', entries: [], questions: [], record: {answer: 'Saved.'}}};
  }});
  await m.loadList(); await m.setAll(true); await m.select('[ap:ABC123]', {refresh: true});
  await m.loadQuestions('[ap:ABC123]'); await m.chooseAnswer('[ap:ABC123]', 'record-old');
  assert.deepEqual(bodies, [
    {schemaVersion: 1, mode: 'list', since: '48h', all: false, refresh: false},
    {schemaVersion: 1, mode: 'list', since: '48h', all: true, refresh: false},
    {schemaVersion: 1, mode: 'program', handle: '[ap:ABC123]', refresh: true},
    {schemaVersion: 1, mode: 'questions', handle: '[ap:ABC123]'},
    {schemaVersion: 1, mode: 'answer', handle: '[ap:ABC123]', run: 'record-old'},
  ]);
});

test('a late saved answer cannot change the selected program or a newer question choice', async () => {
  const pending = [], m = load().createModel({transport: body => new Promise(resolve => pending.push({body, resolve}))});
  const old = m.chooseAnswer('[ap:ABC123]', 'old'), newer = m.chooseAnswer('[ap:ABC123]', 'new');
  const selected = m.select('[ap:OTHER1]');
  pending[1].resolve({status: 200, data: {schemaVersion: 1, status: 'ok', record: {answer: 'New.'}}}); await newer;
  pending[0].resolve({status: 200, data: {schemaVersion: 1, status: 'ok', record: {answer: 'Old.'}}}); await old;
  pending[2].resolve({status: 200, data: {schemaVersion: 1, status: 'ok', entries: []}}); await selected;
  assert.equal(m.state.selected, '[ap:OTHER1]'); assert.equal(m.choice('[ap:ABC123]'), 'new');
  assert.equal(m.answer('[ap:ABC123]', 'old').payload.record.answer, 'Old.');
  assert.equal(m.answer('[ap:ABC123]', 'new').payload.record.answer, 'New.');
});

test('all three actual pages load Boom without the deleted question assets', () => {
  for (const page of ['index.html', 'm.html', 'glimpse.html']) {
    const text = fs.readFileSync(path.join(__dirname, '../static', page), 'utf8');
    assert.match(text, page === 'glimpse.html' ? /src="\/boom\.js"/ : /glimpse\.html/, page);
    assert.doesNotMatch(text, /boom-question\.(js|css)/, page);
  }
  for (const removed of ['../static/boom-question.js', '../static/boom-question.css', 'boom-questions.html', 'composer-boom.test.cjs'])
    assert.equal(fs.existsSync(path.join(__dirname, removed)), false, removed);
  assert.equal(fs.existsSync(path.join(__dirname, 'composer-boom-choice.test.cjs')), true);
});
