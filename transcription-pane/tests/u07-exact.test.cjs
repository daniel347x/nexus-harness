// U07: one verified current+original+parked write, and a Send receipt that clears only the version it acknowledged.
// These cases fail on the 2f117ca0 mutable-key store (no transition, sent deletes prefix:id).
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { webcrypto } = require('node:crypto');

const recordsSrc = fs.readFileSync(path.join(__dirname, '../static/edit-records.js'), 'utf8');
const draftsSrc = fs.readFileSync(path.join(__dirname, '../static/drafts.js'), 'utf8');
// These historical multi-original cases exercise old stored lines and their exact settlement, not the new
// latest-tuple retention policy. Seed them as a pre-Leg 7 writer would: no latest-tuple marker on a new draft.
// The production settlement, adoption, read-failure and foreign-version code below is otherwise unmodified.
// draft-storage-pressure.test.cjs and phone-draft-storage-migration cover current retention and the real migration.
const legacyDraftsSrc = draftsSrc
  .replace('d.historyReady = true;\n      drafts.set', 'd.historyReady = false;\n      drafts.set')
  .replace('function retirePast(d) {', 'function retirePast(d) { return; // The legacy writer did not run this collector.');

function memory(map = new Map()) {
  const fail = { write: 0, read: 0, remove: 0 };
  const arm = { on: false, key: null };
  const api = {
    map, fail, arm,
    get length() { return map.size; },
    key: i => [...map.keys()][i] ?? null,
    getItem(k) {
      if (arm.on && arm.key === k) throw new Error('read failed');
      if (fail.read) { fail.read--; throw new Error('read failed'); }
      return map.get(k) ?? null;
    },
    setItem(k, v) { if (fail.write) { fail.write--; throw new Error('quota'); } map.set(k, String(v)); },
    removeItem(k) { if (fail.remove) { fail.remove--; throw new Error('remove failed'); } map.delete(k); },
  };
  return api;
}
function open(storage, page) {
  const ctx = vm.createContext({ crypto: webcrypto, TextEncoder, setTimeout: fn => fn && 0 });
  vm.runInContext(recordsSrc, ctx);
  vm.runInContext(legacyDraftsSrc, ctx);
  let n = 0;
  const s = ctx.opcDrafts.create({ prefix: 'pane_drafts_v1', storage, page, tabId: page, now: () => 1_700_000_000_000 + n,
    random: () => String(++n).padStart(12, 'a') });
  return s;
}
function versions(storage, id) {
  return [...storage.map.keys()].filter(key => key.startsWith('pane_drafts_v1:' + id + '~'));
}

test('ack_preserves_persisted_newer_tab', () => {
  const storage = memory();
  const t = open(storage, 'tab-t');
  const d = t.load('sent words');
  t.transition(d.id, { text: 'refined', alt: { text: 'sent words', kind: 'original' } });
  const witness = t.witnessOf(d.id);
  const t2 = open(storage, 'tab-t2');
  t2.load('');
  const theirs = t2.get(d.id);
  t2.setText(theirs.id, 'newer from the other tab');
  assert.equal(t.sent(d.id, d.rev, 'refined', { ...witness, release: () => true }), true);
  assert.equal(storage.getItem(witness.key), null, 'the acknowledged version is gone');
  const left = [...storage.map.entries()].filter(([key, value]) => key.startsWith('pane_drafts_v1:') && key.includes('~') && JSON.parse(value).text === 'newer from the other tab');
  assert.equal(left.length, 1, 'the other tab\'s newer version keeps its own key');
});

test('write_between_read_and_clear', () => {
  // Other-tab interleaving: T2 writes its own version between T's witness read and delete.
  const storage = memory();
  const t = open(storage, 'tab-t');
  const d = t.load('before');
  const witness = t.witnessOf(d.id);
  const t2 = open(storage, 'tab-t2');
  t2.load('');
  const before = storage.getItem;
  storage.getItem = function (key) {
    if (key === witness.key && !storage.getItem.fired) {
      storage.getItem.fired = true;
      t2.setText(d.id, 't2 wrote between read and clear');
    }
    return before.call(this, key);
  };
  assert.equal(t.sent(d.id, d.rev, 'before', { ...witness, release: () => true }), true);
  assert.equal(storage.getItem(witness.key), null, 'the acknowledged version is removed');
  const left = [...storage.map.entries()].filter(([, value]) => {
    try { return JSON.parse(value).text === 't2 wrote between read and clear'; } catch (_) { return false; }
  });
  assert.equal(left.length, 1, 'T2\'s version survives');
  assert.equal(JSON.parse(left[0][1]).owner, 'tab-t2');
});

test('write_between_read_and_clear same tab keeps the edited draft', () => {
  const storage = memory();
  const t = open(storage, 'tab-t');
  const d = t.load('before');
  const witness = t.witnessOf(d.id);
  const before = storage.getItem;
  storage.getItem = function (key) {
    if (key === witness.key && !storage.getItem.fired) {
      storage.getItem.fired = true;
      t.setText(d.id, 'written between read and clear');
    }
    return before.call(this, key);
  };
  assert.equal(t.sent(d.id, d.rev, 'before', { ...witness, release: () => true }), false);
  assert.notEqual(t.live(d.id)?.mark, 'sent');
  assert.equal(t.get(d.id).text, 'written between read and clear');
});

test('refine_tuple_quota_failure', () => {
  const storage = memory();
  const s = open(storage, 'tab-q');
  const d = s.load('original words');
  const before = [...storage.map.entries()];
  storage.fail.write = 1;
  assert.throws(() => s.transition(d.id, { text: 'refined', alt: { text: 'original words', kind: 'original' } }), /readback|quota/);
  assert.equal(s.get(d.id).text, 'refined');
  assert.equal(s.get(d.id).alt.text, 'original words');
  assert.deepEqual([...storage.map.entries()], before, 'the previous durable tuple is untouched');
});

test('original_survives_reload', () => {
  const storage = memory();
  const s = open(storage, 'tab-r');
  const d = s.load('first');
  s.transition(d.id, { text: 'refined', alt: { text: 'first', kind: 'original' } });
  const again = open(storage, 'tab-r');
  const loaded = again.load('');
  const found = again.get(d.id) || loaded;
  assert.equal(found.text, 'refined');
  assert.equal(found.alt.kind, 'original');
  assert.equal(found.alt.text, 'first');
  assert.equal(again.nameOf(found.id), 'yellow');
});

test('legacy draft keeps colour, order and alternate, and is not a note', () => {
  const storage = memory();
  const id = 'abc12345';
  storage.setItem('pane_drafts_v1', JSON.stringify({ schemaVersion: 1, order: [id], active: id, deleted: null }));
  storage.setItem('pane_drafts_v1:' + id, JSON.stringify({
    schemaVersion: 1, id, color: 2, text: 'legacy draft', rev: 4, createdAt: 10, alt: { text: 'before refine', kind: 'original', at: 11 },
  }));
  const s = open(storage, 'tab-l');
  const d = s.load('');
  assert.equal(d.id, id);
  assert.equal(d.text, 'legacy draft');
  assert.equal(d.alt.text, 'before refine');
  assert.equal(s.nameOf(d.id), 'pink');
  assert.equal(storage.getItem('pane_drafts_v1:' + id), null, 'the legacy key is removed only after the version is durable');
  const draftKeys = [...storage.map.keys()].filter(key => key.startsWith('pane_drafts_v1:') && key.includes('~'));
  assert.equal(draftKeys.length, 1);
  const parsed = JSON.parse(storage.getItem(draftKeys[0]));
  assert.equal(parsed.targetKind, 'main');
  assert.notEqual(parsed.targetKind, 'note');
  assert.equal(parsed.meta.color, 2);
});

test('concurrent clear and index write leaves the other version', () => {
  const storage = memory();
  const t = open(storage, 'tab-t');
  const d = t.load('mine');
  const witness = t.witnessOf(d.id);
  const t2 = open(storage, 'tab-t2');
  t2.load('');
  t2.switchTo(t2.get(d.id).id);
  storage.setItem('pane_drafts_v1', JSON.stringify({ schemaVersion: 1, order: [], active: null, deleted: null }));
  assert.equal(t.sent(d.id, d.rev, 'mine', witness), true);
  const again = open(storage, 'tab-t3');
  again.load('');
  const holdsMine = value => { try { return JSON.parse(value).text === 'mine'; } catch (_) { return false; } };
  assert.equal([...storage.map.values()].some(holdsMine), false, 'no stored version holds the acknowledged words');
  assert.equal(again.list().some(item => item.text === 'mine'), false, 'a fresh load does not list the acknowledged draft');
  for (const item of again.list()) {
    if (!item.text) continue;
    assert.ok([...storage.map.values()].some(value => { try { return JSON.parse(value).text === item.text; } catch (_) { return false; } }), 'a listed chip is not what storage holds');
  }
});

test('storage delete failure is sent-but-kept and does not resend', () => {
  const storage = memory();
  const s = open(storage, 'tab-f');
  const d = s.load('keep me');
  const witness = s.witnessOf(d.id);
  storage.fail.remove = 1;
  assert.equal(s.sent(d.id, d.rev, 'keep me', witness), false);
  assert.equal(s.get(d.id).text, 'keep me');
  assert.equal(storage.getItem(witness.key), witness.value);
  assert.notEqual(s.live(d.id)?.mark, 'sent');
});

test('pane restart with the same owner clears a pending receipt once', () => {
  const storage = memory();
  const s = open(storage, 'tab-same');
  const d = s.load('pending');
  const witness = s.witnessOf(d.id);
  const rev = s.get(d.id).rev;
  const restarted = open(storage, 'tab-same');
  restarted.load('');
  assert.equal(restarted.sent(d.id, rev, 'pending', witness), true);
  assert.equal(storage.getItem(witness.key), null);
  const after = [...storage.map.keys()];
  restarted.sent(d.id, rev, 'pending', witness);
  assert.deepEqual([...storage.map.keys()], after, 'a second receipt deletes nothing else');
  const third = open(storage, 'tab-same');
  third.load('');
  assert.equal(third.list().some(item => item.text === 'pending'), false, 'a third load does not list the acknowledged draft');
  assert.equal([...storage.map.values()].some(value => { try { return JSON.parse(value).text === 'pending'; } catch (_) { return false; } }), false, 'no stored version holds pending');
});

test('pane restart of a refined draft clears the adopted copy and hands the original once', () => {
  const storage = memory();
  const s = open(storage, 'tab-same');
  const d = s.load('dictated words');
  s.transition(d.id, { text: 'refined words', alt: { text: 'dictated words', kind: 'original' } });
  const witness = s.witnessOf(d.id);
  const rev = s.get(d.id).rev;
  const restarted = open(storage, 'tab-same');
  restarted.load('');
  const holder = [];
  assert.equal(restarted.sent(d.id, rev, 'refined words', { ...witness, release: words => { holder.push(...words); return true; } }), true);
  assert.deepEqual(holder, ['dictated words']);
  const third = open(storage, 'tab-same');
  third.load('');
  assert.equal(third.list().some(item => item.text === 'refined words'), false);
  assert.equal([...storage.map.values()].some(value => { try { return JSON.parse(value).text === 'refined words'; } catch (_) { return false; } }), false);
});

test('an edited refined draft keeps its protected original', () => {
  const storage = memory();
  const s = open(storage, 'tab-m');
  const d = s.load('words');
  s.transition(d.id, { text: 'refined', alt: { text: 'words', kind: 'original' } });
  s.setText(d.id, 'refined and edited');
  const keys = [...storage.map.keys()].filter(key => key.startsWith('pane_drafts_v1:'));
  const records = keys.map(key => JSON.parse(storage.getItem(key)));
  assert.equal(records.some(record => record.original === 'words' || record.parked === 'words'), true);
});

test('MN1 refined send and reply cycles: raw key counts and bytes', () => {
  const storage = memory();
  const s = open(storage, 'tab-mn');
  const kept = s.load('unsent draft that must stay');
  const protectedText = kept.text;
  const holder = [];
  for (let i = 0; i < 12; i++) {
    const d = s.add('cycle ' + i);
    s.transition(d.id, { text: 'refined ' + i, alt: { text: 'before ' + i, kind: 'original' } });
    const witness = s.witnessOf(d.id);
    assert.equal(s.sent(d.id, s.get(d.id).rev, 'refined ' + i, { ...witness, release: words => { holder.push(...words); return true; } }), true);
  }
  // One second-Refine cycle and one reload. Residue is versions still holding an acknowledged text, not text === base
  // (drafts' base is always null, so that comparison never sees a stranded revision).
  const twice = s.add('second refine');
  s.transition(twice.id, { text: 'once', alt: { text: 'raw second', kind: 'original' } });
  s.transition(twice.id, { text: 'twice', alt: { text: 'once', kind: 'original' } });
  const twiceWitness = s.witnessOf(twice.id);
  assert.equal(s.sent(twice.id, s.get(twice.id).rev, 'twice', { ...twiceWitness, release: words => { holder.push(...words); return true; } }), true);
  const reloaded = open(storage, 'tab-mn');
  reloaded.load('');
  const keys = [...storage.map.keys()];
  const versioned = keys.filter(key => key.includes('~'));
  const bytes = versioned.reduce((sum, key) => sum + storage.getItem(key).length, 0);
  const records = versioned.map(key => JSON.parse(storage.getItem(key)));
  const protectedRecords = records.filter(record => record.original != null || record.parked != null || record.text === protectedText);
  const holdingAcknowledged = records.filter(record => record.text === 'twice' || record.text === 'once' || /^refined \d+$/.test(record.text)).length;
  console.log(JSON.stringify({
    totalKeys: keys.length, versionedKeys: versioned.length, serializedBytes: bytes,
    protectedRecords: protectedRecords.length, holdingAcknowledged,
  }));
  assert.equal(holdingAcknowledged, 0, 'settled drafts leave no version holding the acknowledged words');
  assert.ok(protectedRecords.length > 0 || holder.length >= 12);
  assert.equal(reloaded.list().some(item => item.text === 'twice'), false);
});

test('MN1 two tabs and reply cycles: per-prefix total keys and bytes, protected separate from eligible-resolved', () => {
  const storage = memory();
  // Drafts, two tabs: 12 refined Send/ACK cycles split across both, one unsent draft, one parked result kept.
  const a = open(storage, 'mn-a'), b = open(storage, 'mn-b');
  const kept = a.add('unsent words that must stay');
  const parked = b.add('before the parked result');
  b.transition(parked.id, { text: 'after the parked result', alt: { text: 'the parked result that must stay', kind: 'refined' } });
  const handed = [];
  for (let i = 0; i < 12; i++) {
    const tab = i % 2 ? a : b;
    const d = tab.add('cycle ' + i);
    tab.transition(d.id, { text: 'refined ' + i, alt: { text: 'before ' + i, kind: 'original' } });
    const witness = tab.witnessOf(d.id);
    assert.equal(tab.sent(d.id, tab.get(d.id).rev, 'refined ' + i, { ...witness, release: words => { handed.push(...words); return true; } }), true);
  }
  const second = a.add('second refine');
  a.transition(second.id, { text: 'once more', alt: { text: 'raw second', kind: 'original' } });
  a.transition(second.id, { text: 'twice more', alt: { text: 'once more', kind: 'original' } });
  const secondWitness = a.witnessOf(second.id);
  assert.equal(a.sent(second.id, a.get(second.id).rev, 'twice more', { ...secondWitness, release: words => { handed.push(...words); return true; } }), true);
  const reloaded = open(storage, 'mn-a');
  reloaded.load('');
  assert.equal(handed.length, 14, 'every cycle, including the second Refine, handed its originals to the bounded holder');
  assert.equal(versions(storage, kept.id).length, 1, 'the unsent draft keeps exactly one version');
  assert.equal(versions(storage, parked.id).length, 1, 'the parked draft keeps exactly one version');

  // Reply, two tabs, the per-target protocol reply.js publishes: each save writes one version per live target
  // (instruction by wanted id, pills by wanted id), and a Send's dropped target clears with the released hand-off.
  const rctx = vm.createContext({ crypto: webcrypto, TextEncoder });
  vm.runInContext(recordsSrc, rctx);
  let rn = 0;
  const replyRecords = name => rctx.opcEditRecords.create({ prefix: 'pane_replies_v1:', storage, tabId: name,
    now: () => 1_700_000_100_000 + ++rn, random: () => String(++rn).padStart(12, 'r'), legacy: () => null });
  const publishTarget = (owner, records, memoMap, id, key, kind, words, meta) => {
    let existing = null;
    const known = memoMap.get(id);
    if (known) { const byId = records.read(known); if (byId && byId.record.owner === owner && byId.record.key === key) existing = byId; }
    if (!existing) existing = records.read({ includeResolved: true }).find(e => e.record.owner === owner && e.record.key === key && e.record.targetKind === kind && (e.record.meta?.wanted ?? e.record.id) === id);
    const patch = { ...words, meta: { ...meta, wanted: id } };
    if (existing) { memoMap.set(id, existing.record.id); return records.transition(existing.record.id, patch); }
    const began = records.begin({ targetKind: kind, key, id, base: null, keep: true, ...patch });
    memoMap.set(id, began.record.id);
    return began;
  };
  const replyCycles = (owner, records) => {
    const memoMap = new Map();
    const key = 'item:opencode:mn1@reply';
    for (let i = 0; i < 8; i++) {
      // One realistic reply cycle: refine the instruction (its pre-Refine original travels on the version), Send
      // both targets, and the acknowledged versions clear through the released hand-off, as reply.js's drop loop
      // does after R1 has handed the original to the bounded holder.
      const instruction = publishTarget(owner, records, memoMap, 'i:' + key, key, 'replyInstruction',
        { text: 'refined instruction ' + i, original: 'instruction ' + i, parked: null }, { reply: { schemaVersion: 1, key, at: 1 } });
      const pill = publishTarget(owner, records, memoMap, 'p' + i, key, 'replyPill',
        { text: 'pill words ' + i, original: null, parked: null }, { summary: 'topic ' + i, color: 0, ticked: true, unread: false, refined: '' });
      for (const target of [instruction, pill]) {
        assert.equal(records.clear(target.record.id, target.witness, { released: true }), true);
      }
    }
    // A reply whose words were never sent stays protected on its original.
    publishTarget(owner, records, memoMap, 'i:unsent-' + owner, 'item:opencode:mn1@kept', 'replyInstruction',
      { text: 'kept reply words', original: 'kept original words', parked: null }, { reply: { schemaVersion: 1, key: 'item:opencode:mn1@kept', at: 1 } });
  };
  replyCycles('reply-a', replyRecords('reply-a'));
  replyCycles('reply-b', replyRecords('reply-b'));

  const table = prefix => {
    const keys = [...storage.map.keys()].filter(key => key.startsWith(prefix));
    const versioned = keys.filter(key => key.includes('~'));
    const bytes = versioned.reduce((sum, key) => sum + storage.getItem(key).length, 0);
    const all = versioned.map(key => JSON.parse(storage.getItem(key)));
    const protectedRecords = all.filter(record => record.original != null || record.parked != null || record.text.includes('must stay'));
    const holdingAcknowledged = all.filter(record => record.text === 'twice more' || record.text === 'once more' || /^refined \d+$/.test(record.text) || /^refined instruction /.test(record.text) || /^pill words /.test(record.text)).length;
    return { totalKeys: keys.length, versionedKeys: versioned.length, serializedBytes: bytes, protectedRecords: protectedRecords.length, holdingAcknowledged };
  };
  const draftsTable = table('pane_drafts_v1');
  const replyTable = table('pane_replies_v1:');
  console.log('MN1 two-tab drafts ' + JSON.stringify(draftsTable));
  console.log('MN1 two-tab reply ' + JSON.stringify(replyTable));
  assert.equal(draftsTable.holdingAcknowledged, 0, 'drafts: no stored version still holds an acknowledged text');
  assert.equal(replyTable.holdingAcknowledged, 0, 'reply: no stored version still holds an acknowledged text');
  assert.ok(draftsTable.protectedRecords >= 2, 'the unsent draft and the parked result are protected');
  assert.ok(replyTable.protectedRecords >= 2, 'both tabs\' kept reply originals are protected');
  assert.ok(draftsTable.versionedKeys <= 20, 'raw count recorded, not a threshold: two tabs, twelve settled cycles, two kept drafts, one index');
});

test('reload adopts the stored version so the first edit persists', () => {
  const storage = memory();
  const first = open(storage, 'tab-r');
  const d = first.load('words before the reload');
  first.setText(d.id, 'typed in the first boot');
  // The same tab reloaded: the owner survives (sessionStorage), a fresh instance must load and edit again.
  const second = open(storage, 'tab-r');
  second.load('');
  const again = second.get(d.id);
  assert.ok(again, 'the stored draft loads');
  second.setText(again.id, 'typed after the reload');
  const persisted = [...storage.map.keys()].filter(key => key.includes('~')).map(key => JSON.parse(storage.getItem(key)))
    .filter(record => record.key === d.id && record.text === 'typed after the reload');
  assert.equal(persisted.length, 1, 'the first edit after a reload writes a real version, not a memory-only copy');
});

test('R1 hand-off failure keeps the refined version', () => {
  const storage = memory();
  const s = open(storage, 'tab-h');
  const d = s.load('before');
  s.transition(d.id, { text: 'after', alt: { text: 'before', kind: 'original' } });
  const witness = s.witnessOf(d.id);
  assert.equal(s.sent(d.id, d.rev, 'after', { ...witness, release: () => false }), false);
  assert.equal(storage.getItem(witness.key), witness.value);
  const holder = [];
  assert.equal(s.sent(d.id, d.rev, 'after', { ...witness, release: words => { holder.push(...words); return true; } }), true);
  assert.deepEqual(holder, ['before']);
  assert.equal(storage.getItem(witness.key), null);
});

function chips(store) { return store.list().filter(item => item.text.trim()); }
function holds(storage, text) {
  return [...storage.map.values()].some(value => { try { return JSON.parse(value).text === text; } catch (_) { return false; } });
}

test('two Refines then a reload shows one chip and keeps the older original stored', () => {
  const storage = memory();
  const t = open(storage, 'tab');
  const d = t.load('');
  t.setText(d.id, 'raw dictation T0');
  t.transition(d.id, { text: 'refined R1', alt: { text: 'raw dictation T0', kind: 'original' } });
  t.setText(d.id, 'refined R1 plus more dictation D');
  t.transition(d.id, { text: 'refined R1 plus refined R2', alt: { text: 'refined R1 plus more dictation D', kind: 'original' } });
  const next = open(storage, 'tab');
  next.load('');
  assert.equal(chips(next).length, 1);
  assert.equal(chips(next)[0].text, 'refined R1 plus refined R2');
  assert.ok([...storage.map.values()].some(value => { try { return JSON.parse(value).original === 'raw dictation T0'; } catch (_) { return false; } }));
});

test('Undo Refine then a reload shows one chip', () => {
  const storage = memory();
  const t = open(storage, 'tab-undo');
  const d = t.load('');
  t.setText(d.id, 'raw dictation T0');
  t.transition(d.id, { text: 'refined R', alt: { text: 'raw dictation T0', kind: 'original' } });
  t.swapAlt(d.id);
  const next = open(storage, 'tab-undo');
  next.load('');
  assert.equal(chips(next).length, 1);
  assert.equal(chips(next)[0].text, 'raw dictation T0');
});

test('Use Refine result then a reload shows one chip', () => {
  const storage = memory();
  const t = open(storage, 'tab-use');
  const d = t.load('');
  t.setText(d.id, 'raw dictation T0');
  t.setText(d.id, 'raw dictation T0 edited while refining');
  t.transition(d.id, { alt: { text: 'refined R', kind: 'refined' } });
  t.swapAlt(d.id);
  const next = open(storage, 'tab-use');
  next.load('');
  assert.equal(chips(next).length, 1);
  assert.equal(chips(next)[0].text, 'refined R');
});

test('two Refines then the exact ACK clears the own line and hands both originals', () => {
  const storage = memory();
  const t = open(storage, 'tab-ack');
  const d = t.load('');
  t.setText(d.id, 'raw dictation T0');
  t.transition(d.id, { text: 'refined R1', alt: { text: 'raw dictation T0', kind: 'original' } });
  t.setText(d.id, 'refined R1 plus more dictation D');
  t.transition(d.id, { text: 'refined R1 plus refined R2', alt: { text: 'refined R1 plus more dictation D', kind: 'original' } });
  const witness = t.witnessOf(d.id);
  const holder = [];
  assert.equal(t.sent(d.id, t.get(d.id).rev, 'refined R1 plus refined R2', { ...witness, release: words => { holder.push(...words); return true; } }), true);
  assert.ok(holder.includes('raw dictation T0'));
  assert.ok(holder.includes('refined R1 plus more dictation D'));
  const next = open(storage, 'tab-ack');
  next.load('');
  assert.equal(chips(next).length, 0);
  assert.equal(holds(storage, 'refined R1 plus refined R2') || holds(storage, 'refined R1 plus more dictation D'), false);
});

test('Undo Refine then the exact ACK leaves no chip', () => {
  const storage = memory();
  const t = open(storage, 'tab-undo-ack');
  const d = t.load('');
  t.setText(d.id, 'raw dictation T0');
  t.transition(d.id, { text: 'refined R', alt: { text: 'raw dictation T0', kind: 'original' } });
  t.swapAlt(d.id);
  const witness = t.witnessOf(d.id);
  assert.equal(t.sent(d.id, t.get(d.id).rev, 'raw dictation T0', { ...witness, release: () => true }), true);
  const next = open(storage, 'tab-undo-ack');
  next.load('');
  assert.equal(chips(next).length, 0);
});

test('two Refines then Delete leaves no chip and the restore slot is the current text', () => {
  const storage = memory();
  const t = open(storage, 'tab-del');
  const d = t.load('');
  t.setText(d.id, 'raw dictation T0');
  t.transition(d.id, { text: 'refined R1', alt: { text: 'raw dictation T0', kind: 'original' } });
  t.transition(d.id, { text: 'refined R2', alt: { text: 'refined R1', kind: 'original' } });
  const holder = [];
  t.remove(d.id, { release: words => { holder.push(...words); return true; } });
  assert.equal(t.deleted().text, 'refined R2');
  assert.ok(holder.includes('raw dictation T0'));
  const next = open(storage, 'tab-del');
  next.load('');
  assert.equal(chips(next).length, 0);
});

test('WO-6 a version written after this tab loaded stays listed beside the edit', () => {
  // Genuine divergence: X writes a newer version after Y has loaded the displayed one, then Y edits.
  // The displayed version is taken over; the later independent write stays. X is not left open on that draft.
  const storage = memory();
  const x = open(storage, 'tab-x');
  const d = x.load('');
  x.setText(d.id, 'displayed');
  const y = open(storage, 'tab-y');
  y.load('');
  x.setText(d.id, 'written after y loaded');
  y.setText(d.id, 'y edited the displayed words');
  const z = open(storage, 'tab-z');
  z.load('');
  assert.ok(z.list().some(item => item.text === 'written after y loaded'), 'the later independent write stays');
  assert.ok(z.list().some(item => item.text === 'y edited the displayed words'), 'the edit stays');
  assert.equal(z.list().some(item => item.text === 'displayed'), false, 'the displayed version was taken over');
});

test('a shared owner exchange drains without growing the stored draft', () => {
  const map = new Map();
  const queue = [];
  const hooked = onWrite => ({
    map, get length() { return map.size; }, key: i => [...map.keys()][i] ?? null,
    getItem(k) { return map.has(k) ? map.get(k) : null; },
    setItem(k, v) { map.set(k, String(v)); onWrite(k); },
    removeItem(k) { const had = map.has(k); map.delete(k); if (had) onWrite(k); },
  });
  const a = open(hooked(() => queue.push('b')), 'dup-owner');
  const d = a.load('');
  a.setText(d.id, 'words in a draft');
  queue.length = 0;
  const b = open(hooked(() => queue.push('a')), 'dup-owner');
  b.load('');
  const before = [...map.entries()].filter(([key]) => key.includes('~')).map(([key, value]) => key + '=' + value.length).sort().join('|');
  let steps = 0;
  while (queue.length && steps < 20) {
    const to = queue.shift();
    steps++;
    (to === 'a' ? a : b).sync({ key: 'pane_drafts_v1' });
  }
  const after = [...map.entries()].filter(([key]) => key.includes('~')).map(([key, value]) => key + '=' + value.length).sort().join('|');
  assert.equal(queue.length, 0, 'still queued after ' + steps);
  assert.ok(steps < 8, 'steps ' + steps);
  assert.equal(after, before);
  assert.equal(a.get(d.id).text, 'words in a draft');
});

test('an edit after Send, with the box moved, keeps the draft visible', () => {
  const storage = memory();
  const t = open(storage, 'phone-tab');
  const draft = t.load('');
  t.setText(draft.id, 'first words');
  const witness = t.witnessOf(draft.id);
  const rev = t.get(draft.id).rev;
  t.setText(draft.id, 'first words plus words dictated after Send');
  t.openEmpty();
  assert.equal(t.sent(draft.id, rev, 'first words', { ...witness, release: () => true }), false);
  assert.notEqual(t.live(draft.id)?.mark, 'sent');
  assert.equal(t.get(draft.id).text, 'first words plus words dictated after Send');
  const next = open(storage, 'phone-tab');
  next.load('');
  assert.ok(next.list().some(item => item.text === 'first words plus words dictated after Send'));
});

// WO-6: a draft another tab wrote settles in the tab that sends or edits it.
// X is closed (never synced) so the still-open re-save cannot disguise a failed clear.

test('WO-6 NT1 typed in X and sent unchanged from Y clears exactly and hands the original off', () => {
  const storage = memory();
  const x = open(storage, 'tab-x');
  const d = x.load('');
  x.setText(d.id, 'words typed in the earlier tab');
  x.transition(d.id, { text: 'words typed in the earlier tab', alt: { text: 'parked beside the typed words', kind: 'refined' } });
  const y = open(storage, 'tab-y');
  y.load('');
  const text = y.get(d.id).text;
  const witness = y.witnessOf(d.id);
  const holder = [];
  assert.equal(y.sent(d.id, y.get(d.id).rev, text, { ...witness, release: words => { holder.push(...words); return true; } }), true);
  assert.equal(y.live(d.id)?.mark, 'sent');
  assert.ok(holder.includes('parked beside the typed words'));
  assert.equal(storage.getItem(witness.key), null);
  assert.equal(holds(storage, text), false);
  const fresh = open(storage, 'tab-z');
  fresh.load('');
  assert.equal(fresh.list().some(item => item.text === text), false);
});

test('WO-6 NT2 edited and sent in Y leaves no chip on reload or in a fresh tab', () => {
  const storage = memory();
  const x = open(storage, 'tab-x');
  const d = x.load('');
  x.setText(d.id, 'earlier words');
  const y = open(storage, 'tab-y');
  y.load('');
  y.setText(d.id, 'earlier words plus more typed in the later tab');
  const witness = y.witnessOf(d.id);
  assert.equal(y.sent(d.id, y.get(d.id).rev, 'earlier words plus more typed in the later tab', { ...witness, release: () => true }), true);
  const y2 = open(storage, 'tab-y');
  y2.load('');
  assert.equal(chips(y2).length, 0);
  assert.equal(holds(storage, 'earlier words'), false);
  const fresh = open(storage, 'tab-z');
  fresh.load('');
  assert.equal(chips(fresh).length, 0);
});

test('WO-6 NT3 edited in Y then reloaded shows one chip with the edited words', () => {
  const storage = memory();
  const x = open(storage, 'tab-x');
  const d = x.load('');
  x.setText(d.id, 'earlier words');
  const y = open(storage, 'tab-y');
  y.load('');
  y.setText(d.id, 'earlier words, edited in the later tab');
  const y2 = open(storage, 'tab-y');
  y2.load('');
  assert.equal(chips(y2).map(item => item.text).join('|'), 'earlier words, edited in the later tab');
});

test('WO-6 NT4 a third tab after two owners shows one chip with the later edit', () => {
  const storage = memory();
  const x = open(storage, 'tab-x');
  const d = x.load('');
  for (const text of ['v1', 'v1 v2', 'v1 v2 v3', 'v1 v2 v3 v4']) x.setText(d.id, text);
  const y = open(storage, 'tab-y');
  y.load('');
  y.setText(d.id, 'v1 v2 v3 v4, edited once in tab y');
  const z = open(storage, 'tab-z');
  z.load('');
  assert.equal(chips(z).map(item => item.text).join('|'), 'v1 v2 v3 v4, edited once in tab y');
  assert.equal(z.active()?.text, 'v1 v2 v3 v4, edited once in tab y');
});

test('WO-6 refined twice in X then sent from Y leaves no earlier-lineage chip and protects both originals', () => {
  const storage = memory();
  const x = open(storage, 'tab-x');
  const d = x.load('');
  x.setText(d.id, 'raw dictation T0');
  x.transition(d.id, { text: 'refined R1', alt: { text: 'raw dictation T0', kind: 'original' } });
  x.transition(d.id, { text: 'refined R2', alt: { text: 'dictation D', kind: 'original' } });
  const y = open(storage, 'tab-y');
  y.load('');
  assert.equal(chips(y).map(item => item.text).join('|'), 'refined R2', 'the earlier refine is history, not a chip');
  const witness = y.witnessOf(d.id);
  const holder = [];
  assert.equal(y.sent(d.id, y.get(d.id).rev, 'refined R2', { ...witness, release: words => { holder.push(...words); return true; } }), true);
  assert.ok(holder.includes('raw dictation T0'));
  assert.ok(holder.includes('dictation D'));
  const fresh = open(storage, 'tab-z');
  fresh.load('');
  assert.equal(chips(fresh).length, 0);
  assert.equal(holds(storage, 'refined R1') || holds(storage, 'refined R2'), false);
});

test('WO-6 a pending receipt after reopen with a new owner clears by its witness', () => {
  const storage = memory();
  const x = open(storage, 'tab-x');
  const d = x.load('');
  x.setText(d.id, 'pending across a new tab');
  const witness = x.witnessOf(d.id);
  const rev = x.get(d.id).rev;
  const y = open(storage, 'tab-y');
  y.load('');
  assert.equal(y.sent(d.id, rev, 'pending across a new tab', witness), true);
  assert.equal(storage.getItem(witness.key), null);
  const fresh = open(storage, 'tab-z');
  fresh.load('');
  assert.equal(fresh.list().some(item => item.text === 'pending across a new tab'), false);
});

test('WO-6 a failed hand-off of a foreign version is sent-but-kept', () => {
  const storage = memory();
  const x = open(storage, 'tab-x');
  const d = x.load('');
  x.setText(d.id, 'foreign words');
  x.transition(d.id, { text: 'foreign words', alt: { text: 'foreign original', kind: 'original' } });
  const y = open(storage, 'tab-y');
  y.load('');
  const witness = y.witnessOf(d.id);
  assert.equal(y.sent(d.id, y.get(d.id).rev, 'foreign words', { ...witness, release: () => false }), false);
  assert.notEqual(y.live(d.id)?.mark, 'sent');
  assert.equal(storage.getItem(witness.key), witness.value);
});

test('WO-6 CV-134 a duplicated tab that moved away keeps its newer words', () => {
  const storage = memory();
  const a = open(storage, 'dup');
  const d = a.load('');
  a.setText(d.id, 'hello');
  const witness = a.witnessOf(d.id);
  const rev = a.get(d.id).rev;
  const b = open(storage, 'dup');
  b.load('');
  b.setText(d.id, 'hello, plus words typed in the duplicate');
  b.openEmpty();
  a.sync({ key: 'pane_drafts_v1:x' });
  assert.equal(a.sent(d.id, rev, 'hello', { ...witness, release: () => true }), false);
  assert.equal(holds(storage, 'hello, plus words typed in the duplicate'), true);
  b.sync({ key: 'pane_drafts_v1:x' });
  assert.equal(holds(storage, 'hello, plus words typed in the duplicate'), true);
  const fresh = open(storage, 'dup');
  fresh.load('');
  assert.ok(fresh.list().some(item => item.text === 'hello, plus words typed in the duplicate'));
});

test('WO-6 F1 a throwing read during settlement is not a clear', () => {
  const storage = memory();
  const s = open(storage, 'tab-a');
  const d = s.load('dictated');
  s.transition(d.id, { text: 'refined', alt: { text: 'dictated', kind: 'original' } });
  const witness = s.witnessOf(d.id);
  const rev = s.get(d.id).rev;
  const same = open(storage, 'tab-a');
  same.load('');
  storage.arm.on = true;
  storage.arm.key = witness.key;
  let returned;
  try { returned = same.sent(d.id, rev, 'refined', { ...witness, release: () => true }); }
  finally { storage.arm.on = false; }
  assert.equal(returned, false);
  assert.notEqual(same.live(d.id)?.mark, 'sent');
  assert.equal(storage.map.get(witness.key), witness.value);
  const third = open(storage, 'tab-a');
  third.load('');
  assert.equal(third.list().some(item => item.text === 'refined'), true);
});

test('WO-6 F1 a throwing read on an older revision refuses the delete', () => {
  const storage = memory();
  const s = open(storage, 'tab-b');
  const d = s.load('');
  s.setText(d.id, 'raw T0');
  s.transition(d.id, { text: 'refined R1', alt: { text: 'raw T0', kind: 'original' } });
  s.transition(d.id, { text: 'refined R2', alt: { text: 'refined R1', kind: 'original' } });
  const cur = s.witnessOf(d.id);
  const older = [...storage.map.keys()].find(key => key.includes('~') && key !== cur.key);
  assert.ok(older);
  storage.arm.on = true;
  storage.arm.key = older;
  assert.throws(() => s.remove(d.id, { release: () => true }), /would not delete/);
  storage.arm.on = false;
  assert.equal(storage.map.has(older), true);
});

// Foreign-line settlement. X is closed, or moved to another draft, before a clear assertion, so the
// intentional open-tab re-save cannot disguise a failed clear. These cases fail on 2cf229da.

function refine(store, id, next) {
  store.mark(id, 'refining');
  const full = store.get(id).text;
  store.transition(id, { text: next, alt: { text: full, kind: 'original' } });
  store.mark(id, 'refined');
}
function twiceForeign(storage) {
  const x = open(storage, 'tab-x');
  const d = x.load('');
  x.setText(d.id, 'raw dictation T0');
  refine(x, d.id, 'refined R1');
  x.setText(d.id, 'refined R1\n\n---\n\nmore dictation');
  refine(x, d.id, 'refined R2');
  return { x, id: d.id };
}
const releaseOf = holder => words => { holder.push(...words); return true; };

test('foreign-line: delete of a twice-refined draft from a new tab hands both originals and nothing returns', () => {
  const storage = memory();
  const { id } = twiceForeign(storage);
  const y = open(storage, 'tab-y');
  y.load('');
  const holder = [];
  y.remove(id, { release: releaseOf(holder) });
  assert.ok(holder.includes('raw dictation T0'), 'the first original reaches the holder');
  assert.ok(holder.includes('refined R1\n\n---\n\nmore dictation'), 'the second original reaches the holder');
  const z = open(storage, 'tab-z');
  z.load('');
  assert.equal(chips(z).length, 0);
  assert.equal(holds(storage, 'refined R1\n\n---\n\nmore dictation') || holds(storage, 'refined R2'), false);
});

test('foreign-line: three Refines then one Delete from a new tab leaves nothing', () => {
  const storage = memory();
  const x = open(storage, 'tab-x');
  const d = x.load('');
  x.setText(d.id, 'raw T0');
  refine(x, d.id, 'refined R1');
  refine(x, d.id, 'refined R2');
  refine(x, d.id, 'refined R3');
  const y = open(storage, 'tab-y');
  y.load('');
  const holder = [];
  y.remove(d.id, { release: releaseOf(holder) });
  assert.ok(holder.includes('raw T0'));
  assert.ok(holder.includes('refined R1'));
  assert.ok(holder.includes('refined R2'));
  const z = open(storage, 'tab-z');
  z.load('');
  assert.equal(chips(z).length, 0);
  assert.equal(holds(storage, 'refined R1') || holds(storage, 'refined R2') || holds(storage, 'refined R3'), false);
});

test('foreign-line: edit then Delete settles the source line', () => {
  const storage = memory();
  const { id } = twiceForeign(storage);
  const y = open(storage, 'tab-y');
  y.load('');
  y.setText(id, 'refined R2 plus an edit in Y');
  const holder = [];
  y.remove(id, { release: releaseOf(holder) });
  assert.ok(holder.includes('raw dictation T0'));
  const z = open(storage, 'tab-z');
  z.load('');
  assert.equal(chips(z).length, 0);
  assert.equal(holds(storage, 'refined R1\n\n---\n\nmore dictation'), false);
});

test('foreign-line: adopt then Send leaves no source-line chip', () => {
  const storage = memory();
  const { id } = twiceForeign(storage);
  const y = open(storage, 'tab-y');
  y.load('');
  y.setText(id, 'refined R2 plus an edit in Y');
  const holder = [];
  const witness = y.witnessOf(id);
  assert.equal(y.sent(id, y.get(id).rev, 'refined R2 plus an edit in Y', { ...witness, release: releaseOf(holder) }), true);
  assert.ok(holder.includes('raw dictation T0'));
  const z = open(storage, 'tab-z');
  z.load('');
  assert.equal(chips(z).length, 0);
  assert.equal(holds(storage, 'refined R1\n\n---\n\nmore dictation') || holds(storage, 'refined R2'), false);
});

test('foreign-line: reload between edit and Send still settles the source line', () => {
  const storage = memory();
  const { id } = twiceForeign(storage);
  const y = open(storage, 'tab-y');
  y.load('');
  y.setText(id, 'refined R2 plus an edit in Y');
  const y2 = open(storage, 'tab-y');
  y2.load('');
  assert.equal(chips(y2).map(item => item.text).join('|'), 'refined R2 plus an edit in Y');
  const holder = [];
  const witness = y2.witnessOf(id);
  assert.equal(y2.sent(id, y2.get(id).rev, y2.get(id).text, { ...witness, release: releaseOf(holder) }), true);
  assert.ok(holder.includes('raw dictation T0'));
  const z = open(storage, 'tab-z');
  z.load('');
  assert.equal(chips(z).length, 0);
  assert.equal(holds(storage, 'refined R1\n\n---\n\nmore dictation'), false);
});

test('foreign-line: a new tab between edit and Send still settles the source line', () => {
  const storage = memory();
  const { id } = twiceForeign(storage);
  const y = open(storage, 'tab-y');
  y.load('');
  y.setText(id, 'refined R2 plus an edit in Y');
  const z = open(storage, 'tab-z');
  z.load('');
  const holder = [];
  const witness = z.witnessOf(id);
  assert.equal(z.sent(id, z.get(id).rev, z.get(id).text, { ...witness, release: releaseOf(holder) }), true);
  assert.ok(holder.includes('raw dictation T0'));
  const fresh = open(storage, 'tab-fresh');
  fresh.load('');
  assert.equal(chips(fresh).length, 0);
  assert.equal(holds(storage, 'refined R1\n\n---\n\nmore dictation') || holds(storage, 'refined R2 plus an edit in Y'), false);
});

test('foreign-line: extra-chip Send settles that record line and leaves the independent edit', () => {
  const storage = memory();
  const x = open(storage, 'tab-x');
  const d = x.load('');
  x.setText(d.id, 'shared start');
  const y = open(storage, 'tab-y');
  y.load('');
  refine(x, d.id, 'x refined once');
  refine(x, d.id, 'x refined twice');
  y.setText(d.id, 'shared start, edited in y');
  const y2 = open(storage, 'tab-y');
  y2.load('');
  const extra = y2.list().find(item => item.id !== d.id && item.text === 'x refined twice');
  assert.ok(extra, 'the later independent refine is a chip beside the edit');
  const holder = [];
  const witness = y2.witnessOf(extra.id);
  assert.equal(y2.sent(extra.id, extra.rev, extra.text, { ...witness, release: releaseOf(holder) }), true);
  assert.ok(holder.includes('x refined once') || holder.includes('shared start'));
  const y3 = open(storage, 'tab-y');
  y3.load('');
  assert.equal(y3.list().some(item => item.text === 'x refined twice' || item.text === 'x refined once'), false);
  assert.ok(y3.list().some(item => item.text === 'shared start, edited in y'));
  assert.equal(holds(storage, 'x refined once') || holds(storage, 'x refined twice'), false);
});

test('foreign-line: a boot load does not adopt a foreign refining draft or a foreign colour repair', () => {
  const storage = memory();
  const x = open(storage, 'tab-x');
  const d = x.load('');
  x.setText(d.id, 'dictated words');
  x.mark(d.id, 'refining');
  const before = [...storage.map.keys()].filter(key => key.includes('~')).sort();
  const y = open(storage, 'tab-y');
  y.load('');
  assert.equal(y.get(d.id).mark, 'failed');
  assert.equal(y.get(d.id).owner, 'tab-x');
  const after = [...storage.map.keys()].filter(key => key.includes('~')).sort();
  assert.deepEqual(after, before, 'the stopped-mark repair did not write');
  const yDraft = y.openEmpty();
  y.setText(yDraft.id, 'second draft');
  const witness = y.witnessOf(yDraft.id);
  const record = JSON.parse(storage.getItem(witness.key));
  record.meta.color = 0;
  storage.setItem(witness.key, JSON.stringify(record));
  const keys = [...storage.map.keys()].filter(key => key.includes('~')).sort();
  const z = open(storage, 'tab-z');
  z.load('');
  const later = [...storage.map.keys()].filter(key => key.includes('~')).sort();
  assert.deepEqual(later, keys, 'the colour repair did not adopt a foreign draft');
  assert.equal(z.list().filter(item => item.text === 'dictated words' || item.text === 'second draft').length, 2);
});

test('foreign-line control: a once-refined foreign delete stays deleted', () => {
  const storage = memory();
  const x = open(storage, 'tab-x');
  const d = x.load('');
  x.setText(d.id, 'raw T0');
  refine(x, d.id, 'refined once');
  const y = open(storage, 'tab-y');
  y.load('');
  y.remove(d.id, { release: () => true });
  const z = open(storage, 'tab-z');
  z.load('');
  assert.equal(chips(z).length, 0);
  assert.equal(holds(storage, 'refined once'), false);
});

test('foreign-line control: same-tab Delete still hands the originals', () => {
  const storage = memory();
  const { x, id } = twiceForeign(storage);
  const holder = [];
  x.remove(id, { release: releaseOf(holder) });
  assert.ok(holder.includes('raw dictation T0'));
  assert.ok(holder.includes('refined R1\n\n---\n\nmore dictation'));
  const z = open(storage, 'tab-z');
  z.load('');
  assert.equal(chips(z).length, 0);
});

test('foreign-line control: Restore deleted brings the text back and not the source line', () => {
  const storage = memory();
  const { id } = twiceForeign(storage);
  const y = open(storage, 'tab-y');
  y.load('');
  y.remove(id, { release: () => true });
  y.restoreDeleted();
  const z = open(storage, 'tab-z');
  z.load('');
  assert.equal(chips(z).map(item => item.text).join('|'), 'refined R2');
});

test('foreign-line control: a later independent write survives Delete and Send', () => {
  const storage = memory();
  const { x, id } = twiceForeign(storage);
  const y = open(storage, 'tab-y');
  y.load('');
  x.setText(id, 'written independently after Y loaded');
  y.remove(id, { release: () => true });
  const z = open(storage, 'tab-z');
  z.load('');
  assert.ok(z.list().some(item => item.text === 'written independently after Y loaded'));
  assert.equal(holds(storage, 'refined R1\n\n---\n\nmore dictation'), false);
  const x2 = open(storage, 'tab-x2');
  const other = x2.load('');
  x2.setText(other.id, 'a second draft');
  const y2 = open(storage, 'tab-y2');
  y2.load('');
  x2.setText(other.id, 'second draft, written after y2 loaded');
  const witness = y2.witnessOf(other.id);
  assert.equal(y2.sent(other.id, y2.get(other.id).rev, 'a second draft', { ...witness, release: () => true }), true);
  assert.equal(holds(storage, 'second draft, written after y2 loaded'), true);
});

test('foreign-line control: a failed holder hand-off removes nothing', () => {
  const storage = memory();
  const { id } = twiceForeign(storage);
  const y = open(storage, 'tab-y');
  y.load('');
  const witness = y.witnessOf(id);
  assert.throws(() => y.remove(id, { release: () => false }), /would not delete/);
  assert.equal(storage.getItem(witness.key), witness.value);
  assert.equal(holds(storage, 'refined R1\n\n---\n\nmore dictation'), true);
  const send = open(storage, 'tab-send');
  send.load('');
  const ack = send.witnessOf(id);
  assert.equal(send.sent(id, send.get(id).rev, 'refined R2', { ...ack, release: () => false }), false);
  assert.equal(storage.getItem(ack.key), ack.value);
});

test('foreign-line control: a still-open idle tab respects a durable deletion made elsewhere', () => {
  const storage = memory();
  const { x, id } = twiceForeign(storage);
  const y = open(storage, 'tab-y');
  y.load('');
  y.remove(id, { release: () => true });
  x.sync({ key: 'pane_drafts_v1:x' });
  // Sync never rewrites a removed durable draft back: no deleted words return to memory, storage or another tab.
  assert.notEqual(x.get(id)?.text, 'refined R2');
  assert.equal(x.list().some(item => item.text === 'refined R2' || item.text === 'refined R1\n\n---\n\nmore dictation'), false);
  assert.equal(holds(storage, 'refined R2') || holds(storage, 'refined R1\n\n---\n\nmore dictation'), false);
  const z = open(storage, 'tab-z');
  z.load('');
  assert.equal(chips(z).length, 0);
});

test('foreign-line control: the writing tab on another draft does not bring the deleted line back', () => {
  const storage = memory();
  const { x, id } = twiceForeign(storage);
  const other = x.openEmpty();
  x.setText(other.id, 'another draft in the box');
  const y = open(storage, 'tab-y');
  y.load('');
  y.remove(id, { release: () => true });
  x.sync({ key: 'pane_drafts_v1:x' });
  assert.equal(x.get(id), null);
  const z = open(storage, 'tab-z');
  z.load('');
  assert.equal(z.list().some(item => item.text === 'refined R2' || item.text === 'refined R1\n\n---\n\nmore dictation'), false);
  assert.ok(z.list().some(item => item.text === 'another draft in the box'));
});
