'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
require('../static/refine-core.js');
require('../static/structure-pass.js');
const core = require('../static/composer-core.js');
const {create} = require('../static/composer.js');
function fixture() {
  let serial = 0; const seen = [], store = new Map();
  const c = create({core, window: {}, uuid: () => 'boom-choice-' + ++serial,
    storage: {getItem: key => store.get(key), setItem: (key, value) => store.set(key, value)}});
  c.register('boom', {send: async context => {seen.push(context); return {acknowledged: false, reason: 'Inert bridge refused.'};}});
  c.openBox('boom:fixture', 'boom');
  const id = c.state().shown['boom:fixture'];
  c.type(id, 'Exact answer words.');
  return {c, id, seen};
}
const original = {handle: '[ap:BOOM01]', answerAgent: 'fixture-answer', researchAgent: 'fixture-research'};
test('a failed Boom retry with identical words and cast keeps its retained id and captured destination', async () => {
  const {c, id, seen} = fixture();
  c.send(id, {to: original}); await c.settled();
  c.send(id, {to: {...original}}); await c.settled();
  assert.equal(seen.length, 2); assert.equal(seen[0].sendId, seen[1].sendId);
  assert.deepEqual(seen[1].to, original); assert.equal(seen[1].text, 'Exact answer words.');
  assert.equal(c.state().pills[id].phase, 'failed');
  await c.destroy();
});
test('explicitly changing a failed Boom handle or either agent captures a new operation id at the tap', async () => {
  for (const [key, value] of [['handle', '[ap:BOOM02]'], ['answerAgent', 'fixture-answer-next'], ['researchAgent', 'fixture-research-next']]) {
    const {c, id, seen} = fixture();
    c.send(id, {to: original}); await c.settled();
    const changed = {...original, [key]: value};
    c.send(id, {to: changed}); await c.settled();
    assert.equal(seen.length, 2); assert.notEqual(seen[1].sendId, seen[0].sendId, key);
    assert.deepEqual(seen[0].to, original); assert.deepEqual(seen[1].to, changed);
    assert.equal(seen[1].text, seen[0].text);
    assert.equal(c.state().pills[id].sendId, seen[1].sendId);
    assert.deepEqual(c.state().pills[id].to, changed);
    await c.destroy();
  }
});
