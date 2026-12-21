const test = require('node:test');
const assert = require('node:assert/strict');
const {page, settle} = require('./dictation-scopes-fixture.cjs');

const key = 'item:claude:sess1@core-reply';
const BOX = 'reply:' + key;
const input = (f, text) => {const box = f.q('textarea'); box.value = text; box.fire('input'); return box;};
function open(f) {
  assert.equal(f.ctx.opcReply.open({star: {key}, who: 'assistant', text: 'Ship the fix.'}), true);
  return f.ctx.opcComposer.get();
}
const uniqueChips = f => {
  const seen = new Set(), out = [];
  for (const chip of f.document.body.querySelectorAll('.opc-plan-pill')) {
    if (seen.has(chip.dataset.blockId)) continue;
    seen.add(chip.dataset.blockId); out.push(chip);
  }
  return out;
};
const TWO_TOPIC_PLAN = JSON.stringify({
  blocks: [
    {id: 'b1', kind: 'words', heading: 'First', ranges: [[1, 1]], glue: []},
    {id: 'b2', kind: 'words', heading: 'Second', ranges: [[2, 2]], glue: []},
  ],
  omit: [], feedback: null,
});
const waitForPlan = async (f, c) => {await f.advance(1600); await c.settled();};

test('Reply close and reopen recover its current words on its own surface without an old import', () => {
  const f = page(), c = open(f);
  input(f, 'Recover these Reply words.');
  const id = c.state().shown[BOX];
  f.ctx.opcReply.close();
  assert.equal(f.ctx.opcReply.waiting(key), true);
  assert.ok(!f.q('.opc-reply'));
  open(f);
  assert.equal(c.state().shown[BOX], id);
  assert.equal(f.q('textarea').value, 'Recover these Reply words.');
  const saved = JSON.parse(f.ctx.localStorage.getItem('pane_composer_v1')).snapshot;
  assert.equal(saved.pills.find(p => p.id === id).text, 'Recover these Reply words.');
});

test('a new page restores the Reply words and planned pills on their own surface, keeps the excluded pill out, and starts no work', async () => {
  const store = new Map();
  const first = page({storage: store, planText: TWO_TOPIC_PLAN});
  const c = open(first);
  input(first, 'First point.\nSecond point.');
  await waitForPlan(first, c);
  let chips = uniqueChips(first);
  assert.equal(chips.length, 2);
  assert.equal(first.q('.opc-note-save').textContent, 'Send · 2');
  chips[1].fire('contextmenu');
  assert.equal(chips[1].dataset.selected, 'false');
  assert.equal(first.q('.opc-note-save').textContent, 'Send · 1');
  first.ctx.opcReply.close();
  await c.destroy();

  const next = page({storage: store});
  const restored = next.ctx.opcComposer.get();
  assert.equal(next.ctx.opcReply.waiting(key), true);
  assert.equal(next.state.events.length, 0);
  assert.equal(next.state.sends.length, 0);
  assert.equal(next.state.fetches.length, 0);
  open(next);
  assert.equal(next.q('textarea').value, 'First point.\nSecond point.');
  chips = uniqueChips(next);
  assert.equal(chips.length, 2);
  assert.equal(chips[0].dataset.selected, 'true');
  assert.equal(chips[1].dataset.selected, 'false');
  assert.equal(next.q('.opc-note-save').textContent, 'Send · 1');
  assert.equal(next.state.events.length, 0, 'reload starts no structure or plan pass');
  assert.equal(next.state.fetches.length, 0);
  next.q('.opc-note-save').click();
  await restored.settled();
  assert.equal(next.state.sends.length, 1);
  assert.equal(next.state.sends[0], 'First point.');
  assert.equal(next.ctx.opcReply.waiting(key), false);
});

test('Reply failed Send retains its id and frozen submittedPayload; retry reuses both without re-planning', async () => {
  let fail = true;
  const seen = [], f = page({
    beforeSend: context => {
      seen.push(context);
      return fail ? {acknowledged: false, reason: 'inert uncertain reply'} : {acknowledged: true};
    },
  });
  const c = open(f);
  input(f, 'Exact reply words.');
  await waitForPlan(f, c);
  assert.equal(f.state.plans.length, 1);
  assert.equal(f.q('.opc-note-save').textContent, 'Send · 1');
  f.q('.opc-note-save').click();
  await c.settled();
  assert.equal(seen.length, 1);
  assert.equal(f.ctx.opcReply.isOpen(), false);
  const failed = Object.values(c.state().pills).find(p => p.box === BOX);
  assert.equal(failed.phase, 'failed');
  assert.equal(failed.text, 'Exact reply words.');
  assert.ok(failed.sendId);
  const retained = failed.sendId, original = failed.text, payload = failed.meta.submittedPayload;
  assert.ok(payload, 'the selected plan is frozen for retry');
  assert.deepEqual(payload.plan, failed.meta.plan);
  assert.deepEqual(payload.selectedById, failed.meta.selectedById);
  assert.equal(payload.snapshotText, 'Exact reply words.');
  assert.equal(seen[0].sendId, retained);
  assert.match(seen[0].text, /Exact reply words\./);
  assert.equal(f.state.sends.length, 1);

  open(f);
  assert.equal(f.q('textarea').value, original);
  fail = false;
  f.q('.opc-note-save').click();
  await c.settled();
  assert.equal(seen.length, 2);
  assert.equal(seen[1].sendId, retained);
  assert.deepEqual(seen[1].submittedPayload, payload);
  assert.equal(seen[1].text, seen[0].text);
  assert.equal(f.state.plans.length, 1, 'retry uses the frozen plan and runs no planner pass');
  assert.equal(c.state().pills[failed.id], undefined);
  assert.equal(f.ctx.opcReply.waiting(key), false);
  assert.equal(f.state.sends.length, 2);
});

for (const [name, sheet] of [['desktop', false], ['phone', true]]) {
  test(`Reply Delete and Restore keep the single pill’s newest words across reload, ${name}`, async () => {
    const store = new Map(), f = page({storage: store});
    f.ctx.opcReply.configure({sheet});
    const c = open(f);
    input(f, 'New reply words.');
    const first = c.state().shown[BOX];
    f.q('.opc-reply-delete').click();
    assert.equal(c.state().bin, first);
    assert.equal(c.state().pills[first].text, 'New reply words.');
    assert.equal(c.state().order[BOX].includes(first), false);
    assert.equal(f.q('textarea').value, '');
    assert.equal(f.q('.dr-restore').hidden, false);
    f.q('.dr-restore').click();
    assert.equal(c.state().bin, null);
    assert.equal(c.state().shown[BOX], first);
    assert.equal(c.state().pills[first].text, 'New reply words.');
    assert.deepEqual([...c.state().order[BOX]], [first]);
    assert.equal(f.q('textarea').value, 'New reply words.');
    assert.equal(f.q('.dr-restore').hidden, true);
    f.ctx.opcReply.close();
    await c.destroy();
    const next = page({storage: store});
    next.ctx.opcReply.configure({sheet});
    assert.equal(next.ctx.opcReply.waiting(key), true);
    assert.equal(next.state.events.length, 0);
    open(next);
    assert.equal(next.q('textarea').value, 'New reply words.');
  });

  test(`Reply stale tab refuses a reverted write; take-back reads the latest snapshot, ${name}`, async () => {
    const store = new Map(), a = page({storage: store});
    a.ctx.opcReply.configure({sheet});
    assert.equal(a.ctx.opcReply.open({star: {key}, who: 'assistant', text: 'The turn being answered.'}), true);
    const ca = a.ctx.opcComposer.get();
    input(a, 'From tab A.');
    const b = page({storage: store});
    b.ctx.opcReply.configure({sheet});
    assert.equal(b.ctx.opcReply.open({star: {key}, who: 'assistant', text: 'The turn being answered.'}), true);
    const cb = b.ctx.opcComposer.get();
    input(b, 'From tab B.');
    assert.equal(cb.state().pills[cb.state().shown[BOX]].text, 'From tab B.');
    const before = store.get('pane_composer_v1');
    const refused = ca.type(ca.state().shown[BOX], 'An obsolete write must not win.');
    assert.match(refused.refused, /another tab/);
    assert.equal(store.get('pane_composer_v1'), before);
    assert.equal(ca.state().owner, false);
    ca.takeBack();
    assert.equal(ca.state().owner, true);
    assert.equal(a.ctx.opcReply.open({star: {key}, who: 'assistant', text: 'The turn being answered.'}), true);
    assert.equal(a.q('textarea').value, 'From tab B.');
    assert.equal(ca.state().pills[ca.state().shown[BOX]].text, 'From tab B.');
    input(a, 'From A after take-back.');
    const refusedB = cb.type(cb.state().shown[BOX], 'Stale B must not win either.');
    assert.match(refusedB.refused, /another tab/);
    assert.equal(ca.state().pills[ca.state().shown[BOX]].text, 'From A after take-back.');
    const saved = JSON.parse(store.get('pane_composer_v1')).snapshot;
    assert.equal(saved.pills.find(p => p.id === ca.state().shown[BOX]).text, 'From A after take-back.');
    assert.ok(!saved.pills.some(p => p.text.includes('obsolete') || p.text.includes('Stale B')));
  });
}

test('Reply emptied current words never resurrect after reload; the one bin slot is not another current version', async () => {
  const store = new Map(), f = page({storage: store});
  const c = open(f);
  input(f, 'New reply words.');
  f.q('.opc-reply-delete').click();
  assert.equal(f.q('textarea').value, '');
  f.ctx.opcReply.close();
  await c.destroy();
  for (let n = 0; n < 2; n++) {
    const next = page({storage: store});
    assert.equal(next.ctx.opcReply.waiting(key), false);
    open(next);
    assert.equal(next.q('textarea').value, '');
    assert.equal(next.state.events.length, 0);
    const saved = JSON.parse(store.get('pane_composer_v1')).snapshot;
    assert.ok(saved.bin);
    assert.equal(saved.pills.find(p => p.id === saved.bin).text, 'New reply words.');
    assert.ok(saved.order[BOX].every(id => !saved.pills.find(p => p.id === id).text));
    next.ctx.opcReply.close();
    await next.ctx.opcComposer.get().destroy();
  }
});

test('Reply recorder cleans each chunk, runs idle structure then the block planner, and Send delivers the assembled pills with no extra LLM call', async () => {
  const cleaned = text => text.match(/<transcription>\n([\s\S]*?)\n<\/transcription>/)?.[1] || '';
  const planText = JSON.stringify({
    blocks: [{id: 'b1', kind: 'related', heading: 'Topic', summary: 'The assistant says the keyboard button stays big while idle.', ranges: [[1, 4]], glue: []}],
    omit: [], feedback: null,
  });
  const f = page({
    refineText: cleaned,
    planText,
    structureOps: said => said.includes('Second chunk.')
      ? [{op: 'heading', find: 'First chunk.\n\nSecond chunk.', replace: '## First topic\nFirst chunk.\n\nSecond chunk.'}]
      : [],
  });
  const c = open(f);
  f.replyDictation('First chunk.');
  c.record(); await c.settled();
  f.talk(); c.pause(); await c.settled();
  f.replyDictation('Second chunk.');
  c.resume(); await c.settled();
  f.talk(); c.pause(); await c.settled();
  assert.deepEqual(f.state.events, [
    'refine', 'structure entered', 'structure finished', 'plan',
    'refine', 'structure entered', 'structure finished', 'plan',
  ]);
  assert.equal(f.bodies('refine').length, 2);
  assert.equal(f.bodies('structure').length, 2);
  assert.equal(f.bodies('plan').length, 2);
  assert.equal(f.q('textarea').value, '## First topic\nFirst chunk.\n\nSecond chunk.');
  assert.equal(f.state.sends.length, 0);
  const chips = uniqueChips(f);
  assert.equal(chips.length, 1);
  assert.equal(chips[0].querySelector('.opc-plan-pill-label').textContent, 'Topic');
  assert.equal(f.q('.opc-note-save').textContent, 'Send · 1');
  // Send from the paused recorder flushes Finish and sends the clean box without another LLM pass.
  f.q('.opc-note-save').click();
  await c.settled();
  assert.equal(f.bodies('refine').length + f.bodies('structure').length + f.bodies('plan').length, 6);
  assert.equal(f.state.sends.length, 1);
  assert.match(f.state.sends[0], /↩ REPLY TO AN EARLIER MESSAGE/);
  assert.match(f.state.sends[0], /Summary of what I am replying to/);
  assert.match(f.state.sends[0], /## First topic\nFirst chunk\.\n\nSecond chunk\./);
  assert.equal(c.state().recorder.mode, 'off');
  assert.equal(f.ctx.opcReply.waiting(key), false);
});

test('a failed final plan on dirty Send keeps the exact words, sends nothing, and reopens with the visible reason', async () => {
  const f = page({planText: '{"blocks": "not-an-array"}'});
  const c = open(f);
  input(f, 'Keep these words on failure.');
  f.q('.opc-note-save').click();
  await c.settled();
  assert.equal(f.state.sends.length, 0);
  assert.equal(f.ctx.opcReply.isOpen(), false);
  const pill = Object.values(c.state().pills).find(p => p.box === BOX);
  assert.equal(pill.phase, 'writing');
  assert.equal(pill.text, 'Keep these words on failure.');
  assert.equal(pill.sendId, null);
  assert.equal(pill.work.length, 0);
  assert.match(pill.note, /block planner failed/i);
  assert.match(pill.note, /words kept/);
  assert.ok(f.state.notices.some(row => /block planner failed/i.test(row.text) && row.error));
  assert.equal(f.ctx.opcReply.waiting(key), true);
  open(f);
  assert.equal(f.q('textarea').value, 'Keep these words on failure.');
  assert.match(f.q('.opc-note-status').textContent, /block planner failed/i);
  assert.equal(f.q('.opc-note-status').dataset.error, 'true');
});

test('a failed background plan keeps the exact words and reports a red reason without sending', async () => {
  const f = page({planText: 'not json at all'});
  const c = open(f);
  input(f, 'Background words stay.');
  await waitForPlan(f, c);
  const pill = c.state().pills[c.state().shown[BOX]];
  assert.equal(pill.phase, 'writing');
  assert.equal(pill.text, 'Background words stay.');
  assert.match(pill.note, /block planner failed/i);
  assert.match(pill.note, /words kept/);
  assert.equal(f.state.sends.length, 0);
  assert.equal(f.q('textarea').value, 'Background words stay.');
  assert.match(f.q('.opc-note-status').textContent, /block planner failed/i);
  assert.equal(f.q('.opc-note-status').dataset.error, 'true');
  assert.equal(f.q('.opc-structure-bar').hidden, false);
});

test('Cancel send while the final structure and plan are pending keeps the exact words and sends nothing', async () => {
  let releaseStructure, releasePlan;
  const f = page({
    beforeStructure: () => new Promise(resolve => {releaseStructure = resolve;}),
    beforePlan: () => new Promise(resolve => {releasePlan = resolve;}),
  });
  const c = open(f);
  input(f, 'Cancel these words without losing them.');
  f.q('.opc-note-save').click();
  await settle();
  const pill = Object.values(c.state().pills).find(p => p.box === BOX);
  assert.equal(pill.phase, 'waiting');
  assert.deepEqual([...pill.work].map(job => job.kind), ['structure', 'plan', 'send']);
  assert.equal(typeof releaseStructure, 'function');
  const out = c.cancelSend(pill.id);
  assert.equal(out.refused, null);
  assert.equal(c.state().pills[pill.id].phase, 'writing');
  assert.deepEqual([...c.state().pills[pill.id].work].map(job => job.kind), ['structure', 'plan']);
  releaseStructure();
  await settle(300);
  assert.equal(typeof releasePlan, 'function');
  assert.equal(f.state.sends.length, 0, 'the structure pass is not an acknowledgement');
  releasePlan();
  await c.settled();
  assert.equal(f.state.sends.length, 0, 'the cancelled Send stays cancelled when its final plan lands');
  assert.equal(c.state().pills[pill.id].phase, 'writing');
  assert.equal(c.state().pills[pill.id].text, 'Cancel these words without losing them.');
  assert.equal(f.ctx.opcReply.waiting(key), true);
  open(f);
  assert.equal(f.q('textarea').value, 'Cancel these words without losing them.');
  assert.equal(f.q('.opc-note-save').textContent, 'Send · 1');
  f.q('.opc-note-save').click();
  await c.settled();
  assert.equal(f.state.sends.length, 1);
  assert.match(f.state.sends[0], /Cancel these words without losing them\./);
  assert.equal(f.state.plans.length, 1, 'the landed plan is reused; retry runs no second plan');
});
