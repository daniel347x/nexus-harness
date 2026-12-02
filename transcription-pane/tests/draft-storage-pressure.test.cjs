// Long phone dictation uses the real draft and immutable edit owners; no provider or native transport.
const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');
const { webcrypto } = require('node:crypto');

function fixture(quota = 5 * 1024 * 1024) {
  const map = new Map();
  let tick = 0;
  const storage = {
    get length() { return map.size; },
    key: index => [...map.keys()][index] ?? null,
    getItem: key => map.get(key) ?? null,
    setItem(key, value) {
      value = String(value);
      const size = [...map].reduce((n, [k, v]) => n + (k === key ? 0 : 2 * (k.length + v.length)), 2 * (key.length + value.length));
      if (size > quota) throw new DOMException('Fixture origin quota exceeded', 'QuotaExceededError');
      map.set(key, value);
    },
    removeItem: key => map.delete(key),
  };
  const context = vm.createContext({ crypto: webcrypto, TextEncoder, setTimeout: () => 0 });
  for (const name of ['edit-records.js', 'drafts.js'])
    vm.runInContext(fs.readFileSync(path.join(__dirname, '../static', name), 'utf8'), context);
  const create = (options = {}) => context.opcDrafts.create({ prefix: 'pane_m_v1:drafts', storage, page: 'phone', tabId: 'phone', now: () => ++tick, ...options });
  return { create, storage, map, bytes: () => [...map].reduce((n, [k, v]) => n + 2 * (k.length + v.length), 0) };
}

test('Leg 7: a long many-chunk draft fits a 5 MiB origin and reloads with its full current and last original', t => {
  const f = fixture(), store = f.create(), draft = store.load('');
  let text = '', lastOriginal = '';
  const failures = [];
  // Two prior long, still-open drafts have the same normal current/original pairs. They are not disposable.
  for (let i = 0; i < 2; i++) {
    const old = store.add(('Earlier draft ' + i + '. ').repeat(10000));
    store.transition(old.id, { alt: { text: old.text + ' Before cleanup.', kind: 'original' } });
  }
  store.switchTo(draft.id);
  for (let chunk = 1; chunk <= 100; chunk++) {
    const words = ('Chunk ' + chunk + ' has words that must survive. ').repeat(6);
    const raw = text + (text ? '\n\n' : '') + words;
    lastOriginal = raw;
    const next = raw.replace(/\s+$/, '');
    try {
      store.setText(draft.id, raw);
      store.mark(draft.id, 'refining');
      store.transition(draft.id, { text: next, alt: { text: raw, kind: 'original' } });
      store.mark(draft.id, 'refined');
    } catch (error) { failures.push({ chunk, error: error.message }); }
    text = next;
  }
  t.diagnostic(JSON.stringify({ bytes: f.bytes(), keys: f.map.size, chars: text.length, failures }));
  assert.equal(failures.length, 0, 'Every chunk must persist, not turn Refine into a failed chunk');
  const reload = f.create(); reload.load('');
  assert.equal(reload.get(draft.id).text, text);
  assert.equal(reload.get(draft.id).alt.text, lastOriginal);
});

test('Leg 7: an index-only write failure keeps loaded drafts usable and reports the failed save', () => {
  const f = fixture(), first = f.create(), draft = first.load('Words already saved.');
  const write = f.storage.setItem, errors = [];
  f.storage.setItem = (key, value) => {
    if (key === 'pane_m_v1:drafts') throw new DOMException('Index cannot fit', 'QuotaExceededError');
    return write(key, value);
  };
  const reload = f.create({ onStorageError: error => errors.push(error.message) });
  assert.doesNotThrow(() => reload.load(''));
  assert.equal(reload.get(draft.id).text, 'Words already saved.');
  assert.equal(reload.activeId(), draft.id);
  assert.equal(errors.length, 1);
});

test('Leg 7: current Undo survives, and a journal-held old tuple is not retired by later edits', () => {
  const f = fixture(), store = f.create(), draft = store.load('First raw words.');
  store.transition(draft.id, { text: 'First clean words.', alt: { text: 'First raw words.', kind: 'original' } });
  const witness = store.witnessOf(draft.id);
  f.storage.setItem('pane_m_v1:send:fixture', JSON.stringify({ state: 'accepted', witness: { draftWitness: witness } }));
  store.transition(draft.id, { text: 'Second clean words.', alt: { text: 'Second raw words.', kind: 'original' } });
  assert.equal(f.storage.getItem(witness.key), witness.value);
  store.swapAlt(draft.id);
  assert.equal(store.get(draft.id).text, 'Second raw words.');
  store.swapAlt(draft.id);
  assert.equal(store.get(draft.id).text, 'Second clean words.');
  assert.equal(store.get(draft.id).alt.text, 'Second raw words.');
});

test('Leg 7: legacy own history transfers its longest original before retiring superseded versions', () => {
  const f = fixture(), store = f.create(), draft = store.load('Saved current words.');
  const witness = store.witnessOf(draft.id), original = JSON.parse(witness.value), prefix = witness.key.slice(0, witness.key.lastIndexOf('~') + 1);
  f.map.delete(witness.key);
  for (let rev = 1; rev <= 10; rev++) f.map.set(prefix + rev, JSON.stringify({
    ...original, rev, original: 'The longest historical original. '.repeat(rev), meta: { ...original.meta, latestTuple: false },
  }));
  const transferred = [];
  const reload = f.create({ recoverOriginals: words => { transferred.push(...words); return true; } });
  reload.load('');
  assert.deepEqual(transferred, ['The longest historical original. '.repeat(10)]);
  assert.equal([...f.map.keys()].filter(key => key.includes('~')).length, 1);
});
