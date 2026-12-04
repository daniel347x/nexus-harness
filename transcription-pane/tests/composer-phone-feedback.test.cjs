'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const {phone} = require('./composer-phone-feedback-fixture.cjs');
const {page} = require('./dictation-scopes-fixture.cjs');

test('empty After-break RA&S makes no provider call or Send and keeps the exact pill', async () => {
  const f = phone(); f.type('Above.\n\n---\n\n');
  const action = f.ctx.phone.refineSend('break');
  // Observe admission without waiting for a mistakenly admitted held operation.
  await f.until(() => f.providers.length || !f.c.state().pills[f.id].work.length);
  assert.equal(f.providers.length, 0);
  await action; await f.c.settled();
  assert.equal(f.sends.length, 0);
  assert.equal(f.c.state().pills[f.id].text, 'Above.\n\n---\n\n');
  assert.equal(f.c.state().shown.main, f.id);
});

test('explicit zero-edit Structure reports nothing to change without another job or Undo', async () => {
  const f = phone({providerText: '[]'}); f.type('Unchanged words.');
  f.c.dispatch({type: 'structure', pill: f.id}); await f.c.settled();
  assert.equal(f.el('m-status').textContent, '🧱 Structure pass: nothing to change.');
  assert.equal(f.el('m-status').dataset.error, 'false');
  assert.equal(f.providers.length, 1); assert.equal(f.sends.length, 0);
  assert.equal(f.c.state().pills[f.id].text, 'Unchanged words.');
  assert.equal(f.c.state().pills[f.id].undo, null);
});

test('user Cancel of Refine and RA&S is neutral, while an actual provider failure stays red', async () => {
  for (const send of [false, true]) {
    const f = phone({holdProvider: true}); f.type('Kept raw words.');
    const action = send ? f.ctx.phone.refineSend('whole') : f.ctx.phone.refine();
    await f.until(() => f.providers.length); await f.ctx.phone.refine();
    f.releaseProvider(); await action; await f.c.settled();
    assert.equal(f.el('m-status').textContent, 'Refine cancelled; words kept. Nothing sent.');
    assert.equal(f.el('m-status').dataset.error, 'false');
    assert.equal(f.c.state().pills[f.id].text, 'Kept raw words.'); assert.equal(f.sends.length, 0);
  }
  const f = phone({refuseProvider: true}); f.type('Refusal keeps these words.');
  await f.ctx.phone.refine(); await f.c.settled();
  assert.equal(f.el('m-status').dataset.error, 'true');
  assert.match(f.el('m-status').textContent, /Inert provider refusal/);
  assert.equal(f.providers.length, 1);
  assert.equal(f.c.state().pills[f.id].text, 'Refusal keeps these words.');
});

test('snapshot failure shows the existing inline diagnostics panel and clears it on recovery', () => {
  const f = phone(), write = f.ctx.localStorage.setItem;
  f.ctx.localStorage.setItem = (key, value) => { if (key === 'pane_composer_v1') throw new Error('Inert quota'); return write(key, value); };
  f.type('Words stay usable.');
  assert.equal(f.el('m-composer-problem').hidden, false);
  assert.match(f.el('m-composer-problem').querySelector('.m-problem-text').textContent, /Inert quota/);
  assert.equal(f.c.state().owner, true);
  f.c.plus('main');
  assert.equal(f.el('m-composer-problem').hidden, false, 'the page-wide snapshot failure follows no old pill owner');
  f.ctx.localStorage.setItem = write;
  f.c.type(f.c.state().shown.main, 'New words after recovery.');
  assert.equal(f.el('m-composer-problem').hidden, true);
  assert.equal(f.c.storageError(), null);
});

test('snapshot failure records the exact failed key and error in the existing phone diagnostics state', () => {
  const f = phone();
  f.ctx.localStorage.setItem = () => { throw new Error('Inert failed snapshot'); };
  f.type('Not diagnostic content.');
  assert.equal(f.ctx.phone.state.lastStorageFailure?.key, 'pane_composer_v1');
  assert.equal(f.ctx.phone.state.lastStorageFailure?.error, 'Inert failed snapshot');
  assert.ok(f.ctx.phone.state.lastStorageFailure?.at);
  assert.equal(JSON.stringify(f.ctx.phone.state.lastStorageFailure).includes('Not diagnostic content.'), false);
});

test('max-thinking reminder survives completion, Sending and refusal in the actual current notice', async () => {
  const f = phone({holdProvider: true, holdSend: true, refuse: true});
  f.ctx.localStorage.setItem('refine_think_level', 'max');
  f.type('Words for a costly Refine.');
  const action = f.ctx.phone.refineSend('whole');
  await f.until(() => f.providers.length); f.releaseProvider();
  await f.until(() => f.sends.length);
  assert.equal(f.el('m-status').querySelector('.m-think-warn')?.textContent, 'Reminder: you are currently set to max');
  assert.match(f.el('m-status').textContent, /^Sending\./);
  f.releaseSend(); await action; await f.c.settled();
  assert.equal(f.el('m-status').querySelector('.m-think-warn')?.textContent, 'Reminder: you are currently set to max');
  assert.equal(f.el('m-status').dataset.error, 'true');
  assert.match(f.el('m-status').textContent, /Inert host refusal/);
});

test('refused Reply identifies its exact kept pill without losing words or its retained id', async () => {
  const f = page({beforeSend: async () => ({acknowledged: false, reason: 'Inert Reply refusal'})});
  const key = 'item:claude:fixture@failed-reply';
  f.ctx.opcReply.open({star: {key}, text: 'Earlier turn.'});
  const c = f.ctx.opcComposer.get();
  f.q('.opc-note-save').click(); await c.settled();
  f.q('textarea').value = 'The kept answer.'; f.q('textarea').fire('input');
  f.q('.opc-note-save').click(); await c.settled();
  const kept = Object.values(c.state().pills).find(p => p.box === 'reply:' + key && p.phase === 'failed');
  assert.ok(kept?.sendId); assert.match(kept.text, /The kept answer\./);
  f.ctx.opcReply.open({star: {key}});
  assert.match(f.q('.opc-structure-text').textContent, new RegExp('Kept in the ' + kept.color + ' pill'));
  assert.match(f.q('.opc-structure-text').textContent, /Inert Reply refusal/);
});

test('existing core trace names only captured destination identity through ACK, never words or secrets', async () => {
  const f = phone(); f.type('Private unsent words.');
  f.ctx.phone.state.target = {...f.target, apiKey: 'Never log this credential', title: 'Private title words'};
  await f.ctx.phone.send(); await f.c.settled();
  const rows = f.c.diagnostics(), send = rows.find(r => r.event === 'send'), ack = rows.findLast(r => r.event === 'jobDone');
  assert.equal(send.destination?.executionId, f.target.executionId);
  assert.equal(ack.destination?.executionId, f.target.executionId);
  assert.equal(f.sends.length, 1);
  assert.equal(f.c.state().pills[f.id], undefined, 'the exact acknowledgement, not a fake completion, removed this pill');
  const trace = JSON.stringify(rows);
  for (const forbidden of ['Private unsent words.', 'Never log this credential', 'Private title words']) assert.equal(trace.includes(forbidden), false);
});
