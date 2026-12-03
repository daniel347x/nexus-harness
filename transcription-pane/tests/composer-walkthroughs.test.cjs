/* The twelve walkthroughs of [ap:TPY8UI] section 8, kept as maintained tests of the production
 * composer core. The sequences and their labels come from prototype-world.js unchanged; every test
 * also states what the state must be after a meaningful step, so a green run means the machine still
 * behaves as the accepted design, not only that reduce() did not throw.
 *
 * These tests own the walkthroughs. Core invariants (snapshot shape, tab ownership, the status
 * derivation as such) are the owner's separate suite; immutability is asserted here where a step
 * makes it meaningful.
 */
'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const {
  ComposerCore, WALKTHROUGHS, SELECTED, REPLY_TO, NOTE_TO, WRITER_BLOCKS,
  page, play, at, refusals, transcribes, sends, structureOps, plain, deepFreeze,
} = require('./composer-walkthrough-fixture.cjs');

const status = (p, id) => ComposerCore.status(p.state, id);
const pillText = (p, id) => p.state.pills[id]?.text;
const steps = (p, label) => p.steps.filter(step => step.label === label);
const stepOf = (p, label) => {
  const found = steps(p, label);
  assert.equal(found.length, 1, 'expected exactly one step labelled “' + label + '”, found ' + found.length);
  return found[0];
};
const runOnce = (p, event) => ComposerCore.reduce(p.state, event, { sendId: () => 'never-used' });
const chunkCount = p => Object.keys(p.state.chunks).length;

// ---- The data itself: twelve sequences, still the prototype's twelve, still in their order.
test('the twelve walkthroughs are preserved in order, with their steps', () => {
  assert.deepEqual(WALKTHROUGHS.map(w => w.id),
    ['plus', 'where', 'delete', 'stale', 'turns', 'frozen', 'reply', 'note', 'reload', 'illegal', 'tabs', 'retry']);
  assert.deepEqual(WALKTHROUGHS.map(w => w.steps.length), [8, 10, 6, 7, 14, 8, 13, 11, 7, 10, 5, 9]);
  for (const w of WALKTHROUGHS) {
    assert.ok(w.title && w.story && w.watch, w.id + ' keeps its title, story and watch text');
    for (const step of w.steps) assert.ok(step.label, w.id + ' has a labelled step');
  }
  // Every step is exactly one of the prototype's three kinds: a tap, typing, the world answering,
  // or nothing at all ("Keep it"), so no step can silently do the wrong one.
  for (const w of WALKTHROUGHS) for (const step of w.steps) {
    const kinds = [!!step.ev, !!step.typed, !!step.world].filter(Boolean).length;
    // A step with no event is the prototype's "the dialog was answered with Keep it: nothing happens".
    assert.equal(kinds, step.label === 'Answer: Keep it' ? 0 : 1,
      w.id + ' → “' + step.label + '” has ' + kinds + ' kinds of step');
    if (step.typed) assert.match(step.typed.pill, /^p\d+$/, w.id + ' types into a named pill');
  }
});

// ---- 1 · Paused, ＋, ▶.
test('walkthrough 1: ＋ while paused takes the next words, and ▶ resumes into the new pill', () => {
  const p = play('plus');
  assert.deepEqual(refusals(p), [], 'no step in this walkthrough is refused');

  // Each cut stamps its chunk with the pill in front at that moment.
  assert.deepEqual(transcribes(p), [{ chunk: 1, pill: 'p1' }, { chunk: 2, pill: 'p2' }]);

  assert.equal(pillText(p, 'p1'), 'Testing.', 'the first thought stays in the yellow pill');
  assert.equal(p.state.pills.p1.color, 'yellow');
  assert.equal(pillText(p, 'p2'), 'These words belong in the new pill.', 'the words after ▶ land in the new blue pill');
  assert.equal(p.state.pills.p2.color, 'blue');
  assert.equal(p.state.shown.main, 'p2', 'the box shows the pill that took the last words');
  assert.deepEqual(plain(p.state.order.main), ['p1', 'p2']);
  assert.equal(p.state.recorder.mode, 'paused');
  assert.equal(chunkCount(p), 0, 'both chunks landed and were cleaned');
  for (const pill of Object.values(p.state.pills)) assert.deepEqual(plain(pill.work), [], 'nothing is left running');

  // The cut that did the stamping says so: the second ⏸, the one that lands the words after ▶.
  const pauses = steps(p, '⏸ Pause');
  assert.equal(pauses.length, 2);
  assert.match(pauses[1].notes.join(' '), /Chunk 2 is cut .*blue pill/);
  assert.match(pauses[0].notes.join(' '), /Chunk 1 is cut .*yellow pill/);
  assert.deepEqual(p.inbox, [], 'nothing was sent: this walkthrough only writes');
});

test('walkthrough 1: a second ＋ on an empty box is refused, and the refusal changes nothing', () => {
  const p = page();
  const shown = p.state.shown.main;
  assert.equal(pillText(p, shown), '', 'a fresh page shows one empty pill');
  const again = runOnce(p, { type: 'plus', box: 'main' });
  assert.equal(again.refused, 'The box already shows an empty pill.');
  assert.equal(again.state, p.state, 'the refusal hands back the same state object');
});

// ---- 2 · Nothing entered the box.
test('walkthrough 2: every chunk lands in the pill that was in front at its cut', () => {
  const p = play('where');
  assert.deepEqual(refusals(p), []);
  // 1 and 2 were said in yellow; ＋ cut a chunk with blue in front; the tap on yellow cut again.
  assert.deepEqual(transcribes(p), [
    { chunk: 1, pill: 'p1' },
    { chunk: 2, pill: 'p1' },
    { chunk: 3, pill: 'p2' },
    { chunk: 4, pill: 'p1' },
  ]);
  assert.equal(pillText(p, 'p1'), 'First thought.\n\nSecond thought.\n\nFourth thought.', 'yellow: first, second, fourth');
  assert.equal(pillText(p, 'p2'), 'Third thought.', 'blue: the third, and only the third');
  assert.equal(p.state.shown.main, 'p1', 'the tap shows yellow again');
  assert.equal(p.state.recorder.heard, '', 'the last cut emptied what was heard');
  assert.equal(p.state.recorder.audio, false);
  assert.equal(chunkCount(p), 0);
});

// ---- 3 · The one-tap ✕.
test('walkthrough 3: a pill with words asks first, and Restore brings it back with its words', () => {
  const p = play('delete');
  // Exactly the two unconfirmed ✕ steps are refused, each with its question.
  assert.equal(refusals(p).length, 2);
  for (const step of steps(p, '✕ on the yellow pill')) {
    assert.match(step.refused, /asks first/, 'the delete is refused because the pill holds words');
    assert.ok(step.ask, 'and the view is given a question to put to Dan');
    assert.match(step.ask, /yellow pill/, 'the question names the pill');
    assert.match(step.ask, /6 words/, 'and counts its words');
    assert.equal(step.keptInput, true, 'a refused delete leaves the same state object');
  }
  // "Keep it" ran nothing at all.
  assert.equal(stepOf(p, 'Answer: Keep it').event, null);
  assert.equal(stepOf(p, 'Answer: Keep it').nothing, true);

  // "Yes, delete" puts the pill in the bin and shows a fresh empty pill in its box.
  assert.equal(stepOf(p, 'Answer: Yes, delete').refused, null);
  const deleted = at(p, 'Answer: Yes, delete')[0];
  assert.equal(deleted.bin, 'p1');
  assert.equal(deleted.shown.main, 'p2', 'the box moves on to a fresh pill at once');
  assert.equal(deleted.pills.p2.text, '');

  // Restore returns the same words, in front, and empties the one slot.
  assert.equal(p.state.bin, null);
  assert.equal(p.state.shown.main, 'p1');
  assert.equal(pillText(p, 'p1'), 'a long message I care about');
  assert.deepEqual(plain(p.state.order.main), ['p1']);
  assert.deepEqual(p.inbox, []);
});

test('walkthrough 3: the bin holds one pill, so a second ✕ makes the first unrecoverable', () => {
  const p = play('delete');
  // After Restore the pill is out of the bin; deleting two more pills would leave only the last.
  let state = p.state;
  const go = event => { const out = ComposerCore.reduce(state, event); assert.equal(out.refused, null, out.refused); state = out.state; };
  go({ type: 'plus', box: 'main' });                       // a fresh pill follows the restored one
  go({ type: 'type', pill: state.shown.main, text: 'second pill words here' });
  go({ type: 'delete', pill: 'p1', confirmed: true });      // the restored pill goes to the slot
  assert.equal(state.bin, 'p1');
  const second = state.shown.main;
  go({ type: 'delete', pill: second, confirmed: true });
  assert.equal(state.bin, second, 'the slot now holds the later pill');
  assert.equal(state.pills.p1, undefined, 'the earlier pill is gone for good');
  go({ type: 'restore' });
  assert.equal(state.pills[second].text, 'second pill words here');
  assert.equal(Object.values(state.pills).some(x => x.text === 'a long message I care about'), false);
});

// ---- 4 · The stale status line.
test('walkthrough 4: every status line is derived from the work list and dies with it', () => {
  const p = play('stale');
  assert.deepEqual(refusals(p), []);
  assert.deepEqual(Object.keys(p.state.pills), ['p2'], 'the sent pill left the strip; one fresh empty pill remains');
  assert.equal(status(p, 'p1'), '', 'the sent pill has no status left to go stale');
  assert.equal(status(p, 'p2'), 'Empty');
  assert.equal(p.state.sendingNow, null);
  assert.equal(chunkCount(p), 0);
  assert.equal(p.inbox.length, 1, 'the message arrived once');
  assert.equal(p.inbox[0].sendId, 'saved-id-1');
  assert.equal(p.inbox[0].to, SELECTED);
});

test('walkthrough 4: the line names the running job and then the ones after it, never a stored flag', () => {
  const seen = [];
  const walk = play('stale', (page, step) => {
    if (!page.state.pills.p1) return;
    seen.push({ label: step.label, text: status(page, 'p1') });
  });
  const workAt = label => plain(walk.states.find(x => x.label === label).state.pills.p1.work.map(j => j.kind));
  // Each line names the job running now, and then the jobs still ahead of the Send, in order.
  const line = label => seen.find(x => x.label === label).text;
  assert.match(line('📤 Finish and send'), /Waiting .*Manager-Session-356.*now .*chunk 1 transcribing.*then structure pass.*send/);
  assert.match(line('ElevenLabs sends back chunk 1'), /now .*cleaning chunk 1.*then structure pass.*send/);
  assert.match(line('Chunk 1’s clean-up finishes'), /now .*structure pass running.*then send/);
  assert.match(line('The structure pass finishes'), /On its way to Manager-Session-356/);
  // The same moments in the work list itself: the head advances, the tail keeps its order.
  assert.deepEqual(workAt('📤 Finish and send'), ['chunk', 'structure', 'send']);
  assert.deepEqual(workAt('Chunk 1’s clean-up finishes'), ['structure', 'send']);
  assert.deepEqual(workAt('The structure pass finishes'), ['send']);
});

test('walkthrough 4: the structure pass applied the real engine plan, adding a heading without changing the words', () => {
  const p = play('stale');
  // The chunk clean-up tidied the chunk, then opcStructure.plan applied the pass's heading edit.
  assert.equal(p.inbox[0].text,
    '### Please check the build\n\nPlease check the build and tell me what broke.');
  // The pass answered with one heading op, and the engine applied it (the pill's words kept).
  const heading = at(p, 'Chunk 1’s clean-up finishes')[0];
  const applied = p.log.find(e => e.label === 'The structure pass finishes');
  assert.equal(applied.event.type, 'jobDone');
  assert.equal(applied.event.result.length, 1);
  assert.equal(applied.event.result[0].op, 'heading');
  assert.equal(heading.pills.p1.text, 'Please check the build and tell me what broke.');
  assert.equal(p.state.pills.p1, undefined, 'the pill is gone with its line');
});

// ---- 5 · Two turns at once.
test('walkthrough 5: two pills work at once, but one Send goes at a time and the second waits', () => {
  const p = play('turns');
  assert.deepEqual(refusals(p), []);
  assert.deepEqual(transcribes(p), [{ chunk: 1, pill: 'p1' }, { chunk: 2, pill: 'p2' }]);

  const waiting = [];
  play('turns', (pg, step) => {
    for (const pill of Object.values(pg.state.pills)) {
      const line = ComposerCore.status(pg.state, pill.id);
      if (/waits: another pill is on its way/.test(line)) waiting.push({ label: step.label, id: pill.id, head: pill.work[0]?.stage });
    }
  });
  assert.ok(waiting.length > 0, 'the second pill’s status says it waits');
  assert.equal(waiting.find(x => x.label === 'Blue’s structure pass finishes').id, 'p2');
  assert.ok(waiting.every(x => x.head !== 'sending'), 'the waiting pill is never the one actually sending');

  assert.deepEqual(p.inbox.map(m => m.sendId), ['saved-id-1', 'saved-id-2'], 'the ids were minted in send order');
  assert.deepEqual(p.inbox.map(m => m.text), ['First message.', 'Second message.']);
  assert.equal(sends(p).length, 2, 'both pills emitted exactly one Send effect');
  assert.deepEqual(Object.keys(p.state.pills), ['p3'], 'both sent pills left; one fresh empty pill remains');
});

// ---- 6 · Tap a sending pill while recording.
test('walkthrough 6: tapping a sending pill while recording opens a fresh pill for the new words', () => {
  const p = play('frozen');
  assert.deepEqual(refusals(p), []);
  // The first recorded words went to a fresh pill (p2); the tap then cut chunk 2 into p2, so
  // the later words opened p3, which is what Dan sees.
  assert.deepEqual(transcribes(p), [{ chunk: 1, pill: 'p2' }, { chunk: 2, pill: 'p3' }]);
  assert.equal(p.state.pills.p1, undefined, 'the sending pill left after delivery');
  assert.equal(p.inbox.length, 1);
  assert.equal(p.inbox[0].text, 'message one');
  assert.equal(p.inbox[0].sendId, 'saved-id-1');
  assert.equal(pillText(p, 'p2'), 'A note to self.');
  assert.equal(pillText(p, 'p3'), 'More words.');
  assert.equal(p.state.shown.main, 'p3', 'the last words are in the pill Dan sees');
  assert.equal(p.state.recorder.mode, 'recording', 'this walkthrough is still recording at its end');
  for (const pill of Object.values(p.state.pills)) assert.equal(pill.phase, 'writing');
});

// ---- 7 · Reply.
test('walkthrough 7: Reply is one more box, and its pills join into one message', () => {
  const p = play('reply');
  assert.deepEqual(refusals(p), []);
  assert.deepEqual(plain(p.state.order['reply:t1']), [], 'the Reply’s pills all left with the sent reply');
  const sent = at(p, 'Send the reply')[0];
  assert.deepEqual(plain(sent.order['reply:t1']), ['p2', 'p4'], 'the blocks joined into one pill that went on its way, with the instruction');
  assert.deepEqual(plain(p.state.order.main), ['p1']);
  assert.equal(pillText(p, 'p1'), '', 'the main chat’s pill never took a word of it');

  assert.equal(p.inbox.length, 1, 'one reply was delivered');
  const message = p.inbox[0];
  assert.equal(message.to, REPLY_TO, 'the destination captured when Reply opened is where it went');
  assert.ok(message.text.startsWith(WRITER_BLOCKS[0]), 'the first block starts the reply');
  assert.match(message.text, /\n\n---\n\n### The fix\n> Summary: the prefix is now pinned\.\n\nThanks for the fix\.\n\n---\n\nAnd thank it for the fix\.$/);
  assert.equal((message.text.match(/\n\n---\n\n/g) || []).length, 2, 'three parts, two joins');
  assert.equal(message.sendId, 'saved-id-1');
  assert.equal(p.state.stack.includes('reply:t1'), false, 'the Reply closed when it sent');
  assert.equal(p.state.pills.p2, undefined, 'the instruction left with the sent reply');
});

test('walkthrough 7: words said while the block writer runs open their own pill in the Reply', () => {
  const p = play('reply');
  assert.equal(stepOf(p, '✍️ Write blocks').refused, null);
  // The instruction was frozen for the writer, so ▶ resumed into a fresh arrow of the Reply.
  const resumed = stepOf(p, '▶ Resume');
  assert.equal(resumed.refused, null);
  const notes = p.log.flatMap(entry => entry.notes).join('\n');
  assert.match(notes, /is frozen; a fresh .*pill takes the new words/, 'the core opened a fresh pill rather than holding words out of view');
  // The run after the cut: the fresh pill is shown in the Reply and holds the later words.
  const landed = at(p, 'Run all background work')[1];
  assert.equal(landed.shown['reply:t1'], 'p3');
  assert.equal(landed.pills.p3.text, 'And thank it for the fix.');
  assert.equal(landed.pills.p2.phase, 'writing', 'the instruction is free again once the writer finished');
  // The writer made exactly two block pills, between the instruction and the later words.
  const afterWriter = at(p, 'The block writer finishes')[0];
  assert.deepEqual(plain(afterWriter.order['reply:t1']), ['p2', 'p4', 'p5', 'p3']);
  assert.equal(afterWriter.pills.p4.role, 'block');
  assert.equal(afterWriter.pills.p5.role, 'block');
  assert.equal(afterWriter.pills.p3.role, null, 'the later words are not a block');
});

// ---- 8 · A note while recording.
test('walkthrough 8: the note keeps its words, closes on Save, and the save finishes in the background', () => {
  const p = play('note');
  assert.deepEqual(refusals(p), []);
  // Three cuts: main (p1), the note (p2), main again (p1).
  assert.deepEqual(transcribes(p), [{ chunk: 1, pill: 'p1' }, { chunk: 2, pill: 'p2' }, { chunk: 3, pill: 'p1' }]);
  assert.equal(pillText(p, 'p1'), 'Main chat words.\n\nBack to the chat.');
  assert.equal(p.state.shown.main, 'p1');

  assert.equal(p.inbox.length, 1);
  assert.equal(p.inbox[0].to, NOTE_TO, 'the note saved to the route captured when it opened');
  assert.equal(p.inbox[0].text, 'A note for myself about the cache.');
  assert.equal(p.state.stack.includes('note:t1'), false, 'the note window closed at the Save tap');
  assert.deepEqual(plain(p.state.order['note:t1']), [], 'no note pill is left behind');
  assert.equal(p.state.pills.p1.phase, 'writing', 'the main box never went to the note');
  assert.deepEqual(plain(p.state.pills.p1.work), []);
});

test('walkthrough 8: the note’s words are still there when it is reopened before Save', () => {
  const p = play('note');
  const reopened = steps(p, '📝 Open the note again')[0];
  assert.equal(reopened.refused, null);
  // Read the state right then: the Save tap that follows closes the note again.
  const justOpened = at(p, '📝 Open the note again')[0];
  assert.deepEqual(plain(justOpened.stack), ['main', 'note:t1']);
  assert.equal(justOpened.shown['note:t1'], 'p2', 'the note shows the pill that holds its words');
  assert.equal(justOpened.pills.p2.text, 'A note for myself about the cache.');
});

// ---- 9 · Reload while sending.
test('walkthrough 9: a reload mid-send comes back failed with its saved id, and Send again delivers once', () => {
  const p = play('reload');
  assert.deepEqual(refusals(p), []);

  // Reload restores the pill and runs nothing: the only effect it asks for is the save.
  const reload = stepOf(p, '⟳ Reload the page');
  assert.deepEqual(reload.effects, [{ do: 'save' }]);
  // Read the restored state as it stood right after the reload, before the retry changes it.
  const restored = at(p, '⟳ Reload the page')[0];
  const p1 = restored.pills.p1;
  assert.ok(p1, 'the pill came back from the snapshot');
  assert.equal(p1.phase, 'failed', 'a pill that was on its way comes back failed, not sending');
  assert.equal(p1.sendId, 'saved-id-1', 'the saved send id survives the reload');
  assert.equal(p1.to, SELECTED, 'so does where it was going');
  assert.match(p1.note, /may have arrived/i);
  assert.equal(restored.sendingNow, null, 'nothing is on its way after a reload');
  assert.deepEqual(Object.keys(restored.chunks), [], 'the snapshot carries no chunk');
  // The retry is typed back in and sent again from the same pill, with the same id.
  assert.equal(at(p, 'Tap the yellow pill')[0].shown.main, 'p1');

  // Both sends used the same id, and the inert inbox has the message exactly once.
  assert.deepEqual(sends(p).map(x => ({ to: x.to, sendId: x.sendId })), [
    { to: SELECTED, sendId: 'saved-id-1' },
    { to: SELECTED, sendId: 'saved-id-1' },
  ]);
  assert.equal(p.inbox.length, 1, 'the reload stand-in received it once, not twice');
  assert.equal(p.inbox[0].sendId, 'saved-id-1');
  assert.equal(p.inbox[0].text, 'important: ship the fix today');
  assert.equal(p.state.pills.p1, undefined, 'after the acknowledgement the pill leaves');
  assert.deepEqual(plain(p.state.order.main), ['p3'], 'only the fresh pill the send opened is left');
});

// ---- 10 · Changing a pill that waits is refused.
test('walkthrough 10: typing into and deleting a waiting pill are refused; Cancel send gives it back', () => {
  const p = play('illegal');
  assert.equal(refusals(p).length, 2, 'exactly the two illegal taps are refused');
  assert.match(stepOf(p, 'Try typing into the yellow pill').refused, /waiting.*Cancel send/,
    'the refusal names the way out: ✕ Cancel send');
  assert.match(stepOf(p, 'Try ✕ on the yellow pill').refused, /waiting/i,
    'a waiting pill cannot be deleted either');
  assert.equal(stepOf(p, 'Try ✕ on the yellow pill').ask, null, 'a frozen pill never asks: it is simply refused');
  assert.equal(stepOf(p, 'Try typing into the yellow pill').keptInput, true);
  assert.equal(stepOf(p, 'Try ✕ on the yellow pill').keptInput, true);

  // Cancel send makes the pill Dan’s again: the words stay; the destination is dropped with the send.
  const cancelled = stepOf(p, '✕ Cancel send');
  assert.equal(cancelled.refused, null);
  assert.equal(p.state.pills.p1.phase, 'writing');
  assert.equal(p.state.pills.p1.to, null);
  assert.equal(p.state.pills.p1.sendId, null);

  // The chunk cut before the Send still landed in that same pill, after the cancel.
  assert.deepEqual(transcribes(p), [{ chunk: 1, pill: 'p1' }]);
  assert.equal(pillText(p, 'p1'), '### Deploy the new build\n\ndeploy the new build and run the tests');
  assert.equal(p.inbox.length, 0, 'a cancelled Send delivers nothing');
  assert.deepEqual(sends(p), [], 'no Send effect was ever emitted');
  assert.equal(p.state.pills.p1.sendId, null);
});

// ---- 11 · Two tabs.
test('walkthrough 11: the second tab is read-only, and taking the pills back restores typing', () => {
  const p = play('tabs');
  assert.equal(refusals(p).length, 1, 'only the typing in the non-owning tab is refused');
  assert.equal(refusals(p)[0].label, 'Try typing here');
  assert.match(refusals(p)[0].refused, /another tab|Take (the pills|them) back/i);
  assert.equal(stepOf(p, 'Try typing here').keptInput, true);
  assert.equal(stepOf(p, 'Open /m in a second tab').refused, null, 'opening the second tab is not itself a refusal');

  assert.equal(p.state.owner, true, 'after Take the pills back this tab owns the pills');
  assert.equal(pillText(p, 'p1'), 'draft in this tab more', 'typing works again, appending to the same pill');
  assert.equal(stepOf(p, 'Type “more”').refused, null);
});

// ---- 12 · A chunk that does not come back.
test('walkthrough 12: a failed chunk holds the pill’s list, ↻ retries it, and both land in order', () => {
  const p = play('retry');
  assert.deepEqual(refusals(p), []);
  // Chunk 1 was cut, failed, retried; both chunks then landed in their order.
  assert.deepEqual(transcribes(p), [{ chunk: 1, pill: 'p1' }, { chunk: 2, pill: 'p1' }, { chunk: 1, pill: 'p1' }]);
  assert.equal(pillText(p, 'p1'), 'One.\n\nTwo.');
  assert.deepEqual(plain(p.state.pills.p1.work), []);
  assert.equal(chunkCount(p), 0);
  assert.deepEqual(p.inbox, []);
});

test('walkthrough 12: while chunk 1 is failed nothing later lands, and the line names the ↻', () => {
  const lines = [];
  play('retry', (p, step) => {
    if (step.label === 'ElevenLabs fails chunk 1 (three tries)') {
      lines.push({ text: status(p, 'p1'), chunk2: p.state.chunks[2] && p.state.chunks[2].status, words: pillText(p, 'p1') });
    }
  });
  assert.equal(lines.length, 1);
  assert.match(lines[0].text, /↻ chunk 1 failed.*rest waits.*then .*chunk 2 transcribing/);
  assert.equal(lines[0].words, '', 'nothing from chunk 1 or 2 has landed yet');
});

// ---- Across all twelve.
test('no walkthrough refuses an ordinary step: only 3, 10 and 11 expect a refusal', () => {
  const expected = { delete: 2, illegal: 2, tabs: 1 };
  for (const w of WALKTHROUGHS) {
    const p = play(w.id);
    assert.equal(refusals(p).length, expected[w.id] || 0,
      w.id + ' refused ' + refusals(p).length + ' step(s): ' + JSON.stringify(refusals(p)));
    for (const entry of p.log) {
      if (entry.refused) assert.equal(entry.keptInput, true, w.id + ' → ' + entry.label + ': a refusal changed the state');
    }
  }
});

test('every walkthrough ends with no background work left and nothing in flight', () => {
  for (const w of WALKTHROUGHS) {
    const p = play(w.id);
    assert.equal(chunkCount(p), 0, w.id + ' left a chunk behind');
    for (const [id, pill] of Object.entries(p.state.pills)) {
      assert.deepEqual(plain(pill.work), [], w.id + ' left work on ' + id);
      assert.ok(['writing', 'failed', 'sending', 'waiting'].includes(pill.phase), w.id + ' ended in an unknown phase');
    }
    assert.equal(p.state.sendingNow, null, w.id + ' left a Send in flight');
    // One tab owns the words, except in walkthrough 11, which leaves them taken back by this one.
    assert.equal(typeof p.state.owner, 'boolean', w.id + ' leaves the one-tab owner flag set');
  }
});

test('every step of every walkthrough reduced a frozen input: the core never writes to the state it was given', () => {
  // `apply` deep-freezes the incoming state before every call, so a core that mutated it in place
  // would throw. Each walkthrough therefore proves immutability for its own events as it runs.
  for (const w of WALKTHROUGHS) {
    const p = play(w.id);
    assert.ok(p.steps.length === w.steps.length, w.id + ' ran every step');
  }
  // And a successful step never hands back the same object as a refusal would: the input is kept intact.
  const p = page();
  const before = p.state;
  deepFreeze(before);
  const out = ComposerCore.reduce(before, { type: 'type', pill: 'p1', text: 'one two three' });
  assert.equal(out.refused, null);
  assert.notEqual(out.state, before, 'a real change returns a new state object');
  assert.equal(before.pills.p1.text, '', 'the input state still holds its old words');
  assert.equal(Object.isFrozen(before), true, 'and it was frozen throughout');
});

test('the destination captured at a Send is the one the effect carries, even if the Manager changes after', () => {
  let state = ComposerCore.initial({ selected: 'Manager-356' });
  const go = event => {
    const out = ComposerCore.reduce(state, event, { sendId: () => 'id-fixed' });
    assert.equal(out.refused, null, out.refused);
    state = out.state;
    return out;
  };
  go({ type: 'type', pill: 'p1', text: 'first message to the Manager' });
  const sent = go({ type: 'send', pill: 'p1', to: { title: 'Manager 356', executionId: 'exec-356' } });
  assert.deepEqual(plain(sent.effects.find(x => x.job === 'send').to), { title: 'Manager 356', executionId: 'exec-356' });
  // A later selection cannot re-target a pill that failed and is sent again.
  go({ type: 'jobFailed', pill: 'p1', reason: 'refused' });
  go({ type: 'select', manager: 'Manager-999' });
  const again = go({ type: 'send', pill: 'p1' });
  assert.deepEqual(plain(again.effects.find(x => x.job === 'send').to), { title: 'Manager 356', executionId: 'exec-356' });
  assert.equal(again.effects.find(x => x.job === 'send').sendId, 'id-fixed');
});

test('the real structure engine decides: a heading edit applies, a word-changing edit is skipped', () => {
  assert.deepEqual(structureOps(''), []);
  assert.deepEqual(structureOps('just one short'), [], 'a passage too short to anchor gets no op');
  const drive = (answer) => {
    let state = ComposerCore.initial({ selected: SELECTED });
    const go = event => {
      const out = ComposerCore.reduce(state, event);
      assert.equal(out.refused, null, out.refused);
      state = out.state;
      return out;
    };
    go({ type: 'record' });
    go({ type: 'say', words: 'deploy the new build today' });
    go({ type: 'finish', send: false });
    go({ type: 'heard', chunk: 1, text: 'deploy the new build today' });
    const clean = state.pills.p1.work[0];
    go({ type: 'jobDone', pill: 'p1', jobId: clean.id, result: 'Deploy the new build today.' });
    const pass = state.pills.p1.work[0];
    assert.equal(pass.kind, 'structure');
    go({ type: 'jobDone', pill: 'p1', jobId: pass.id, result: answer });
    assert.deepEqual(plain(state.pills.p1.work), [], 'the pass ended either way');
    return state.pills.p1.text;
  };
  // A heading over a 4-word anchor is a structure op: the word guard reads Dan's words unchanged,
  // so opcStructure.plan applies it (the heading line is not words).
  assert.equal(drive([{ op: 'heading', find: 'Deploy the new build', replace: '### A different title\n\nDeploy the new build' }]),
    '### A different title\n\nDeploy the new build today.');
  // The same anchor rewritten to say something else fails the word guard, and the words stay.
  assert.equal(drive([{ op: 'heading', find: 'Deploy the new build', replace: '### Ship it now\n\nDelay the new build' }]),
    'Deploy the new build today.', 'the word-changing edit was skipped by the engine');
  // An anchor too short for the engine is skipped too.
  assert.equal(drive([{ op: 'heading', find: 'Deploy the', replace: '### Deploy\n\nDeploy the' }]),
    'Deploy the new build today.');
});
