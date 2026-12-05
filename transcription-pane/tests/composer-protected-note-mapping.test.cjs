const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {page, settle} = require('./dictation-scopes-fixture.cjs');

test('protected Note Save admission keeps pending and failed markers, original base and id until acknowledged retry', async () => {
  const f = page(), E = f.ctx.opcNoteEditor, c = f.ctx.opcComposer.get(), key = 'item:protected-note';
  let canonical = 'Original saved note.', folded = false, release;
  const attempts = [], markers = [];
  E.subscribe((changed, status) => { if (changed === key) markers.push(status); });
  const open = () => E.open({key, title: 'Protected reader note', text: canonical,
    save: (text, capture) => {
      attempts.push(capture);
      return new Promise(resolve => { release = ok => { if (ok) canonical = text; resolve(ok ? true : {ok: false, error: 'fixture disk full'}); }; });
    }, afterSave: () => { folded = true; }});
  open(); f.q('.opc-note-text').value = 'Exact pending words.'; f.q('.opc-note-text').fire('input');
  f.q('.opc-note-save').click();
  assert.equal(E.isOpen(), false);
  await settle(5);
  assert.equal(E.status(key), 'pending');
  assert.equal(markers.at(-1), 'pending');
  assert.equal(folded, false);
  assert.equal(canonical, 'Original saved note.');
  release(false); await c.settled();
  const id = c.state().order['note:' + key][0], failed = c.state().pills[id];
  assert.equal(E.isOpen(), false);
  assert.equal(E.status(key), 'failed');
  assert.equal(markers.at(-1), 'failed');
  assert.equal(failed.text, 'Exact pending words.');
  assert.equal(failed.meta.base, 'Original saved note.');
  assert.match(failed.note, /fixture disk full/);
  assert.equal(folded, false);
  assert.equal(canonical, 'Original saved note.');
  open();
  assert.equal(c.state().shown['note:' + key], id);
  assert.equal(c.state().pills[id].sendId, failed.sendId);
  assert.equal(f.q('.opc-note-text').value, failed.text);
  assert.match(f.q('.opc-note-status').textContent, /fixture disk full/);
  f.q('.opc-note-save').click(); await settle(5);
  assert.equal(attempts.length, 2);
  assert.equal(attempts[1].operationId, attempts[0].operationId);
  assert.equal(attempts[1].base, attempts[0].base);
  release(true); await c.settled();
  assert.equal(canonical, 'Exact pending words.');
  assert.equal(folded, true);
  assert.equal(c.state().pills[id], undefined);
  await c.destroy();
});

test('the protected background setup performs real Take back before typing and preserves the former owner words', async () => {
  const listeners = new Set(), store = new Map();
  const originalSet = store.set.bind(store);
  store.set = (key, value) => {
    originalSet(key, value);
    if (key === 'pane_composer_v1') for (const listener of listeners) listener({key});
    return store;
  };
  const make = () => {
    const f = page({storage: store});
    f.ctx.addEventListener = (type, listener) => { if (type === 'storage') listeners.add(listener); };
    return f;
  };
  const a = make(), ac = a.ctx.opcComposer.get(), b = make(), bc = b.ctx.opcComposer.get();
  const words = 'Independent draft while the reply settles';
  bc.type(bc.state().shown.main, words);
  const key = 'item:background-take-back';
  a.ctx.opcNoteEditor.open({key, title: 'Background note', text: 'Saved note.', save: async () => true});
  assert.equal(a.q('.opc-note-text').readOnly, true);
  const html = fs.readFileSync(process.env.COMPOSER_CONVERSATION_HARNESS_SOURCE ||
    path.join(__dirname, 'conversation-harness-browser.js'), 'utf8');
  const start = html.indexOf('          if(action.takeBack===true){');
  const stop = html.indexOf('          if(action.text!==undefined)', start);
  const setup = start === -1 ? '' : html.slice(start, stop);
  const run = Function('action', 'doc', 'until',
    'let box=doc.querySelector(".opc-note-text");return (async()=>{\n' + setup + '\nreturn box;})();');
  const query = a.document.querySelector.bind(a.document);
  a.document.querySelector = selector => selector === '.opc-note-editor .opc-composer-take-back' ?
    a.q('.opc-composer-take-back') : query(selector);
  const box = await run({takeBack: true}, a.document, async fn => {
    const value = fn(); assert.ok(value, 'The real Take back exposes a writable note'); return value;
  });
  assert.equal(box.readOnly, false);
  assert.equal(ac.state().owner, true);
  assert.equal(bc.state().owner, false);
  assert.equal(ac.state().pills[ac.state().shown.main].text, words);
  const snapshot = JSON.parse(store.get('pane_composer_v1')).snapshot;
  assert.equal(snapshot.pills.find(p => p.id === snapshot.shown.main).text, words);
  a.ctx.opcNoteEditor.close(); await ac.destroy(); await bc.destroy();
});
