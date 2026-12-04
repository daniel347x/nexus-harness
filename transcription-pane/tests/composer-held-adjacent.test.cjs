const test = require('node:test');
const assert = require('node:assert/strict');
require('../static/refine-core.js');
require('../static/structure-pass.js');
const core = require('../static/composer-core.js');
const { create, KEY } = require('../static/composer.js');
const deferred = () => { let resolve; const promise = new Promise(done => { resolve = done; }); return { promise, resolve }; };

function origin() {
  const data = new Map(), windows = [];
  let sequence = 0;
  const open = () => {
    const win = new EventTarget();
    const storage = { getItem: key => data.get(key) ?? null, setItem(key, value) {
      data.set(key, value);
      for (const other of windows) if (other !== win) {
        const event = new Event('storage');
        Object.defineProperties(event, { key: { value: key }, newValue: { value } });
        other.dispatchEvent(event);
      }
    } };
    windows.push(win);
    return create({ core, window: win, storage, uuid: () => 'held-proof-' + ++sequence,
      recorder: { hasAudio: () => false, stop() {}, destroy() {} } });
  };
  return { open, saved: id => JSON.parse(data.get(KEY)).snapshot.pills.find(p => p.id === id) };
}

test('a second captured Send has no id or POST before the page slot frees and the earlier ACK clears no independent words', async () => {
  const env = origin(), c = env.open(), firstEntered = deferred(), secondEntered = deferred();
  const firstAck = deferred(), secondAck = deferred(), posts = [];
  let manager = { executionId: 'Manager A', generation: 1 };
  c.register('main', { capture: () => manager, send: context => {
    posts.push(context);
    assert.equal(env.saved(context.pill).sendId, context.sendId);
    assert.equal(env.saved(context.pill).text, context.text);
    if (posts.length === 1) { firstEntered.resolve(); return firstAck.promise; }
    secondEntered.resolve(); return secondAck.promise;
  } });
  const a = c.state().shown.main; c.type(a, 'Exact captured A words.\n '); c.send(a); await firstEntered.promise;
  const aSendId = c.state().pills[a].sendId;
  manager = { executionId: 'Manager B', generation: 1 };
  const b = c.state().shown.main; c.type(b, 'Exact captured B words.\n '); c.send(b);
  assert.equal(c.state().pills[b].phase, 'waiting'); assert.equal(c.state().pills[b].sendId, null);
  assert.equal(c.state().pills[b].to.executionId, 'Manager B'); assert.equal(posts.length, 1);
  const later = c.state().shown.main; c.type(later, 'Unrelated later words.');
  firstAck.resolve({ acknowledged: true }); await secondEntered.promise;
  assert.equal(c.state().pills[a], undefined); assert.equal(c.state().pills[b].text, 'Exact captured B words.\n ');
  assert.equal(posts.length, 2); assert.notEqual(posts[1].sendId, aSendId);
  assert.equal(posts[0].to.executionId, 'Manager A'); assert.equal(posts[1].to.executionId, 'Manager B');
  assert.equal(c.state().pills[later].text, 'Unrelated later words.');
  secondAck.resolve({ acknowledged: true }); await c.settled();
  assert.equal(c.state().pills[b], undefined); assert.equal(c.state().pills[later].text, 'Unrelated later words.');
  await c.destroy();
});

test('real storage-event ownership and Take back keep latest words through a former owner late acknowledgement', async () => {
  const env = origin(), first = env.open(), entered = deferred(), ack = deferred(), posts = [];
  first.register('main', { capture: () => ({ executionId: 'Manager A', generation: 1 }),
    send: context => { posts.push(context); entered.resolve(); return ack.promise; } });
  const id = first.state().shown.main; first.type(id, 'Exact original words.'); first.send(id); await entered.promise;
  const sendId = first.state().pills[id].sendId, second = env.open();
  assert.equal(first.state().owner, false); assert.equal(second.state().owner, true);
  assert.equal(second.state().pills[id].phase, 'failed'); assert.equal(second.state().pills[id].sendId, sendId);
  second.tapPill(id); second.type(id, 'The latest owner words.\n ');
  ack.resolve({ acknowledged: true }); await first.settled();
  assert.equal(second.state().pills[id].text, 'The latest owner words.\n ');
  assert.equal(env.saved(id).text, 'The latest owner words.\n '); assert.equal(posts.length, 1);
  assert.ok(first.type(id, 'Stale words.').refused);
  first.takeBack();
  assert.equal(first.state().owner, true); assert.equal(second.state().owner, false);
  assert.equal(first.state().pills[id].text, 'The latest owner words.\n ');
  assert.equal(env.saved(id).text, 'The latest owner words.\n ');
  await first.destroy(); await second.destroy();
});
