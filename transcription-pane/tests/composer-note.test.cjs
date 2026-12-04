/* Note ports on the real core and shell. Inert writer, saver and microphone only;
 * no Note UI, provider, server, legacy store or substitute composer is used. */
'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
require('../static/refine-core.js');
require('../static/structure-pass.js');
const core = require('../static/composer-core.js');
const {create} = require('../static/composer.js');
const tick = () => new Promise(resolve => setImmediate(resolve));
function note(ports = {}, recorder) {
  const saved = new Map(); let serial = 0;
  const c = create({core, window: {}, uuid: () => 'note-test-' + ++serial,
    storage: {getItem: key => saved.get(key), setItem: (key, value) => saved.set(key, value)},
    ...(recorder ? {recorder} : {})});
  c.register('note', ports);
  c.openBox('note:fixture', 'note', {key: 'fixture', base: 'original-base'}, 'Fixture note');
  const id = c.state().shown['note:fixture'];
  return {c, id, saved};
}
test('empty note Save uses the existing Send port and removes only on acknowledgement', async () => {
  let acknowledge; const calls = [];
  const {c, id} = note({send: context => {calls.push(context); return new Promise(resolve => acknowledge = resolve);}});
  assert.equal(c.send(id).refused, null);
  await tick();
  assert.equal(c.state().stack.includes('note:fixture'), false);
  assert.equal(c.state().pills[id].phase, 'sending');
  assert.equal(calls[0].text, '');
  assert.deepEqual(calls[0].to, {key: 'fixture', base: 'original-base'});
  assert.ok(calls[0].sendId);
  acknowledge({acknowledged: true}); await c.settled();
  assert.equal(c.state().pills[id], undefined);
  await c.destroy();
});
test('note writer success keeps the same shown pill and persists one Undo without Send', async () => {
  let finish; const calls = [];
  const {c, id, saved} = note({write: context => {calls.push(context); return new Promise(resolve => finish = resolve);}});
  c.type(id, 'Original note words.');
  assert.equal(c.write(id, {mode: 'full'}).refused, null);
  await tick();
  assert.equal(c.state().shown['note:fixture'], id);
  assert.equal(c.state().pills[id].phase, 'waiting');
  assert.equal(calls[0].job.mode, 'full');
  assert.equal(calls[0].text, 'Original note words.');
  assert.match(c.type(id, 'Not an allowed frozen edit.').refused, /waiting/);
  finish('Written note words.'); await c.settled();
  assert.equal(c.state().pills[id].text, 'Written note words.');
  assert.equal(c.state().pills[id].undo, 'Original note words.');
  assert.equal(c.state().pills[id].phase, 'writing');
  const p = JSON.parse(saved.get('pane_composer_v1')).snapshot.pills.find(p => p.id === id);
  assert.equal(p.text, 'Written note words.'); assert.equal(p.undo, 'Original note words.');
  c.undo(id); assert.equal(c.state().pills[id].text, 'Original note words.');
  await c.destroy();
});
test('note writer callback drops a changed-word result and stops its through Send', () => {
  let state = core.initial();
  const act = event => {const out = core.reduce(state, event); assert.equal(out.refused, null); state = out.state; return out;};
  act({type: 'openBox', box: 'note:fixture', kind: 'note'});
  const id = state.shown['note:fixture'];
  act({type: 'type', pill: id, text: 'Captured words.'});
  act({type: 'write', pill: id, mode: 'short', through: true});
  // Pure callback-boundary control, not a UI edit hook: vary the reducer input to
  // prove the same unchanged-text apply predicate used by Refine.
  state = structuredClone(state);
  state.pills[id].text = 'Changed words at the callback boundary.';
  state.pills[id].version++;
  const out = act({type: 'jobDone', pill: id, jobId: state.pills[id].work[0].id, result: 'Stale writer result.'});
  assert.equal(state.pills[id].text, 'Changed words at the callback boundary.');
  assert.equal(state.pills[id].undo, null);
  assert.equal(state.pills[id].phase, 'writing');
  assert.match(state.pills[id].note, /did not apply/);
  assert.equal(out.effects.some(effect => effect.job === 'send'), false);
});
test('Cancel stops an ordinary note writer and rejects its late result with words kept', async () => {
  let finish, signal;
  const {c, id} = note({write: context => {signal = context.signal; return new Promise(resolve => finish = resolve);}});
  c.type(id, 'Keep these note words.');
  c.write(id); await tick();
  assert.equal(c.cancelSend(id).refused, null);
  assert.equal(signal.aborted, true);
  finish('Late note result.'); await c.settled();
  assert.equal(c.state().pills[id].text, 'Keep these note words.');
  assert.equal(c.state().pills[id].phase, 'writing');
  assert.deepEqual(c.state().pills[id].work, []);
  await c.destroy();
});
test('note writer through closes at admission and uses one Send after its successful whole-string result', async () => {
  let finish, acknowledge; const sends = [];
  const {c, id} = note({write: () => new Promise(resolve => finish = resolve),
    send: context => {sends.push(context); return new Promise(resolve => acknowledge = resolve);}});
  c.type(id, 'Original.');
  c.write(id, {mode: 'short', through: true}); await tick();
  assert.equal(c.state().stack.includes('note:fixture'), false);
  assert.equal(sends.length, 0);
  finish('Sealed note.'); await tick();
  assert.equal(sends.length, 1); assert.equal(sends[0].text, 'Sealed note.');
  assert.equal(c.state().sendingNow, id);
  assert.equal(c.state().pills[id].undo, 'Original.');
  acknowledge({acknowledged: true}); await c.settled();
  assert.equal(c.state().pills[id], undefined);
  await c.destroy();
});
test('note writer failure or invalid result stops through and keeps the original words', async () => {
  for (const result of ['failure', 'invalid']) {
    const sends = [];
    const {c, id} = note({write: async () => {if (result === 'failure') throw Error('Inert writer refused.'); return [];},
      send: async context => {sends.push(context); return {acknowledged: true};}});
    c.type(id, 'Original note.');
    c.write(id, {through: true}); await c.settled();
    assert.equal(sends.length, 0); assert.equal(c.state().pills[id].text, 'Original note.');
    assert.equal(c.state().pills[id].phase, 'writing');
    assert.match(c.state().pills[id].note, /writer/);
    await c.destroy();
  }
});
test('ordinary note writer queues dictated chunks behind itself on the same shown pill', async () => {
  let finish;
  const recorder = {start() {}, stop() {}, pause() {}, resume() {}, hasAudio: () => false,
    cut: () => new Uint8Array([1]), transcribe: async () => ({text: 'Later dictated words.'})};
  const {c, id} = note({write: () => new Promise(resolve => finish = resolve),
    refine: async context => context.job.region.transcription}, recorder);
  c.type(id, 'Original note.'); c.write(id); await tick();
  c.record(); c.dispatch({type: 'say', words: 'Inert audio marker.'}); c.chunk(); await tick();
  assert.equal(c.state().shown['note:fixture'], id);
  assert.equal(Object.values(c.state().chunks)[0].pill, id);
  assert.deepEqual(c.state().pills[id].work.map(job => job.kind), ['write', 'chunk']);
  assert.equal(c.state().pills[id].text, 'Original note.');
  finish('Written note.'); await c.settled();
  assert.equal(c.state().pills[id].text, 'Written note.\n\nLater dictated words.');
  assert.equal(c.state().order['note:fixture'].length, 1);
  await c.destroy();
});
test('a note reopened during through writing takes fresh words that its earlier acknowledgement cannot clear', async () => {
  let finish; const sends = [];
  const {c, id} = note({write: () => new Promise(resolve => finish = resolve),
    send: async context => {sends.push(context); return {acknowledged: true};}});
  c.type(id, 'First note.'); c.write(id, {through: true}); await tick();
  c.openBox('note:fixture', 'note');
  const later = c.state().shown['note:fixture'];
  assert.notEqual(later, id); c.type(later, 'Later note words.');
  finish('Written first note.'); await c.settled();
  assert.equal(sends[0].text, 'Written first note.');
  assert.equal(c.state().pills[id], undefined);
  assert.equal(c.state().pills[later].text, 'Later note words.');
  assert.equal(c.state().shown['note:fixture'], later);
  await c.destroy();
});
test('an empty sealed note writer result can continue to the existing empty Save', async () => {
  const sends = [];
  const {c, id} = note({write: async () => '', send: async context => {sends.push(context); return {acknowledged: true};}});
  c.type(id, 'A note to remove.');
  c.write(id, {through: true}); await c.settled();
  assert.equal(sends.length, 1); assert.equal(sends[0].text, '');
  assert.equal(c.state().pills[id], undefined);
  await c.destroy();
});
test('Finish during an ordinary note writer queues its last chunk and structure before the same Save', async () => {
  let finish; const order = [];
  const recorder = {start() {}, stop() {}, pause() {}, resume() {}, hasAudio: () => false,
    cut: () => new Uint8Array([1]), transcribe: async () => ({text: 'Last dictated words.'})};
  const {c, id} = note({write: () => new Promise(resolve => finish = resolve),
    refine: async context => {order.push('chunk'); return context.job.region.transcription;},
    structure: async () => {order.push('structure'); return [];},
    send: async context => {order.push('save'); assert.equal(context.text, 'Written note.\n\nLast dictated words.'); return {acknowledged: true};}}, recorder);
  c.type(id, 'Original note.'); c.write(id); await tick();
  c.record(); c.dispatch({type: 'say', words: 'Inert audio marker.'});
  assert.equal(c.finish({send: true}).refused, null);
  assert.equal(c.state().stack.includes('note:fixture'), false);
  assert.equal(c.state().recorder.mode, 'off');
  assert.deepEqual(c.state().pills[id].work.map(job => job.kind), ['write', 'chunk', 'structure']);
  finish('Written note.'); await c.settled();
  assert.deepEqual(order, ['chunk', 'structure', 'save']);
  assert.equal(c.state().pills[id], undefined);
  await c.destroy();
});
test('both device pages and standalone note hosts load one core shell and view before their host opens a note', () => {
  for (const [page, host] of [['m.html', 'm.js'], ['index.html', 'app.js'], ['sessions.html', 'sessions.js'], ['glimpse.html', 'glimpse.js']]) {
    const html = fs.readFileSync(path.join(__dirname, '../static', page), 'utf8');
    const scripts = [...html.matchAll(/<script[^>]+src="\/?([^"]+)"/g)].map(match => match[1]);
    for (const file of ['composer-core.js', 'composer.js', 'composer-view.js']) {
      assert.equal(scripts.filter(name => name === file).length, 1, page + ' loads ' + file + ' exactly once');
      assert.ok(scripts.indexOf(file) < scripts.indexOf(host), page + ' loads ' + file + ' before ' + host);
    }
    assert.ok(scripts.indexOf('composer-core.js') < scripts.indexOf('composer.js'));
    assert.ok(scripts.indexOf('composer.js') < scripts.indexOf('composer-view.js'));
  }
});
