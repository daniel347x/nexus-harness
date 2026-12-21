'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const {phone} = require('./composer-phone-feedback-fixture.cjs');
const {page, settle} = require('./dictation-scopes-fixture.cjs');

test('actual phone RA&S refines a second pill while the page slot is occupied, with no second id or POST until the first ACK', async () => {
  const f = phone({holdSend: true, providerText: 'The second exact refined words.'});
  f.type('The first exact words.');
  const first = f.ctx.phone.send();
  await f.until(() => f.sends.length === 1);
  const firstId = f.sends[0].messageUuid, secondPill = f.c.state().shown.main;
  f.c.type(secondPill, 'The second raw words.');
  const second = f.ctx.phone.refineSend('whole');
  await f.until(() => f.providers.length === 1 &&
    f.c.state().pills[secondPill]?.work[0]?.kind === 'send');
  const pending = f.c.state().pills[secondPill];
  assert.equal(pending.phase, 'waiting');
  assert.equal(pending.text, 'The second exact refined words.');
  assert.equal(pending.sendId, null);
  assert.equal(pending.to.manager.executionId, f.target.executionId);
  assert.equal(pending.to.target, 'role:primary');
  assert.equal(f.sends.length, 1);
  const laterPill = f.c.state().shown.main;
  f.c.type(laterPill, 'Independent later words. ');
  f.releaseSend();
  await first; await second; await f.c.settled();
  assert.equal(f.sends.length, 2);
  assert.equal(f.sends[0].original, 'The first exact words.');
  assert.equal(f.sends[1].original, 'The second exact refined words.');
  assert.notEqual(f.sends[1].messageUuid, firstId);
  assert.equal(f.sends[1].target, 'role:primary');
  assert.equal(f.sends[1].submitted, 'The second exact refined words.');
  assert.equal(f.c.state().pills[secondPill], undefined);
  assert.equal(f.c.state().pills[laterPill].text, 'Independent later words. ');
  await f.c.destroy();
});

test('actual phone refusal and explicit real-pill retry keep the captured words, destination and id without clearing the fresh pill', async () => {
  const f = phone({refuse: true}), words = 'The refused exact words.\n ';
  f.type(words);
  await f.ctx.phone.send(); await f.c.settled();
  const failed = f.c.state().pills[f.id], first = f.sends[0];
  assert.equal(failed.phase, 'failed');
  assert.equal(failed.sendId, first.messageUuid);
  assert.equal(failed.text, words);
  const fresh = f.c.state().shown.main;
  f.c.type(fresh, 'Independent fresh words. ');
  f.ctx.phone.state.target = {...f.target, executionId: 'a different newly selected Manager'};
  f.c.tapPill(f.id);
  await f.ctx.phone.send(); await f.c.settled();
  assert.equal(f.sends.length, 2);
  assert.equal(f.sends[1].messageUuid, first.messageUuid);
  assert.equal(f.sends[1].target, first.target);
  assert.equal(f.sends[1].original, words);
  assert.equal(f.c.state().pills[f.id].phase, 'failed');
  assert.equal(f.c.state().pills[fresh].text, 'Independent fresh words. ');
  assert.equal(f.el('m-status').dataset.error, 'true');
  await f.c.destroy();
});

test('the older Manager Reply waits for actual planned blocks before sending, never a premature empty delivery', async () => {
  let release;
  const held = new Promise(resolve => { release = resolve; });
  const words = 'My words for the current Manager.';
  const f = page({beforePlan: () => held,
    planText: JSON.stringify({blocks: [{id: 'b1', kind: 'related', heading: 'Topic', summary: 'Old decisions summarized.', ranges: [[1, 1]], glue: []}], omit: [], feedback: null})}),
    key = 'item:claude:fixture@adjacent-planner';
  f.ctx.opcReply.open({star: {key}, text: 'An earlier settled turn.'});
  f.q('textarea').value = words; f.q('textarea').fire('input');
  const c = f.ctx.opcComposer.get();
  const id = c.state().shown['reply:' + key];
  c.dispatch({type: 'planTrigger', pill: id});
  await settle();
  assert.equal(f.state.plans.length, 1);
  assert.equal(c.state().pills[id].work.some(j => j.kind === 'plan'), true);
  assert.equal(f.state.sends.length, 0);
  release(); await c.settled();
  assert.equal(c.state().pills[id].work.length, 0);
  assert.equal(c.state().pills[id].meta.plan.blocks[0].danText, words);
  assert.equal(f.state.sends.length, 0);
  await c.destroy();
});

test('a stopped phone RA&S names the full reason on the captured pill and a second attempt explicitly selects its kept words', async () => {
  const f = phone({refuseProvider: true});
  f.type('Fail me');
  await f.ctx.phone.refineSend('whole'); await f.c.settled();
  assert.equal(f.c.state().pills[f.id].text, 'Fail me');
  assert.equal(f.c.state().pills[f.id].undo, null);
  assert.notEqual(f.c.state().shown.main, f.id);
  assert.equal(f.c.state().pills[f.c.state().shown.main].text, '');
  assert.equal(f.el('m-status').textContent, 'Refine failed: Inert provider refusal · words kept. · Nothing sent.');
  f.c.tapPill(f.id);
  await f.ctx.phone.refineSend('whole'); await f.c.settled();
  assert.equal(f.providers.length, 2); assert.equal(f.sends.length, 0);
  assert.equal(f.c.state().pills[f.id].text, 'Fail me');
  assert.equal(f.el('m-status').textContent, 'Refine failed: Inert provider refusal · words kept. · Nothing sent.');
  await f.c.destroy();
});
