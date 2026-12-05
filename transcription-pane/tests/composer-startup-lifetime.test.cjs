'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
require('../static/refine-core.js');
require('../static/structure-pass.js');
const core = require('../static/composer-core.js');
const {create} = require('../static/composer.js');

const fixture = vm.createContext({});
vm.runInContext(fs.readFileSync(path.join(__dirname, 'startup-focus-browser.js'), 'utf8'), fixture);

test('startup disposal waits for already released composer work, destroys that owner and removes both documents once', async () => {
  const data = new Map(), removed = [];
  let next = 0, release;
  const c = create({core, uuid: () => 'startup-' + ++next,
    window: {addEventListener() {}, removeEventListener() {}},
    storage: {getItem: key => data.get(key) || null, setItem: (key, value) => data.set(key, value)}});
  c.register('main', {refine: () => new Promise(resolve => { release = resolve; })});
  const id = c.state().shown.main;
  c.type(id, 'Work released by its existing case.');
  c.refine(id);
  await new Promise(resolve => setImmediate(resolve));
  const entry = {core: c, frame: {remove: () => removed.push('app')},
    parent: {remove: () => removed.push('parent')}, disposed: false};
  const disposing = fixture.disposeStartupFocus(entry);
  await Promise.resolve();
  assert.deepEqual(removed, [], 'the disposer does not answer or cancel the held job');
  release('Completed work.');
  await disposing;
  assert.deepEqual(removed, ['app', 'parent']);
  assert.match(c.type(id, 'No retired write.').refused, /closed/);
  await fixture.disposeStartupFocus(entry);
  assert.deepEqual(removed, ['app', 'parent']);
});

test('startup disposal without a real consumer removes its documents without creating a composer', async () => {
  let gets = 0;
  const removed = [], entry = {core: null, disposed: false,
    frame: {contentWindow: {opcComposer: {get() { gets++; throw new Error('No dummy owner'); }}},
      remove: () => removed.push('app')},
    parent: {remove: () => removed.push('parent')}};
  await fixture.disposeStartupFocus(entry);
  assert.equal(gets, 0);
  assert.deepEqual(removed, ['app', 'parent']);
});

test('startup apps have a neutral direct parent while their session-note child still borrows the actual app', () => {
  const source = fs.readFileSync(path.join(__dirname, 'startup-focus-browser.js'), 'utf8');
  assert.match(source, /const parent = document\.createElement\('iframe'\)/);
  assert.match(source, /parent\.contentDocument\.createElement\('iframe'\)/);
  assert.match(source, /parent\.contentDocument\.body\.append\(frame\)/);
  assert.match(source, /const child = d\.getElementById\('claude-sessions-frame'\)/);
  assert.match(source, /w = e\.child\.contentWindow/);
  assert.match(source, /if \(w\.opcNoteEditor\.isOpen\(\)\) e\.lifetime\.core = e\.w\.opcComposer\.get\(\)/);
  assert.doesNotMatch(source, /e\.frame\.remove\(\)/);
});
