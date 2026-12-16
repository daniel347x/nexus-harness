'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const {phone} = require('./composer-phone-feedback-fixture.cjs');

function notices(f) {
  const rows = [], get = f.ctx.document.getElementById;
  const status = f.el('m-status'), observed = new Proxy(status, {
    set(node, key, value) {
      if (key === 'textContent') rows.push(String(value));
      return Reflect.set(node, key, value);
    },
  });
  f.ctx.document.getElementById = id => id === 'm-status' ? observed : get(id);
  return rows;
}
test('phone applied RA&S records its Refining and Refined notices before the held Send and keeps the max reminder', async () => {
  const f = phone({holdSend: true}), rows = notices(f);
  f.ctx.localStorage.setItem('refine_think_level', 'max');
  f.type('Raw words for the captured Manager.');
  const run = f.ctx.phone.refineSend('whole');
  try {
    await f.until(() => f.sends.length);
    const refining = rows.findIndex(text => text.startsWith('Refining…'));
    const refined = rows.findIndex(text => text.startsWith('Refined.'));
    assert.ok(refining >= 0, JSON.stringify(rows));
    assert.ok(refined > refining, JSON.stringify(rows));
    assert.equal(f.el('m-status').querySelector('.m-think-warn').textContent, 'Reminder: you are currently set to max');
    assert.equal(f.sends.length, 1);
    assert.equal(f.sends[0].original, 'Clean words.');
  } finally { f.releaseSend(); await run; await f.c.settled(); }
});

for (const outcome of ['edited', 'cancelled', 'refused']) {
  test('phone completion never reports a Refined success for a result that was ' + outcome, async () => {
    const f = phone({holdProvider: true, refuseProvider: outcome === 'refused'}), rows = notices(f);
    f.type('Raw words kept.');
    // A plain Refine remains editable. RA&S freezes its source, so public typing
    // during RA&S is a fresh pill rather than an edit of the captured work.
    const run = outcome === 'edited' ? f.ctx.phone.refine() : f.ctx.phone.refineSend('whole');
    await f.until(() => f.providers.length);
    if (outcome === 'edited') f.c.type(f.id, 'Later exact words.');
    if (outcome === 'cancelled') await f.ctx.phone.refine();
    f.releaseProvider(); await run; await f.c.settled();
    assert.equal(rows.some(text => text.startsWith('Refined.')), false);
    assert.equal(f.sends.length, 0);
    assert.equal(f.c.state().pills[f.id].text, outcome === 'edited' ? 'Later exact words.' : 'Raw words kept.');
  });
}
