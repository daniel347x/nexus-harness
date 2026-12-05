'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
require('../static/refine-core.js');
require('../static/structure-pass.js');
const core = require('../static/composer-core.js');
const {create, KEY} = require('../static/composer.js');

const context = vm.createContext({});
vm.runInContext(fs.readFileSync(path.join(__dirname, 'composer-reply-browser.js'), 'utf8'), context);

function documents() {
  const data = new Map(), tabs = [], writes = [];
  function open(prefix) {
    const listeners = new Set(), window = {
      addEventListener(type, callback) { if (type === 'storage') listeners.add(callback); },
      removeEventListener(type, callback) { if (type === 'storage') listeners.delete(callback); },
    };
    const storage = {
      getItem: key => data.get(key) || null,
      setItem(key, value) {
        data.set(key, value); writes.push({key, value});
        for (const tab of tabs) if (tab !== listeners)
          for (const callback of tab) callback({key, newValue: value});
      },
    };
    tabs.push(listeners); let next = 0;
    return create({core, window, storage, uuid: () => prefix + '-' + ++next});
  }
  return {open, data, writes};
}

function observed(composer) {
  let subscriptions = 0, stops = 0;
  return {
    editor: {c: {subscribe(callback) {
      subscriptions++;
      const stop = composer.subscribe(callback);
      return () => { stops++; stop(); };
    }}},
    counts: () => ({subscriptions, stops}),
  };
}

test('Reply ownerLost resolves an already completed public owner transition and unsubscribes without a write', async () => {
  const documents_ = documents(), a = documents_.open('a');
  documents_.open('b');
  assert.equal(a.state().owner, false);
  const watched = observed(a), before = documents_.writes.length, saved = documents_.data.get(KEY);
  await context.ownerLost(watched.editor);
  assert.deepEqual(watched.counts(), {subscriptions: 1, stops: 1});
  assert.equal(documents_.writes.length, before);
  assert.equal(documents_.data.get(KEY), saved);
});

test('Reply ownerLost waits for the later public owner transition and unsubscribes without dispatching', async () => {
  const documents_ = documents(), a = documents_.open('a'), watched = observed(a);
  let completed = false;
  const waiting = context.ownerLost(watched.editor).then(() => { completed = true; });
  await Promise.resolve();
  assert.equal(completed, false);
  assert.deepEqual(watched.counts(), {subscriptions: 1, stops: 0});
  const b = documents_.open('b'), before = documents_.writes.length, saved = documents_.data.get(KEY);
  await waiting;
  assert.equal(a.state().owner, false);
  assert.equal(b.state().owner, true);
  assert.deepEqual(watched.counts(), {subscriptions: 1, stops: 1});
  assert.equal(documents_.writes.length, before);
  assert.equal(documents_.data.get(KEY), saved);
});
