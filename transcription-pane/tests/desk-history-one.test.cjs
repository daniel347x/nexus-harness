const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, '../static/desk-history.js'), 'utf8');
const fixture = JSON.parse(fs.readFileSync(path.join(__dirname, 'fixtures/desk/history.json'), 'utf8'));
const copy = value => JSON.parse(JSON.stringify(value));
function model() {
  const win = {console}; require('./_app_metadata_fixture.cjs').inject(win); vm.createContext(win); vm.runInContext(source, win);
  const calls = [], pending = [];
  const m = win.opcDeskHistory.createModel({transport: body => new Promise(resolve => { calls.push(copy(body)); pending.push(resolve); })});
  const answer = (i, records = fixture.rulings, status = 200) => pending[i]({status, data: {...fixture, rulings: records, ok: status === 200}});
  return {m, calls, answer};
}
test('a link asks only its id and shows no other ruling even from an older server', async () => {
  const {m, calls, answer} = model(), id = fixture.rulings[2].id;
  const read = m.reveal(id);
  assert.deepEqual(calls, [{id, refresh: false}]);
  assert.equal(m.filters.since, 'one');
  answer(0); assert.deepEqual(copy(await read), {id, good: true, found: true});
  assert.deepEqual(copy(m.shown().rulings.map(r => r.id)), [id]);
});
test('different id reads stay separate when replies arrive in reverse order', async () => {
  const {m, calls, answer} = model(), a = fixture.rulings[0].id, b = fixture.rulings[1].id;
  const first = m.reveal(a), second = m.reveal(b);
  answer(1); await second; answer(0); await first;
  assert.equal(m.state.id, b);
  assert.deepEqual(copy(m.shown().rulings.map(r => r.id)), [b]);
  assert.deepEqual(calls.map(c => c.id), [a, b]);
});
test('One without an id reads nothing; a missing id never falls back to All', async () => {
  const {m, calls, answer} = model();
  await m.set({since: 'one'}); assert.equal(calls.length, 0);
  const read = m.reveal('DR-20271231-1000'); answer(0, []);
  assert.equal((await read).found, false);
  assert.deepEqual(copy(m.shown().rulings), []);
  assert.deepEqual(calls, [{id: 'DR-20271231-1000', refresh: false}]);
});

test('ruling IDs use the injected grammar dynamically, including the H19 minimum and unbounded width', () => {
  const metadata = {identities: {memory: {patterns: {DR: '^DR-\\d{8}-\\d{3,}$'}}}};
  const win = {opcAppMetadata: {get: () => metadata}};
  vm.runInNewContext(source, win);
  const {rulingId} = win.opcDeskHistory;
  assert.equal(rulingId('DR-20261211-1234'), 'DR-20261211-1234');
  assert.equal(rulingId('DR-20261211-123456789'), 'DR-20261211-123456789');
  assert.equal(rulingId('DR-20261211-12'), '');
  metadata.identities.memory.patterns.DR = '^DECISION-[0-9]{4}$';
  assert.equal(rulingId('decision-1234'), 'DECISION-1234');
  assert.equal(rulingId('DR-20261211-1234'), '');
});
