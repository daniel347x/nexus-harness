const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const {page, read} = require('./dictation-scopes-fixture.cjs');
const key = 'item:claude:cc-older@reply-view';

function olderFixture() {
  const f = page();
  vm.runInContext(read('manager-order.js') + '\n' + read('older-manager.js'), f.ctx);
  const here = {session: 'claude:cc-older', names: ['Manager-Session-246'], row: {executionId: 'cc-older'}};
  const current = {session: 'claude:cc-current', names: ['Manager-Session-247'], row: {executionId: 'cc-current'}};
  f.ctx.opcReply.configure({host: {
    target: () => ({session: here.session, name: here.names[0]}),
    origin: () => here.row, managerPair: () => ({here, current}),
  }});
  return {...f, open: archived => f.ctx.opcReply.open({star: {key}, archived, title: here.names[0], text: 'The earlier message.'})};
}

test('Reply preserves the older-Manager warning and exact accessible switch state without a blocking question', () => {
  const f = olderFixture();
  f.open(false);
  assert.equal(f.q('.opc-reply-destination').hidden, false);
  assert.equal(f.q('.opc-reply-destination-text')?.textContent, 'This is an older Manager session. Do you still want to target it?');
  const toggle = f.q('.opc-reply-destination-switch');
  assert.equal(toggle.getAttribute('aria-checked'), 'true');
  toggle.click();
  assert.equal(toggle.getAttribute('aria-checked'), 'false');
  assert.match(f.q('.opc-reply-destination-name').textContent, /Manager-Session-247/);
  toggle.click();
  assert.equal(toggle.getAttribute('aria-checked'), 'true');
  assert.match(f.q('.opc-reply-destination-name').textContent, /Manager-Session-246/);
});

test('a live Reply reopen after its archived copy restores the existing older-Manager choice', () => {
  const f = olderFixture();
  f.open(true);
  assert.equal(f.q('.opc-reply-destination').hidden, true);
  f.open(false);
  assert.equal(f.q('.opc-reply-destination').hidden, false);
  assert.equal(f.ctx.opcReply.reply(key).turn.archived, false);
  assert.equal(f.q('.opc-reply-destination-switch').getAttribute('aria-checked'), 'true');
});

test('a partial Reply Send preserves an unchosen blank summary block for reopening and later words', async () => {
  const f = page({writerText: 'First summary.\n<<<NOTE-BLOCK>>>\nSecond summary.'});
  f.ctx.opcReply.open({star: {key}, text: 'Two topics.'});
  const c = f.ctx.opcComposer.get();
  f.q('.opc-note-save').click(); await c.settled();
  for (const row of f.q('.opc-note-picker-list').children) row.querySelector('input').checked = true;
  f.q('.opc-note-picker-ok').click();
  const kept = f.ctx.opcReply.reply(key).pills[1];
  f.q('textarea').value = 'First answer.'; f.q('textarea').fire('input');
  f.q('.opc-note-save').click(); await c.settled();
  assert.equal(f.state.sends.length, 1);
  assert.equal(c.state().pills[kept.id]?.text, '');
  assert.equal(c.state().pills[kept.id]?.meta.summary, 'Second summary.');
  assert.equal(f.ctx.opcReply.waiting(key), true);
  f.ctx.opcReply.open({star: {key}});
  assert.equal(c.state().shown['reply:' + key], kept.id);
  assert.equal(f.q('textarea').value, '');
  assert.equal(f.q('.opc-reply-summary').textContent, 'Second summary.');
});
