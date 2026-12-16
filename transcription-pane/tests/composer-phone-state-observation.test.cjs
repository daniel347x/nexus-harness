'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const {phone} = require('./composer-phone-feedback-fixture.cjs');

function holdSession(f) {
  const request = f.ctx.fetch;
  let release;
  f.ctx.fetch = (url, options) => {
    if (!String(url).startsWith('/api/v2/sessions/')) return request(url, options);
    return new Promise(resolve => {
      release = async () => resolve(await request(url, options));
    });
  };
  return async () => {
    await f.until(() => !!release);
    await release();
  };
}

test('a late phone Room session response for a Manager no longer selected cannot replace the newer selection', async () => {
  const f = phone(); f.type('Unchanged words on their original pill.');
  const release = holdSession(f), revision = f.ctx.phone.state.selectionRevision;
  const pending = f.ctx.phone.observeState();
  // While the first Manager's Room read is held, Dan selects another Manager.
  const newer = {...f.target, executionId: 'cc-22222222-2222-4222-8222-222222222222',
    title: 'Manager-Session-999', generation: 5};
  f.ctx.phone.state.selected = newer.executionId;
  f.ctx.phone.state.target = {...newer, scope: 'main'};
  await release(); await pending;
  assert.equal(f.ctx.phone.state.selectionRevision, revision);
  assert.equal(f.ctx.phone.state.selected, newer.executionId);
  assert.equal(f.ctx.phone.state.target.executionId, newer.executionId);
  assert.equal(f.ctx.phone.state.target.title, 'Manager-Session-999');
  assert.equal(f.ctx.phone.state.target.generation, 5);
  assert.equal(f.c.state().pills[f.id].text, 'Unchanged words on their original pill.');
  assert.equal(f.sends.length, 0);
});

test('a phone Room session response for the current selected Manager applies its fresh session state', async () => {
  const f = phone(), release = holdSession(f);
  f.ctx.phone.state.target = {...f.target, scope: 'main', state: 'closed', turnLive: true, generation: 1};
  const pending = f.ctx.phone.observeState();
  await f.until(() => !!release);
  await release(); await pending;
  assert.ok(f.urls.includes('/api/v2/sessions/' + encodeURIComponent(f.target.executionId)),
    'observeState reads GET /api/v2/sessions/<sid>');
  assert.equal(f.ctx.phone.state.target.id, f.target.executionId);
  assert.equal(f.ctx.phone.state.target.state, 'open');
  assert.equal(f.ctx.phone.state.target.turnLive, false);
  assert.equal(f.ctx.phone.state.target.generation, 1);
  assert.equal(f.sends.length, 0);
});
