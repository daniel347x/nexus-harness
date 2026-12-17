'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const {phone} = require('./composer-phone-feedback-fixture.cjs');

test('immediate manual Refine then equal-text RA&S records each completion with its max reminder under status signature deduplication', async () => {
  const f = phone({providerText: 'Clean words.'});
  const fixed = Date.UTC(2026, 11, 5, 10, 25);
  f.ctx.Date = class extends Date {
    constructor(...args) { super(...(args.length ? args : [fixed])); }
    static now() { return fixed; }
  };
  const status = f.el('m-status'), entries = [];
  let last = '', queued = false;
  const capture = () => {
    queued = false;
    const text = status.textContent, failed = status.dataset.error === 'true';
    // The real status owner deduplicates the same [text, failed] signature.
    const signature = JSON.stringify([text, failed]);
    if (signature === last) return;
    last = signature;
    if (text.trim()) entries.push({text, failed});
  };
  const schedule = () => { if (!queued) { queued = true; queueMicrotask(capture); } };
  const observed = new Proxy(status, {
    get(node, key) {
      if (key === 'append') return (...children) => { node.append(...children); schedule(); };
      return node[key];
    },
    set(node, key, value) {
      Reflect.set(node, key, value);
      if (key === 'textContent') schedule();
      return true;
    },
  });
  const get = f.ctx.document.getElementById;
  f.ctx.document.getElementById = id => id === 'm-status' ? observed : get(id);
  f.ctx.localStorage.setItem('refine_think_level', 'max');
  f.type('Raw words.');
  await f.ctx.phone.refine(); await f.c.settled(); await Promise.resolve();
  const prior = entries.findLast(row => row.text.startsWith('Refined.'));
  assert.ok(prior?.text.includes('Reminder: you are currently set to max'));
  const before = entries.length;
  await f.ctx.phone.refineSend('whole'); await f.c.settled(); await Promise.resolve();
  const next = entries.slice(before), completion = next.find(row => row.text.startsWith('Refined.'));
  assert.equal(f.providers.length, 2);
  assert.equal(f.sends.length, 1);
  assert.ok(completion, 'a second successful operation is not lost as an identical polling notice');
  assert.equal(completion.text, prior.text, 'the two completion texts really are byte-identical');
  const refiningIndex = next.findIndex(row => row.text.startsWith('Refining…'));
  assert.ok(refiningIndex >= 0, JSON.stringify(next));
  assert.ok(next[refiningIndex].text.includes('Reminder: you are currently set to max'));
  assert.ok(next.indexOf(completion) > refiningIndex, 'the Refined completion follows its Refining notice');
  assert.ok(next.every(row => row.failed === false));
});
