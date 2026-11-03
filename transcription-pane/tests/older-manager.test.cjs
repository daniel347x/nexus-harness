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
const none = {has: () => false};

test('the unsent draft comes first, even beside a just-sent text', () => {
  assert.deepEqual(plain(older.offer({draft: 'unsent', sent: delivered, moved: none, now})), {kind: 'draft'});
});

test('anything on its way offers nothing: a Send still holds its text in the draft', () => {
  assert.equal(older.offer({draft: 'being sent', busy: true, sent: null, moved: none, now}), null);
  assert.equal(older.offer({draft: '', busy: true, sent: delivered, moved: none, now}), null);
});

test('just-sent text is offered only while it is unambiguous', () => {
  assert.deepEqual(plain(older.offer({draft: '  ', sent: delivered, moved: none, now})), {kind: 'sent', id: 'one', text: 'what I said'});
  assert.deepEqual(plain(older.offer({draft: '', sent: {...delivered, delivered: false}, moved: none, now})), {kind: 'go'});
  assert.deepEqual(plain(older.offer({draft: '', sent: {...delivered, at: now - older.JUST_SENT_MS - 1}, moved: none, now})), {kind: 'go'});
  assert.deepEqual(plain(older.offer({draft: '', sent: {...delivered, at: now - older.JUST_SENT_MS}, moved: none, now})), {kind: 'sent', id: 'one', text: 'what I said'});
  assert.deepEqual(plain(older.offer({draft: '', sent: {...delivered, text: ' '}, moved: none, now})), {kind: 'go'});
  assert.deepEqual(plain(older.offer({draft: '', sent: delivered, moved: {has: id => id === 'one'}, now})), {kind: 'go'});
  assert.deepEqual(plain(older.offer({draft: '', sent: null, moved: none, now})), {kind: 'go'});
});

test('a time that cannot be read is never just-sent', () => {
  assert.deepEqual(plain(older.offer({draft: '', sent: {...delivered, at: undefined}, moved: none, now})), {kind: 'go'});
});

test('the bar names both Managers and says what the tap does', () => {
  const verdict = {here: '246', current: '247'};
  assert.equal(older.words(verdict, {kind: 'draft'}).line, 'Send goes to Manager-Session-246. The current Manager is Manager-Session-247.');
  assert.equal(older.words(verdict, {kind: 'draft'}, {compact: true}).line, 'Send goes to 246. The current Manager is 247.');
  assert.equal(older.words(verdict, {kind: 'draft'}).button, 'Send to 247');
  assert.equal(older.words(verdict, {kind: 'go'}).button, 'Go to 247');
  const sent = older.words(verdict, {kind: 'sent', id: 'x', text: 'a\n  message   with\nlines'});
  assert.equal(sent.button, 'Send it to 247 too');
  assert.equal(sent.note, 'Just sent: “a message with lines”. 246 keeps it.');
  assert.match(sent.title, /undoes nothing/);
  const none = older.words(verdict, null);
  assert.equal(none.button, null);
  const moving = older.words(verdict, null, {moving: true});
  assert.equal(moving.button, 'Moving to 247…');
  assert.equal(moving.disabled, true);
});

test('a long just-sent text is cut in the note, never in what is moved', () => {
  const text = 'word '.repeat(100), choice = older.offer({draft: '', sent: {...delivered, text}, moved: none, now});
  assert.equal(choice.text, text);
  assert.ok(older.words({here: '1', current: '2'}, choice).note.length < 90);
});

test('moved Sends are remembered across a reload, bounded, and a damaged list only forgets', () => {
  let stored = null;
  const store = () => older.movedStore(() => stored, value => { stored = value; });
  const first = store();
  first.add('a');
  assert.ok(first.has('a'));
  assert.ok(store().has('a'));
  for (let i = 0; i < 60; i++) first.add('id' + i);
  assert.equal(JSON.parse(stored).length, 40);
  stored = '{broken';
  assert.equal(store().has('a'), false);
  const refusing = older.movedStore(() => null, () => { throw new Error('quota'); });
  refusing.add('kept');
  assert.ok(refusing.has('kept'));
});

test('paint touches the bar only when it changed, so the button under a press stays', () => {
  const nodes = {'.older-line': {textContent: ''}, '.older-note': {textContent: '', hidden: true}};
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
