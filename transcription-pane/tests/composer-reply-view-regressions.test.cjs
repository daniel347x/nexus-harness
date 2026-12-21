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
  return {...f, here, current, open: archived => f.ctx.opcReply.open({star: {key}, archived, title: here.names[0], text: 'The earlier message.'})};
}

test('Reply preserves the older-Manager warning and exact accessible switch state without a blocking question', () => {
  const f = olderFixture();
  f.open(false);
  assert.equal(f.q('.opc-reply-destination').hidden, false);
  assert.equal(f.q('.opc-reply-destination-text')?.textContent, 'This is an older Manager session. Do you still want to target it?');
  const toggle = f.q('.opc-reply-destination-switch');
  assert.equal(toggle.getAttribute('role'), 'switch');
  assert.equal(toggle.getAttribute('aria-label'), 'Target older Manager');
  assert.equal(toggle.getAttribute('aria-checked'), 'true');
  assert.equal(f.q('.opc-reply-destination-name').textContent, 'Send to Manager-Session-246');
  toggle.click();
  assert.equal(toggle.getAttribute('aria-checked'), 'false');
  assert.match(f.q('.opc-reply-destination-name').textContent, /Manager-Session-247/);
  toggle.click();
  assert.equal(toggle.getAttribute('aria-checked'), 'true');
  assert.match(f.q('.opc-reply-destination-name').textContent, /Manager-Session-246/);
});

test('switching to the current Manager invalidates the plan and re-plans with wholeConversation from the source session', async () => {
  const f = olderFixture();
  f.open(false);
  const c = f.ctx.opcComposer.get();
  const box = f.q('textarea'); box.value = 'Answering old manager.'; box.fire('input');
  await f.advance(1600);
  await c.settled();
  assert.equal(f.state.plans.length, 1);
  assert.equal(f.state.plans[0].system.includes('WHOLE SOURCE CONVERSATION'), false);
  const toggle = f.q('.opc-reply-destination-switch');
  toggle.click();
  assert.equal(toggle.getAttribute('aria-checked'), 'false');
  assert.match(f.q('.opc-reply-destination-name').textContent, /Manager-Session-247/);
  await c.settled();
  assert.equal(f.state.plans.length, 2);
  assert.equal(f.state.plans[1].system.includes('WHOLE SOURCE CONVERSATION'), true);
  assert.equal(f.state.plans[1].user.includes('<previous-plan>'), false, 'an invalidated plan is never reused');
  assert.equal(f.state.sends.length, 0);
  assert.equal(f.q('textarea').value, 'Answering old manager.');
  assert.equal(f.q('.opc-note-save').textContent, 'Send · 1');
});

test('a live Reply reopen after its archived copy restores the existing older-Manager choice', () => {
  const f = olderFixture();
  f.open(true);
  assert.equal(f.q('.opc-reply-destination').hidden, true);
  f.open(false);
  assert.equal(f.q('.opc-reply-destination').hidden, false);
  assert.equal(f.ctx.opcReply.reply(key).turn.archived, false);
  assert.equal(f.q('.opc-reply-destination-switch').getAttribute('aria-checked'), 'true');
  assert.equal(f.q('.opc-reply-destination-name').textContent, 'Send to Manager-Session-246');
});
