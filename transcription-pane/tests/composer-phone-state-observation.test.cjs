'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const {phone} = require('./composer-phone-feedback-fixture.cjs');

function holdState(f) {
  const request = f.ctx.fetch;
  let release;
  f.ctx.fetch = (url, options) => {
    if (!String(url).startsWith('/api/claude/state?')) return request(url, options);
    return new Promise(resolve => {
      release = async () => resolve(await request(url, options));
    });
  };
  return async () => {
    await f.until(() => !!release);
    await release();
  };
}

test('an earlier phone state response cannot replace a newer generation of the same selected Manager', async () => {
  const f = phone(); f.type('Unchanged words on their original pill.');
  const release = holdState(f), revision = f.ctx.phone.state.selectionRevision;
  const pending = f.ctx.phone.observeState();
  // bindManager can renew this same selection without changing its revision or targetRef.
  f.ctx.phone.state.target = {...f.target, generation: 2, liveState: {newer: true}};
  await release(); await pending;
  assert.equal(f.ctx.phone.state.selectionRevision, revision);
  assert.equal(f.ctx.phone.state.target.targetRef, f.target.targetRef);
  assert.equal(f.ctx.phone.state.target.generation, 2);
  assert.equal(f.ctx.phone.state.target.liveState.newer, true);
  assert.equal(f.c.state().pills[f.id].text, 'Unchanged words on their original pill.');
  assert.equal(f.sends.length, 0);
});

test('a phone state response for the unchanged current Manager still applies its ordinary live state', async () => {
  const f = phone(), release = holdState(f);
  f.ctx.phone.state.target.liveState = {older: true};
  const pending = f.ctx.phone.observeState();
  await release(); await pending;
  assert.equal(f.ctx.phone.state.target.generation, 1);
  assert.equal(f.ctx.phone.state.target.liveState.busy, false);
  assert.equal(f.ctx.phone.state.target.liveState.older, undefined);
  assert.equal(f.sends.length, 0);
});
