'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
require('../static/refine-core.js');
require('../static/structure-pass.js');
const core = require('../static/composer-core.js');
const {create, KEY} = require('../static/composer.js');

function environment() {
  const data = new Map(), tabs = [], tasks = [];
  const tab = label => {
    const listeners = new Map(), window = {
      addEventListener(name, fn) { listeners.set(name, fn); },
      removeEventListener(name) { listeners.delete(name); },
    };
    const storage = {
      getItem: key => data.get(key) ?? null,
      setItem(key, value) {
        const oldValue = data.get(key) ?? null;
        data.set(key, value);
        if (oldValue !== value) for (const other of tabs) if (other !== window)
          tasks.push(() => other.emit({key, oldValue, newValue: value}));
      },
    };
    window.emit = event => listeners.get('storage')?.(event);
    tabs.push(window);
    let next = 0;
    return {c: create({core, window, storage, uuid: () => label + '-' + ++next}), window};
  };
  return {tab, data, flush() { while (tasks.length) tasks.shift()(); }};
}

test('explicit take-back before a queued ownership event reads the newer owner words instead of publishing the stale snapshot', () => {
  const env = environment(), a = env.tab('a'), id = a.c.state().shown.main;
  a.c.type(id, 'First owner words.');
  const b = env.tab('b'); b.c.type(id, 'The newer exact owner words.');
  // Native storage events are tasks. The explicit action may run first, while
  // the old document still paints its previously true owner flag.
  assert.equal(a.c.state().owner, true);
  a.c.takeBack();
  assert.equal(a.c.state().owner, true);
  assert.equal(a.c.state().pills[id].text, 'The newer exact owner words.');
  assert.equal(JSON.parse(env.data.get(KEY)).snapshot.pills.find(p => p.id === id).text, 'The newer exact owner words.');
  env.flush();
  assert.equal(a.c.state().owner, true, 'an older queued claim cannot revoke the current durable owner');
  assert.equal(b.c.state().owner, false);
});

test('a delayed old storage event does not revoke a later explicit take-back or undo its current edit', () => {
  const env = environment(), a = env.tab('a'), id = a.c.state().shown.main;
  a.c.type(id, 'Initial words.');
  const b = env.tab('b'); b.c.type(id, 'Words from B.');
  env.flush();
  assert.equal(a.c.state().owner, false);
  const delayed = env.data.get(KEY);
  a.c.takeBack(); a.c.type(id, 'Latest words after explicit take-back.');
  a.window.emit({key: KEY, newValue: delayed});
  assert.equal(a.c.state().owner, true);
  a.c.type(id, 'Still the current owner.');
  assert.equal(a.c.state().pills[id].text, 'Still the current owner.');
  assert.equal(JSON.parse(env.data.get(KEY)).snapshot.pills.find(p => p.id === id).text, 'Still the current owner.');
});
