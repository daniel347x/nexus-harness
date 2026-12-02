'use strict';

const {test} = require('node:test');
const assert = require('node:assert/strict');
const {fixture, key, A, B, rows, settle, plain} = require('./u27-p3-boundary.test.cjs');

const check = (name, options, body) => test(name, {timeout: 10000}, async () => {
  const f = await fixture(options);
  try {
    assert.equal(typeof f.owner.markAllRead, 'function', 'interface absent: coordinator markAllRead/operation Undo (P4)');
    await body(f);
  } finally { await f.close(); }
});
const operation = f => {
  const op = f.command();
  assert.equal(typeof op.undo, 'function', 'interface absent: operation undo (P4)');
  return op;
};
const lastText = f => f.messages.at(-1)?.text;
const setters = f => f.reader.requests.filter(request => request.method === 'POST' && request.path === '/api/marks/round-reads');

check('U27 P4 M1 Undo restores known false and absence before discovery',
  {known: ['false-before', 'absent-before'], explicit: {'false-before': false, unrelated: true}}, async f => {
    const op = operation(f); await settle();
    const undo = op.undo(); await undo; await op.done;
    await f.outline();
    assert.equal(f.values()[key('false-before')]?.read, false);
    assert.equal(Object.hasOwn(f.values(), key('absent-before')), false);
    assert.equal(f.values()[key('unrelated')]?.read, true);
    assert.equal(f.calls.length, 1); assert.equal(f.undos.length, 1);
    await op.undo(); assert.equal(f.undos.length, 1);
    assert.deepEqual(plain(setters(f).at(-1).body.set), {[key('false-before')]: false, [key('absent-before')]: null});
  });

check('U27 P4 M2 Undo also restores committed discovery receipts',
  {older: ['older-false', 'older-absent'], explicit: {'older-false': false}}, async f => {
    const op = operation(f); await settle(); await f.outline(); await op.done;
    assert.equal(f.calls.length, 2);
    await op.undo();
    assert.equal(f.undos.length, 2);
    assert.equal(f.values()[key('older-false')]?.read, false);
    assert.equal(Object.hasOwn(f.values(), key('older-absent')), false);
    assert.equal(Object.hasOwn(f.values(), key('latest')), false);
    assert.equal(f.offers.length, 1);
  });

check('U27 P4 M3 Undo compensates a held discovery ACK before any further discovery',
  {older: Array.from({length: 2001}, (_, index) => 'discovery-' + index)}, async f => {
    const op = operation(f); await settle();
    f.holdAck('discovery-held'); await f.outline();
    assert.equal(f.calls.length, 2); assert.equal(f.calls[1].keys.length, 2000);
    const undo = op.undo(); let resolved = false; undo.then(() => { resolved = true; });
    await settle(); assert.equal(resolved, false);
    f.release('discovery-held'); await undo; await op.done;
    f.pump(); await settle();
    assert.equal(f.calls.length, 2, 'The unsent discovery remainder never starts.');
    assert.equal(Object.keys(f.values()).length, 0);
    assert.equal(f.undos.length, 2);
  });

check('U27 P4 M4 a lost ACK is compensated from its captured receipt', {explicit: {latest: false}}, async f => {
  f.reader.plan({lane: 'ack', path: '/api/marks/round-reads', fail: 'Fixture lost the ACK'});
  f.reader.plan({method: 'GET', path: '/api/marks/round-reads', error: 'Fixture cannot prove the lost ACK', status: 503});
  const op = operation(f); await settle();
  assert.equal(op.uncertain, true);
  assert.ok(f.calls[0].receipt.chunks.some(chunk => chunk.state === 'uncertain'));
  await op.undo(); await op.done;
  assert.equal(f.values()[key('latest')]?.read, false);
  assert.deepEqual(plain(setters(f).at(-1).body.set), {[key('latest')]: false});
});

check('U27 P4 M5 Undo while watching B writes only captured A values',
  {known: ['false-before', 'absent-before'], explicit: {'false-before': false}}, async f => {
    const op = operation(f); await settle();
    await f.switchToB();
    const beforeB = plain(f.values(B)), beforePosts = setters(f).length;
    await op.undo(); await op.done;
    assert.deepEqual(plain(f.values(B)), beforeB);
    assert.equal(f.values()[key('false-before')]?.read, false);
    assert.equal(Object.hasOwn(f.values(), key('absent-before')), false);
    assert.ok(setters(f).slice(beforePosts).every(request => request.body.session === A));
    assert.equal(f.reads.session(), B);
  });

check('U27 P4 M6 the offer survives running and expires after the last settled change', {realOffer: true}, async f => {
  assert.equal(typeof f.ctx.opcSeenLatest.offerUndo, 'function', 'interface absent: offerUndo (P1 prerequisite)');
  const op = operation(f); await settle();
  const row = f.doc.row(); assert.ok(row);
  f.clock.tick(f.ctx.opcSeenLatest.UNDO_MS * 3);
  assert.equal(f.doc.row(), row, 'Running discovery keeps the actual offer unsettled.');
  await f.outline(); await op.done;
  f.clock.tick(f.ctx.opcSeenLatest.UNDO_MS - 1); assert.equal(f.doc.row(), row);
  f.clock.tick(1); assert.equal(f.doc.row(), null);
  assert.equal(f.offers.length, 1);
});

for (const ending of ['left', 'outline']) {
  check(`U27 P4 M6 the ${ending} ending keeps Undo offered until submitted writes settle`,
    {known: Array.from({length: 4001}, (_, index) => 'queued-' + index), realOffer: true}, async f => {
      f.reader.plan({id: 'second-known', lane: 'ack', path: '/api/marks/round-reads', hold: true,
        match: request => Object.hasOwn(request.body?.set || {}, key('queued-2000'))});
      const op = operation(f);
      let operationDone = false;
      op.done.then(() => { operationDone = true; });
      assert.deepEqual(f.calls.map(call => call.keys.length), [2000, 2000, 1]);
      await settle();
      assert.equal(op.marked, 2000);
      assert.equal(setters(f).length, 2, 'The third submitted group is still in the client queue.');
      const row = f.doc.row();
      assert.ok(row, 'The first committed group has offered the real inline Undo.');
      if (ending === 'left') await f.switchToB();
      else await f.failOutline();
      assert.equal(op.status, 'stopped');
      assert.equal(op.reason, ending);
      const undoMs = f.ctx.opcSeenLatest.UNDO_MS;
      f.clock.tick(undoMs + 1);
      const rowAtExpiry = f.doc.row();
      assert.equal(operationDone, false, 'Operation completion still waits for the submitted writes.');
      f.release('second-known');
      await op.done;
      assert.equal(setters(f).length, 3, 'The third submitted group commits after the held ACK.');
      assert.equal(op.marked, 4001);
      assert.deepEqual({
        rowAtExpiry: !!rowAtExpiry,
        rowAfterFinalReceipt: !!f.doc.row(),
      }, {
        rowAtExpiry: true,
        rowAfterFinalReceipt: true,
      }, 'M6 keeps Undo offered while writes can still land and after the final receipt.');
      assert.equal(rowAtExpiry, row, 'Outstanding writes keep the same Undo row.');
      assert.equal(f.doc.row(), row, 'The final receipt retains that same Undo row.');
      f.clock.tick(undoMs - 1);
      assert.equal(f.doc.row(), row, 'The final receipt starts the full settled Undo window.');
      f.clock.tick(1);
      assert.equal(f.doc.row(), null);
    });
}

check('U27 P4 leaving after discovery completed ends with the plain count (first write in flight)',
  {known: ['latest'], older: []}, async f => {
    f.holdAck('first-complete');
    const op = operation(f);
    assert.deepEqual(f.calls.map(call => call.keys), [[key('latest')]]);
    await settle();
    assert.equal(op.marked, 0, 'The first write is still awaiting its ACK.');
    await f.outline();
    assert.equal(f.owner.outline().state, 'completeThrough');
    assert.equal(f.calls.length, 1, 'The completed outline has no further unread key to submit.');
    await f.switchToB();
    assert.notEqual(op.reason, 'left', 'Leaving after complete discovery cuts nothing short.');
    f.release('first-complete');
    assert.deepEqual(plain(await op.done), {marked: 1, status: 'done', reason: null});
    assert.equal(lastText(f), 'Marked 1 read');
    assert.equal(f.messages.at(-1).settled, true);
  });

check('U27 P4 leaving after discovery completed keeps the plain count while later writes settle',
  {known: Array.from({length: 4001}, (_, index) => 'complete-' + index), older: [], realOffer: true}, async f => {
    f.reader.plan({id: 'second-complete', lane: 'ack', path: '/api/marks/round-reads', hold: true,
      match: request => Object.hasOwn(request.body?.set || {}, key('complete-2000'))});
    const op = operation(f);
    assert.deepEqual(f.calls.map(call => call.keys.length), [2000, 2000, 1]);
    await settle();
    assert.equal(op.marked, 2000);
    assert.equal(setters(f).length, 2, 'The third submitted group is still in the client queue.');
    const row = f.doc.row();
    assert.ok(row, 'The first committed group has offered the real inline Undo.');
    await f.outline();
    assert.equal(f.owner.outline().state, 'completeThrough');
    assert.equal(f.calls.length, 3, 'The completed outline has no further unread key to submit.');
    assert.equal(f.doc.row(), row);
    assert.equal(row.children[0].textContent, 'Marked 2000 read');
    const undoMs = f.ctx.opcSeenLatest.UNDO_MS;
    f.clock.tick(undoMs + 1);
    assert.equal(f.doc.row(), row, 'Submitted writes keep the plain-count offer unsettled.');
    await f.switchToB();
    assert.notEqual(op.reason, 'left', 'An existing offer does not change whether discovery is complete.');
    f.release('second-complete');
    assert.deepEqual(plain(await op.done), {marked: 4001, status: 'done', reason: null});
    assert.equal(setters(f).length, 3);
    assert.equal(f.doc.row(), row, 'The final receipt retains the same Undo row.');
    assert.equal(row.children[0].textContent, 'Marked 4001 read');
    f.clock.tick(undoMs - 1);
    assert.equal(f.doc.row(), row, 'The final receipt starts the full settled Undo window.');
    f.clock.tick(1);
    assert.equal(f.doc.row(), null);
  });

check('U27 P4 M7 outline failure reports its count and keeps complete Undo', {}, async f => {
  const op = operation(f); await settle(); await f.failOutline(); await op.done;
  assert.equal(lastText(f), 'Marked 1 read · older rounds could not be read; tap again later');
  assert.equal(op.status, 'stopped'); assert.equal(op.reason, 'outline');
  await op.undo(); assert.equal(Object.hasOwn(f.values(), key('latest')), false);
  assert.equal(f.calls.length, 1);
  // A successful ordinary retry does not reactivate the ended operation.
  void f.owner.start();
  await f.outline(); f.pump(); await settle();
  assert.equal(f.calls.length, 1);
});

check('U27 P4 one offer reports running done left outline and uncertain texts', {}, async f => {
  const op = operation(f); await settle();
  assert.equal(lastText(f), 'Marked 1 read · finding older rounds…');
  assert.equal(f.messages.at(-1).settled, false);
  await f.outline(); await op.done;
  assert.equal(lastText(f), 'Marked 1 read');
  assert.equal(f.messages.at(-1).settled, true); assert.equal(f.offers.length, 1);
});

check('U27 P4 the left ending says where the remaining tap belongs', {}, async f => {
  const op = operation(f); await settle(); await f.switchToB(); await op.done;
  assert.equal(lastText(f), 'Marked 1 read · stopped when you left this conversation; tap again there for the rest');
});

check('U27 P4 a rejected ending reports its unmarked remainder', {}, async f => {
  f.reader.plan({lane: 'ack', path: '/api/marks/round-reads', status: 400,
    reply: {schemaVersion: 1, status: 'not-saved', error: 'Fixture rejected the setter'}});
  const op = operation(f); await settle(); await f.outline(); await op.done;
  // There was no confirmed or uncertain commit, so a fresh offer is not invented.
  assert.equal(op.marked, 0); assert.equal(op.rejected, 1);
  assert.equal(op.reason, 'rejected');
  assert.equal(f.offers.length, 0);
});

check('U27 P4 a committed prefix reports a rejected discovery remainder', {older: ['rejected-older']}, async f => {
  const op = operation(f); await settle();
  f.reader.plan({lane: 'ack', path: '/api/marks/round-reads', status: 400,
    reply: {schemaVersion: 1, status: 'not-saved', error: 'Fixture rejected discovery'}});
  await f.outline(); await op.done;
  assert.equal(lastText(f), 'Marked 1 read · 1 were not saved; tap again for the rest');
  await op.undo(); assert.equal(Object.keys(f.values()).length, 0);
});

check('U27 P4 a missing null-time boundary reports the incomplete operation',
  {times: {latest: null}, explicit: {latest: false}}, async f => {
    const op = operation(f); await settle();
    f.model.replace(rows(['other'], {start: 1})); f.pump(); await f.outline(); await op.done;
    assert.equal(lastText(f), 'Marked 1 read · the newest round you saw is gone; tap again for the rest');
  });

check('U27 P4 uncertainty appends its exact completion qualification', {}, async f => {
  f.reader.plan({lane: 'ack', path: '/api/marks/round-reads', fail: 'Fixture lost the ACK'});
  f.reader.plan({method: 'GET', path: '/api/marks/round-reads', error: 'Fixture reconciliation unavailable', status: 503});
  const op = operation(f); await settle(); await f.outline(); await op.done;
  assert.equal(lastText(f), 'Marked 0 read (completion uncertain)');
});

check('U27 P4 a chunk settling after Undo is also restored',
  {known: Array.from({length: 2001}, (_, index) => 'known-' + index)}, async f => {
    f.holdAck('first-known'); const op = operation(f); await settle();
    assert.equal(f.calls.length, 2, 'Both known groups were submitted in the tap turn.');
    const undo = op.undo(); let undoDone = false, operationDone = false;
    undo.then(() => { undoDone = true; }); op.done.then(() => { operationDone = true; });
    await settle(); assert.equal(undoDone, false); assert.equal(operationDone, false);
    f.release('first-known');
    await Promise.all([undo, op.done]);
    assert.equal(Object.keys(f.values()).length, 0);
    assert.equal(f.undos.length, 2, 'Both already submitted groups are compensated.');
    assert.equal(op.status, 'stopped'); assert.equal(op.reason, 'undone');
  });
