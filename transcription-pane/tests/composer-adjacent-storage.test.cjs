const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
require('../static/refine-core.js');
require('../static/structure-pass.js');
const core = require('../static/composer-core.js');
const { create, KEY } = require('../static/composer.js');

// Execute the storage seam from the actual page, not a second implementation.
// Only IO is inert; the state, snapshot, ownership and acknowledgement are real.
function storageRig() {
  const html = fs.readFileSync(path.join(__dirname, 'phone-draft-storage.html'), 'utf8');
  const start = html.indexOf('`setItem:') + 1, end = html.indexOf('`);', start);
  assert.ok(start > 0 && end > start);
  const flags = {}, store = new Map([['pane_m_v1:send:legacy', 'Exact old bytes stay untouched.']]);
  const hook = vm.runInNewContext('({' + html.slice(start, end) + '})', { f: flags, store, DOMException });
  const storage = { getItem: key => store.get(key) ?? null, setItem: hook.setItem };
  let sequence = 0;
  const open = () => create({ core, window: {}, storage, uuid: () => 'storage-proof-' + ++sequence,
    recorder: { hasAudio: () => false, stop() {}, destroy() {} } });
  const saved = id => JSON.parse(store.get(KEY)).snapshot.pills.find(p => p.id === id);
  return { flags, store, open, saved };
}

test('the actual page snapshot-failure seam keeps complete memory words until an ordinary successful input persists them', async () => {
  const r = storageRig(), c = r.open(), id = c.state().shown.main;
  c.type(id, 'The older durable words.');
  r.flags.failSnapshot = true;
  const words = 'The complete newer words.\nExact trailing space. ';
  c.type(id, words);
  assert.equal(c.state().pills[id].text, words); assert.equal(r.saved(id).text, 'The older durable words.');
  assert.ok(c.storageError());
  r.flags.failSnapshot = false; c.type(id, words);
  assert.equal(r.saved(id).text, words); assert.equal(c.storageError(), null);
  await c.destroy();
  const next = r.open();
  assert.equal(next.state().pills[id].text, words);
  assert.equal(r.store.get('pane_m_v1:send:legacy'), 'Exact old bytes stay untouched.');
  await next.destroy();
});

for (const changed of [false, true]) {
  test('the semantic ACK-clear failure preserves the pre-POST id and reload starts no work · ' + (changed ? 'changed words' : 'same-id retry'), async () => {
    const r = storageRig(), c = r.open(), id = c.state().shown.main, sends = [];
    const to = { executionId: 'captured Manager A', generation: 1 };
    c.register('main', { capture: () => to, send: async context => {
      const stored = r.saved(id);
      assert.equal(stored.phase, 'sending'); assert.equal(stored.sendId, context.sendId);
      assert.equal(stored.text, context.text); sends.push(context); return { acknowledged: true };
    } });
    const words = 'The acknowledged complete words.\n ';
    c.type(id, words); r.flags.clearFailId = id;
    c.send(id); await c.settled();
    assert.equal(c.state().pills[id], undefined); assert.equal(c.state().pills[c.state().shown.main].text, '');
    assert.equal(c.state().recent[0].sendId, sends[0].sendId);
    assert.equal(r.flags.clearSaw, id); assert.ok(c.storageError());
    assert.equal(r.saved(id).phase, 'sending'); assert.equal(r.saved(id).text, words);
    assert.equal(r.saved(id).sendId, sends[0].sendId);
    await c.destroy(); r.flags.clearFailId = null; r.flags.clearSaw = null;
    const next = r.open();
    assert.equal(next.state().pills[id].phase, 'failed');
    assert.equal(next.state().pills[id].sendId, sends[0].sendId);
    assert.equal(next.state().pills[id].text, words); assert.equal(sends.length, 1);
    next.register('main', { capture: () => ({ executionId: 'newly selected Manager B', generation: 1 }),
      send: async context => { sends.push(context); return { acknowledged: true }; } });
    next.tapPill(id);
    if (changed) {
      next.type(id, 'Explicitly changed words.');
      assert.equal(next.state().pills[id].sendId, null);
    }
    next.send(id); await next.settled();
    assert.equal(sends.length, 2); assert.equal(next.state().pills[id], undefined);
    assert.equal(sends[1].text, changed ? 'Explicitly changed words.' : words);
    if (changed) assert.notEqual(sends[1].sendId, sends[0].sendId);
    else {
      assert.equal(sends[1].sendId, sends[0].sendId);
      assert.deepEqual(sends[1].to, sends[0].to);
    }
    assert.equal(r.store.get('pane_m_v1:send:legacy'), 'Exact old bytes stay untouched.');
    await next.destroy();
  });
}
