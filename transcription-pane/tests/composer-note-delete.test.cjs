'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
require('../static/refine-core.js');
require('../static/structure-pass.js');
const core = require('../static/composer-core.js');
const {create} = require('../static/composer.js');
const tick = () => new Promise(resolve => setImmediate(resolve));
function fixture(store = new Map(), send = async () => ({acknowledged: true})) {
  let serial = 0;
  const c = create({core, window: {}, uuid: () => 'delete-' + Math.random() + '-' + ++serial,
    storage: {getItem: key => store.get(key), setItem: (key, value) => store.set(key, value)}});
  c.register('note', {send});
  c.openBox('note:delete', 'note', {key: 'delete', base: 'Saved server base.'});
  return {c, id: c.state().shown['note:delete'], store};
}
test('confirmed note Delete sends empty once with its base, keeps old words in Undo until exact ACK, then removes its pill', async () => {
  let acknowledge; const calls = [];
  const {c, id, store} = fixture(undefined, context => {calls.push(context); return new Promise(resolve => acknowledge = resolve);});
  c.type(id, 'Unsent edits to keep.');
  assert.equal(c.send(id, {empty: true}).refused, null); await tick();
  assert.equal(calls.length, 1); assert.equal(calls[0].text, '');
  assert.deepEqual(calls[0].to, {key: 'delete', base: 'Saved server base.'});
  assert.ok(calls[0].sendId);
  const p = c.state().pills[id];
  assert.equal(p.text, ''); assert.equal(p.undo, 'Unsent edits to keep.'); assert.equal(p.phase, 'sending');
  assert.equal(JSON.parse(store.get('pane_composer_v1')).snapshot.pills.find(p => p.id === id).undo, p.undo);
  acknowledge({acknowledged: true}); await c.settled();
  assert.equal(c.state().pills[id], undefined); await c.destroy();
});
test('failed note Delete keeps its pre-delete words in the one Undo; Undo restores them and retires the empty Send id', async () => {
  const {c, id} = fixture(undefined, async () => ({acknowledged: false, reason: 'Inert refused Delete.'}));
  c.type(id, 'Unsent edits.');
  c.send(id, {empty: true}); await c.settled();
  assert.equal(c.state().pills[id].phase, 'failed'); assert.equal(c.state().pills[id].text, '');
  assert.equal(c.state().pills[id].undo, 'Unsent edits.'); assert.ok(c.state().pills[id].sendId);
  c.openBox('note:delete', 'note'); c.undo(id);
  assert.equal(c.state().pills[id].text, 'Unsent edits.'); assert.equal(c.state().pills[id].sendId, null);
  assert.equal(c.state().pills[id].phase, 'writing'); await c.destroy();
});
test('a note Delete reload starts nothing; explicit retry keeps the empty body, id, base and recoverable words', async () => {
  const store = new Map(), delivered = new Set(), seen = [];
  const first = fixture(store, async context => {
    seen.push(context); delivered.add(context.sendId);
    return {acknowledged: false, reason: 'Inert reply lost after Delete.'};
  });
  first.c.type(first.id, 'Recover these edits.'); first.c.send(first.id, {empty: true}); await first.c.settled();
  const id = first.id, retained = first.c.state().pills[id].sendId; await first.c.destroy();
  const next = fixture(store, async context => {seen.push(context); delivered.add(context.sendId); return {acknowledged: true};});
  assert.equal(seen.length, 1);
  assert.equal(next.c.state().pills[id].undo, 'Recover these edits.');
  assert.equal(next.c.state().pills[id].text, '');
  next.c.tapPill(id); next.c.send(id, {empty: true}); await next.c.settled();
  assert.equal(seen.length, 2); assert.equal(seen[1].sendId, retained);
  assert.equal(seen[1].text, ''); assert.deepEqual(seen[1].to, seen[0].to);
  assert.equal(delivered.size, 1); assert.equal(next.c.state().pills[id], undefined);
  await next.c.destroy();
});
test('note Delete captures words that finish queued Refine before it, with no second words store', async () => {
  let finish; const sent = [];
  const {c, id} = fixture(undefined, async context => {sent.push(context); return {acknowledged: false};});
  c.register('note', {refine: () => new Promise(resolve => finish = resolve),
    send: async context => {sent.push(context); return {acknowledged: false};}});
  c.type(id, 'Raw words.'); c.refine(id); await tick();
  c.send(id, {empty: true}); finish('Clean words.'); await c.settled();
  assert.equal(sent.length, 1); assert.equal(sent[0].text, '');
  assert.equal(c.state().pills[id].undo, 'Clean words.');
  assert.equal(c.state().pills[id].text, ''); await c.destroy();
});
