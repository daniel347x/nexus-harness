const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { page } = require('./dictation-scopes-fixture.cjs');

// Node analogue of the distinct HTTP-origin page case: actual modules and two
// independent storage scopes. Only the browser case proves native origin isolation.
test('independent desktop and phone storage scopes keep exact note words through Close, reload and one-sided Save', async () => {
  const key = 'session:composer-distinct-origin', desktopStore = new Map(), phoneStore = new Map();
  function mount(storage, sheet) {
    const f = page({ storage }), E = f.ctx.opcNoteEditor, c = f.ctx.opcComposer.get(), saves = [];
    E.configure({ sheet });
    const open = () => E.open({ title: 'Independent origin note', key, text: 'original base',
      save: (text, capture) => { saves.push({ text, capture }); return true; } });
    open();
    return { f, E, c, saves, open, pill: () => c.state().pills[c.state().shown['note:' + key]],
      type(text) { f.q('.opc-note-text').value = text; f.q('.opc-note-text').fire('input'); } };
  }
  let desktop = mount(desktopStore, false), phone = mount(phoneStore, true);
  const desktopWords = 'Desktop origin only.\nExact trailing space. ', phoneWords = 'Phone origin only.\nDifferent trailing space. ';
  desktop.type(desktopWords); phone.type(phoneWords);
  for (const [actor, words] of [[desktop, desktopWords], [phone, phoneWords]]) {
    actor.E.close(); actor.open();
    assert.equal(actor.f.q('.opc-note-text').value, words);
    assert.equal(actor.pill().meta.base, 'original base');
    actor.E.close(); await actor.c.destroy();
  }
  desktop = mount(desktopStore, false); phone = mount(phoneStore, true);
  assert.equal(desktop.f.q('.opc-note-text').value, desktopWords);
  assert.equal(phone.f.q('.opc-note-text').value, phoneWords);
  assert.equal(desktop.c.state().owner, true); assert.equal(phone.c.state().owner, true);
  assert.equal(desktop.saves.length, 0); assert.equal(phone.saves.length, 0);
  const desktopId = desktop.pill().id, phoneId = phone.pill().id;
  const phoneSnapshot = phoneStore.get('pane_composer_v1');
  desktop.f.q('.opc-note-save').click(); await desktop.c.settled();
  assert.equal(desktop.E.isOpen(), false); assert.equal(desktop.c.state().pills[desktopId], undefined);
  assert.equal(desktop.saves.length, 1); assert.equal(desktop.saves[0].text, desktopWords);
  assert.equal(desktop.saves[0].capture.base, 'original base');
  assert.equal(phone.E.isOpen(), true); assert.equal(phone.pill().id, phoneId);
  assert.equal(phone.pill().text, phoneWords); assert.equal(phoneStore.get('pane_composer_v1'), phoneSnapshot);
  assert.equal(phone.saves.length, 0);
  phone.f.q('.opc-note-save').click(); await phone.c.settled();
  assert.equal(phone.E.isOpen(), false); assert.equal(phone.c.state().pills[phoneId], undefined);
  assert.equal(phone.saves.length, 1); assert.equal(phone.saves[0].text, phoneWords);
  assert.equal(phone.saves[0].capture.base, 'original base');
  await desktop.c.destroy(); await phone.c.destroy();
});

test('the origin page controller drives the actual note window and returns exact snapshot and saver observations', async () => {
  const f = page(), replies = [], listeners = [], parent = { postMessage: message => replies.push(JSON.parse(JSON.stringify(message))) };
  f.ctx.parent = parent; f.ctx.location = { origin: 'http://localhost:9911' };
  f.ctx.Event = class { constructor(type) { this.type = type; } };
  f.ctx.addEventListener = (type, listener) => { if (type === 'message') listeners.push(listener); };
  const createElement = f.document.createElement;
  f.document.createElement = tag => {
    const node = createElement(tag); node.dispatchEvent = event => node.fire(event.type); return node;
  };
  vm.runInContext(fs.readFileSync(path.join(__dirname, 'composer-note-origin.js'), 'utf8'), f.ctx);
  assert.deepEqual(replies.shift(), { type: 'composer note origin ready' });
  let sequence = 0;
  const request = async (action, fields = {}) => {
    const id = ++sequence;
    await listeners[0]({ source: parent, origin: 'http://127.0.0.1:9911',
      data: { type: 'composer note origin request', id, action, ...fields } });
    const reply = replies.shift();
    assert.equal(reply.type, 'composer note origin reply'); assert.equal(reply.id, id);
    assert.equal(reply.error, undefined); return reply.value;
  };
  const key = 'session:origin-controller';
  const opened = await request('open', { key, sheet: true });
  assert.equal(opened.origin, 'http://localhost:9911'); assert.equal(opened.base, 'original base');
  const text = 'Exact controller words.\n ';
  const typed = await request('type', { text });
  assert.equal(typed.text, text); assert.equal(typed.stored.text, text);
  assert.equal((await request('close')).open, false);
  assert.equal((await request('open', { key, sheet: true })).text, text);
  const before = await request('read');
  assert.equal(before.owner, true); assert.equal(before.saves.length, 0);
  const saved = await request('save');
  assert.equal(saved.open, false); assert.equal(saved.stored, null);
  assert.equal(saved.saves.length, 1); assert.equal(saved.saves[0].text, text);
  assert.equal(saved.saves[0].capture.base, 'original base');
  assert.equal(typeof saved.saves[0].capture.operationId, 'string');
  await request('destroy');
});
