'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const {createNodePhone} = require('./u29-phone-fixture.js');

test('the U29 host places composer controls after their anchor in order and moves attached nodes normally', async () => {
  const host = await createNodePhone();
  try {
    const d = host.document, parent = d.createElement('div'), anchor = d.createElement('span'), next = d.createElement('span');
    const a = d.createElement('button'), b = d.createElement('button'), other = d.createElement('div');
    parent.append(anchor, next); other.append(b);
    anchor.after(a, b);
    assert.deepEqual(parent.children, [anchor, a, b, next]);
    assert.equal(other.children.length, 0);
    assert.equal(b.parentNode, parent);
    const detached = d.createElement('span');
    detached.after(a);
    assert.deepEqual(parent.children, [anchor, a, b, next], 'a detached anchor changes nothing');
    next.after('Status words.');
    assert.equal(parent.children.at(-1).tagName, '#TEXT');
    assert.equal(parent.children.at(-1).textContent, 'Status words.');
  } finally { host.dispose(); }
});
