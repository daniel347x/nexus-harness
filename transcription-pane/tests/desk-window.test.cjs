const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, '../static/desk-history.js'), 'utf8');
const fixture = JSON.parse(fs.readFileSync(path.join(__dirname, 'fixtures/desk/history.json'), 'utf8'));
const copy = value => JSON.parse(JSON.stringify(value));
test('a saved broad window does not replace the six-hour default; other filters survive', () => {
  const win = {}; vm.createContext(win); vm.runInContext(source, win);
  for (const since of ['all', '7d', 'one', '24h']) {
    const m = win.opcDeskHistory.createModel({storage: {getItem: () => JSON.stringify({since, text: 'seat', state: 'active'})}});
    assert.equal(m.filters.since, '6h'); assert.equal(m.filters.text, 'seat'); assert.equal(m.filters.state, 'active');
  }
});
test('a cheap count uses only held readings, without a request or filter change', async () => {
  const win = {}; vm.createContext(win); vm.runInContext(source, win);
  const calls = [], m = win.opcDeskHistory.createModel({clock: () => 1800000000000,
    transport: async body => { calls.push(copy(body)); return {status: 200, data: fixture}; }});
  assert.equal(m.shown('7d').source, null); assert.equal(calls.length, 0);
  await m.load({since: 'all'});
  const count = m.shown('7d').rulings.length;
  assert.equal(count, fixture.rulings.filter(r => Date.parse(r.written.at) >= 1800000000000 - 7 * 86400e3).length);
  assert.equal(m.filters.since, '6h'); assert.deepEqual(calls, [{since: 'all', refresh: false}]);
});
