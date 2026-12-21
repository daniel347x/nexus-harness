const test = require('node:test');
const assert = require('node:assert/strict');
const {page, settle} = require('./dictation-scopes-fixture.cjs');

for (const variant of ['open', 'structure', 'plan']) {
  test(`Reply Send admission with its dirty ${variant} wait keeps one saved submission until the acknowledgement`, async () => {
    let releaseStructure, releasePlan, acknowledge, admission;
    const key = 'item:claude:sess1@admission-' + variant, box = 'reply:' + key;
    const f = page({
      beforeStructure: () => new Promise(resolve => {releaseStructure = resolve;}),
      beforePlan: () => new Promise(resolve => {releasePlan = resolve;}),
      beforeSend: context => new Promise(resolve => {
        const snapshot = JSON.parse(f.ctx.localStorage.getItem('pane_composer_v1')).snapshot;
        admission = {context, snapshot, live: JSON.parse(JSON.stringify(f.ctx.opcComposer.get().state()))};
        acknowledge = resolve;
      }),
    });
    const open = () => f.ctx.opcReply.open({star: {key}, who: 'assistant', text: 'The earlier turn.'});
    open();
    const c = f.ctx.opcComposer.get(), main = c.state().shown.main;
    const boxEl = f.q('textarea'); boxEl.value = 'The answer, unfinished plan yet.'; boxEl.fire('input');
    f.q('.opc-note-save').click();
    await settle();
    assert.equal(f.ctx.opcReply.isOpen(), false);
    assert.equal(f.state.sends.length, 0);
    const sourceId = Object.values(c.state().pills).find(p => p.box === box).id;
    assert.equal(c.state().pills[sourceId].phase, 'waiting');
    assert.equal(c.state().pills[sourceId].text, 'The answer, unfinished plan yet.');
    assert.deepEqual([...c.state().pills[sourceId].work].map(job => job.kind), ['structure', 'plan', 'send']);
    assert.equal(typeof releaseStructure, 'function');
    // Reopening while the Send waits shows a fresh empty pill; the saved submission stays frozen on its own pill.
    open();
    const meanwhile = c.state().shown[box];
    assert.notEqual(meanwhile, sourceId);
    assert.equal(c.state().pills[meanwhile].text, '');
    assert.equal(c.state().pills[sourceId].phase, 'waiting');
    if (variant === 'open') {
      const boxNow = f.q('textarea'); boxNow.value = 'Meanwhile words stay in the fresh pill.'; boxNow.fire('input');
      assert.equal(c.state().pills[sourceId].text, 'The answer, unfinished plan yet.');
    }
    if (variant === 'structure') f.ctx.opcReply.close();
    releaseStructure();
    await settle(300);
    assert.equal(typeof releasePlan, 'function');
    assert.equal(f.state.sends.length, 0, 'the structure pass is not an acknowledgement');
    if (variant === 'plan') f.ctx.opcReply.close();
    releasePlan();
    await settle(300);
    assert.equal(f.state.sends.length, 1);
    const sent = admission.snapshot.pills.find(p => p.sendId === admission.context.sendId);
    assert.ok(sent);
    assert.equal(sent.box, box);
    assert.equal(sent.text, 'The answer, unfinished plan yet.');
    assert.equal(sent.phase, 'sending');
    assert.equal(admission.live.pills[sent.id].phase, 'sending');
    assert.equal(sent.to.origin.executionId, 'fixture-Manager');
    assert.equal(sent.to.target.name, 'Manager-Session-1');
    assert.match(admission.context.text, /The answer, unfinished plan yet\./);
    assert.ok(sent.meta.submittedPayload, 'the frozen plan rides with the saved submission');
    assert.equal(sent.meta.submittedPayload.snapshotText, 'The answer, unfinished plan yet.');
    assert.equal(c.state().pills[sent.id].text, sent.text, 'unacknowledged words still exist');
    assert.equal(c.state().shown.main, main, 'no main staging');
    if (variant === 'open') {
      assert.equal(admission.snapshot.pills.find(p => p.id === meanwhile).text, 'Meanwhile words stay in the fresh pill.');
      assert.equal(c.state().pills[sourceId].text, 'The answer, unfinished plan yet.', 'meanwhile words never touch the saved submission');
    } else {
      assert.equal(c.state().pills[meanwhile], undefined);
      assert.equal(c.state().order[box].includes(meanwhile), false);
    }
    acknowledge({acknowledged: true, sendId: admission.context.sendId});
    await c.settled();
    assert.equal(c.state().pills[sent.id], undefined);
    assert.equal(f.state.sends.length, 1);
    if (variant === 'open') {
      assert.equal(c.state().pills[meanwhile].text, 'Meanwhile words stay in the fresh pill.');
      assert.equal(f.ctx.opcReply.waiting(key), true);
    } else {
      assert.equal(f.ctx.opcReply.waiting(key), false);
    }
  });
}
