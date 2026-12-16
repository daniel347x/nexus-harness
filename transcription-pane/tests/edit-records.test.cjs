// U06 G1/G3: scheduled storage operations, not two sequential UI calls. All words and origins are invented.
const test = require('node:test');
const assert = require('node:assert/strict');
const { create, automaticCandidates } = require('../static/edit-records.js');
const { makeStorage, makeClock } = require('./conversation-harness.cjs');
const P = 'opc_note_draft_v1:';
function fixture(initial) {
  const storage = makeStorage(initial), clock = makeClock();
  let id = 0;
  const owner = (tabId, adapter = storage.connect(tabId, () => {})) => create({ storage: adapter, now: clock.now, tabId, random: () => 'edit-' + (++id) });
  return { storage, clock, owner };
}
const fields = (text = 'unsent words', extra = {}) => ({ targetKind: 'note', key: 'session:fixture', base: 'saved base', text, ...extra });
const records = storage => Object.entries(storage.snapshot().entries).filter(([key]) => key.startsWith(P)).map(([key, value]) => ({ key, value, record: JSON.parse(value) }));
const tuple = record => [record.base, record.text, record.original, record.parked, record.rev];

test('U06 §7 two tabs same note Save/Cancel: both owners survive the other owner settlement', () => {
  const { storage, owner } = fixture(), A = owner('A'), B = owner('B');
  const a = A.begin(fields('A words')), b = B.begin(fields('B words'));
  assert.equal(a.outcome, 'kept'); assert.equal(b.outcome, 'kept');
  assert.notEqual(a.witness.key, b.witness.key);
  assert.equal(A.clear(a.record.id, b.witness), false, 'a forged foreign clear is not ownership');
  assert.equal(A.clear(a.record.id, a.witness), true);
  assert.equal(storage.getItem(b.witness.key), b.witness.value);
  assert.deepEqual(B.read({ key: 'session:fixture' }).map(e => e.record.text), ['B words']);
});

test('Leg 2: released clear ends the current own memory-only tuple, not a durable version without its witness', () => {
  const f = fixture(), A = f.owner('A'), old = A.begin(fields('Old words'));
  assert.equal(A.clear(old.record.id, null, { released: true }), false, 'A durable version still requires its exact witness.');
  f.storage.fail();
  const pending = A.transition(old.record.id, { text: 'New words', original: 'Complete original words.' });
  assert.equal(pending.outcome, 'memoryOnly');
  f.storage.recover();
  assert.equal(A.clear(old.record.id, null), false, 'Unreleased protected words still belong to the owner.');
  assert.equal(A.clear(old.record.id, old.witness, { released: true }), true);
  assert.equal(A.clear(old.record.id, null, { released: true }), true);
  assert.equal(A.read(old.record.id), null);
  A.begin(fields('Unrelated next draft.'));
  assert.ok(!A.read().some(entry => entry.record.id === old.record.id));
});

test('U06 exact clear schedule: a newer owning write occurs precisely between witness getItem and removeItem', () => {
  const f = fixture(), adapter = f.storage.connect('A', () => {}), remove = adapter.removeItem;
  let newer, armed = false, watched, A;
  adapter.removeItem = key => {
    if (armed && key === watched.witness.key) { armed = false; newer = A.transition(watched.record.id, { text: 'newer words during clear' }); }
    return remove(key);
  };
  A = f.owner('A', adapter); watched = A.begin(fields('submitted version')); armed = true;
  A.clear(watched.record.id, watched.witness);
  assert.ok(newer);
  assert.equal(f.storage.getItem(newer.witness.key), newer.witness.value);
  assert.equal(A.read(watched.record.id).record.text, 'newer words during clear');
});

test('U06 prefix discovery schedule: overwritten order/index and orphan versions never hide words', () => {
  const { storage, owner } = fixture(), A = owner('A'), B = owner('B');
  storage.setItem('pane_drafts_v1', JSON.stringify({ order: ['unrelated'] }));
  const a = A.begin(fields('A orphan')), b = B.begin(fields('B orphan'));
  storage.setItem('pane_drafts_v1', JSON.stringify({ order: [] }));
  const reload = owner('reload').read({ key: 'session:fixture' });
  assert.deepEqual(new Set(reload.map(e => e.record.text)), new Set(['A orphan', 'B orphan']));
  assert.ok(reload.some(e => e.witness.key === a.witness.key) && reload.some(e => e.witness.key === b.witness.key));
  assert.equal(records(storage).length, 2, 'discovery needs no extra index or store');
});

test('U06 legacy restore retains its own base, converts before removal and leaves unrelated families byte-exact', () => {
  const raw = JSON.stringify({ text: 'legacy words', base: 'legacy own base', at: 17 });
  const f = fixture({ [P + 'session:fixture']: raw, 'pane_m_v1:drafts': 'unrelated phone words', 'pane_replies_v1:x': 'Reply alternate' });
  const A = f.owner('A'), recovered = A.read({ key: 'session:fixture' });
  assert.equal(recovered.length, 1); assert.equal(recovered[0].record.base, 'legacy own base');
  const restored = A.restore(recovered[0], { consume: false });
  assert.equal(restored.record.base, 'legacy own base');
  assert.equal(f.storage.getItem(P + 'session:fixture'), null);
  const writes = f.storage.log;
  assert.ok(writes.findIndex(w => w.type === 'set' && w.key.includes('~')) < writes.findIndex(w => w.type === 'remove' && w.key === P + 'session:fixture'));
  assert.equal(f.storage.getItem('pane_m_v1:drafts'), 'unrelated phone words');
  assert.equal(f.storage.getItem('pane_replies_v1:x'), 'Reply alternate');
});

test('U06 legacy conversion keeps a U05 editId as the record id when it is free, and a collision keeps both drafts', () => {
  const raw = JSON.stringify({ text: 'kept words', base: 'own base', at: 3, editId: 7 });
  const f = fixture({ [P + 'item:kept']: raw });
  const recovered = f.owner('A').read({ key: 'item:kept' });
  assert.equal(recovered.length, 1);
  assert.equal(recovered[0].record.id, '7');
  assert.equal(recovered[0].record.base, 'own base');
  assert.equal(recovered[0].record.text, 'kept words');
  const g = fixture({ [P + 'item:one']: raw, [P + 'item:two']: raw });
  const both = g.owner('A').read({});
  assert.equal(both.length, 2);
  assert.equal(both.filter(entry => entry.record.id === '7').length, 1);
  assert.ok(both.every(entry => entry.record.text === 'kept words' && entry.record.base === 'own base'));
});

test('U06 legacy discovery schedule: an old tab changes bytes during conversion, so its new legacy version stays', () => {
  const key = P + 'session:fixture', raw = JSON.stringify({ text: 'old legacy', base: 'base', at: 1 });
  const f = fixture({ [key]: raw }), adapter = f.storage.connect('A', () => {}), set = adapter.setItem;
  let changed = false;
  adapter.setItem = (k, value) => { set(k, value); if (!changed && k.includes('~')) { changed = true; f.storage.setItem(key, JSON.stringify({ text: 'old tab newer words', base: 'base', at: 2 })); } };
  const A = f.owner('A', adapter);
  A.read();
  assert.equal(JSON.parse(f.storage.getItem(key)).text, 'old tab newer words');
  assert.ok(A.read().some(e => e.record.text === 'old tab newer words'));
});

test('U06 quota schedule: a failed atomic transition keeps the full new memory tuple and the full old durable tuple', () => {
  const f = fixture(), A = f.owner('A'), old = A.begin(fields('current old', { original: 'original old', parked: 'parked old' }));
  f.storage.fail();
  const next = A.transition(old.record.id, { text: 'current new', original: 'original new', parked: 'parked new' });
  assert.equal(next.outcome, 'memoryOnly'); assert.equal(next.witness, null);
  assert.deepEqual(tuple(next.record).slice(0, 4), ['saved base', 'current new', 'original new', 'parked new']);
  assert.equal(f.storage.getItem(old.witness.key), old.witness.value);
  assert.deepEqual(tuple(A.read(old.record.id).record), tuple(next.record));
  f.storage.recover();
  const retry = A.transition(old.record.id, {});
  assert.equal(retry.outcome, 'kept'); assert.ok(retry.record.rev > next.record.rev);
  assert.equal(f.storage.getItem(retry.witness.key), retry.witness.value);
  assert.equal(f.storage.getItem(old.witness.key), old.witness.value, 'the only earlier original and parked words remain protected');
});

test('U06 read-back failure schedule: a full write with a failed read leaves only complete old/new tuples and uses a new revision on retry', () => {
  const f = fixture(), adapter = f.storage.connect('A', () => {}), get = adapter.getItem;
  let bad = false;
  adapter.getItem = key => { if (bad && key.includes('~')) throw Error('read-back unavailable'); return get(key); };
  const A = f.owner('A', adapter), old = A.begin(fields('old words', { original: 'full original' }));
  bad = true;
  const next = A.transition(old.record.id, { text: 'new words', parked: 'complete result' });
  assert.equal(next.outcome, 'memoryOnly'); assert.equal(next.witness, null);
  assert.equal(f.storage.getItem(old.witness.key), old.witness.value);
  bad = false;
  const reload = f.owner('reload').read();
  assert.ok(reload.some(e => e.record.text === 'old words' && e.record.original === 'full original'));
  assert.ok(reload.some(e => e.record.text === 'new words' && e.record.original === 'full original' && e.record.parked === 'complete result'));
  const retry = A.transition(old.record.id, {});
  assert.equal(retry.outcome, 'kept'); assert.ok(retry.record.rev > next.record.rev);
  const writes = f.storage.log.filter(w => w.type === 'set' && w.key.startsWith(P));
  assert.equal(new Set(writes.map(w => w.key)).size, writes.length, 'every physical version was written once');
});

test('U06 total storage failure and legacy failure preserve complete memory without inventing durability', () => {
  const raw = JSON.stringify({ text: 'legacy failure words', base: 'own base', at: 1 }), f = fixture({ [P + 'k']: raw });
  f.storage.fail();
  const A = f.owner('A'), recovered = A.read({ key: 'k' });
  assert.equal(recovered[0].outcome, 'memoryOnly'); assert.equal(recovered[0].witness, null);
  assert.equal(f.storage.getItem(P + 'k'), raw);
  const a = A.begin(fields('in memory', { original: 'entire original', parked: 'entire parked result' }));
  assert.equal(a.outcome, 'memoryOnly'); assert.equal(a.witness, null);
  assert.deepEqual(tuple(A.read(a.record.id).record), tuple(a.record));
});

test('U06 automatic restore copies without consuming; explicit adoption writes first and removes only its source version', () => {
  const f = fixture(), A = f.owner('A'), B = f.owner('B'), a = A.begin(fields('A recovery', { original: 'A original' }));
  const auto = B.restore(a, { consume: false });
  assert.equal(f.storage.getItem(a.witness.key), a.witness.value);
  assert.equal(auto.record.owner, 'B'); assert.equal(auto.record.base, 'saved base');
  const C = f.owner('C'), adopted = C.restore(a);
  const newer = A.transition(a.record.id, { text: 'A newer after adoption' });
  assert.equal(f.storage.getItem(a.witness.key), null);
  assert.equal(f.storage.getItem(adopted.witness.key), adopted.witness.value);
  assert.equal(C.clear(adopted.record.id, adopted.witness), false, 'the only original is protected');
  assert.equal(f.storage.getItem(newer.witness.key), newer.witness.value);
  const writes = f.storage.log;
  assert.ok(writes.findIndex(w => w.type === 'set' && w.key === adopted.witness.key) < writes.findIndex(w => w.type === 'remove' && w.key === a.witness.key));
});

test('U06 adoption failure never consumes the source immutable version', () => {
  const f = fixture(), A = f.owner('A'), a = A.begin(fields('source exact words'));
  f.storage.fail();
  const B = f.owner('B'), b = B.restore(a);
  assert.equal(b.outcome, 'memoryOnly'); assert.equal(b.record.text, 'source exact words');
  assert.equal(f.storage.getItem(a.witness.key), a.witness.value);
});

test('U06 pane reload and generation/view changes retain base/current/original/parked with no generation namespace', () => {
  const f = fixture(), A = f.owner('desktop-generation-1');
  A.begin(fields('typed after request', { original: 'untrimmed before transform\n ', parked: 'result that arrived later\n' }));
  const B = f.owner('desktop-generation-2'), restored = B.restore(B.read({ key: 'session:fixture' })[0], { consume: false });
  assert.deepEqual(tuple(restored.record).slice(0, 4), ['saved base', 'typed after request', 'untrimmed before transform\n ', 'result that arrived later\n']);
  assert.equal(B.read({ key: 'view:another' }).length, 0);
  assert.equal(B.read({ key: 'session:fixture' }).length, 2);
});

test('U06 desktop and phone independent origins do not synchronize unsent edits', () => {
  const desktop = fixture(), phone = fixture(), A = desktop.owner('desktop'), B = phone.owner('phone');
  A.begin(fields('desktop only')); B.begin(fields('phone only'));
  assert.deepEqual(A.read().map(e => e.record.text), ['desktop only']);
  assert.deepEqual(B.read().map(e => e.record.text), ['phone only']);
});

test('U06 exact witness rejects changed bytes and foreign or invented keys without a mutable-slot fallback', () => {
  const f = fixture(), A = f.owner('A'), a = A.begin(fields());
  assert.equal(A.clear(a.record.id, { ...a.witness, key: P + 'session:fixture' }), false);
  f.storage.setItem(a.witness.key, 'corrupted witness bytes');
  assert.equal(A.clear(a.record.id, a.witness), false);
  assert.equal(f.storage.getItem(a.witness.key), 'corrupted witness bytes');
});

test('U06 retirement/MN1: total eligible resolved slots return to zero across notes and reload cycles; protected growth is counted separately', () => {
  const f = fixture(), A = f.owner('A'), B = f.owner('B');
  const protectedEntries = [A.begin(fields('unsent stays', { key: 'item:unsent' })), A.begin(fields('later typing', { key: 'view:parked', parked: 'parked stays' })),
    A.begin(fields('saved base', { key: 'session:original', original: 'the only full original stays' })), B.begin(fields('other owner stays', { key: 'item:other' }))];
  const evidence = [];
  for (let cycle = 0; cycle < 25; cycle++) {
    const C = f.owner('cycle-' + cycle);
    for (const kind of ['item', 'session', 'view', 'recent-root']) {
      const edit = C.begin(fields('settled words ' + cycle, { key: kind + ':' + cycle }));
      const changed = C.transition(edit.record.id, { text: 'final words ' + cycle });
      C.clear(changed.record.id, changed.witness);
    }
    f.storage.setItem(P + 'old-empty-' + cycle, 'null');
    C.read();
    const snapshot = f.storage.snapshot(), all = records(f.storage), eligible = all.filter(e => e.record.text === e.record.base && e.record.original == null && e.record.parked == null);
    evidence.push({ cycle, totalKeys: snapshot.keys, serializedBytes: snapshot.serializedBytes, protectedRecords: all.length, eligibleResolved: eligible.length });
    assert.equal(eligible.length, 0);
    assert.equal(snapshot.keys, protectedEntries.length);
    for (const entry of protectedEntries) assert.equal(f.storage.getItem(entry.witness.key), entry.witness.value);
  }
  console.log('U06 MN1 isolated storage evidence ' + JSON.stringify(evidence));
});

test('U06 supersession protects earlier unique originals but retires all superseded same-tuple bookkeeping', () => {
  const f = fixture(), A = f.owner('A'), a = A.begin(fields('first', { original: 'earliest complete original' }));
  let latest = a;
  for (let i = 0; i < 12; i++) latest = A.transition(a.record.id, { text: 'typed ' + i });
  assert.equal(records(f.storage).length, 1);
  const transformed = A.transition(a.record.id, { text: 'second transform', original: latest.record.text });
  assert.equal(records(f.storage).length, 2);
  assert.equal(A.clear(transformed.record.id, transformed.witness), false);
  assert.ok(records(f.storage).some(e => e.record.original === 'earliest complete original'));
});

test('U06 retirement never uses a simultaneously retired resolved tuple as the only original owner', () => {
  const f = fixture(), A = f.owner('A'), a = A.begin(fields('working text', { original: 'unique full original' }));
  const settled = A.transition(a.record.id, { text: 'unique full original', base: 'unique full original', original: null });
  assert.equal(settled.outcome, 'unchanged'); assert.equal(settled.witness, null);
  assert.ok(records(f.storage).some(e => e.record.original === 'unique full original'));
});

test('U06 unresolved Save receipt references protect their physical version until exact acknowledgement', () => {
  const storage = makeStorage(), held = new Set(); let id = 0;
  const A = create({ storage, tabId: 'A', random: () => 'receipt-' + (++id), referenced: entry => held.has(entry.witness.key) });
  const submitted = A.begin(fields('submitted before later input')); held.add(submitted.witness.key);
  const newer = A.transition(submitted.record.id, { text: 'later unsent input' });
  assert.equal(storage.getItem(submitted.witness.key), submitted.witness.value);
  held.delete(submitted.witness.key); A.clear(submitted.record.id, submitted.witness);
  assert.equal(storage.getItem(newer.witness.key), newer.witness.value);
});

test('U06 opaque identity delimiters cannot alias another record or owner', () => {
  const storage = makeStorage(), A = create({ storage, tabId: 'y~z', random: () => 'x' }), B = create({ storage, tabId: 'z', random: () => 'x~y' });
  const a = A.begin(fields('A exact words')), b = B.begin(fields('B exact words'));
  assert.notEqual(a.witness.key, b.witness.key);
  assert.equal(storage.getItem(a.witness.key), a.witness.value); assert.equal(storage.getItem(b.witness.key), b.witness.value);
});

test('U06 actual host loaders precede note-editor with the one shared record module; unowned deletion is unreachable', () => {
  const fs = require('node:fs'), path = require('node:path');
  for (const file of ['index.html', 'sessions.html', 'm.html']) {
    const html = fs.readFileSync(path.join(__dirname, '../static', file), 'utf8');
    assert.ok(html.indexOf('edit-records.js') < html.indexOf('note-editor.js') && html.indexOf('edit-records.js') >= 0, file);
  }
  const source = fs.readFileSync(path.join(__dirname, '../static/note-editor.js'), 'utf8');
  assert.doesNotMatch(source, /function clearDraft\b|clearDraft\(|removeItem\(DRAFTS|setItem\(DRAFTS/);
  assert.doesNotMatch(source, /undoState\s*=\s*\{\s*before/);
});

test('U06 W2 never-durable original survives a later memory replacement and a verified input', () => {
  const f = fixture();
  f.storage.fail();
  const A = f.owner('A');
  const first = A.begin(fields('R1 after the first transform', { original: 'only full original' }));
  assert.equal(first.outcome, 'memoryOnly');
  assert.equal(first.witness, null);
  assert.equal(records(f.storage).length, 0, 'the original was durable before the failing replacement');
  const second = A.transition(first.record.id, { text: 'R2 after the second transform', original: 'R1 after the first transform' });
  assert.equal(second.outcome, 'memoryOnly');
  assert.equal(records(f.storage).length, 0);
  const held = A.read({ key: 'session:fixture' });
  assert.ok(held.some(entry => [entry.record.text, entry.record.original, entry.record.parked].includes('only full original')), 'replacement erased the only full original');
  assert.ok(held.some(entry => entry.record.text === 'R2 after the second transform' && entry.record.original === 'R1 after the first transform'), 'the current tuple was not published in memory');
  f.storage.recover();
  const verified = A.transition(second.record.id, { text: 'R2 typed once storage returned' });
  assert.equal(verified.outcome, 'kept');
  const originalOwner = A.read().find(entry => [entry.record.text, entry.record.original, entry.record.parked].includes('only full original'));
  assert.ok(originalOwner && originalOwner.outcome === 'kept', 'input did not establish verified recovery for the only full original');
  assert.equal(f.storage.getItem(originalOwner.witness.key), originalOwner.witness.value);
});

test('U06 W2 never-durable original survives use as current text, a correction and a later verified input', () => {
  const original = 'Full dictated original with alpha detail\n ';
  const corrected = 'Full dictated original with corrected detail\n ';
  const f = fixture();
  f.storage.fail();
  const A = f.owner('A');
  const dictated = A.begin(fields(original));
  assert.equal(dictated.outcome, 'memoryOnly');
  assert.equal(dictated.witness, null);
  assert.equal(records(f.storage).length, 0, 'the original was durable before the failing transform');
  const transformed = A.transition(dictated.record.id, { text: 'R1 transformed words', original });
  assert.equal(transformed.outcome, 'memoryOnly');
  assert.equal(transformed.record.original, original);
  // The existing Undo/recovery swap. Current text holding O is not a verified transfer.
  const used = A.transition(transformed.record.id, { text: original, original: 'R1 transformed words' });
  assert.equal(used.outcome, 'memoryOnly');
  assert.equal(used.record.text, original);
  assert.equal(used.witness, null);
  const edited = A.transition(used.record.id, { text: corrected });
  assert.equal(edited.outcome, 'memoryOnly');
  assert.equal(edited.record.text, corrected);
  assert.equal(edited.record.original, 'R1 transformed words');
  const held = A.read({ key: 'session:fixture' });
  const memoryOwner = held.find(entry => [entry.record.text, entry.record.original, entry.record.parked].includes(original));
  assert.ok(memoryOwner, 'using the original as current text then correcting it erased the only full original');
  assert.equal(records(f.storage).length, 0, 'a durable owner appeared while writes were still failing');
  f.storage.recover();
  const verified = A.transition(edited.record.id, { text: corrected + ' kept' });
  assert.equal(verified.outcome, 'kept');
  const durable = A.read().find(entry => [entry.record.text, entry.record.original, entry.record.parked].includes(original));
  assert.ok(durable && durable.outcome === 'kept', 'input did not establish verified recovery for the only full original');
  assert.equal(f.storage.getItem(durable.witness.key), durable.witness.value);
  assert.ok([JSON.parse(durable.witness.value).text, JSON.parse(durable.witness.value).original, JSON.parse(durable.witness.value).parked].includes(original));
  assert.ok(A.read().some(entry => entry.record.text === corrected + ' kept'), 'the correction was dropped to keep the original');
});

test('U06 W2 never-durable original survives successive Recovery holders before its first verified transfer', () => {
  const original = 'Full dictated original with alpha detail\n ';
  const firstCorrection = 'Full dictated original with corrected detail\n ';
  const secondCorrection = 'Full dictated original with second correction detail\n ';
  const holds = (entry, text) => [entry.record.text, entry.record.original, entry.record.parked].includes(text);
  const f = fixture();
  f.storage.fail();
  const A = f.owner('A');
  const dictated = A.begin(fields(original));
  assert.equal(dictated.outcome, 'memoryOnly');
  assert.equal(records(f.storage).length, 0, 'the original was durable before the failing transform');
  const transformed = A.transition(dictated.record.id, { text: 'R1 transformed words', original });
  const undone = A.transition(transformed.record.id, { text: original, original: 'R1 transformed words' });
  assert.equal(undone.record.text, original);
  const retained = A.read({ key: 'session:fixture' }).find(entry => entry.record.id !== undone.record.id && entry.record.original === original);
  assert.ok(retained, 'Undo did not retain the snapshot whose original Recovery can use');
  const used = A.transition(retained.record.id, { text: original, original: retained.record.text });
  assert.equal(used.record.text, original);
  assert.equal(used.witness, null);
  const corrected = A.transition(used.record.id, { text: firstCorrection });
  assert.equal(corrected.record.text, firstCorrection);
  const other = A.read().find(entry => entry.record.id !== corrected.record.id && entry.record.text === original);
  assert.ok(other, 'the other exact current copy was not still recoverable before it was corrected');
  const restored = A.transition(other.record.id, { text: secondCorrection });
  assert.equal(restored.record.text, secondCorrection);
  const after = A.read({ key: 'session:fixture' });
  assert.ok(after.some(entry => holds(entry, original)), 'successive Recovery use erased the only full original before verification');
  assert.ok(after.some(entry => entry.record.text === firstCorrection), 'the first correction was dropped to keep the original');
  assert.ok(after.some(entry => entry.record.text === secondCorrection), 'the second correction was dropped to keep the original');
  assert.equal(records(f.storage).length, 0, 'a durable owner appeared while writes were still failing');
  f.storage.recover();
  const verified = A.transition(restored.record.id, { text: secondCorrection + ' kept' });
  assert.equal(verified.outcome, 'kept');
  const durable = A.read().find(entry => holds(entry, original));
  assert.ok(durable && durable.outcome === 'kept', 'input did not establish verified recovery for the only full original');
  assert.equal(f.storage.getItem(durable.witness.key), durable.witness.value);
  assert.ok([JSON.parse(durable.witness.value).text, JSON.parse(durable.witness.value).original, JSON.parse(durable.witness.value).parked].includes(original));
  const verifiedRead = A.read();
  assert.ok(verifiedRead.some(entry => entry.record.text === secondCorrection + ' kept'), 'the later correction was dropped to keep the original');
  assert.ok(verifiedRead.some(entry => entry.record.text === firstCorrection), 'the earlier correction was dropped when storage returned');
});

test('U06 W2 unresolved parked words survive a later successful write that introduces a different parked result', () => {
  const f = fixture();
  f.storage.fail();
  const A = f.owner('A');
  const parked = A.begin(fields('current beside parked', { parked: 'unresolved parked one' }));
  assert.equal(parked.outcome, 'memoryOnly');
  assert.equal(parked.witness, null);
  assert.equal(records(f.storage).length, 0, 'the parked words were durable before replacement');
  f.storage.recover();
  const replaced = A.transition(parked.record.id, { text: 'current after parked replacement', parked: 'unresolved parked two' });
  assert.equal(replaced.outcome, 'kept');
  assert.equal(replaced.record.parked, 'unresolved parked two');
  const parkedOwner = A.read().find(entry => [entry.record.text, entry.record.original, entry.record.parked].includes('unresolved parked one'));
  assert.ok(parkedOwner, 'the successful write erased unresolved parked words');
  assert.equal(parkedOwner.outcome, 'kept');
  assert.equal(f.storage.getItem(parkedOwner.witness.key), parkedOwner.witness.value);
  assert.equal(f.storage.getItem(replaced.witness.key), replaced.witness.value);
});

test('U06 unreadable storage after a durable edit keeps its complete memory record on discovery', () => {
  const f = fixture(), adapter = f.storage.connect('A', () => {}), get = adapter.getItem;
  let unreadable = false;
  adapter.getItem = key => { if (unreadable) throw Error('storage became unreadable'); return get(key); };
  const A = f.owner('A', adapter), a = A.begin(fields('current full words', { original: 'full original', parked: 'full parked result' }));
  unreadable = true;
  const recovered = A.read({ key: 'session:fixture' });
  assert.equal(recovered.length, 1);
  assert.deepEqual(tuple(recovered[0].record), tuple(a.record));
  assert.equal(recovered[0].outcome, 'memoryOnly');
});

test('U06 equal-text adoption finishes the captured set when the recovered words are the note the copy stands on', () => {
  const f = fixture(), A = f.owner('A'), B = f.owner('B');
  const source = A.begin(fields('submitted S', { base: 'base B', key: 'session:equal-text' }));
  const copied = B.restore(source, { consume: false });
  assert.equal(f.storage.getItem(source.witness.key), source.witness.value, 'opening consumed the source');
  const stood = B.transition(copied.record.id, { base: 'submitted S' });
  assert.equal(stood.record.text, 'submitted S');
  assert.equal(stood.record.base, 'submitted S');
  const finished = B.restore(stood.record.id, { settleCopied: true });
  assert.notEqual(finished.outcome, 'memoryOnly', 'a resolved equal-text adoption was reported as not kept');
  assert.equal(finished.sourceKept, undefined);
  assert.equal(f.storage.getItem(source.witness.key), null, 'the captured leftover remained');
  assert.equal(B.restore(stood.record.id, { settleCopied: true }), null, 'a second finish rediscovered a source');

  const moved = A.begin(fields('kept words', { base: 'old base', key: 'session:other-base' }));
  const movedCopy = B.restore(moved, { consume: false });
  B.transition(movedCopy.record.id, { base: 'unrelated base', text: 'kept words and more' });
  const refused = B.restore(movedCopy.record.id, { settleCopied: true });
  assert.equal(refused.sourceKept, true, 'a base moved off the recovered words finished the set');
  assert.equal(f.storage.getItem(moved.witness.key), moved.witness.value);

  const protectedSource = A.begin(fields('submitted S', { base: 'base B', key: 'session:protected-equal', original: 'sole original' }));
  const protectedCopy = B.restore(protectedSource, { consume: false });
  const protectedStood = B.transition(protectedCopy.record.id, { base: 'submitted S' });
  assert.equal(protectedStood.outcome, 'kept', 'the original did not make the stood copy durable');
  const protectedFinished = B.restore(protectedStood.record.id, { settleCopied: true });
  assert.notEqual(protectedFinished && protectedFinished.sourceKept, true, 'a verified original blocked the finish');
  assert.equal(f.storage.getItem(protectedSource.witness.key), null, 'the protected leftover remained after a verified owner held it');
  assert.ok(records(f.storage).some(entry => [entry.record.text, entry.record.original, entry.record.parked].includes('sole original')),
    'the original was dropped before a verified owner held it');

  const failed = fixture(), sourceOwner = failed.owner('A');
  const failedSource = sourceOwner.begin(fields('submitted S', { base: 'base B', key: 'session:failed-equal' }));
  failed.storage.fail();
  const adopter = failed.owner('B');
  const memory = adopter.restore(failedSource, { consume: false });
  assert.equal(memory.outcome, 'memoryOnly');
  adopter.transition(memory.record.id, { base: 'submitted S', text: 'submitted S and unsaved' });
  const keptSource = adopter.restore(memory.record.id, { settleCopied: true });
  assert.equal(keptSource.sourceKept, true, 'unsaved memory-only words finished the source');
  assert.equal(failed.storage.getItem(failedSource.witness.key), failedSource.witness.value, 'a failed store removed the only durable source');
});

test('U06 a resolved copy treats a positively absent captured source as already done', () => {
  const f = fixture(), A = f.owner('A'), B = f.owner('B');
  const source = A.begin(fields('submitted S', { base: 'base B', key: 'session:gone' }));
  const copied = B.restore(source, { consume: false });
  const stood = B.transition(copied.record.id, { base: 'submitted S' });
  assert.equal(stood.record.text, stood.record.base);
  f.storage.removeItem(source.witness.key);
  const finished = B.restore(stood.record.id, { settleCopied: true });
  assert.notEqual(finished && finished.outcome, 'memoryOnly', 'an already-ended set was reported as not kept');
  assert.equal(finished.sourceKept, undefined);
  assert.equal(B.restore(stood.record.id, { settleCopied: true }), null, 'a second finish rediscovered a source');

  const changed = A.begin(fields('submitted S', { base: 'base B', key: 'session:changed' }));
  const changedCopy = B.restore(changed, { consume: false });
  const changedStood = B.transition(changedCopy.record.id, { base: 'submitted S' });
  f.storage.setItem(changed.witness.key, '{"not":"the captured witness"}');
  const refusedChanged = B.restore(changedStood.record.id, { settleCopied: true });
  assert.equal(refusedChanged.sourceKept, true, 'a key that still exists was treated as already gone');
  assert.equal(f.storage.getItem(changed.witness.key), '{"not":"the captured witness"}');

  const unsavedSource = A.begin(fields('submitted S', { base: 'base B', key: 'session:gone-unsaved' }));
  const unsavedCopy = B.restore(unsavedSource, { consume: false });
  B.transition(unsavedCopy.record.id, { base: 'submitted S', text: 'submitted S and unsaved' });
  f.storage.removeItem(unsavedSource.witness.key);
  const refusedUnsaved = B.restore(unsavedCopy.record.id, { settleCopied: true });
  assert.equal(refusedUnsaved.sourceKept, true, 'unsaved words on a gone source were treated as done');
});

test('U06 explicit settlement of a non-consuming copy removes only the captured source witness', () => {
  const f = fixture(), A = f.owner('A'), B = f.owner('B');
  const source = A.begin(fields('Words dictated before the page went away\n'));
  const copied = B.restore(source, { consume: false });
  assert.equal(f.storage.getItem(source.witness.key), source.witness.value, 'opening consumed the source');
  assert.equal(copied.record.base, 'saved base');
  assert.equal(copied.record.owner, 'B');
  const edited = B.transition(copied.record.id, { text: 'Corrected words saved after the reload' });
  assert.equal(edited.record.base, 'saved base', 'typing replaced the recovered base');
  const finished = B.restore(edited.record.id, { settleCopied: true });
  assert.equal(finished.outcome, 'kept');
  assert.equal(f.storage.getItem(source.witness.key), null, 'the captured source remained an automatic candidate');
  assert.equal(f.storage.getItem(edited.witness.key), edited.witness.value, 'settlement discarded the adopter');
  assert.equal(B.restore(edited.record.id, { settleCopied: true }), null, 'a second finish rediscovered a source');
});

test('U06 explicit settlement leaves a newer source revision and a write at the source deletion boundary', () => {
  const f = fixture(), adapter = f.storage.connect('B', () => {}), A = f.owner('A'), B = f.owner('B', adapter);
  const source = A.begin(fields('copied source words'));
  const copied = B.restore(source, { consume: false });
  const newer = A.transition(source.record.id, { text: 'newer source words after the copy' });
  const finished = B.restore(copied.record.id, { settleCopied: true });
  assert.equal(finished.outcome, 'kept');
  assert.equal(f.storage.getItem(source.witness.key), null);
  assert.equal(f.storage.getItem(newer.witness.key), newer.witness.value, 'settlement deleted the newer source revision');
  const again = A.begin(fields('boundary source words', { key: 'session:boundary' }));
  const copy = B.restore(again, { consume: false });
  const remove = adapter.removeItem.bind(adapter);
  let atBoundary = null, fired = false;
  adapter.removeItem = key => {
    if (!fired && key === again.witness.key) {
      fired = true;
      atBoundary = A.transition(again.record.id, { text: 'words written at the deletion boundary' });
    }
    return remove(key);
  };
  B.restore(copy.record.id, { settleCopied: true });
  assert.equal(fired, true, 'the source removal did not run');
  assert.equal(f.storage.getItem(atBoundary.witness.key), atBoundary.witness.value, 'the write at the deletion boundary was lost');
  assert.equal(f.storage.getItem(again.witness.key), null);
});

test('U06 failed copied-source verification keeps the source and does not throw', () => {
  const f = fixture(), A = f.owner('A'), source = A.begin(fields('source exact words', { original: 'only full original' }));
  f.storage.fail();
  const B = f.owner('B'), copied = B.restore(source, { consume: false });
  assert.equal(copied.outcome, 'memoryOnly');
  assert.equal(f.storage.getItem(source.witness.key), source.witness.value);
  const finished = B.restore(copied.record.id, { settleCopied: true });
  assert.equal(finished.outcome, 'memoryOnly');
  assert.equal(finished.sourceKept, true);
  assert.equal(f.storage.getItem(source.witness.key), source.witness.value, 'failed verification removed the only durable source');
  f.storage.recover();
  assert.doesNotThrow(() => B.restore(copied.record.id, { settleCopied: true }));
});

test('U06 explicit settlement does not promote protected source history into the next automatic draft', () => {
  const f = fixture(), A = f.owner('A'), B = f.owner('B');
  const S = 'Saved note before dictation', O = 'Exact full dictated original with an independent detail\n ';
  const R1 = 'First Refine result retaining the original', T = 'Second Refine result before the source page goes away';
  const started = A.begin(fields(O, { base: S, key: 'session:protected-history' }));
  const withOriginal = A.transition(started.record.id, { text: R1, original: O });
  const latest = A.transition(withOriginal.record.id, { text: T, original: R1 });
  const before = records(f.storage).filter(entry => entry.record.id === latest.record.id);
  const protectedOlder = before.find(entry => entry.record.original === O && entry.record.text === R1);
  assert.ok(protectedOlder, 'the only full original was not retained on an older source revision');
  assert.notEqual(protectedOlder.key, latest.witness.key);
  const copied = B.restore(latest, { consume: false });
  assert.equal(copied.record.text, T);
  assert.equal(f.storage.getItem(latest.witness.key), latest.witness.value, 'opening consumed the latest source');
  assert.equal(f.storage.getItem(protectedOlder.key), protectedOlder.value, 'opening consumed protected history');
  const edited = B.transition(copied.record.id, { text: 'Corrected note saved after recovery' });
  const finished = B.restore(edited.record.id, { settleCopied: true });
  assert.equal(finished.outcome, 'kept');
  assert.equal(f.storage.getItem(latest.witness.key), null, 'the captured latest source remained an automatic candidate');
  assert.equal(f.storage.getItem(protectedOlder.key), protectedOlder.value, 'settlement rewrote the protected history key');
  B.transition(edited.record.id, { text: 'Corrected note saved after recovery', base: 'Corrected note saved after recovery' });
  const after = records(f.storage).filter(entry => entry.record.key === 'session:protected-history');
  assert.ok(after.some(entry => [entry.record.text, entry.record.original, entry.record.parked].includes(O)), 'settlement dropped the only full original');
  const evidence = after.find(entry => entry.record.id === latest.record.id && entry.record.owner !== latest.record.owner &&
    entry.record.text === entry.record.base && entry.record.rev > latest.record.rev);
  assert.ok(evidence, 'settlement did not leave a settling-tab evidence revision of the copied edit');
  assert.equal(evidence.record.original, O);
  assert.notEqual(evidence.key, latest.witness.key.replace(/~\d+$/, '~' + (latest.record.rev + 1)), 'evidence reused the source tab next physical key');
  const newest = automaticCandidates(after);
  assert.ok(!newest.some(entry => entry.record.text === R1 || entry.record.text === T), 'a retained revision was still an automatic current candidate: ' + JSON.stringify(newest.map(entry => tuple(entry.record))));
  const fresh = f.owner('C').read({ key: 'session:protected-history' });
  const freshNewest = automaticCandidates(fresh);
  assert.ok(!freshNewest.some(entry => entry.record.text === R1 || entry.record.text === T), 'a fresh reader still selects protected history as current');
  assert.ok(fresh.some(entry => [entry.record.text, entry.record.original, entry.record.parked].includes(O)), 'fresh Recovery lost exact O');
  assert.equal(B.restore(edited.record.id, { settleCopied: true }), null, 'a second finish rediscovered a source');
});

test('U06 protected-history settlement leaves a newer source revision automatic and keeps the original', () => {
  const f = fixture(), A = f.owner('A'), B = f.owner('B');
  const O = 'Exact full dictated original with an independent detail\n ';
  const started = A.begin(fields(O, { original: null }));
  const older = A.transition(started.record.id, { text: 'first result', original: O });
  const latest = A.transition(older.record.id, { text: 'copied latest', original: 'first result' });
  const protectedOlder = records(f.storage).find(entry => entry.record.original === O);
  const copied = B.restore(latest, { consume: false });
  const newer = A.transition(latest.record.id, { text: 'newer source words after the copy' });
  const finished = B.restore(copied.record.id, { settleCopied: true });
  assert.equal(finished.outcome, 'kept');
  assert.equal(f.storage.getItem(newer.witness.key), newer.witness.value, 'settlement hid or deleted the newer source revision');
  assert.equal(f.storage.getItem(protectedOlder.key), protectedOlder.value, 'settlement rewrote protected history while a newer revision remained');
  const read = f.owner('C').read({ key: 'session:fixture' });
  const newest = read.filter(entry => entry.record.id === latest.record.id && !read.some(other =>
    other.record.id === entry.record.id && other.record.owner === entry.record.owner && other.record.rev > entry.record.rev));
  assert.equal(newest.length, 1);
  assert.equal(newest[0].record.text, 'newer source words after the copy');
  assert.ok(read.some(entry => entry.record.original === O), 'the newer revision path dropped the only full original');
});

test('U06 settled evidence does not reuse the source tab next key when that tab publishes during the finish', () => {
  const f = fixture(), sourceAdapter = f.storage.connect('source A', () => {}), adopterAdapter = f.storage.connect('adopter B', () => {});
  const A = f.owner('source A', sourceAdapter), B = f.owner('adopter B', adopterAdapter);
  const S = 'Saved note before dictation', O = 'Exact full dictated original with an independent detail\n ';
  const R1 = 'First Refine result retaining the original', T = 'Second Refine result before the source page goes away';
  const C = 'Corrected note saved after recovery', T2 = 'New source words published while settled evidence is being written\n ';
  const started = A.begin(fields(O, { base: S, key: 'session:evidence-publication' }));
  const older = A.transition(started.record.id, { text: R1, original: O });
  const selected = A.transition(older.record.id, { text: T, original: R1 });
  const copied = B.restore(selected, { consume: false });
  const edited = B.transition(copied.record.id, { text: C });
  const sourceNext = selected.witness.key.replace(/~\d+$/, '~' + (selected.record.rev + 1));
  const originalSet = adopterAdapter.setItem.bind(adopterAdapter);
  let boundaryReached = false, newer = null, evidenceKey = null;
  adopterAdapter.setItem = (key, value) => {
    if (!boundaryReached && key.startsWith(P)) {
      boundaryReached = true;
      evidenceKey = key;
      newer = A.transition(selected.record.id, { text: T2 });
    }
    return originalSet(key, value);
  };
  const finished = B.restore(edited.record.id, { settleCopied: true });
  assert.equal(boundaryReached, true, 'the finishing evidence write was not reached');
  assert.equal(newer && newer.outcome, 'kept', 'the competing source publication was not verified');
  assert.notEqual(evidenceKey, newer.witness.key, 'finishing evidence reused the source publication key');
  assert.notEqual(evidenceKey, sourceNext, 'finishing evidence targeted the source tab next physical key');
  assert.equal(f.storage.getItem(newer.witness.key), newer.witness.value, 'settled evidence overwrote the verified newer source tuple');
  assert.equal(f.storage.getItem(sourceNext), newer.witness.value, 'the source next key does not still hold the source tuple');
  assert.equal(finished.outcome, 'kept', 'a non-colliding finish was reported as not durable');
  const fresh = f.owner('fresh reader C').read({ key: 'session:evidence-publication' });
  assert.ok(fresh.some(entry => [entry.record.text, entry.record.original, entry.record.parked].includes(T2)), 'a fresh recovery reader cannot find the newer source words');
  assert.ok(fresh.some(entry => [entry.record.text, entry.record.original, entry.record.parked].includes(O)), 'the protected original was lost');
  const automatic = automaticCandidates(fresh);
  assert.ok(automatic.some(entry => entry.record.text === T2), 'the newer source revision was not an automatic candidate');
  assert.ok(!automatic.some(entry => entry.record.text === R1 || entry.record.text === T), 'protected history became the automatic candidate beside the newer source');
  const evidenceValue = f.storage.getItem(evidenceKey);
  const continued = A.transition(selected.record.id, { text: 'source continuation after the finish' });
  assert.equal(continued.outcome, 'kept');
  assert.notEqual(continued.witness.key, evidenceKey, 'a later source continuation reused the evidence key');
  assert.notEqual(continued.witness.key, newer.witness.key, 'source continuation reused the newer recovery key');
  assert.equal(f.storage.getItem(continued.witness.key), continued.witness.value, 'source continuation was not durable');
  assert.equal(f.storage.getItem(evidenceKey), evidenceValue, 'source continuation rewrote the finishing evidence');
  const retiredOrKept = f.storage.getItem(newer.witness.key);
  assert.ok(retiredOrKept === null || retiredOrKept === newer.witness.value, 'the newer recovery key was overwritten rather than kept or exactly retired by its owner');
});

test('U06 copied-source settlement keeps a sole original on the verified adopter and does not clear a foreign newer key', () => {
  const f = fixture(), A = f.owner('A'), B = f.owner('B'), C = f.owner('C');
  const source = A.begin(fields('source current', { original: 'sole full original' }));
  const foreign = C.begin(fields('foreign newer words'));
  const copied = B.restore(source, { consume: false });
  assert.equal(copied.record.original, 'sole full original');
  const finished = B.restore(copied.record.id, { settleCopied: true });
  assert.equal(finished.outcome, 'kept');
  assert.equal(f.storage.getItem(source.witness.key), null);
  assert.equal(f.storage.getItem(foreign.witness.key), foreign.witness.value, 'settlement cleared an unrelated owner');
  const held = JSON.parse(f.storage.getItem(copied.witness.key));
  assert.equal(held.original, 'sole full original');
  assert.equal(held.base, 'saved base');
});

test('U06 failed clear read-back is not reported as a successful exact removal', () => {
  const f = fixture(), adapter = f.storage.connect('A', () => {}), get = adapter.getItem;
  let unreadable = false;
  adapter.getItem = key => { if (unreadable) throw Error('clear cannot verify storage'); return get(key); };
  const A = f.owner('A', adapter), a = A.begin(fields('words whose clear was not verified'));
  unreadable = true;
  assert.equal(A.clear(a.record.id, a.witness), false);
  assert.equal(f.storage.getItem(a.witness.key), a.witness.value);
  assert.equal(A.read(a.record.id).record.text, 'words whose clear was not verified');
  A.read({ key: 'session:fixture' }); unreadable = false;
  assert.equal(A.clear(a.record.id, a.witness), true);
  assert.equal(A.read(a.record.id), null, 'verified settlement cannot resurrect the same memory-only version');
});

test('U06 Chain 3 take-over set: a deliberate finish ends exactly the versions that edit took over', () => {
  // S3X29O §3 item 4. Pages are separate owners on one store; dropping an owner is a discarded page.
  // Selection is the owner's rule. A finish is the editor's settleEdit sequence, not a handler special case.
  const rule = require('../static/edit-records.js').automaticCandidates;
  if (typeof rule !== 'function') throw new Error('owner automaticCandidates is not exported');
  const failures = [];
  const check = (name, fn) => { try { fn(); } catch (error) { failures.push(name + ': ' + error.message); } };
  const draftEntries = storage => Object.entries(storage.snapshot().entries).filter(([key]) => key.startsWith(P));
  const wordsOf = record => [record.text, record.original, record.parked];
  function world() {
    const storage = makeStorage();
    let t = 1700000000000, n = 0;
    const owner = tabId => create({ storage, tabId, now: () => ++t, random: () => 'takeover-' + (++n) });
    return { storage, owner };
  }
  function unresolved(owner, key) {
    return rule(owner.read({ key })).filter(entry => entry.record.text !== entry.record.base).map(entry => entry.record.text);
  }
  function hold(owner, key, word) {
    return owner.read({ key }).find(entry => wordsOf(entry.record).includes(word)) || null;
  }
  function page(w, tab, key, saved) {
    const owner = w.owner(tab);
    const state = { owner, key, noteText: saved, edit: null };
    state.open = serverText => {
      const before = w.storage.snapshot().entries;
      const entries = owner.read({ key });
      const latest = rule(entries);
      const selected = latest.find(entry => entry.record.text !== entry.record.base) || latest[0];
      let edit = selected ? owner.restore(selected, { consume: false }) : owner.begin({ targetKind: 'note', key, base: serverText, text: serverText });
      if (!edit) throw new Error('open produced no edit');
      if (selected && selected.record.text === selected.record.base) edit = owner.transition(edit.record.id, { text: serverText, base: serverText });
      const after = w.storage.snapshot().entries;
      for (const physical of Object.keys(before)) {
        if (after[physical] !== before[physical]) throw new Error('open removed or rewrote ' + physical);
      }
      state.edit = edit; state.noteText = serverText; return state;
    };
    state.type = text => { state.edit = owner.transition(state.edit.record.id, { text }); return state; };
    state.refine = text => { state.edit = owner.transition(state.edit.record.id, { text, original: state.edit.record.text }); return state; };
    state.park = (text, parked) => { state.edit = owner.transition(state.edit.record.id, { text, original: state.edit.record.text, parked }); return state; };
    state.escape = () => {
      const before = w.storage.snapshot().entries;
      const after = w.storage.snapshot().entries;
      for (const physical of Object.keys(before)) if (after[physical] !== before[physical]) throw new Error('Escape removed or rewrote ' + physical);
      return state;
    };
    state.recover = (entry, action, text) => {
      if (!entry) throw new Error('recovery entry is missing');
      const displaced = state.edit;
      const restored = owner.restore(entry, { consume: true, displaced });
      if (!restored) throw new Error('restore returned null');
      state.edit = action ? owner.transition(restored.record.id, { text, original: restored.record.text }) : restored;
      return state;
    };
    state.finish = settled => {
      const captured = state.edit;
      owner.restore(captured.record.id, { settleCopied: true });
      const latest = owner.read(captured.record.id);
      if (latest && latest.record.rev !== captured.record.rev) {
        owner.clear(captured.record.id, captured.witness);
        return state;
      }
      if (captured.record.original !== null || captured.record.parked != null) {
        state.edit = owner.transition(captured.record.id, { text: settled, base: settled });
      } else if (!captured.witness) {
        state.edit = owner.transition(captured.record.id, { text: settled, base: settled });
        owner.clear(captured.record.id, state.edit.witness);
      } else owner.clear(captured.record.id, captured.witness);
      return state;
    };
    state.open(saved);
    return state;
  }
  function expectEnded(w, live, key, saved, stale, kept, survive) {
    const readers = [...live.map(item => item.owner), w.owner('fresh-' + key + '-' + live.length)];
    for (const owner of readers) {
      const texts = unresolved(owner, key);
      for (const bad of stale) if (texts.includes(bad)) throw new Error('offers ' + JSON.stringify(bad) + ' instead of saved ' + JSON.stringify(saved) + '; candidates ' + JSON.stringify(texts));
      for (const good of survive) if (!texts.includes(good)) throw new Error('untaken version ' + JSON.stringify(good) + ' was not offered; candidates ' + JSON.stringify(texts));
      if (!survive.length && (texts[0] ?? saved) !== saved) throw new Error('quick Save would submit ' + JSON.stringify(texts[0]) + ' instead of ' + JSON.stringify(saved));
    }
    const present = draftEntries(w.storage).map(([, value]) => JSON.parse(value));
    for (const word of kept) if (!present.some(record => wordsOf(record).includes(word))) throw new Error('protected word lost: ' + JSON.stringify(word));
  }
  const S = 'Saved note', T = 'First page unsent text', T2 = 'Middle page replacement', U = 'Live page unsent text', C = 'Corrected saved text';
  const O = 'Exact dictated original', R1 = 'First refine result', TT = 'Second refine result', PARKED = 'Parked refine result';

  check('W1(a) Save', () => {
    const w = world(), key = 'session:w1a-save';
    const d1 = page(w, 'D1', key, S).type(T).escape();
    const d2 = page(w, 'D2', key, S).escape();
    const d3 = page(w, 'D3', key, S).type(C);
    d3.finish(C);
    expectEnded(w, [d3], key, C, [T], [], []);
  });
  check('W1(a) Cancel', () => {
    const w = world(), key = 'session:w1a-cancel';
    page(w, 'D1', key, S).type(T).escape();
    page(w, 'D2', key, S).escape();
    const d3 = page(w, 'D3', key, S);
    d3.finish(S);
    expectEnded(w, [d3], key, S, [T], [], []);
  });
  check('W1(b) Save', () => {
    const w = world(), key = 'session:w1b';
    page(w, 'D1', key, S).type(T).escape();
    page(w, 'D2', key, S).type(T2).escape();
    const d3 = page(w, 'D3', key, S).type(C);
    d3.finish(C);
    expectEnded(w, [d3], key, C, [T, T2], [], []);
  });
  check('W1(c) two live pages Save', () => {
    const w = world(), key = 'session:w1c';
    const a = page(w, 'A', key, S).type(U).escape();
    const b = page(w, 'B', key, S).escape();
    a.open(S).type(C).finish(C);
    expectEnded(w, [a, b], key, C, [U], [], []);
  });
  check('W2(a) Use original then Save', () => {
    const w = world(), key = 'session:w2a-save';
    const a = page(w, 'A', key, S).type(O).refine(R1).refine(TT);
    const older = hold(a.owner, key, O);
    a.recover(older, true, O).finish(O);
    expectEnded(w, [a], key, O, [TT, R1], [O], []);
  });
  check('W2(a) Use original then Cancel', () => {
    const w = world(), key = 'session:w2a-cancel';
    const a = page(w, 'A', key, S).type(O).refine(R1).refine(TT);
    const older = hold(a.owner, key, O);
    a.recover(older, true, O).finish(S);
    expectEnded(w, [a], key, S, [TT, R1], [O], []);
  });
  check('W2(b) later page Use original then Save', () => {
    const w = world(), key = 'session:w2b';
    const a = page(w, 'A', key, S).type(O).refine(R1).refine(TT).escape();
    const b = page(w, 'B', key, S);
    b.recover(hold(b.owner, key, O), true, O).finish(O);
    expectEnded(w, [b], key, O, [TT, R1], [O], []);
  });
  check('W2(c) Restore this edit then Save', () => {
    const w = world(), key = 'session:w2c-save';
    const b = page(w, 'B', key, S);
    const a = page(w, 'A', key, S).type(O).refine(R1).refine(TT).escape();
    b.recover(hold(b.owner, key, TT), false).type(C).finish(C);
    expectEnded(w, [b], key, C, [TT, R1], [O], []);
  });
  check('W2(c) Restore this edit then Cancel', () => {
    const w = world(), key = 'session:w2c-cancel';
    const b = page(w, 'B', key, S);
    page(w, 'A', key, S).type(O).refine(R1).refine(TT).escape();
    b.recover(hold(b.owner, key, TT), false).finish(S);
    expectEnded(w, [b], key, S, [TT, R1], [O], []);
  });
  check('M1 Delete after two-hop pickup', () => {
    const w = world(), key = 'session:m1-delete';
    page(w, 'D1', key, S).type(T).escape();
    page(w, 'D2', key, S).escape();
    const d3 = page(w, 'D3', key, S);
    d3.finish('');
    expectEnded(w, [d3], key, '', [T], [], []);
  });
  check('M1 RA&S landing after two-hop pickup', () => {
    const w = world(), key = 'session:m1-ras';
    page(w, 'D1', key, S).type(T).escape();
    page(w, 'D2', key, S).escape();
    const d3 = page(w, 'D3', key, S).refine(C);
    d3.finish(C);
    expectEnded(w, [d3], key, C, [T], [], []);
  });
  check('M2 Use original, Escape, reload, Save', () => {
    const w = world(), key = 'session:m2';
    const a = page(w, 'A', key, S).type(O).refine(R1).refine(TT);
    a.recover(hold(a.owner, key, O), true, O).escape();
    const reloaded = page(w, 'A-reloaded', key, S);
    reloaded.finish(O);
    expectEnded(w, [reloaded], key, O, [TT, R1], [O], []);
  });
  check('M3 stale own-current Use original then Save', () => {
    const w = world(), key = 'session:m3';
    const a = page(w, 'A', key, S).type(O).refine(R1);
    const painted = hold(a.owner, key, O);
    a.type(R1 + ' plus a few words');
    a.recover(painted, true, O).finish(O);
    expectEnded(w, [a], key, O, [R1, R1 + ' plus a few words'], [O], []);
  });
  check('M4 Cancel of Use original in an automatic copy', () => {
    const w = world(), key = 'session:m4-cancel';
    page(w, 'A', key, S).type(O).refine(R1).refine(TT).escape();
    const b = page(w, 'B', key, S);
    b.recover(hold(b.owner, key, O), true, O).finish(S);
    expectEnded(w, [b], key, S, [TT, R1], [O], []);
  });
  check('M4 Use parked result inside an automatic copy, then Cancel', () => {
    const w = world(), key = 'session:m4-parked';
    page(w, 'A', key, S).type(O).park(R1, PARKED).refine(TT).escape();
    const b = page(w, 'B', key, S);
    const parkedEntry = b.owner.read({ key }).find(entry => entry.record.parked === PARKED && entry.record.id !== b.edit.record.id);
    b.recover(parkedEntry, true, PARKED).finish(S);
    expectEnded(w, [b], key, S, [TT, R1], [PARKED, O], []);
  });
  check('M4 Restore this edit inside an automatic copy, then Save', () => {
    const w = world(), key = 'session:m4-restore';
    page(w, 'A', key, S).type(O).refine(R1).refine(TT).escape();
    const b = page(w, 'B', key, S);
    const painted = hold(b.owner, key, TT);
    b.type('copy typing');
    b.recover(painted, false).type(C).finish(C);
    expectEnded(w, [b], key, C, [TT, 'copy typing', R1], [O], []);
  });
  check('J4 Use original on the window current version then Save', () => {
    const w = world(), key = 'session:j4';
    const a = page(w, 'A', key, S).type(O).refine(R1);
    a.recover(hold(a.owner, key, O), true, O).finish(O);
    expectEnded(w, [a], key, O, [R1], [O], []);
  });
  check('control: newer source revision survives the copy finish', () => {
    const w = world(), key = 'session:newer';
    const a = page(w, 'A', key, S).type(T).escape();
    const b = page(w, 'B', key, S);
    a.type('newer source words');
    b.finish(C);
    expectEnded(w, [a, b], key, C, [T], [], ['newer source words']);
  });
  check('control: another page typing the finisher never took over survives', () => {
    const w = world(), key = 'session:sibling';
    page(w, 'A', key, S).type(T).escape();
    const finisher = page(w, 'B', key, S).type(C);
    const sibling = page(w, 'C', key, S).type('sibling typing');
    finisher.finish(C);
    expectEnded(w, [finisher, sibling], key, C, [T], [], ['sibling typing']);
  });
  check('control: open and Escape remove nothing', () => {
    const w = world(), key = 'session:nonconsume';
    const a = page(w, 'A', key, S).type(T).escape();
    const before = w.storage.snapshot().entries;
    const b = page(w, 'B', key, S).escape();
    const after = w.storage.snapshot().entries;
    for (const physical of Object.keys(before)) if (after[physical] !== before[physical]) throw new Error('open or Escape consumed ' + physical);
    if (!hold(b.owner, key, T)) throw new Error('Escape dropped the unsent text');
    expectEnded(w, [a, b], key, S, [], [], [T]);
  });
  assert.equal(failures.length, 0, failures.length + ' order(s) failed:\n' + failures.join('\n'));
});

// W-G. One unfinished open must not store another record inside itself. KB is 1,000 bytes.
function growthWorld() {
  const storage = makeStorage();
  let t = 1700000000000, n = 0;
  const owner = tabId => create({ storage, tabId, now: () => ++t, random: () => 'g-' + (++n) });
  return { storage, owner };
}
function growthValues(storage) {
  return Object.entries(storage.snapshot().entries).filter(([key]) => key.startsWith(P)).map(([, value]) => value);
}
function assertNoEmbedding(values, where) {
  for (let i = 0; i < values.length; i++) {
    for (let j = 0; j < values.length; j++) {
      if (i === j || values[j].length < 40) continue;
      const escaped = JSON.stringify(values[j]).slice(1, -1);
      assert.equal(values[i].includes(values[j]), false, where + ' embeds another record raw');
      assert.equal(values[i].includes(escaped), false, where + ' embeds another record JSON-escaped');
    }
  }
}
function unfinishedChain(noteText, unsent, hops, bound) {
  const { storage, owner } = growthWorld();
  const key = 'session:growth';
  const d1 = owner('D1');
  const begun = d1.begin({ targetKind: 'note', key, base: noteText, text: noteText });
  const typed = d1.transition(begun.record.id, { text: unsent });
  const plain = typed.witness.value.length;
  assert.equal(typed.witness.value.includes('"takenOver"'), false, 'the plain copy already carries a take-over field');
  console.log('plain copy size', plain, 'note', noteText.length, 'unsent', unsent.length);
  const curve = [];
  for (let hop = 2; hop <= hops; hop++) {
    const page = owner('D' + hop);
    const entries = page.read({ key });
    const latest = automaticCandidates(entries);
    const selected = latest.find(entry => entry.record.text !== entry.record.base) || latest[0];
    page.restore(selected, { consume: false });
    const values = growthValues(storage);
    const total = storage.snapshot().serializedBytes;
    const largest = Math.max(...values.map(value => value.length));
    curve.push({ hop, total, largest, records: values.length });
    console.log('hop', hop, 'total', total, 'largest', largest, 'records', values.length);
    assertNoEmbedding(values, 'hop ' + hop);
    const recordCap = 3 * plain;
    assert.ok(largest <= recordCap, 'largest record ' + largest + ' exceeds 3 x plain copy ' + plain + ' (' + recordCap + ') at N=' + hop);
    if (bound.total) {
      const cap = bound.total(hop);
      assert.ok(total <= cap, 'total ' + total + ' exceeds ' + cap + ' at N=' + hop);
    }
  }
  const finisher = owner('finisher');
  const open = finisher.read({ key });
  const picked = automaticCandidates(open).find(entry => entry.record.text !== entry.record.base) || automaticCandidates(open)[0];
  const copied = finisher.restore(picked, { consume: false });
  finisher.restore(copied.record.id, { settleCopied: true });
  if (copied.record.original !== null || copied.record.parked != null) {
    finisher.transition(copied.record.id, { text: noteText, base: noteText });
  } else if (copied.witness) finisher.clear(copied.record.id, copied.witness);
  const fresh = owner('fresh');
  const candidates = automaticCandidates(fresh.read({ key }));
  const unresolved = candidates.filter(entry => entry.record.text !== entry.record.base);
  assert.deepEqual(unresolved.map(entry => entry.record.text), [], 'a chain member remained automatic current: ' + JSON.stringify(unresolved.map(entry => entry.record.text)));
  const selected = unresolved[0] || candidates[0];
  assert.equal(selected ? selected.record.text : noteText, noteText, 'a fresh open would not show the saved note');
  return { plain, curve };
}
const growthNote = 'A realistic saved note for Dan. '.repeat(12).slice(0, 420);
const growthEdit = 'Unsent correction typed over the saved note, about the same length as an ordinary edit. '.repeat(3).slice(0, 130);
const growthLong = 'A realistic saved note for Dan, long enough to fill a real edit. '.repeat(90).slice(0, 5000);

test('U06 W-G byte growth: unfinished opens stay linear and one finish ends the chain', () => {
  assert.equal(growthNote.length, 384);
  assert.equal(growthEdit.length, 130);
  assert.equal(growthLong.length, 5000);
  unfinishedChain(growthNote, growthEdit, 20, { total: hop => 50000 + 1500 * hop });
  unfinishedChain(growthLong, growthEdit, 12, { total: hop => hop === 12 ? 300000 : Infinity });
});

test('U06 W-G control: planted bytes at a taken-over key are not removed', () => {
  const { storage, owner } = growthWorld();
  const key = 'session:planted', S = 'Saved note', T = 'Unsent text', planted = 'planted bytes that are not the captured record';
  function scenario(depth) {
    const writer = owner('W' + depth);
    const begun = writer.begin({ targetKind: 'note', key: key + depth, base: S, text: S });
    const typed = writer.transition(begun.record.id, { text: T });
    let page = owner('C' + depth + '-2');
    let selected = automaticCandidates(page.read({ key: key + depth })).find(entry => entry.record.text !== entry.record.base);
    let copied = page.restore(selected, { consume: false });
    for (let hop = 3; hop <= depth; hop++) {
      page = owner('C' + depth + '-' + hop);
      selected = automaticCandidates(page.read({ key: key + depth })).find(entry => entry.record.text !== entry.record.base);
      copied = page.restore(selected, { consume: false });
    }
    storage.setItem(typed.witness.key, planted);
    page.restore(copied.record.id, { settleCopied: true });
    assert.equal(storage.getItem(typed.witness.key), planted, 'planted bytes at depth ' + depth + ' were removed');
  }
  scenario(2);
  scenario(4);
});

test('U06 W-G control: a copy published without the field settles as before', () => {
  const { storage, owner } = growthWorld();
  const key = 'session:absent', S = 'Saved note', T = 'Old unsent text';
  const d1 = owner('old-D1');
  const typed = d1.transition(d1.begin({ targetKind: 'note', key, base: S, text: S }).record.id, { text: T });
  const oldCopy = { ...JSON.parse(typed.witness.value), id: 'oldcopy1', owner: 'old-D2', rev: 1, at: typed.record.at + 5 };
  delete oldCopy.takenOver;
  storage.setItem(P + encodeURIComponent('oldcopy1') + '~' + encodeURIComponent('old-D2') + '~1', JSON.stringify(oldCopy));
  const finishCopy = tab => {
    const page = owner(tab);
    const selected = automaticCandidates(page.read({ key })).find(entry => entry.record.text !== entry.record.base) || automaticCandidates(page.read({ key }))[0];
    const copied = page.restore(selected, { consume: false });
    page.restore(copied.record.id, { settleCopied: true });
    if (copied.witness && copied.record.original == null && copied.record.parked == null) page.clear(copied.record.id, copied.witness);
    return copied;
  };
  const first = finishCopy('D3');
  assert.equal(first.record.text, T, 'the field-less copy was not the automatic selection');
  const afterFirst = growthValues(storage).map(value => JSON.parse(value));
  assert.ok(!afterFirst.some(record => record.id === 'oldcopy1' && record.text === T), 'the finished old copy itself survived');
  assert.ok(afterFirst.some(record => record.id === typed.record.id && record.text === T), 'the grandfathered source did not survive the first finish');
  finishCopy('D4');
  const stale = automaticCandidates(owner('fresh').read({ key })).filter(entry => entry.record.text !== entry.record.base);
  assert.deepEqual(stale.map(entry => entry.record.text), [], 'a second finish did not end the remaining stale version');
});
