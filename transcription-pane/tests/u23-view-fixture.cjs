/* Reuse the committed View VM mechanics without registering its unrelated tests.
 * The prefix loads the actual glimpse.js and view-history.js controllers. No
 * product handler is extracted, copied or replaced.
 */
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {createRequire} = require('node:module');

const input = path.join(__dirname, 'glimpse-view.test.cjs');
const text = fs.readFileSync(input, 'utf8');
const boundary = text.indexOf('\ntest(');
assert.ok(boundary > 0, 'The existing View fixture prefix has a test-registration boundary');
const moduleRecord = {exports:{}};
vm.runInNewContext(text.slice(0, boundary) + '\nmodule.exports = {page, flush, El};', {
  require:createRequire(input), module:moduleRecord, __dirname,
  console, setTimeout, clearTimeout, performance, Buffer, URL, URLSearchParams,
}, {filename:'existing View VM fixture mechanics'});
module.exports = moduleRecord.exports;
