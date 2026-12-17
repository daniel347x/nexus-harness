'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
require('../static/refine-core.js');
require('../static/structure-pass.js');
const core = require('../static/composer-core.js');
const {create, KEY} = require('../static/composer.js');
const delivery = require('../static/composer-delivery.js');

const jsonReply = (data, status = 200) => ({ ok: status >= 200 && status < 300, status,
  text: async () => JSON.stringify(data), json: async () => JSON.parse(JSON.stringify(data)) });

function fixture({ responder } = {}) {
  const target = {source: 'host', backend: 'claude', role: 'Manager',
    executionId: 'cc-11111111-1111-4111-8111-111111111111',
    uuid: '11111111-1111-4111-8111-111111111111', generation: 1, targetRef: 'target-first'};
  const data = new Map(), sends = [], sendSnapshots = [];
  const localStorage = {getItem: key => data.get(key) || null, setItem: (key, value) => data.set(key, value)};
  let next = 0;
  const c = create({core, selected: target, storage: localStorage, uuid: () => 'conversation-' + ++next,
    window: {addEventListener() {}, removeEventListener() {}}});
  const adapter = delivery.create({fetch: async (url, options) => {
    const body = JSON.parse(options.body);
    sends.push({url, body});
    sendSnapshots.push(JSON.parse(localStorage.getItem(KEY)).snapshot);
    return responder(body);
  }});
  c.register('main', {send: adapter.send});
  return {c, target, sends, sendSnapshots};
}

test('an absent or non-OK Send route claims no acknowledgement and keeps the exact words, id and destination', async () => {
  for (const responder of [
    () => jsonReply({error: 'missing route'}, 404),
    () => jsonReply({error: 'busy: own_turn'}, 409),
  ]) {
    const f = fixture({responder}), id = f.c.state().shown.main;
    f.c.type(id, 'The same exact pending words.'); f.c.send(id); await f.c.settled();
    const kept = f.c.state().pills[id], body = f.sends[0].body;
    assert.equal(f.sends.length, 1);
    assert.equal(f.sends[0].url, '/api/send');
    assert.deepEqual(body, {target: f.target, messageUuid: kept.sendId, original: 'The same exact pending words.',
      submitted: 'The same exact pending words.', reply_segments: null, delivery: null});
    assert.equal(kept.phase, 'failed');
    assert.equal(kept.text, body.original);
    assert.equal(kept.sendId, body.messageUuid);
    assert.equal(kept.to.executionId, f.target.executionId);
    assert.equal(f.c.state().recent.length, 0);
  }
});

test('a 200 POST /api/send acknowledgement follows admission and removes only its acknowledged submission', async () => {
  let release; const gate = new Promise(resolve => { release = resolve; });
  const f = fixture({responder: async () => { await gate; return jsonReply({schemaVersion: 1, message: {id: 'm-1', key: 'm-1'}}); }});
  const id = f.c.state().shown.main;
  f.c.type(id, 'The same exact pending words.'); f.c.send(id);
  const fresh = f.c.state().shown.main; f.c.type(fresh, 'Later words stay.');
  for (let i = 0; i < 40 && f.sends.length === 0; i++) await new Promise(r => setImmediate(r));
  const body = f.sends[0].body, admitted = f.sendSnapshots[0].pills.find(pill => pill.id === id);
  assert.equal(f.sends.length, 1);
  assert.equal(admitted.phase, 'sending');
  assert.equal(admitted.text, body.original);
  assert.equal(admitted.sendId, body.messageUuid);
  assert.equal(admitted.to.executionId, body.target.executionId);
  assert.equal(admitted.to.generation, body.target.generation);
  assert.equal(admitted.to.targetRef, body.target.targetRef);
  release(); await f.c.settled();
  assert.equal(f.c.state().pills[id], undefined);
  assert.equal(f.c.state().pills[fresh].text, 'Later words stay.');
  assert.equal(f.c.state().recent[0].sendId, body.messageUuid);
  assert.equal(f.sends.length, 1, 'one acknowledgement, no retry or poll');
});

test('an unreadable acknowledgement never claims success and retains the submission', async () => {
  const f = fixture({responder: () => ({ok: true, status: 200, json: async () => { throw new Error('not json'); }})});
  const id = f.c.state().shown.main;
  f.c.type(id, 'Unreadable reply words stay.'); f.c.send(id); await f.c.settled();
  assert.equal(f.sends.length, 1);
  assert.equal(f.c.state().pills[id].phase, 'failed');
  assert.equal(f.c.state().pills[id].text, 'Unreadable reply words stay.');
  assert.ok(f.c.state().pills[id].sendId);
  assert.equal(f.c.state().recent.length, 0);
});
