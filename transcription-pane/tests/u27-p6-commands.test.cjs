'use strict';

const {test} = require('node:test');
const assert = require('node:assert/strict');
const {fixture, deferred, settle, plain, key} = require('./u27-p3-boundary.test.cjs');

async function commandFixture() {
  const f = await fixture(), shows = [], remembered = [], whole = [], focused = [];
  let closes = 0, popup = true;
  Object.assign(f.host, {
    show(target) { const gate = deferred(); shows.push({target, gate}); return gate.promise; },
    closePopup() { closes++; },
    rememberOpened(id) { remembered.push(id); },
    popup: () => popup,
    focusRow(li) { focused.push(li); },
    wholeText: item => Promise.resolve('Whole text of ' + item.uuid),
    readWhole(options) { whole.push(options); },
  });
  return {...f, shows, remembered, whole, focused, closes: () => closes, popup: value => { popup = value; }};
}
const check = (name, body) => test(name, {timeout: 10000}, async () => {
  const f = await commandFixture(); try { await body(f); } finally { await f.close(); }
});

check('U27 P6 jump freezes the ledger target or supplied row fallback', async f => {
  assert.equal(typeof f.owner.jump, 'function', 'interface absent: coordinator jump (P6)');
  const entry = f.owner.rounds().rounds.find(entry => entry.info.readKey === key('latest'));
  const pending = f.owner.jump({id: entry.id});
  assert.deepEqual(plain(f.shows[0].target), {seq: entry.info.reply.seq, uuid: 'latest', epoch: 'u27-epoch'});
  assert.deepEqual(f.remembered, [entry.id]);
  f.shows[0].gate.resolve(false); await pending;
  const message = {seq: entry.info.you[0].seq, uuid: entry.info.you[0].uuid};
  const userJump = f.owner.jump({id: entry.id, message});
  assert.deepEqual(plain(f.shows[1].target), {...message, epoch: 'u27-epoch'});
  f.shows[1].gate.resolve(false); await userJump;
  const item = {seq: 999, uuid: 'retained-painter-row', role: 'assistant'};
  const fallback = f.owner.jump({id: 'not-in-the-current-ledger', item});
  item.seq = 123; item.uuid = 'mutated-after-the-press';
  assert.deepEqual(plain(f.shows[2].target), {seq: 999, uuid: 'retained-painter-row', epoch: 'u27-epoch'});
  f.shows[2].gate.resolve(false); await fallback;
  assert.equal(f.calls.length, 0, 'Jump never submits a read mark.');
});

check('U27 P6 only a current successful landing closes the popup', async f => {
  assert.equal(typeof f.owner.jump, 'function', 'interface absent: coordinator jump (P6)');
  const entry = f.owner.rounds().rounds[0];
  const first = f.owner.jump({id: entry.id});
  const second = f.owner.jump({id: entry.id, message: entry.info.you[0]});
  assert.equal(f.closes(), 0, 'No popup close before landing.');
  f.shows[1].gate.resolve(true); await second; assert.equal(f.closes(), 1);
  f.shows[0].gate.resolve(true); await first; assert.equal(f.closes(), 1);
  const failed = f.owner.jump({id: entry.id});
  f.shows[2].gate.resolve(false); await failed; assert.equal(f.closes(), 1);
  const left = f.owner.jump({id: entry.id});
  await f.switchToB(); f.shows[3].gate.resolve(true); await left;
  assert.equal(f.closes(), 1, 'An A landing cannot close B.');
  assert.equal(f.calls.length, 0);
});

check('U27 P6 Whole refocuses a connected row only for popup refocus', async f => {
  assert.equal(typeof f.owner.readWhole, 'function', 'interface absent: coordinator readWhole (P6)');
  const item = {seq: 2, uuid: 'latest', role: 'assistant', star: {key: key('latest')}};
  const li = {isConnected: true};
  f.owner.readWhole({item, li});
  assert.equal(f.whole.length, 1); assert.equal(f.whole[0].item, item);
  assert.equal(await f.whole[0].text, 'Whole text of latest');
  f.whole[0].onClose({refocus: false}); assert.equal(f.focused.length, 0);
  f.popup(false); f.whole[0].onClose({refocus: true}); assert.equal(f.focused.length, 0);
  f.popup(true); li.isConnected = false; f.whole[0].onClose({refocus: true}); assert.equal(f.focused.length, 0);
  li.isConnected = true; f.whole[0].onClose({refocus: true}); assert.deepEqual(f.focused, [li]);
  f.whole[0].onClose(); assert.deepEqual(f.focused, [li]);
  assert.equal(f.calls.length, 0); await settle();
});
