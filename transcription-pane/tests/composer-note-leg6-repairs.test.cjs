'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const { page, settle } = require('./dictation-scopes-fixture.cjs');

test('note row status subscribe emits no spurious empty transitions while opening or typing before RA&S', async () => {
  const f = page(), E = f.ctx.opcNoteEditor, c = f.ctx.opcComposer.get();
  const heard = [], calls = [];
  f.ctx.opcRefineCore = {
    ...f.ctx.opcRefineCore,
    callWithRetry: options => new Promise((resolve, reject) => {
      calls.push({ options, resolve, reject });
      options.signal?.addEventListener('abort', () => reject(Object.assign(new Error('Refine canceled.'), { userCanceled: true })), { once: true });
    }),
  };
  f.ctx.opcRefineSettings = () => ({ provider: 'anthropic', model: 'fixture', apiKey: 'sk-test', thinking: 'medium', historyMode: 'whole', budgetKb: 50 });
  const off = E.subscribe((key, status) => heard.push(key + '=' + status));
  const openRas = key => {
    E.open({ title: '📝 Note · ' + key, key, text: '', save: async () => true });
    f.q('.opc-note-text').value = 'um ' + key;
    f.q('.opc-note-text').fire('input');
    f.q('.opc-note-ras').click();
    f.q('.opc-note-ras-refine').click();
  };
  openRas('item:st-a');
  await settle(5);
  openRas('item:st-b');
  await settle(5);
  assert.equal(E.status('item:st-a'), 'pending');
  assert.equal(E.status('item:st-b'), 'pending');
  assert.equal(E.status('item:other'), '');
  assert.equal(heard.join('|'), 'item:st-a=pending|item:st-b=pending');
  calls[1].resolve({ text: 'Note B.' });
  await settle(10);
  assert.equal(E.status('item:st-b'), 'done');
  assert.equal(heard.at(-1), 'item:st-b=done');
  calls[0].reject(Object.assign(new Error('HTTP 529'), { status: 529 }));
  await c.settled();
  assert.equal(E.status('item:st-a'), 'failed');
  assert.equal(heard.at(-1), 'item:st-a=failed');
  off();
  await c.destroy();
});

test('interactive picker Cancel clears the write job synchronously so an immediate next writer click starts and Stop writer aborts it', async () => {
  const writes = [];
  const f = page();
  const json = (body, status = 200) => ({ ok: status >= 200 && status < 300, status, json: async () => body });
  f.ctx.fetch = (url, init = {}) => {
    const s = String(url);
    if (s.includes('/api/item-stars/note-context')) {
      return Promise.resolve(json({
        schemaVersion: 1, kind: 'message', item: 'A message from the assistant:\nSubject.', history: 'A message from the user:\nSubject.', after: '',
      }));
    }
    if (s === '/api/note-writer') {
      return new Promise((resolve, reject) => {
        init.signal?.addEventListener('abort', () => reject(Object.assign(new Error('aborted'), { name: 'AbortError' })), { once: true });
        writes.push({ init, reply: (body, status = 200) => resolve(json(body, status)) });
      });
    }
    return Promise.reject(new Error('unexpected ' + s));
  };
  const E = f.ctx.opcNoteEditor, c = f.ctx.opcComposer.get(), key = 'session:claude:sync-picker-cancel';
  E.open({ title: '📝 Note · sync cancel', key, text: 'pricing', context: { session: 'session:claude:sess1' }, save: async () => true });
  f.q('.opc-note-write').click();
  await settle(10);
  assert.equal(writes.length, 1);
  writes[0].reply({ schemaVersion: 1, text: '<<<NOTE-BLOCK>>>\nFirst block.' });
  await settle(10);
  assert.ok(f.q('.opc-note-picker'));
  // Click Cancel on the picker and IMMEDIATELY click ✍️ Short with no await between them (matches note-writer.html:178 -> :183).
  f.q('.opc-note-picker-cancel').click();
  assert.equal(f.q('.opc-note-picker'), null);
  assert.equal(c.state().pills[c.state().shown['note:' + key]].phase, 'writing');
  assert.match(f.q('.opc-note-status').textContent, /blocks were closed; your note is unchanged/);
  f.q('.opc-note-write').click();
  await settle(10);
  assert.equal(writes.length, 2, 'immediate click after picker Cancel must start a new writer request');
  f.q('.opc-note-write').click(); // Stop writer
  await settle(10);
  assert.equal(writes[1].init.signal.aborted, true);
  assert.equal(f.q('.opc-note-text').value, 'pricing');
  assert.equal(f.q('.opc-note-text').readOnly, false);
  assert.equal(f.q('.opc-note-write').textContent, '✍️ Short');
  assert.match(f.q('.opc-note-status').textContent, /cancelled; your note is unchanged/);

  // Picker Cancel followed immediately by E.close() must not mark the row failed (matches note-writer.html:229, view-saved.html:601).
  f.q('.opc-note-write').click();
  await settle(10);
  writes[2].reply({ schemaVersion: 1, text: '<<<NOTE-BLOCK>>>\nClose after cancel.' });
  await settle(10);
  assert.ok(f.q('.opc-note-picker'));
  f.q('.opc-note-picker-cancel').click();
  E.close();
  await c.settled();
  assert.equal(E.status(key), '');

  // Closing the window while the picker is open must not mark the row failed either.
  E.open({ title: '📝 Note · sync cancel', key, text: 'pricing', context: { session: 'session:claude:sess1' }, save: async () => true });
  f.q('.opc-note-write').click();
  await settle(10);
  writes[3].reply({ schemaVersion: 1, text: '<<<NOTE-BLOCK>>>\nClose block.' });
  await settle(10);
  assert.ok(f.q('.opc-note-picker'));
  E.close();
  await c.settled();
  assert.equal(E.status(key), '');
  await c.destroy();
});

test('open-window writer server refusal uses plain wording while closed background writer failure keeps its notice format', async () => {
  const writes = [], said = [];
  const f = page();
  const json = (body, status = 200) => ({ ok: status >= 200 && status < 300, status, json: async () => body });
  f.ctx.fetch = (url, init = {}) => {
    const s = String(url);
    if (s.includes('/api/item-stars/note-context')) {
      return Promise.resolve(json({
        schemaVersion: 1, kind: 'message', item: 'A message from the assistant:\nSubject.', history: 'A message from the user:\nSubject.', after: '',
      }));
    }
    if (s === '/api/note-writer') {
      return new Promise(resolve => writes.push({
        reply: (body, status = 200) => resolve(json(body, status)),
      }));
    }
    return Promise.reject(new Error('unexpected ' + s));
  };
  const E = f.ctx.opcNoteEditor, c = f.ctx.opcComposer.get();
  E.configure({ notify: (text, error) => said.push({ text, error }) });
  const key1 = 'session:claude:writer-409';
  E.open({ title: '📝 Note · 💬 Answer', subtitle: 'This conversation', key: key1, text: 'pricing', context: { session: 'session:claude:sess1' }, save: async () => true });
  f.q('.opc-note-write').click();
  await settle(10);
  writes[0].reply({ schemaVersion: 1, status: 'switching', error: 'a Claude account switch is in progress; try again once it settles' }, 409);
  await c.settled();
  assert.match(f.q('.opc-note-status').textContent, /The writer couldn’t write the note: a Claude account switch is in progress/);
  assert.equal(f.q('.opc-note-status').dataset.error, 'true');
  E.close();

  const key2 = 'session:claude:writer-bg-500';
  E.open({ title: '📝 Note · 💬 Answer', subtitle: 'This conversation', key: key2, text: 'kept', context: { session: 'session:claude:sess1' }, save: async () => true });
  f.q('.opc-note-ras').click();
  f.q('.opc-note-ras-write-full').click();
  await settle(10);
  writes[1].reply({ schemaVersion: 1, error: 'boom' }, 500);
  // Writers now use Refine's existing retry owner, with the same virtual delays.
  for (const delay of [500, 1000, 2000, 4000, 8000]) {
    await settle(10); await f.advance(delay);
    writes.at(-1).reply({ schemaVersion: 1, error: 'boom' }, 500);
  }
  await c.settled();
  assert.equal(E.status(key2), 'failed');
  assert.match(said.at(-1).text, /^📝 Note · 💬 Answer: The note writer failed: boom · words kept\. Open the note to save it again\.$/);
  await c.destroy();
});

test('background RA&S Refine failure prepends Refine & Save stopped while failed Save keeps plain host notice', async () => {
  const said = [], calls = [];
  const f = page(), E = f.ctx.opcNoteEditor, c = f.ctx.opcComposer.get();
  E.configure({ notify: (text, error) => said.push({ text, error }) });
  f.ctx.opcRefineCore = {
    ...f.ctx.opcRefineCore,
    callWithRetry: options => new Promise((resolve, reject) => calls.push({ options, resolve, reject })),
  };
  f.ctx.opcRefineSettings = () => ({ provider: 'anthropic', model: 'fixture', apiKey: 'sk-test', thinking: 'medium', historyMode: 'whole', budgetKb: 50 });

  const rasKey = 'session:claude:ras-529';
  E.open({ title: '📝 Note · session:ras-529', subtitle: 'Where it is', key: rasKey, text: 'saved before', context: { session: 'session:claude:sess1' }, save: async () => true });
  f.q('.opc-note-text').value = 'um failing note';
  f.q('.opc-note-text').fire('input');
  f.q('.opc-note-ras').click();
  f.q('.opc-note-ras-refine').click();
  await settle(5);
  calls[0].reject(Object.assign(new Error('HTTP 529'), { status: 529 }));
  await c.settled();
  assert.equal(E.status(rasKey), 'failed');
  assert.equal(said.at(-1).error, true);
  assert.match(said.at(-1).text, /^Refine & Save stopped · 📝 Note · session:ras-529: Refine failed: HTTP 529 · words kept\. Open the note to save it again\.$/);
  await c.destroy();
});

test('lost-reply Save keeps exact wording on reopen with same operationId retry while decided refusal stays Not sent', async () => {
  const f = page(), E = f.ctx.opcNoteEditor, c = f.ctx.opcComposer.get();
  const attempts = [];
  let mode = 'drop';
  const lostKey = 'item:lost-reply';
  const saver = (text, capture) => {
    attempts.push(capture);
    if (mode === 'drop') {
      const err = new Error('Failed to fetch');
      err.received = false;
      return Promise.reject(err);
    }
    if (mode === 'refuse') return Promise.reject(new Error('disk full'));
    return Promise.resolve(true);
  };
  E.open({ title: '📝 Note · lost', key: lostKey, text: 'opening', save: saver });
  f.q('.opc-note-text').value = 'phone retry words';
  f.q('.opc-note-text').fire('input');
  f.q('.opc-note-save').click();
  assert.equal(E.isOpen(), false);
  await c.settled();
  assert.equal(E.status(lostKey), 'failed');
  E.open({ title: '📝 Note · lost', key: lostKey, text: 'opening', save: saver });
  const status = f.q('.opc-note-status').textContent;
  assert.match(status, /^The reply did not arrive:/);
  assert.match(status, /your text is kept here\./);
  assert.match(status, /Save again sends the same operation\./);
  assert.doesNotMatch(status, /Not saved:/);
  assert.equal(f.q('.opc-note-text').value, 'phone retry words');
  mode = 'ok';
  f.q('.opc-note-save').click();
  await c.settled();
  assert.equal(attempts.length, 2);
  assert.equal(attempts[1].operationId, attempts[0].operationId);
  assert.equal(attempts[1].retry, true);

  // Decided refusal keeps Not sent: <reason>
  mode = 'refuse';
  const refuseKey = 'item:refuse';
  E.open({ title: '📝 Note · refuse', key: refuseKey, text: 'opening', save: saver });
  f.q('.opc-note-text').value = 'refused words';
  f.q('.opc-note-text').fire('input');
  f.q('.opc-note-save').click();
  await c.settled();
  E.open({ title: '📝 Note · refuse', key: refuseKey, text: 'opening', save: saver });
  assert.match(f.q('.opc-note-status').textContent, /Not sent: disk full/);
  E.close();
  await c.destroy();
});
