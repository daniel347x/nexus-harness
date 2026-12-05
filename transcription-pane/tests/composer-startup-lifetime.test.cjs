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

test('CV-B6: startup disposal bounds settled() at 500 ms with console.warn, releases no held work, calls destroy() and removes frames', async () => {
  const warnings = [];
  const bounded = vm.createContext({
    setTimeout, clearTimeout,
    console: { warn: (...args) => warnings.push(args.join(' ')) },
  });
  vm.runInContext(fs.readFileSync(path.join(__dirname, 'startup-focus-browser.js'), 'utf8'), bounded);
  const removed = [];
  let destroyed = false;
  const entry = {
    core: {
      settled: () => new Promise(() => { /* deliberately held forever */ }),
      destroy: async () => { destroyed = true; },
    },
    frame: {title: 'Actual delayed startup fixture', remove: () => removed.push('app')},
    parent: {remove: () => removed.push('parent')},
    disposed: false,
  };
  const started = Date.now();
  await Promise.race([
    bounded.disposeStartupFocus(entry),
    new Promise((_, reject) => setTimeout(() => reject(new Error('disposeStartupFocus exceeded 1200 ms bound')), 1200)),
  ]);
  const elapsed = Date.now() - started;
  assert.ok(elapsed >= 450 && elapsed < 1200, 'bounded teardown waited ~500 ms: ' + elapsed);
  assert.equal(destroyed, true, 'destroy() ran after the 500 ms settled() bound won');
  assert.equal(warnings.length, 1, 'one console.warn emitted when bound won');
  assert.match(warnings[0], /settled\(\) bound reached/);
  assert.match(warnings[0], /Actual delayed startup fixture/);
  assert.deepEqual(removed, ['app', 'parent']);
});
