const test = require('node:test');
const assert = require('node:assert/strict');
const {phone} = require('./composer-phone-feedback-fixture.cjs');

function notices(f) {
  const node = f.el('m-status'), get = f.ctx.document.getElementById.bind(f.ctx.document), writes = [];
  const observed = new Proxy(node, {
    set(target, key, value) {
      if (key === 'textContent') writes.push(String(value));
      return Reflect.set(target, key, value);
    },
  });
  f.ctx.document.getElementById = id => id === 'm-status' ? observed : get(id);
  return writes;
}

test('ordinary phone Refine emits its completion notice before later Send replaces it', async () => {
  const f = phone(), writes = notices(f);
  f.ctx.phone.state.config.set('refine_think_level', 'max');
  f.type('Raw ordinary words.');
  await f.ctx.phone.refine(); await f.c.settled();
  assert.ok(writes.some(text => text.startsWith('Refined.')), JSON.stringify(writes));
});

test('phone RA&S emits its Refining and Refined completion notices before the held Send', async () => {
  const f = phone({holdSend: true}), writes = notices(f);
  f.ctx.phone.state.config.set('refine_think_level', 'max');
  f.type('Raw through words.');
  const run = f.ctx.phone.refineSend('whole');
  try {
    await f.until(() => f.sends.length === 1);
    assert.equal(f.sends[0].original, 'Clean words.');
    assert.ok(writes.some(text => text.startsWith('Refining…')), JSON.stringify(writes));
    assert.ok(writes.some(text => text.startsWith('Refined.')), JSON.stringify(writes));
  } finally { f.releaseSend(); await run; await f.c.settled(); }
});
