const test = require('node:test');
const assert = require('node:assert/strict');
const {page, settle} = require('./dictation-scopes-fixture.cjs');
const source = require('./fixtures/reply-brain-dump.cjs');

for (const closedAt of ['open', 'refine', 'writer']) {
  test(`Reply admission with the view ${closedAt}: one saved submission stays until its own acknowledgement`, async () => {
    let releaseRefine, releaseWriter, acknowledge, admission;
    const key = 'item:claude:sess1@admission', box = 'reply:' + key;
    const f = page({
      writerText: source.output,
      refineText: text => text.match(/<transcription>\n([\s\S]*?)\n<\/transcription>/)[1],
      beforeRefine: () => new Promise(resolve => { releaseRefine = resolve; }),
      beforeWriter: () => new Promise(resolve => { releaseWriter = resolve; }),
      beforeSend: context => new Promise(resolve => {
        const snapshot = JSON.parse(f.ctx.localStorage.getItem('pane_composer_v1')).snapshot;
        admission = {context, snapshot, live: JSON.parse(JSON.stringify(c.state()))};
        acknowledge = resolve;
      }),
    });
    const open = () => f.ctx.opcReply.open({star: {key}, who: 'assistant', text: 'The earlier turn.'});
    open();
    const c = f.ctx.opcComposer.get(), main = c.state().shown.main;
    f.q('textarea').value = source.source; f.q('textarea').fire('input');
    f.q('.opc-reply-rab-whole-short-send').click();
    await settle();
    assert.equal(f.ctx.opcReply.isOpen(), false);
    open();
    const sourceId = c.state().order[box].find(id => c.state().pills[id].role === 'instruction');
    const meanwhile = c.state().shown[box];
    assert.notEqual(meanwhile, sourceId);
    assert.equal(c.state().pills[meanwhile].text, '');
    assert.equal(c.state().pills[sourceId].phase, 'waiting');
    assert.equal(f.q(`[data-id="${meanwhile}"]`).getAttribute('aria-pressed'), 'true');
    if (closedAt === 'refine') f.ctx.opcReply.close();
    releaseRefine(); await settle();
    assert.equal(typeof releaseWriter, 'function');
    if (closedAt === 'writer') f.ctx.opcReply.close();
    if (closedAt !== 'open') {
      assert.equal(c.state().pills[meanwhile], undefined);
      assert.equal(c.state().order[box].includes(meanwhile), false);
    } else assert.equal(c.state().pills[meanwhile].text, '');
    assert.equal(f.state.sends.length, 0, 'writer completion is not an acknowledgement');
    releaseWriter(); await settle();
    assert.equal(f.state.sends.length, 1);
    const sent = admission.snapshot.pills.find(p => p.sendId === admission.context.sendId);
    assert.equal(sent.box, box);
    assert.equal(sent.text, admission.context.text);
    assert.equal(sent.phase, 'sending');
    assert.equal(admission.live.pills[sent.id].phase, 'sending');
    assert.equal(sent.to.origin.executionId, 'fixture-Manager');
    assert.equal(c.state().pills[sent.id].text, sent.text, 'unacknowledged words still exist');
    assert.equal(c.state().shown.main, main, 'no main staging');
    acknowledge({acknowledged: true, sendId: admission.context.sendId});
    await c.settled();
    assert.equal(c.state().pills[sent.id], undefined);
    assert.equal(f.ctx.opcReply.waiting(key), false);
    assert.equal(f.state.sends.length, 1);
  });
}
