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
  assert.equal(pending.to.executionId, f.target.executionId);
  assert.equal(f.sends.length, 1);
  const laterPill = f.c.state().shown.main;
  f.c.type(laterPill, 'Independent later words. ');
  f.releaseSend();
  await first; await second; await f.c.settled();
  assert.equal(f.sends.length, 2);
  assert.equal(f.sends[0].original, 'The first exact words.');
  assert.equal(f.sends[1].original, 'The second exact refined words.');
  assert.notEqual(f.sends[1].messageUuid, firstId);
  assert.equal(f.sends[1].executionId, f.target.executionId);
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
  assert.equal(f.sends[1].executionId, first.executionId);
  assert.equal(f.sends[1].original, words);
  assert.equal(f.c.state().pills[f.id].phase, 'failed');
  assert.equal(f.c.state().pills[fresh].text, 'Independent fresh words. ');
  assert.equal(f.el('m-status').dataset.error, 'true');
  await f.c.destroy();
});

test('the older Manager page waits for actual written Reply words, not the empty fresh pill created while the writer runs', async () => {
  let release;
  const held = new Promise(resolve => { release = resolve; });
  const words = 'My words for the current Manager.';
  const f = page({beforeWriter: () => held,
    writerText: '<<<NOTE-BLOCK>>>\n### Topic\nOld decisions summarized.\n<<<REPLY-DRAFT>>>\n' + words}),
    key = 'item:claude:fixture@adjacent-writer';
  f.ctx.opcReply.open({star: {key}, text: 'An earlier settled turn.'});
  f.q('textarea').value = words; f.q('textarea').fire('input');
  const c = f.ctx.opcComposer.get();
  const blocks = () => Object.values(c.state().pills).filter(p => p.box === f.ctx.opcReply.reply(key).box && p.role !== 'instruction');
  const ready = () => blocks().some(p => p.text.trim()) && !f.ctx.opcReply.writing(key);
  f.q('.opc-note-save').click();
  await settle();
  assert.equal(f.state.writers.length, 1);
  assert.equal(f.ctx.opcReply.writing(key), true);
  assert.equal(ready(), false);
  release(); await c.settled();
  assert.equal(ready(), true, JSON.stringify({pills: c.state().pills, notices: f.state.notices}));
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

test('phone delivery adopts an accepted reconnected Manager identity without a second reconnect, while still rejecting unaccepted server drift', async () => {
  const f = phone();
  const sleeping = {...f.target, lifecycle: 'sleeping', capabilities: {nativeInput: false, controls: false, reconnect: true}};
  const reconnected = {...f.target, generation: 2, targetRef: 'reconnected-target', lifecycle: 'live',
    capabilities: {send: true, nativeInput: true, controls: true, reconnect: true}};
  let reconnectCalls = 0;
  const baseFetch = f.ctx.fetch;
  f.ctx.fetch = async (url, options = {}) => {
    url = String(url);
    if (url === '/api/claude/reconnect') { reconnectCalls++; throw new Error('unexpected second reconnect'); }
    if (url.startsWith('/api/claude/state?')) {
      return {ok: true, status: 200,
        text: async () => JSON.stringify({...reconnected, schemaVersion: 1, liveState: {busy: false}}),
        json: async () => ({...reconnected, schemaVersion: 1, liveState: {busy: false}})};
    }
    if (url === '/api/claude/send') {
      const body = JSON.parse(options.body); f.sends.push(body);
      return {ok: true, status: 200,
        text: async () => JSON.stringify({...reconnected, schemaVersion: 1, receipt: {
          execution_id: body.executionId, generation: body.generation, message_uuid: body.messageUuid,
          original: body.original, submitted: body.submitted, durable: true, acknowledged: true}}),
        json: async () => ({...reconnected, schemaVersion: 1, receipt: {
          execution_id: body.executionId, generation: body.generation, message_uuid: body.messageUuid,
          original: body.original, submitted: body.submitted, durable: true, acknowledged: true}})};
    }
    return baseFetch(url, options);
  };
  // Earlier main Send already reconnected this Manager into state.target while this pill captured the sleeping copy.
  f.ctx.phone.state.target = reconnected;
  f.type('Reply after earlier phone reconnect.');
  f.c.send(f.id, {to: sleeping});
  await f.c.settled();
  assert.equal(reconnectCalls, 0);
  assert.equal(f.sends.length, 1);
  assert.equal(f.sends[0].generation, 2);
  assert.equal(f.sends[0].targetRef, 'reconnected-target');
  assert.equal(f.c.state().pills[f.id], undefined);
  await f.c.destroy();

  // Unaccepted server-only drift (state.target stays at generation 1 while server answers generation 2) still fails.
  const drift = phone();
  const driftBase = drift.ctx.fetch;
  drift.ctx.fetch = async (url, options = {}) => {
    if (String(url).startsWith('/api/claude/state?')) {
      return {ok: true, status: 200,
        text: async () => JSON.stringify({...drift.target, generation: 2, schemaVersion: 1, liveState: {busy: false}}),
        json: async () => ({...drift.target, generation: 2, schemaVersion: 1, liveState: {busy: false}})};
    }
    return driftBase(url, options);
  };
  drift.type('Should reject unaccepted server drift.');
  await drift.ctx.phone.send();
  await drift.c.settled();
  assert.equal(drift.c.state().pills[drift.id].phase, 'failed');
  assert.equal(drift.sends.length, 0);
  await drift.c.destroy();

  // An already-live captured pill keeps its captured generation across a local bindManager generation bump.
  const local = phone();
  local.type('Captured at live gen 1.');
  local.ctx.phone.state.target = {...local.target, generation: 2};
  local.c.send(local.id, {to: {...local.target, generation: 1}});
  await local.c.settled();
  assert.equal(local.sends.length, 1);
  assert.equal(local.sends[0].generation, 1, 'live captured pill must not adopt a later local bindManager generation');
  assert.equal(local.c.state().pills[local.id], undefined);
  await local.c.destroy();
});
