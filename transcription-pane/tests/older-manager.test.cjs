'use strict';
// The older-Manager banner's decisions (static/older-manager.js), with the real manager-order.js: who is older, what the
// one tap carries, what the bar says. The pages' wiring is in older-manager.html and phone-older-manager.html.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const context = vm.createContext({});
for (const file of ['manager-order.js', 'older-manager.js']) vm.runInContext(fs.readFileSync(path.join(__dirname, '../static', file), 'utf8'), context);
const {opcManagerOrder: order, opcOlderManager: older} = context;
const plain = value => JSON.parse(JSON.stringify(value));
const name = n => ['Manager-Session-' + n];

test('only a higher Manager-Session number is older: sub-sessions of the current primary never are', () => {
  assert.deepEqual(plain(older.judge(order, name(246), name(247))), {here: '246', current: '247'});
  assert.deepEqual(plain(older.judge(order, name('246-a'), name(247))), {here: '246-a', current: '247'});
  assert.equal(older.judge(order, name(247), name(247)), null);
  assert.equal(older.judge(order, name('247-a'), name(247)), null);
  assert.equal(older.judge(order, name(247), name('247-a')), null);
  assert.equal(older.judge(order, name(248), name(247)), null);
});

test('a name with no number, or no known current Manager, is never judged', () => {
  assert.equal(older.judge(order, ['Scratch conversation'], name(247)), null);
  assert.equal(older.judge(order, name(246), ['Scratch conversation']), null);
  assert.equal(older.judge(order, [undefined, null], name(247)), null);
  assert.equal(older.judge(undefined, name(246), name(247)), null);
});

test('the first name carrying a number decides, as the Manager order reads it', () => {
  assert.deepEqual(plain(older.judge(order, ['Manager-Session-240', 'A renamed Manager'], [null, 'Manager-Session-241'])), {here: '240', current: '241'});
});

const now = 1_800_000_000_000, delivered = {id: 'one', text: 'what I said', at: now - 60_000, delivered: true};

test('the unsent draft comes first, even beside a just-sent text', () => {
  assert.deepEqual(plain(older.offer({draft: 'unsent', sent: delivered, now})), {kind: 'draft'});
});

test('anything on its way offers nothing: a Send still holds its text in the draft', () => {
  assert.equal(older.offer({draft: 'being sent', busy: true}), null);
  assert.equal(older.offer({draft: '', busy: true, sent: delivered, now}), null);
});

test('an empty box only offers navigation, even immediately after a delivered Send', () => {
  // Old callers' journal facts cannot turn navigation into a resend.
  for (const draft of ['', '  \n']) {
    for (const sent of [delivered, {...delivered, at: now}, {...delivered, delivered: false}, null]) {
      assert.deepEqual(plain(older.offer({draft, sent, now})), {kind: 'go'});
    }
  }
});

test('the bar names both Managers and says what the tap does', () => {
  const verdict = {here: '246', current: '247'};
  assert.equal(older.words(verdict, {kind: 'draft'}).line, 'Send goes to Manager-Session-246. The current Manager is Manager-Session-247.');
  assert.equal(older.words(verdict, {kind: 'draft'}, {compact: true}).line, 'Send goes to 246. The current Manager is 247.');
  assert.equal(older.words(verdict, {kind: 'draft'}).button, 'Send to 247');
  assert.equal(older.words(verdict, {kind: 'go'}).button, 'Go to 247');
  assert.match(older.words(verdict, {kind: 'go'}).title, /Nothing is sent/);
  const none = older.words(verdict, null);
  assert.equal(none.button, null);
  const moving = older.words(verdict, null, {moving: true});
  assert.equal(moving.button, 'Moving to 247…');
  assert.equal(moving.disabled, true);
});

test('the shared bar has no delivered-message carry store or timer', () => {
  assert.deepEqual(Object.keys(older).sort(), ['judge', 'offer', 'paint', 'words']);
});

test('paint touches the bar only when it changed, so the button under a press stays', () => {
  const nodes = {'.older-line': {textContent: ''}};
  const button = {hidden: true, textContent: '', title: '', disabled: false};
  const bar = {dataset: {}, hidden: true, querySelector: selector => selector === 'button' ? button : nodes[selector]};
  const view = older.words({here: '246', current: '247'}, {kind: 'draft'});
  assert.equal(older.paint(bar, view), true);
  assert.equal(bar.hidden, false);
  assert.equal(button.textContent, 'Send to 247');
  button.textContent = 'untouched';
  assert.equal(older.paint(bar, {...view}), false);
  assert.equal(button.textContent, 'untouched');
  assert.equal(older.paint(bar, null), true);
  assert.equal(bar.hidden, true);
  assert.equal(older.paint(bar, null), false);
});
