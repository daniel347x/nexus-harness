/* The shared composer's accepted storage-failure limitation, named in [ap:JTKCJ5].
 *
 * Typing and Send stay usable while browser writes fail, and the guarantee is stated
 * per retained send id: only an acknowledged Send clears a pill. If writes fail
 * through delivery, the acknowledged id and the cleared pill never reach storage.
 * A reload then restores the old words without an id, so the next explicit user Send
 * mints a different id and can deliver the same words again. That duplicate is an
 * accepted named limitation, not a defect this test asks anyone to fix, and the
 * persistence gate that would close it stays unbuilt under Proposals.
 *
 * The send functions below are transport stand-ins: they record the shell's send
 * context and acknowledge it. They are neither the Claude adapter nor the OpenCode
 * adapter; this file proves the real composer shell and core, not either adapter.
 */
'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
require('../static/refine-core.js');
require('../static/structure-pass.js');
const core = require('../static/composer-core.js');
const { create, KEY } = require('../static/composer.js');

const LEGACY_KEY = 'pane_m_v1:drafts';

function environment() {
  const data = new Map(), reads = [], writes = [], attempts = [], windows = [];
  function tab() {
    const listeners = new Map(), win = {
      addEventListener(type, fn) { if (!listeners.has(type)) listeners.set(type, new Set()); listeners.get(type).add(fn); },
      removeEventListener(type, fn) { listeners.get(type)?.delete(fn); },
      emit(type, e) { for (const fn of listeners.get(type) || []) fn(e); },
    };
    windows.push(win);
    const storage = {
      getItem(key) { reads.push(key); return data.get(key) || null; },
      setItem(key, value) {
        attempts.push({ key, value, failed: !!storage.fail });
        if (storage.fail) throw new Error('QuotaExceededError');
        data.set(key, value); writes.push({ key, value });
        for (const other of windows) if (other !== win) other.emit('storage', { key, newValue: value });
      },
    };
    return { win, storage };
  }
  return { tab, data, reads, writes, attempts };
}
function shell(options = {}, env = environment()) {
  const { win, storage } = env.tab(), notes = [];
  let ids = 0;
  const composer = create({ core, window: win, storage, uuid: () => (options.idPrefix || 'tab') + '-' + ++ids,
    selected: 'Manager A', notice: (text, error) => notes.push({ text, error }), ...options });
  return { c: composer, env, win, storage, notes };
}
function fill(c, text) { const id = c.state().shown.main; c.type(id, text); return id; }
const payloadPill = (value, id) => JSON.parse(value).snapshot.pills.find(p => p.id === id);
const durable = env => JSON.parse(env.data.get(KEY)).snapshot;
const savedPill = (env, id) => payloadPill(env.data.get(KEY), id);
const keysUsed = env => [...new Set([...env.reads, ...env.attempts.map(a => a.key), ...env.writes.map(w => w.key)])];

test('accepted limitation: writes failing through an acknowledged Send lose the id, and reload replays the words', async () => {
  const env = environment();
  env.data.set(LEGACY_KEY, 'old drafts stay untouched');
  const before = shell({ idPrefix: 'before' }, env);
  const words = 'the same words go twice';
  const id = fill(before.c, words);

  // The durable snapshot before the failure is exact: words, no send id, still writing.
  const healthy = durable(env);
  assert.deepEqual(healthy, core.snapshot(before.c.state()));
  assert.deepEqual(savedPill(env, id), {
    id: 'p1', box: 'main', color: 'yellow', role: null, text: words, undo: null,
    phase: 'writing', to: null, sendId: null, note: '', version: 1,
  });
  assert.equal(healthy.nextPill, 2);
  assert.equal(healthy.nextSend, 1);
  const landed = env.writes.length, attempted = env.attempts.length;

  // Browser writes fail now. Typing and Send stay usable: no gate, no second store.
  before.storage.fail = true;
  const deliveries = [];
  before.c.register('main', {
    send: async context => { deliveries.push(context); return { acknowledged: true }; }, // transport stand-in
  });
  const out = before.c.send(id);
  assert.equal(out.refused, null);
  assert.equal(out.ask, null);
  assert.equal(before.c.state().pills[id].phase, 'sending');
  await before.c.settled();

  // The Send was delivered and acknowledged; the pill was cleared in memory only.
  assert.equal(deliveries.length, 1);
  assert.equal(deliveries[0].text, words);
  assert.equal(deliveries[0].to, 'Manager A');
  const firstId = deliveries[0].sendId;
  assert.ok(firstId, 'the acknowledged Send carried an id');
  assert.equal(before.c.state().pills[id], undefined);
  assert.equal(before.c.state().recent[0].sendId, firstId);

  // Every write failed, so that id and the cleared pill are not in storage.
  assert.equal(env.writes.length, landed);
  assert.deepEqual(durable(env), healthy);
  const tried = env.attempts.slice(attempted);
  assert.ok(tried.length >= 2, 'the shell attempted the pre-Send and acknowledgement snapshots');
  assert.ok(tried.every(a => a.failed && a.key === KEY));
  assert.ok(tried.some(a => payloadPill(a.value, id)?.sendId === firstId), 'the delivered id went toward storage');
  assert.equal(before.notes.filter(n => /could not be saved/.test(n.text)).length, 1,
    'one informational notice, deduplicated; never a blocking gate');
  assert.match(before.notes.at(-1).text, /remain on this page/);

  // Typing still works while storage keeps failing.
  const next = before.c.state().shown.main;
  assert.equal(before.c.type(next, 'typed while storage fails').refused, null);
  assert.equal(before.c.state().pills[next].text, 'typed while storage fails');
  assert.deepEqual(durable(env), healthy);

  // Reload: the old words come back with no id, so the acknowledged Send is forgotten.
  await before.c.destroy();
  const after = shell({ idPrefix: 'after', confirm: () => { throw new Error('no confirmation or retry question is expected'); } }, env);
  assert.deepEqual(durable(env), healthy, 'the reload re-saved the same old snapshot');
  const restored = after.c.state().pills[id];
  assert.equal(restored.text, words);
  assert.equal(restored.phase, 'writing');
  assert.equal(restored.sendId, null);
  assert.equal(restored.to, null);
  assert.equal(restored.note, '');

  // A second explicit user Send mints a different id and delivers the same words again.
  const replays = [];
  after.c.register('main', {
    send: async context => { replays.push(context); return { acknowledged: true }; }, // transport stand-in
  });
  const again = after.c.send(id);
  assert.equal(again.refused, null, 'no persistence gate and no content duplicate check');
  assert.equal(again.ask, null, 'no retry question');
  await after.c.settled();
  assert.equal(replays.length, 1);
  assert.equal(replays[0].text, words);
  assert.equal(replays[0].to, 'Manager A');
  assert.notEqual(replays[0].sendId, firstId, 'one message per id, so the destination sees a second message');
  assert.equal(after.c.state().pills[id], undefined);
  assert.equal(savedPill(env, id), undefined, 'this late acknowledgement clears the words');

  // One key throughout, and no alternate words store was opened.
  assert.deepEqual(keysUsed(env), [KEY]);
  assert.deepEqual([...env.data.keys()].sort(), [LEGACY_KEY, KEY].sort());
  assert.equal(env.data.get(LEGACY_KEY), 'old drafts stay untouched');
});

test('control: a retained send id survives reload and the next Send reuses it for the same destination', async () => {
  const env = environment();
  const first = shell({ idPrefix: 'retain-a' }, env);
  const words = 'retry keeps its one key';
  const id = fill(first.c, words);

  const calls = [];
  first.c.register('main', {
    send: async context => { calls.push(context); return { received: true }; }, // transport stand-in: a resolved fetch, not an acknowledgement
  });
  first.c.send(id); await first.c.settled();

  // Uncertain Send: words, destination and the minted id are kept, and this snapshot saves.
  const failed = first.c.state().pills[id];
  assert.equal(calls.length, 1);
  assert.equal(failed.phase, 'failed');
  assert.equal(failed.text, words);
  assert.equal(failed.to, 'Manager A');
  assert.ok(failed.sendId);
  assert.match(first.c.status(id), /may have arrived|not acknowledged/i);
  assert.deepEqual(savedPill(env, id), {
    id: 'p1', box: 'main', color: 'yellow', role: null, text: words, undo: null,
    phase: 'failed', to: 'Manager A', sendId: failed.sendId,
    note: 'Delivery was not acknowledged; it may have arrived.', version: 1,
  });

  // Reload restores the failed pill with the same id and destination.
  await first.c.destroy();
  const second = shell({ idPrefix: 'retain-b' }, env);
  const restored = second.c.state().pills[id];
  assert.equal(restored.phase, 'failed');
  assert.equal(restored.text, words);
  assert.equal(restored.sendId, failed.sendId);
  assert.equal(restored.to, 'Manager A');
  assert.equal(restored.note, 'Delivery was not acknowledged; it may have arrived.');

  // A new selection cannot redirect the retry; the next Send reuses the retained id.
  const again = [];
  second.c.register('main', {
    send: async context => { again.push(context); return { acknowledged: true }; }, // transport stand-in
  });
  second.c.select('Manager C');
  second.c.send(id); await second.c.settled();
  assert.equal(again.length, 1);
  assert.equal(again[0].sendId, failed.sendId, 'the same id, so one retained Send cannot duplicate');
  assert.equal(again[0].to, 'Manager A');
  assert.equal(again[0].text, words);
  assert.equal(second.c.state().pills[id], undefined);
  assert.deepEqual(keysUsed(env), [KEY]);
});
