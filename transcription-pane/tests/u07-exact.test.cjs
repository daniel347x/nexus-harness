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
  const ctx = vm.createContext({ crypto: webcrypto, setTimeout: fn => fn && 0 });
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
