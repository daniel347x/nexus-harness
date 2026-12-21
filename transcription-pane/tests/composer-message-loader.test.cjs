'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

test('message-in-view loads the real composer stack in production order before its first shared consumer', () => {
  const scripts = source => [...source.matchAll(/<script\b[^>]*\bsrc="([^"]+)"/g)]
    .map(match => path.posix.basename(match[1]));
  const page = scripts(fs.readFileSync(path.join(__dirname, 'message-in-view.html'), 'utf8'));
  const production = scripts(fs.readFileSync(path.join(__dirname, '../static/index.html'), 'utf8'));
  const stack = ['structure-pass.js', 'block-planner.js', 'dictation.js', 'composer-core.js', 'composer.js', 'composer-view.js'];
  assert.deepEqual(production.filter(file => stack.includes(file)), stack);
  const consumer = page.findIndex(file => file === 'note-editor.js' || file === 'reply.js');
  assert.ok(consumer >= stack.length, 'the shared consumer has its real dependencies');
  assert.deepEqual(page.slice(consumer - stack.length, consumer), stack);
  for (const file of stack) assert.equal(page.filter(name => name === file).length, 1, file);
});
