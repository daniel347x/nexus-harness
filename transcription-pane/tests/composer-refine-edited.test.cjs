const test = require('node:test');
const assert = require('node:assert/strict');
const { page } = require('./dictation-scopes-fixture.cjs');

const RAW = 'This is the first long paragraph that Dan asked to refine while he keeps dictating the next section of his message.';
const CLEAN = 'The first paragraph, refined.';
function rig() {
  const f = page(), c = f.ctx.opcComposer.get(), box = f.document.createElement('textarea');
  const view = f.ctx.opcComposerView.mount({ composer: c, box: 'main', textarea: box, document: f.document });
  let release, entered;
  const ready = new Promise(resolve => { entered = resolve; });
  c.register('main', { refine: () => { entered(); return new Promise(resolve => { release = resolve; }); } });
  return { f, c, box, view, ready, release: () => release(CLEAN),
    edit(text) { box.value = text; box.fire('input'); },
    saved(id) { return JSON.parse(f.ctx.localStorage.getItem('pane_composer_v1')).snapshot.pills.find(p => p.id === id); } };
}
function pose(r) { return [r.box.selectionStart, r.box.selectionEnd, r.f.document.activeElement, r.box.scrollTop, r.box.scrollLeft]; }

for (const position of ['before', 'after', 'inside', 'selection', 'short', 'repeated', 'altered', 'composition']) {
  test('changed main Refine drops its stale answer and preserves exact words, snapshot and caret · ' + position, async () => {
    const r = rig(), id = r.c.state().shown.main;
    r.edit(position === 'short' ? 'E' : RAW);
    r.c.refine(id); await r.ready;
    const later = position === 'short' ? 'E\nNew words.' : position === 'repeated' ? RAW + '\n\n' + RAW
      : position === 'altered' ? RAW.replace('first', 'changed') + '\nNew words.'
      : position === 'composition' ? RAW + '\n\nStill composing.' : 'New heading.\n' + RAW + '\nNew dictation.';
    r.edit(later); r.box.focus();
    const at = later.indexOf(RAW), end = at + RAW.length;
    const range = position === 'before' ? [3, 3] : position === 'inside' ? [at + 20, at + 20]
      : position === 'selection' ? [end + 1, end + 4] : [later.length, later.length];
    r.box.setSelectionRange(...range); r.box.scrollTop = 123; r.box.scrollLeft = 7;
    const before = pose(r);
    r.release(); await r.c.settled();
    const p = r.c.state().pills[id], saved = r.saved(id);
    assert.equal(r.c.state().shown.main, id); assert.equal(r.box.value, later);
    assert.equal(p.text, later); assert.equal(saved.text, later);
    assert.equal(p.undo, null); assert.equal(saved.undo, null);
    assert.equal(p.work.length, 0); assert.equal('parked' in p, false);
    assert.deepEqual(pose(r), before);
    if (position === 'composition') {
      const committed = RAW + '\n\nCommitted words.'; r.edit(committed);
      r.box.setSelectionRange(committed.length, committed.length);
      assert.equal(r.c.state().pills[id].text, committed); assert.equal(r.saved(id).text, committed);
      assert.equal(r.c.state().pills[id].undo, null); assert.equal(r.box.value.includes(CLEAN), false);
    }
    r.view.destroy(); await r.c.destroy();
  });
}

for (const edited of [false, true]) {
  test((edited ? 'edited' : 'unchanged') + ' background Refine preserves the independent shown pill and its native observation', async () => {
    const r = rig(), id = r.c.state().shown.main;
    r.edit(RAW); r.c.refine(id); await r.ready;
    const later = RAW + '\n\nMore words on the first draft.';
    if (edited) r.edit(later);
    r.c.plus('main'); const shown = r.c.state().shown.main;
    r.edit('The next independent pill.'); r.box.focus(); r.box.setSelectionRange(4, 8);
    r.box.scrollTop = 23; r.box.scrollLeft = 2; const before = pose(r);
    r.release(); await r.c.settled();
    const p = r.c.state().pills[id], saved = r.saved(id);
    assert.equal(p.text, edited ? later : CLEAN); assert.equal(saved.text, p.text);
    assert.equal(p.undo, edited ? null : RAW); assert.equal(saved.undo, p.undo);
    assert.equal(r.c.state().shown.main, shown); assert.equal(r.box.value, 'The next independent pill.');
    assert.deepEqual(pose(r), before);
    r.view.destroy(); await r.c.destroy();
  });
}
