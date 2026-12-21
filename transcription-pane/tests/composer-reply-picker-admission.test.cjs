'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const {page} = require('./dictation-scopes-fixture.cjs');

test('Reply phone Help still names ElevenLabs Record separately from typed or Wispr words in the speaking box', () => {
  const f = page();
  f.ctx.opcReply.configure({sheet: true});
  f.ctx.opcReply.open({star: {key: 'item:claude:sess1@record-help'}, text: 'Earlier turn.'});
  const mic = f.q('.opc-dictation-mic');
  assert.match(mic.textContent, /🎙 Record and refine/);
  assert.match(mic.title, / · ElevenLabs Scribe$/);
  f.q('.opc-reply-help').click();
  const sheet = f.q('.opc-reply-help-sheet'), help = sheet.textContent;
  assert.match(help, /One-pass Reply/);
  assert.match(help, /🎙 Record and refine/);
  assert.match(help, /ElevenLabs Scribe/);
  assert.match(help, /Speak or edit anywhere in the bottom box/);
  assert.match(help, /Topic pills/);
  assert.match(help, /Press and hold a pill to include or exclude it/);
  assert.match(help, /If nothing changed since the last plan, Send goes immediately/);
  assert.match(help, /Failed or uncertain Send keeps its words, destination and saved id/);
  assert.equal(f.state.sends.length, 0);
  assert.equal(f.state.writers.length, 0);
  assert.equal(f.state.plans.length, 0);
  assert.equal(f.state.events.length, 0);
  sheet.click();
  assert.equal(f.q('.opc-reply-help-sheet'), null);
});
