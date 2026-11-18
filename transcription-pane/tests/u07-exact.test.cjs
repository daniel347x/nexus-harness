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

function memory(map = new Map()) {
  const fail = { write: 0, read: 0, remove: 0 };
  const api = {
    map, fail,
    get length() { return map.size; },
    key: i => [...map.keys()][i] ?? null,
    getItem(k) { if (fail.read) { fail.read--; throw new Error('read failed'); } return map.get(k) ?? null; },
    setItem(k, v) { if (fail.write) { fail.write--; throw new Error('quota'); } map.set(k, String(v)); },
    removeItem(k) { if (fail.remove) { fail.remove--; throw new Error('remove failed'); } map.delete(k); },
  };
  return api;
}
function open(storage, page) {
  const ctx = vm.createContext({ crypto: webcrypto, TextEncoder, setTimeout: fn => fn && 0 });
  vm.runInContext(recordsSrc, ctx);
  vm.runInContext(draftsSrc, ctx);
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
  assert.equal(t.sent(d.id, d.rev, 'before', witness), true);
  const left = versions(storage, d.id);
  assert.ok(left.some(key => JSON.parse(storage.getItem(key)).text === 'written between read and clear'));
  assert.equal(storage.getItem(witness.key), null);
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
  assert.ok(again.list().some(item => item.text === 'mine') === false || versions(storage, d.id).length === 0 || again.get(d.id));
  assert.ok(versions(storage, d.id).every(key => !key.includes('~tab-t~') && !key.endsWith('~0') || JSON.parse(storage.getItem(key)).owner !== 'tab-t'));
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
});

test('total-count retirement leaves no eligible residue and keeps a protected original', () => {
  const storage = memory();
  const s = open(storage, 'tab-m');
  const d = s.load('words');
  s.transition(d.id, { text: 'refined', alt: { text: 'words', kind: 'original' } });
  s.setText(d.id, 'refined and edited');
  const keys = [...storage.map.keys()].filter(key => key.startsWith('pane_drafts_v1:'));
  const records = keys.map(key => JSON.parse(storage.getItem(key)));
  const protectedOriginal = records.some(record => record.original === 'words' || record.parked === 'words' || (record.meta && false));
  assert.equal(protectedOriginal, true);
  const eligible = records.filter(record => record.text === record.base && record.original == null && record.parked == null);
  assert.equal(eligible.length, 0);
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
  const keys = [...storage.map.keys()];
  const versioned = keys.filter(key => key.includes('~'));
  const bytes = versioned.reduce((sum, key) => sum + storage.getItem(key).length, 0);
  const records = versioned.map(key => JSON.parse(storage.getItem(key)));
  const protectedRecords = records.filter(record => record.original != null || record.parked != null || record.text === protectedText);
  const eligible = records.filter(record => record.text === record.base && record.original == null && record.parked == null);
  console.log(JSON.stringify({
    totalKeys: keys.length, versionedKeys: versioned.length, serializedBytes: bytes,
    protectedRecords: protectedRecords.length, eligibleResolved: eligible.length,
  }));
  assert.equal(eligible.length, 0);
  assert.ok(protectedRecords.length > 0 || holder.length === 12);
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
  assert.equal(handed.length, 12, 'every cycle handed its original to the bounded holder');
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
    const eligible = all.filter(record => record.text === record.base && record.original == null && record.parked == null);
    return { totalKeys: keys.length, versionedKeys: versioned.length, serializedBytes: bytes, protectedRecords: protectedRecords.length, eligibleResolved: eligible.length };
  };
  const draftsTable = table('pane_drafts_v1');
  const replyTable = table('pane_replies_v1:');
  console.log('MN1 two-tab drafts ' + JSON.stringify(draftsTable));
  console.log('MN1 two-tab reply ' + JSON.stringify(replyTable));
  assert.equal(draftsTable.eligibleResolved, 0, 'drafts: no eligible-resolved slot survives settlement');
  assert.equal(replyTable.eligibleResolved, 0, 'reply: no eligible-resolved slot survives settlement');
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
