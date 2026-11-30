// The `item-tags` kind in the marks client (static/marks.js SHAPES), offline: a VM, an in-memory /api/marks/item-tags
// with the kind's own merge rules (marks.py ItemTagsKind, proved on the real store by test_item_tags.py) and inert
// timers. What a partial command paints before its reply, what the reply leaves, the order of two commands on one key,
// a failed save's rollback, and the exact Undo of a several-key operation. No browser, server or Library is touched.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const marksSource = fs.readFileSync(path.join(__dirname, '../static/marks.js'), 'utf8');
const ROUTE = '/api/marks/item-tags';
const SWARM = 'tag:swarm001', IDEA = 'tag:idea0002';
const item = n => 'item:opencode:ses_fixture256@msg-' + n;
const plain = value => JSON.parse(JSON.stringify(value));
const tick = () => new Promise(resolve => setImmediate(resolve));
async function settle(n = 8) { for (let i = 0; i < n; i++) await tick(); }

function server(entries = {}) {
  const doc = plain(entries), requests = [];
  let revision = 1, fail = 0, hold = null;
  const reply = (code, data) => ({ok: code < 400, status: code, text: async () => JSON.stringify(data)});
  const answer = () => ({schemaVersion: 1, kind: 'item-tags', revision: String(revision), entries: plain(doc)});
  function apply(set) {
    const changes = {...set}, gone = Object.keys(changes).filter(key => key.startsWith('tag:') && changes[key] === null).map(key => key.slice(4));
    for (const [key, value] of Object.entries(doc)) if (key.startsWith('item:') && !(key in changes) && value.tags.some(id => gone.includes(id))) changes[key] = {remove: gone};
    for (const [key, value] of Object.entries(changes)) {
      const old = doc[key];
      if (value === null) { delete doc[key]; continue; }
      if (key.startsWith('tag:')) { doc[key] = {name: 'name' in value ? value.name : old.name, color: value.color || old?.color || 'gray', created: old?.created || value.created || 2000}; continue; }
      let tags = value.tags ? [...value.tags] : (old?.tags || []).filter(id => !(value.remove || []).includes(id));
      if (!value.tags) for (const id of value.add || []) if (!tags.includes(id)) tags.push(id);
      if (tags.length) doc[key] = {tags}; else delete doc[key];
    }
  }
  async function fetch(url, init = {}) {
    const u = new URL(url, 'http://pane.test'), method = init.method || 'GET', body = init.body ? JSON.parse(init.body) : null;
    requests.push({method, url: u.pathname + u.search, body});
    if (hold) await hold;
    if (method === 'GET') return u.searchParams.get('rev') === String(revision) ? reply(200, {schemaVersion: 1, kind: 'item-tags', revision: String(revision), unchanged: true}) : reply(200, answer());
    if (fail) return reply(fail, {schemaVersion: 1, status: 'read-failure', error: 'item-tags store write failed'});
    apply(body.set); revision++;
    return reply(200, answer());
  }
  return {fetch, requests, doc, posts: () => requests.filter(r => r.method === 'POST'), set fail(v) { fail = v; }, set hold(v) { hold = v; }};
}
function load(fake) {
  const notes = [];
  const ctx = {fetch: fake.fetch, URL, URLSearchParams, document: {visibilityState: 'visible', addEventListener() {}}, console: {warn() {}, error() {}},
    setTimeout: () => 1, clearTimeout() {}, setInterval: () => 1, Promise, JSON, Object, Map, Set, Date, Number, String, Array, WeakMap, encodeURIComponent,
    opcMarksNote: (text, error) => notes.push({text, error})};
  ctx.globalThis = ctx;
  vm.runInNewContext(marksSource, ctx);
  return {tags: ctx.opcMarks.kind('item-tags'), notes};
}
const base = () => ({[SWARM]: {name: 'Sample Swarm', color: 'blue', created: 1000}, [IDEA]: {name: 'Idea', color: 'amber', created: 1000},
  [item(1)]: {tags: ['swarm001']}, [item(2)]: {tags: ['swarm001', 'idea0002']}});

test('the kind is a declaration: the one marks route, item: and tag: keys, read whole', async () => {
  const fake = server(base()), {tags} = load(fake);
  await settle();
  assert.equal(fake.requests[0].url, ROUTE);
  assert.equal(tags.shape, 'document');
  assert.deepEqual(plain(tags.get(item(2))), {tags: ['swarm001', 'idea0002']});
  assert.deepEqual(plain(tags.get(SWARM)), {name: 'Sample Swarm', color: 'blue', created: 1000});
  assert.equal(await tags.set('program:K8FSEV', {add: ['swarm001']}), false, 'a key of another form is refused before any request');
  assert.equal(await tags.set('session:opencode:ses_fixture256', {add: ['swarm001']}), false);
  assert.equal(fake.posts().length, 0);
});

test('an item\'s add and remove paint at once, the reply stands, and an emptied list leaves no entry', async () => {
  const fake = server(base()), {tags} = load(fake);
  await settle();
  let release; fake.hold = new Promise(resolve => { release = resolve; });
  const adding = tags.set(item(3), {add: ['idea0002']});
  assert.deepEqual(plain(tags.get(item(3))), {tags: ['idea0002']}, 'painted before the reply');
  const more = tags.set(item(3), {add: ['swarm001'], remove: ['idea0002']});
  assert.deepEqual(plain(tags.get(item(3))), {tags: ['swarm001']}, 'the second command paints over the first');
  fake.hold = null; release();
  assert.equal(await adding, true); assert.equal(await more, true);
  assert.deepEqual(fake.posts().map(r => r.body), [{schemaVersion: 1, set: {[item(3)]: {add: ['idea0002']}}},
    {schemaVersion: 1, set: {[item(3)]: {add: ['swarm001'], remove: ['idea0002']}}}], 'two commands on one key go out in order, one at a time');
  assert.deepEqual(plain(tags.get(item(3))), {tags: ['swarm001']});
  assert.equal(await tags.set(item(3), {remove: ['swarm001']}), true);
  assert.equal(tags.get(item(3)), null); assert.equal(tags.has(item(3)), false);
  assert.equal(item(3) in fake.doc, false);
  assert.equal(await tags.set(item(1), {add: ['swarm001']}), true, 'adding a tag it already carries changes nothing');
  assert.deepEqual(plain(tags.get(item(1))), {tags: ['swarm001']});
});

test('a tag\'s name or colour overlays its entry; a new tag and its first item are one command', async () => {
  const fake = server(base()), {tags} = load(fake);
  await settle();
  let release; fake.hold = new Promise(resolve => { release = resolve; });
  const recolour = tags.set(SWARM, {color: 'pink'});
  assert.deepEqual(plain(tags.get(SWARM)), {name: 'Sample Swarm', color: 'pink', created: 1000}, 'the name stays while the colour paints');
  fake.hold = null; release(); await recolour;
  assert.equal(await tags.set(SWARM, {name: 'Swarm'}), true);
  assert.deepEqual(plain(tags.get(SWARM)), {name: 'Swarm', color: 'pink', created: 1000});
  const made = await tags.setMany({'tag:later003': {name: 'Later', color: 'green'}, [item(4)]: {add: ['later003']}});
  assert.equal(made.ok, true);
  assert.deepEqual(fake.posts().at(-1).body, {schemaVersion: 1, set: {'tag:later003': {name: 'Later', color: 'green'}, [item(4)]: {add: ['later003']}}});
  assert.deepEqual(plain(tags.get('tag:later003')), {name: 'Later', color: 'green', created: 2000}, 'only the server stamps created');
  assert.deepEqual(plain(tags.get(item(4))), {tags: ['later003']});
});

test('removing a tag paints it gone and the reply takes it off every item', async () => {
  const fake = server(base()), {tags} = load(fake);
  await settle();
  assert.equal(await tags.remove(SWARM), true);
  assert.deepEqual(fake.posts()[0].body, {schemaVersion: 1, set: {[SWARM]: null}});
  assert.equal(tags.get(SWARM), null);
  assert.equal(tags.get(item(1)), null, 'its only tag gone: no entry');
  assert.deepEqual(plain(tags.get(item(2))), {tags: ['idea0002']});
});

test('a several-key operation is undone exactly: every entry goes back as it was', async () => {
  const fake = server(base()), {tags} = load(fake);
  await settle();
  const keys = Array.from({length: 150}, (_, n) => item(n + 1)), before = plain(fake.doc);
  const receipt = await tags.setMany(Object.fromEntries(keys.map(key => [key, {add: ['idea0002']}])));
  assert.equal(receipt.ok, true);
  assert.deepEqual(fake.posts().map(r => Object.keys(r.body.set).length), [100, 50], 'chunks of 100 keys a POST');
  assert.deepEqual(plain(tags.get(item(1))), {tags: ['swarm001', 'idea0002']});
  assert.deepEqual(plain(tags.get(item(150))), {tags: ['idea0002']});
  const undone = await tags.undo(receipt);
  assert.equal(undone.ok, true);
  const sent = fake.posts().slice(2).reduce((all, r) => Object.assign(all, r.body.set), {});
  assert.deepEqual(sent[item(1)], {tags: ['swarm001']}, 'an entry that existed goes back whole');
  assert.equal(sent[item(150)], null, 'an entry that did not exist is removed');
  assert.deepEqual(plain(fake.doc), before);
  assert.deepEqual(plain(tags.entries()), before);
});

test('a save the store refuses rolls the paint back, says so, and reads the store again', async () => {
  const fake = server(base()), {tags, notes} = load(fake);
  await settle();
  fake.fail = 502;
  const saved = tags.set(item(1), {add: ['idea0002']});
  assert.deepEqual(plain(tags.get(item(1))), {tags: ['swarm001', 'idea0002']});
  assert.equal(await saved, false);
  await settle();
  assert.deepEqual(plain(tags.get(item(1))), {tags: ['swarm001']}, 'the list is the store\'s again');
  assert.equal(notes.length, 1); assert.match(notes[0].text, /^Tag not saved: /);
  assert.match(fake.requests.at(-1).url, /uncached=1/, 'the re-read asks past the stamp');
});

test('a mixed several-key add and remove names each picked key once and Undo restores every list exactly', async () => {
  const fake = server(base()), {tags} = load(fake);
  await settle();
  const before = plain(fake.doc);
  let release; fake.hold = new Promise(resolve => { release = resolve; });
  const saved = tags.setMany({[item(1)]: {add: ['idea0002']}, [item(2)]: {remove: ['swarm001']}, [item(3)]: {add: ['idea0002']}});
  assert.deepEqual(plain(tags.get(item(1))), {tags: ['swarm001', 'idea0002']}, 'the picked key that gains the tag paints at once');
  assert.deepEqual(plain(tags.get(item(2))), {tags: ['idea0002']}, 'the picked key that loses it paints at once');
  assert.deepEqual(plain(tags.get(item(3))), {tags: ['idea0002']}, 'a picked key with no entry gains one');
  assert.deepEqual(plain(tags.get(SWARM)), {name: 'Sample Swarm', color: 'blue', created: 1000}, 'no tag definition is touched');
  fake.hold = null; release();
  const receipt = await saved;
  assert.equal(receipt.ok, true);
  assert.equal(fake.posts().length, 1);
  assert.deepEqual(fake.posts()[0].body, {schemaVersion: 1, set: {[item(1)]: {add: ['idea0002']}, [item(2)]: {remove: ['swarm001']}, [item(3)]: {add: ['idea0002']}}},
    'one command names only the picked keys that need it, each with its own partial add or remove');
  assert.deepEqual(plain(receipt.previousValues), {[item(1)]: {tags: ['swarm001']}, [item(2)]: {tags: ['swarm001', 'idea0002']}, [item(3)]: null},
    'the receipt keeps each key\'s own list before the command');
  const undone = await tags.undo(receipt);
  assert.equal(undone.ok, true);
  assert.deepEqual(fake.posts()[1].body.set, {[item(1)]: {tags: ['swarm001']}, [item(2)]: {tags: ['swarm001', 'idea0002']}, [item(3)]: null},
    'Undo writes each key\'s whole previous list, not an inverse partial command');
  assert.deepEqual(plain(fake.doc), before);
  assert.deepEqual(plain(tags.entries()), before);
});

test('a several-key command the store refuses puts every picked list back as it was', async () => {
  const fake = server(base()), {tags, notes} = load(fake);
  await settle();
  const before = plain(fake.doc);
  let release; fake.hold = new Promise(resolve => { release = resolve; });
  const saved = tags.setMany({[item(1)]: {add: ['idea0002']}, [item(2)]: {remove: ['swarm001']}, [item(3)]: {add: ['idea0002']}});
  assert.deepEqual(plain(tags.get(item(2))), {tags: ['idea0002']}, 'every named key paints before the reply');
  fake.fail = 502; fake.hold = null; release();
  const receipt = await saved;
  assert.equal(receipt.ok, false);
  await settle();
  assert.deepEqual(plain(tags.entries()), before, 'each named key goes back to its own list');
  assert.deepEqual(plain(fake.doc), before, 'nothing reached the store');
  assert.equal(notes.length, 1); assert.match(notes[0].text, /^Tag not saved: /);
  assert.match(fake.requests.at(-1).url, /uncached=1/, 'the re-read asks past the stamp');
});
