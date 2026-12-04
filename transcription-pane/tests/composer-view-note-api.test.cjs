'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, '../static/view-history.js'), 'utf8');
const code = source.match(/    function noteApi\(\) \{[\s\S]*?\n    \}/)?.[0];
assert.ok(code, 'the exact current noteApi body is present');
function editor(context) {
  return vm.runInNewContext('(' + code + ')()', context);
}
test('View recognises a local shared note editor by open without a versions API', () => {
  const local = {open() {}}, parent = {open() {}};
  assert.equal(editor({opcNoteEditor: local, parent: {opcNoteEditor: parent}}), local);
  assert.equal('registerVersions' in local, false);
});
test('View keeps the existing parent note editor fallback when no local open exists', () => {
  const parent = {open() {}};
  assert.equal(editor({opcNoteEditor: {}, parent: {opcNoteEditor: parent}}), parent);
});
test('View keeps the existing null answer for an inaccessible parent', () => {
  const context = {};
  Object.defineProperty(context, 'parent', {get() {throw Error('Different origin.');}});
  assert.equal(editor(context), null);
});
