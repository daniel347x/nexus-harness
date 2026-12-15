// Several drafts (static/drafts.js): the store's rules on their own, then the desktop's actual app.js with drafts loaded
// (offline VM, inert provider and /api/send): a long Refine runs in the background while another draft is written and sent,
// RA&S sends the draft it began on, and an edit during a Refine keeps the edit and parks the result. On the code before
// drafts, refine() holds the one box read-only and blocks Send until it ends, and there is no drafts.js to load.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { webcrypto } = require('node:crypto');
const { pane, streamResponse, messageEvents } = require('./pane-fixture.cjs');
const src = fs.readFileSync(path.join(__dirname, '../static/drafts.js'), 'utf8');
const recordsSrc = fs.readFileSync(path.join(__dirname, '../static/edit-records.js'), 'utf8');

function memory(map = new Map()) {
  return { map, get length() { return map.size; }, key: i => [...map.keys()][i] ?? null, getItem: k => map.get(k) ?? null,
    setItem: (k, v) => map.set(k, String(v)), removeItem: k => map.delete(k) };
}
function store(storage = memory(), page = 'tab-a', options = {}) {
  const ctx = vm.createContext({ crypto: webcrypto, setTimeout: () => 0 });
  vm.runInContext(recordsSrc, ctx);
  vm.runInContext(src, ctx);
  const timers = [];
  const s = ctx.opcDrafts.create({ prefix: 'p', storage, page, later: fn => timers.push(fn), ...options });
  return { s, storage, timers, api: ctx.opcDrafts };
}

test('the old single draft becomes the first (yellow) draft, and ＋ keeps at most one empty draft, only while active', () => {
  const { s, storage } = store();
  const first = s.load('old dictation');
  assert.equal(s.list().length, 1); assert.equal(first.text, 'old dictation'); assert.equal(s.nameOf(first.id), 'yellow');
  const blank = s.openEmpty();
  assert.equal(s.nameOf(blank.id), 'cyan'); assert.equal(s.activeId(), blank.id);
  assert.equal(s.openEmpty().id, blank.id, 'a second ＋ stays on the same empty draft');
  s.switchTo(first.id);
  assert.deepEqual(Array.from(s.list(), d => d.id), [first.id], 'leaving an empty draft makes it vanish');
  assert.equal(storage.getItem('p:' + blank.id), null);
});

test('colours stay with their drafts; a freed colour is the next one taken; 24 drafts at most', () => {
  const { s } = store();
  const y = s.load('yellow text');
  const c = s.add('cyan text'), p = s.add('pink text');
  assert.deepEqual(Array.from(s.list(), d => s.nameOf(d.id)), ['yellow', 'cyan', 'pink']);
  s.remove(c.id);
  assert.deepEqual(Array.from(s.list(), d => s.nameOf(d.id)), ['yellow', 'pink'], 'the others close up and keep their colours');
  assert.equal(s.nameOf(s.add('next').id), 'cyan');
  while (s.list().length < s.MAX) s.add('more ' + s.list().length);
  assert.equal(s.canAdd(), false);
  assert.throws(() => s.add('one too many'), /draft colours are in use/);
  assert.ok(y && p);
});

test('a Send receipt clears only the unchanged draft it sent: key gone at once, ✓ a moment, the box to the empty draft', () => {
  const { s, storage, timers } = store();
  const long = s.load('long dictation');
  const reply = s.add('one sentence');
  assert.equal(s.sent(reply.id, reply.rev, 'other text'), false, 'a different text never clears');
  assert.equal(s.sent(reply.id, reply.rev - 1, 'one sentence'), false, 'an edit since Send never clears');
  assert.equal(s.sent(reply.id, reply.rev, 'one sentence'), true);
  assert.equal(storage.getItem('p:' + reply.id), null, 'a reload never brings it back');
  assert.equal(s.live(reply.id).mark, 'sent');
  assert.equal(s.active().text, '', 'the box moves to the empty draft, never into the long one');
  assert.notEqual(s.activeId(), long.id);
  timers.forEach(fn => fn());
  assert.equal(s.get(reply.id), null); assert.ok(s.get(long.id));
});

test('another tab: a draft key the index misses is added back, a cut-off Refine says so, and this tab keeps its own box', () => {
  const storage = memory();
  const a = store(storage, 'tab-a').s;
  const mine = a.load('tab A text');
  const b = store(storage, 'tab-b').s;
  b.load('');
  const theirs = b.add('tab B draft');
  // Tab B's index write is lost (tab A writes its own), yet B's draft key exists: A's next load lists it.
  a.switchTo(mine.id);
  const again = store(storage, 'tab-c').s; again.load('');
  assert.ok(again.list().some(d => d.id === theirs.id && d.text === 'tab B draft'));
  // A Refine marked running in storage when a page loads: that page cut it off.
  a.mark(mine.id, 'refining');
  const reloaded = store(storage, 'tab-d').s; reloaded.load('');
  assert.equal(reloaded.get(mine.id).mark, 'failed'); assert.match(reloaded.get(mine.id).note, /did not finish/);
  // Tab B edits the draft tab A shows: A's box text is not overwritten by the sync.
  a.setText(mine.id, 'tab A typing');
  storage.setItem('p:' + mine.id, JSON.stringify({ ...JSON.parse(storage.getItem('p:' + mine.id)), text: 'tab B typing', rev: 99 }));
  a.sync({ key: 'p:' + mine.id });
  assert.equal(a.get(mine.id).text, 'tab A typing');
});

test('one alternate version per draft: Undo Refine swaps both ways; Delete keeps one deleted draft to restore', () => {
  const { s, storage } = store();
  const d = s.load('refined text');
  s.setAlt(d.id, 'original dictation', 'original');
  s.swapAlt(d.id);
  assert.equal(s.get(d.id).text, 'original dictation'); assert.equal(s.get(d.id).alt.text, 'refined text'); assert.equal(s.get(d.id).alt.kind, 'refined');
  s.swapAlt(d.id);
  assert.equal(s.get(d.id).text, 'refined text'); assert.equal(s.get(d.id).alt.kind, 'original');
  s.remove(d.id);
  assert.equal(s.deleted().text, 'refined text'); assert.equal(s.active().text, '');
  const { s: reopened } = store(storage);
  reopened.load();
  const back = reopened.restoreDeleted();
  assert.equal(back.text, 'refined text'); assert.equal(reopened.nameOf(back.id), 'yellow'); assert.equal(reopened.activeId(), back.id);
  assert.equal(back.alt?.kind, 'original');
  assert.equal(reopened.swapAlt(back.id).text, 'original dictation');
  assert.equal(reopened.deleted(), null);
});

test('an idle tab respects a confirmed deletion instead of republishing its active words', () => {
  const storage = memory(), a = store(storage, 'tab-a').s;
  const d = a.load('Words to delete.');
  a.mark(d.id, 'refining');
  const b = store(storage, 'tab-b').s; b.load('');
  b.sync({ key: 'p' });
  assert.equal(b.get(d.id).mark, 'failed', 'read-only sync repairs the foreign stale mark too');
  b.remove(d.id);
  a.sync({ key: 'p' }); b.sync({ key: 'p' });
  assert.equal(a.get(d.id), null); assert.equal(b.get(d.id), null);
  assert.equal(a.active().text, '');
  const reload = store(storage, 'tab-c').s; reload.load('');
  assert.equal(reload.get(d.id), null);
  assert.equal(reload.deleted().text, 'Words to delete.');
});

test('Delete clears exact copies on another owner line, but not independent changed words', () => {
  const storage = memory(), a = store(storage, 'tab-a').s, d = a.load('Same complete words.');
  const r = JSON.parse(a.witnessOf(d.id).value);
  const copy = { ...r, owner: 'tab-b' };
  storage.setItem('p:' + r.id + '~tab-b~' + r.rev, JSON.stringify(copy));
  const changed = { ...r, id: 'foreign-edit', owner: 'tab-c', text: 'Independent later words.' };
  storage.setItem('p:foreign-edit~tab-c~' + r.rev, JSON.stringify(changed));
  a.remove(d.id);
  const reload = store(storage, 'tab-d').s; reload.load('');
  assert.ok(reload.list().some(d => d.text === 'Independent later words.'));
  assert.ok(!reload.list().some(d => d.text === 'Same complete words.'));
});

test('reload repairs a stale mark but never guesses draft identity from an old deleted slot', () => {
  const storage = memory(), id = 'cccccccccccc', alt = { text: 'Full original words.', kind: 'original', at: 100 };
  storage.setItem('p:' + id, JSON.stringify({ schemaVersion: 1, id, text: 'Deleted complete words.', color: 1,
    rev: 4, createdAt: 100, updatedAt: 300, mark: 'refining', alt }));
  storage.setItem('p', JSON.stringify({ schemaVersion: 1, order: [id], active: id,
    deleted: { text: 'Deleted complete words.', alt, color: 1, at: 200 } }));
  const s = store(storage).s;
  s.load('Deleted complete words.');
  assert.equal(s.get(id).text, 'Deleted complete words.'); assert.equal(s.get(id).mark, 'failed');
  assert.equal(s.get(id).alt.text, alt.text, 'matching bin words are not proof of a deleted draft id');
  assert.equal(s.deleted().text, 'Deleted complete words.'); assert.equal(s.deleted().alt.text, alt.text);
  const reload = store(storage).s; reload.load('');
  assert.equal(reload.get(id).text, 'Deleted complete words.'); assert.equal(reload.get(id).mark, 'failed');
  reload.remove(id);
  const afterDelete = store(storage).s; afterDelete.load('');
  assert.equal(afterDelete.get(id), null);
  const restored = afterDelete.restoreDeleted();
  assert.equal(restored.text, 'Deleted complete words.'); assert.equal(restored.alt.text, alt.text);
});

test('a stale mark is not deletion evidence: unmatched words and a newer same-colour draft stay', () => {
  for (const newer of [false, true]) {
    const storage = memory(), id = 'cccccccccccc';
    storage.setItem('p:' + id, JSON.stringify({ schemaVersion: 1, id, text: 'Current words.', color: 1,
      rev: 4, createdAt: newer ? 300 : 100, updatedAt: 400, mark: 'refining', alt: null }));
    storage.setItem('p', JSON.stringify({ schemaVersion: 1, order: [id], active: id,
      deleted: { text: newer ? 'Current words.' : 'Different deleted words.', alt: null, color: 1, at: 200 } }));
    const s = store(storage).s; s.load('');
    assert.equal(s.get(id).text, 'Current words.'); assert.equal(s.get(id).mark, 'failed');
    s.sync({ key: 'p' }); assert.equal(s.get(id).mark, 'failed');
  }
});

test('sync preserves actual local Refine work on active and background drafts, not the persisted mark alone', () => {
  const storage = memory(), running = new Set(), a = store(storage, 'tab-a', { isRefining: id => running.has(id) }).s;
  const active = a.load('Active real Refine words.'), background = a.add('Background real Refine words.');
  a.switchTo(active.id);
  for (const d of [active, background]) { running.add(d.id); a.mark(d.id, 'refining'); }
  const b = store(storage, 'tab-b').s; b.load('');
  for (const d of [active, background]) b.remove(d.id);
  a.sync({ key: 'p' });
  for (const d of [active, background]) {
    assert.equal(a.get(d.id).text, d.text); assert.equal(a.get(d.id).mark, 'refining');
    running.delete(d.id); a.mark(d.id, 'refined');
  }
  const reload = store(storage, 'tab-c').s; reload.load('');
  assert.equal(reload.get(active.id).text, active.text); assert.equal(reload.get(background.id).text, background.text);
});

test('sync keeps a usable empty box when only background work survives a remote deletion', () => {
  const storage = memory(), running = new Set(), a = store(storage, 'tab-a', { isRefining: id => running.has(id) }).s;
  const background = a.load('Background work words.');
  running.add(background.id); a.mark(background.id, 'refining');
  a.openEmpty();
  // A remote clear can arrive before the background job publishes its result.
  for (const key of [...storage.map.keys()]) if (key.startsWith('p:')) storage.removeItem(key);
  a.sync({ key: null });
  assert.equal(a.get(background.id).text, 'Background work words.');
  assert.equal(a.active().text, ''); assert.notEqual(a.activeId(), background.id);
});

test('one Restore slot for every pill kind: a deleted ↩ reply goes back to its module, or becomes a draft with no module here', () => {
  const { s, storage } = store();
  const main = s.load('main words');
  const reply = { key: 'item:opencode:ses_x@msg_1', words: 'reply words' };
  s.keepDeleted({ kind: 'reply', name: '↩ reply', text: 'reply words', payload: reply });
  assert.equal(s.deleted().name, '↩ reply'); assert.equal(s.deleted().text, 'reply words');
  // Reloaded: the slot survives, and the reply's module takes it back, leaving the box and its drafts as they were.
  const { s: page } = store(storage);
  page.load();
  const taken = [];
  page.restorer('reply', payload => { taken.push(payload); return true; });
  assert.equal(page.restoreDeleted()?.kind, 'reply');
  assert.deepEqual(JSON.parse(JSON.stringify(taken)), [reply]); assert.equal(page.deleted(), null);
  assert.equal(page.active().text, 'main words'); assert.equal(page.list().length, 1);
  // A module that refuses keeps the slot and says so.
  page.keepDeleted({ kind: 'reply', name: '↩ reply', text: 'reply words', payload: reply });
  page.restorer('reply', () => false);
  assert.throws(() => page.restoreDeleted(), /could not be restored/);
  assert.equal(page.deleted().kind, 'reply');
  // No module here to take it: its words come back as a draft of their own, as a deleted draft's would.
  page.restorer('reply', null);
  const back = page.restoreDeleted();
  assert.equal(back.text, 'reply words'); assert.equal(page.activeId(), back.id); assert.equal(page.deleted(), null);
  assert.equal(page.get(main.id).text, 'main words');
  // A draft deleted after it takes the slot: the last deleted, whatever its kind, is what comes back.
  page.keepDeleted({ kind: 'reply', name: '↩ reply', text: 'reply words', payload: reply });
  page.remove(back.id);
  assert.equal(page.deleted().kind, undefined); assert.equal(page.deleted().text, 'reply words');
});

// ---- The desktop's actual app.js with drafts loaded into the page (the fixture has no DOM for the chip row).
function desktop() {
  const gates = [];
  const f = pane({ responseHook: () => new Promise(resolve => gates.push(text =>
    resolve(streamResponse(messageEvents({ stop_reason: 'end_turn', content: [{ type: 'text', text }] }))))) });
  f.api.state.target = { id: 'ses_offline', title: 'Offline Manager', agent: 'manager' };
  vm.runInContext('refreshContext = async () => ({text:"[USER]\\nEarlier.", bytes:16, turns:1});', f.ctx);
  vm.runInContext(recordsSrc, f.ctx);
  vm.runInContext(src, f.ctx);
  f.box.style.setProperty = (name, value) => { f.box.style[name] = value; };  // the fixture's element has no CSSStyleDeclaration
  f.run = code => vm.runInContext(code, f.ctx);
  f.run("drafts = opcDrafts.create({prefix:'pane_drafts_v1', page:state.pageEpoch, isRefining:id=>jobs.has(id)}); shownDraft = drafts.load($('transcript').value).id;");
  f.type = text => { f.box.value = text; f.run('draftChanged()'); };
  f.release = text => gates.shift()(text);
  f.provider = async () => { for (let i = 0; i < 50 && !gates.length; i++) await new Promise(r => setImmediate(r)); assert.ok(gates.length, 'provider called'); };
  f.sends = () => f.requests.filter(([url]) => url === '/api/send').map(([, body]) => body.text);
  return f;
}

test('desktop: a long Refine runs in the background while another draft is written and sent; its result lands in its own draft', async () => {
  const f = desktop();
  f.type('Long dictation, um, about the release.');
  const long = f.run('drafts.activeId()');
  const refining = f.api.refine();
  await f.provider();
  assert.notEqual(f.api.state.refineAbort, null); assert.notEqual(f.box.readOnly, true, 'the box is never read-only during Refine');
  f.run('switchDraft(null)'); f.type('Quick reply to the doorbell.');
  const reply = f.run('drafts.activeId()');
  assert.notEqual(reply, long); assert.equal(f.api.state.refineAbort, null, 'Send is free on the other draft');
  await f.api.send();
  assert.deepEqual(f.sends(), ['Quick reply to the doorbell.']);
  assert.equal(f.storage.has('pane_drafts_v1:' + reply), false, 'the sent draft is gone');
  assert.equal(f.box.value, '', 'the box moved to the empty draft');
  f.release('Long dictation about the release.');
  assert.equal(await refining, 'applied');
  const d = f.run(`drafts.get('${long}')`);
  assert.equal(d.text, 'Long dictation about the release.'); assert.equal(d.mark, 'refined');
  assert.deepEqual({ text: d.alt.text, kind: d.alt.kind }, { text: 'Long dictation, um, about the release.', kind: 'original' });
  assert.equal(f.box.value, '', 'the result never lands in the box showing another draft');
  assert.match(f.el('status').textContent, /^Yellow draft · ✨ refined/);
});

test('desktop: RA&S sends the draft it began on once its Refine applies, while the box shows another draft', async () => {
  const f = desktop();
  f.type('First thread, refine and send it.');
  const first = f.run('drafts.activeId()');
  const chain = f.run("refineAndSend('refine')");
  await f.provider();
  f.run('switchDraft(null)'); f.type('Second thread, still dictating.');
  f.release('First thread, refined.');
  await chain;
  assert.deepEqual(f.sends(), ['First thread, refined.']);
  assert.equal(f.storage.has('pane_drafts_v1:' + first), false);
  assert.equal(f.box.value, 'Second thread, still dictating.', 'the box was never touched');
});

test('desktop: an edit while its Refine runs keeps the edit and parks the result as Use Refine result', async () => {
  const f = desktop();
  f.type('Original words.');
  const id = f.run('drafts.activeId()');
  const refining = f.api.refine();
  await f.provider();
  f.type('Original words. And more dictation.');
  f.release('Refined words.');
  assert.equal(await refining, 'discarded');
  const d = f.run(`drafts.get('${id}')`);
  assert.equal(d.text, 'Original words. And more dictation.'); assert.equal(d.alt.kind, 'refined'); assert.equal(d.alt.text, 'Refined words.');
  f.run(`drafts.swapAlt('${id}')`);
  assert.equal(f.run(`drafts.get('${id}').text`), 'Refined words.');
});

test('a recording\'s hold keeps a fresh pill while words may land; released and empty outside the box, it vanishes (no blank chip left behind)', () => {
  const { s, storage } = store();
  s.load('words in the first pill');
  const b = s.openEmpty();
  s.hold(b.id);                                       // a recording began on the fresh pill
  const c = s.openEmpty();                            // ＋ again: the held pill is not the empty one
  assert.notEqual(c.id, b.id);
  assert.ok(s.get(b.id), 'held: kept while words may be on their way');
  s.unhold(b.id);                                     // the recording followed the box away before a word landed
  assert.equal(s.get(b.id), null, 'released, empty and not in the box: it vanishes');
  assert.equal(storage.getItem('p:' + b.id), null);
  assert.equal(s.activeId(), c.id);
  const d = s.get(c.id); s.hold(d.id); s.unhold(d.id);
  assert.ok(s.get(d.id), 'the empty pill in the box stays');
});

for (const failure of ['write', 'readback']) test('Leg 2: Delete settles a memory-only draft after a failed ' + failure, () => {
  const storage = memory(), s = store(storage).s;
  const d = s.load('Invented original words.');
  const unrelated = s.add('Invented cleaned words.');
  s.switchTo(d.id);
  const set = storage.setItem, get = storage.getItem;
  let broken = true, lastWrite = null;
  storage.setItem = (key, value) => {
    if (broken && key.startsWith('p:') && failure === 'write') throw new Error('Fixture write failed.');
    set(key, value);
    if (broken && key.startsWith('p:')) lastWrite = key;
  };
  storage.getItem = key => {
    if (broken && key === lastWrite && failure === 'readback') throw new Error('Fixture readback failed.');
    return get(key);
  };
  assert.throws(() => s.transition(d.id, { text: 'Invented cleaned words.',
    alt: { text: 'Invented original words.', kind: 'original' } }), /browser storage readback failed/);
  assert.equal(s.get(d.id).memoryOnly, true);
  broken = false;
  const released = [];
  s.remove(d.id, { release: words => { released.push(...words); return true; } });
  assert.equal(s.get(d.id), null);
  assert.ok(released.includes('Invented original words.'), 'The existing recovery hand-off covers the unverified Undo.');
  const versions = [...storage.map].filter(([key]) => key.startsWith('p:')).map(([, raw]) => JSON.parse(raw));
  assert.ok(!versions.some(record => record.key === d.id), 'No physical copy may be flushed back by the replacement blank draft.');
  s.sync({ key: 'p' }); assert.equal(s.get(d.id), null);
  const reload = store(storage).s; reload.load('');
  assert.equal(reload.get(d.id), null);
  assert.equal(reload.get(unrelated.id).text, 'Invented cleaned words.', 'Matching words are not identity.');
  const restored = reload.restoreDeleted();
  assert.equal(restored.text, 'Invented cleaned words.'); assert.equal(restored.alt.text, 'Invented original words.');
});

test('Leg 2: Delete ends all own memory-only identities of a never-durable draft', () => {
  const storage = memory(), set = storage.setItem;
  let broken = true;
  storage.setItem = (key, value) => { if (broken && key.startsWith('p:')) throw new Error('Fixture write failed.'); set(key, value); };
  const s = store(storage).s, d = s.load('Never-durable invented words.');
  s.mark(d.id, 'refining');
  broken = false;
  s.remove(d.id, { release: () => true });
  s.sync({ key: 'p' });
  assert.equal(s.get(d.id), null);
  const reload = store(storage).s; reload.load('');
  assert.equal(reload.get(d.id), null); assert.equal(reload.deleted().text, 'Never-durable invented words.');
});

test('Leg 2: a failed witness deletion keeps the memory owner usable for the next edit', () => {
  const storage = memory(), s = store(storage).s, d = s.load('Invented old words.');
  const witness = s.witnessOf(d.id), set = storage.setItem, remove = storage.removeItem;
  let failWrite = true, failRemoval = true;
  storage.setItem = (key, value) => { if (failWrite && key.startsWith('p:')) throw new Error('Fixture write failed.'); set(key, value); };
  assert.throws(() => s.transition(d.id, { text: 'Invented newer words.',
    alt: { text: 'Invented complete original.', kind: 'original' } }), /browser storage readback failed/);
  failWrite = false;
  storage.removeItem = key => { if (failRemoval && key === witness.key) throw new Error('Fixture removal failed.'); remove(key); };
  assert.throws(() => s.remove(d.id, { release: () => true }), /browser storage would not delete/);
  assert.equal(s.get(d.id).text, 'Invented newer words.');
  assert.equal(s.get(d.id).alt.text, 'Invented complete original.');
  assert.equal(storage.getItem(witness.key), witness.value);
  failRemoval = false;
  assert.doesNotThrow(() => s.setText(d.id, 'Invented next words after recovery.'));
  assert.equal(s.get(d.id).memoryOnly, false);
  const reload = store(storage).s; reload.load('');
  assert.equal(reload.get(d.id).text, 'Invented next words after recovery.');
  assert.equal(reload.get(d.id).alt.text, 'Invented complete original.');
});
