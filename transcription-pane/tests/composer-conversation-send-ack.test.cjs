'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
require('../static/refine-core.js');
require('../static/structure-pass.js');
const core = require('../static/composer-core.js');
const {create, KEY} = require('../static/composer.js');
const delivery = require('../static/composer-delivery.js');

function fixture({missing = false, mismatch = false} = {}) {
  const target = {source: 'host', backend: 'claude', role: 'Manager',
    executionId: 'cc-11111111-1111-4111-8111-111111111111',
    uuid: '11111111-1111-4111-8111-111111111111', generation: 1, targetRef: 'target-first'};
  const selected = {...target, ...(mismatch ? {generation: 2} : {})};
  const data = new Map(), sends = [], sendSnapshots = [];
  const localStorage = {getItem: key => data.get(key) || null, setItem: (key, value) => data.set(key, value)};
  let next = 0;
  const c = create({core, selected, storage: localStorage, uuid: () => 'conversation-' + ++next,
    window: {addEventListener() {}, removeEventListener() {}}});
  const rejecting = async () => { throw new Error('No real transport permitted: /api/claude/send'); };
  const context = vm.createContext({w: {localStorage, Response}, sends, sendSnapshots,
    phoneFixture: {A: target, B: {...target, executionId: 'cc-second'}}, realFetch: rejecting});
  if (missing) {
    context.w.fetch = (url, init) => {
      sends.push(String(init.body)); sendSnapshots.push(JSON.parse(localStorage.getItem(KEY)).snapshot);
      return rejecting(url, init);
    };
  } else {
    const source = fs.readFileSync(path.join(__dirname, 'conversation-notes.html'), 'utf8');
    const start = source.indexOf('    w.fetch=(url,init)=>');
    const end = source.indexOf('\n    phoneFixture.writerText=', start);
    assert.ok(start >= 0 && end > start);
    vm.runInContext(source.slice(start, end), context);
  }
  const adapter = delivery.create({claudeReady: async to => to, busy: () => false,
    claudeRequest: async (url, body) => {
      const response = await context.w.fetch(url, {body: JSON.stringify(body)});
      return response.json();
    }});
  c.register('main', {send: adapter.claudeSend});
  return {c, selected, sends, sendSnapshots};
}

test('the absent conversation Send route claims no acknowledgement and keeps exact words id and destination', async () => {
  const f = fixture({missing: true}), id = f.c.state().shown.main;
  f.c.type(id, 'The same exact pending words.'); f.c.send(id); await f.c.settled();
  const kept = f.c.state().pills[id], body = JSON.parse(f.sends[0]);
  assert.equal(f.sends.length, 1);
  assert.equal(kept.phase, 'failed');
  assert.equal(kept.text, body.original);
  assert.equal(kept.sendId, body.messageUuid);
  assert.equal(kept.to.executionId, f.selected.executionId);
  assert.equal(f.c.state().recent.length, 0);
});

test('the exact conversation wrapper receipt follows admission and removes only its acknowledged submission', async () => {
  const f = fixture(), id = f.c.state().shown.main;
  f.c.type(id, 'The same exact pending words.'); f.c.send(id);
  const fresh = f.c.state().shown.main; f.c.type(fresh, 'Later words stay.');
  await f.c.settled();
  const body = JSON.parse(f.sends[0]), admitted = f.sendSnapshots[0].pills.find(pill => pill.id === id);
  assert.equal(f.sends.length, 1);
  assert.equal(admitted.phase, 'sending');
  assert.equal(admitted.text, body.original);
  assert.equal(admitted.sendId, body.messageUuid);
  assert.equal(admitted.to.executionId, body.executionId);
  assert.equal(admitted.to.generation, body.generation);
  assert.equal(admitted.to.targetRef, body.targetRef);
  assert.equal(f.c.state().pills[id], undefined);
  assert.equal(f.c.state().pills[fresh].text, 'Later words stay.');
  assert.equal(f.c.state().recent[0].sendId, body.messageUuid);
});

test('the conversation wrapper does not acknowledge a mismatched target and retains that submission', async () => {
  const f = fixture({mismatch: true}), id = f.c.state().shown.main;
  f.c.type(id, 'Mismatched target words stay.'); f.c.send(id); await f.c.settled();
  assert.equal(f.sends.length, 1);
  assert.equal(f.c.state().pills[id].phase, 'failed');
  assert.equal(f.c.state().pills[id].text, 'Mismatched target words stay.');
  assert.ok(f.c.state().pills[id].sendId);
  assert.equal(f.c.state().recent.length, 0);
});
