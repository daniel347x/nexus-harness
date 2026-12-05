'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const {page} = require('./dictation-scopes-fixture.cjs');

test('Reply go and its Send shortcuts keep the existing picker choice boundary without posting or writing again', async () => {
  const source = 'Instruction, not ready.';
  const mark = '<<<NOTE-BLOCK>>>';
  // The desktop fixture's unchanged summary-only writer leaves source as a
  // checked words-only block. It must not bypass the still-open block sheet.
  const writerText = mark + '\nFirst summary.\n' + mark + '\nSecond summary.';
  const f = page({writerText}), c = f.ctx.opcComposer.get(), key = 'item:claude:sess1@picker-admission';
  f.ctx.opcReply.open({star: {key}, who: 'assistant', text: 'First and second topics.'});
  const box = f.q('textarea'); box.value = source; box.fire('input');
  f.q('.opc-note-save').click(); await c.settled();
  assert.ok(f.q('.opc-note-picker'));
  const before = JSON.stringify(c.state()), writers = f.state.writers.length;
  f.q('.opc-note-save').click(); await c.settled();
  assert.equal(f.state.sends.length, 0);
  assert.equal(f.state.writers.length, writers);
  assert.equal(JSON.stringify(c.state()), before);
  f.ctx.opcReply.shortcut('send'); await c.settled();
  assert.equal(f.state.sends.length, 0);
  assert.equal(f.state.writers.length, writers);
  assert.equal(JSON.stringify(c.state()), before);
  for (const row of f.q('.opc-note-picker-list').children) row.querySelector('input').checked = true;
  f.q('.opc-note-picker-ok').click();
  assert.equal(f.q('textarea').value, source);
  assert.equal(f.q('.opc-note-save').textContent, 'Send · 1');
  f.q('.opc-note-save').click(); await c.settled();
  assert.equal(f.state.sends.length, 1);
  assert.equal(f.state.sends[0], source);
});

test('Reply phone Help still names ElevenLabs Record separately from Wispr input', () => {
  const f = page();
  f.ctx.opcReply.configure({sheet: true});
  f.ctx.opcReply.open({star: {key: 'item:claude:sess1@record-help'}, text: 'Earlier turn.'});
  f.q('.opc-reply-help').click();
  const help = f.q('.opc-reply-help-sheet').textContent;
  assert.match(help, /🎙 Record/);
  assert.match(help, /ElevenLabs/);
  assert.match(help, /Wispr/);
  assert.equal(f.state.sends.length, 0);
  assert.equal(f.state.writers.length, 0);
});
