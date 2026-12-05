'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
require('../static/refine-core.js');
require('../static/structure-pass.js');
const core = require('../static/composer-core.js');
const {create, KEY} = require('../static/composer.js');

function page() {
  const stored = new Map(), notes = [];
  let id = 0;
  const composer = create({core, uuid: () => 'subscriber-' + ++id,
    window: {addEventListener() {}, removeEventListener() {}},
    storage: {getItem: key => stored.get(key) || null, setItem: (key, value) => stored.set(key, value)},
    notice: (text, error) => notes.push({text, error}),
  });
  return {composer, stored, notes};
}

test('one throwing composer subscriber cannot stop later views or the admitted Send effect', async () => {
  const {composer: c, stored, notes} = page(), seen = [], sent = [];
  const id = c.state().shown.main;
  c.type(id, 'Only the core owns these words.');
  c.subscribe(state => { if (state.sendingNow) throw new Error('Detached view could not paint'); });
  c.subscribe(state => seen.push({sendingNow: state.sendingNow, present: !!state.pills[id]}));
  c.register('main', {send: async context => { sent.push(context); return {acknowledged: true}; }});
  assert.doesNotThrow(() => c.send(id));
  await c.settled();
  assert.equal(sent.length, 1);
  assert.equal(sent[0].text, 'Only the core owns these words.');
  assert.ok(seen.some(row => row.sendingNow === id));
  assert.equal(seen.at(-1).present, false);
  assert.equal(c.state().pills[id], undefined);
  assert.ok(!JSON.parse(stored.get(KEY)).snapshot.pills.some(pill => pill.id === id));
  assert.ok(notes.some(row => row.error && row.text.includes('Detached view could not paint')));
});

test('an initially throwing composer subscriber still returns its unsubscribe and leaves the owner usable', () => {
  const {composer: c, notes} = page();
  let calls = 0, stop;
  assert.doesNotThrow(() => {
    stop = c.subscribe(() => { calls++; throw new Error('Initial view could not paint'); });
  });
  assert.equal(typeof stop, 'function');
  assert.equal(calls, 1);
  stop();
  const id = c.state().shown.main;
  assert.doesNotThrow(() => c.type(id, 'Typing still works.'));
  assert.equal(c.state().pills[id].text, 'Typing still works.');
  assert.equal(calls, 1);
  assert.ok(notes.some(row => row.error && row.text.includes('Initial view could not paint')));
});
