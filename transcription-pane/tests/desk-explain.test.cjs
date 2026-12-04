// Desk explanation presentation: real DOM-free seams, with inert IO only.
// Prefixes classify evidence at the actual build base; missing new seams are absent, never behavioral reds.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, '../static/desk-history.js'), 'utf8');
const fixture = JSON.parse(fs.readFileSync(path.join(__dirname, 'fixtures/desk/history.json'), 'utf8'));
const NOW = 1800000000000, RID = 'DR-20270115-004';
const copy = value => JSON.parse(JSON.stringify(value));
function load() {
  const win = {console}; vm.runInNewContext(source, win); return win.opcDeskHistory;
}
function helpEntry() {
  const win = {window: {}};
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../static/help-content.js'), 'utf8'), win);
  function find(value) {
    if (!value || typeof value !== 'object') return null;
    if (value.id === 'ib-c-desk') return value;
    for (const child of Object.values(value)) { const found = find(child); if (found) return found; }
    return null;
  }
  return find(win.window.opcHelpContent);
}
const filters = change => ({outcomes: [], state: '', program: '', evidence: 'any', text: '', sentToYou: false, ...change});
const reply = (readAt = NOW, report) => ({status: 200, data: {...copy(fixture), readAt,
  rulings: [{...copy(fixture.rulings[0]), ...(report ? {report} : {})}]}});
function deferred() {
  const asked = [];
  return {asked, transport: body => new Promise(resolve => asked.push({body, resolve}))};
}

test('absent at base: the single routing predicate and card nature cover every outcome, state and strict show_dan value', t => {
  const d = load();
  if (!d.reachedManager || !d.cardNature) return t.skip('The two exported helpers are absent at base.');
  for (const outcome of [...d.OUTCOMES.map(o => o[0]), undefined, 'unknown']) {
    for (const state of ['active', 'answered', 'confirmed', 'overruled', 'wiped']) {
      for (const show_dan of [true, false, undefined, 'true']) {
        const r = {outcome, state, ...(show_dan === undefined ? {} : {show_dan})};
        const reached = outcome === 'to-dan' || outcome === 'to-manager' || show_dan === true;
        const hand = outcome === 'to-dan' && state === 'active';
        assert.equal(d.reachedManager(r), reached, JSON.stringify(r));
        assert.deepEqual(copy(d.cardNature(r)), hand
          ? {mark: '✋', kind: 'hand', title: 'This one waits on Dan to decide'}
          : reached ? {mark: 'ℹ️', kind: 'info', title: 'Reached the Manager: information, no decision needed'}
            : {mark: '☑️', kind: 'decided', title: 'Decided by the Desk; not sent to the Manager'}, JSON.stringify(r));
      }
    }
  }
});

test('behavioral red: sent filtering, its own count and outcome counts use routing rather than delivery', () => {
  const d = load(), rows = [
    {outcome: 'settled', state: 'active', sent: {state: 'delivered'}},
    {outcome: 'settled', state: 'active', show_dan: true, sent: {state: 'none'}},
    {outcome: 'to-dan', state: 'answered'}, {outcome: 'to-manager', state: 'active'},
    {outcome: 'parked', state: 'active', show_dan: 'true'},
  ];
  assert.equal(rows.filter(r => d.matches(r, filters())).length, 5);
  assert.equal(d.matches(rows[0], filters({sentToYou: true})), false);
  assert.equal(d.matches(rows[1], filters({sentToYou: true})), true);
  assert.equal(d.matches(rows[4], filters({sentToYou: true})), false);
  assert.equal(d.matches(rows[0], filters({sentToYou: true}), 'sent'), true);
  const f = filters({sentToYou: true, outcomes: ['settled']});
  assert.equal(rows.filter(r => ['to-dan', 'to-manager'].includes(r.outcome) || r.show_dan === true)
    .filter(r => d.matches(r, f, 'sent')).length, 1, 'the toggle count respects the selected outcome');
  assert.equal(rows.filter(r => r.outcome === 'settled' && d.matches(r, f, 'outcome')).length, 1,
    'the outcome count respects sent to you');
});

for (const [label, saved, expected] of [
  ['an older saved set', undefined, false], ['a saved true', true, true], ['a non-boolean', 'true', false],
]) test('behavioral red: ' + label + ' restores the sent toggle and keeps every other non-window choice', () => {
  const d = load(), kept = {since: 'all', outcomes: ['settled'], state: 'active', program: '[ap:ABC123]', evidence: 'l1', text: 'seat',
    ...(saved === undefined ? {} : {sentToYou: saved})};
  const m = d.createModel({storage: {getItem: () => JSON.stringify(kept)}});
  assert.deepEqual(copy(m.filters), {...kept, since: '6h', sentToYou: expected});
});

test('behavioral red: Clear and a direct ruling link turn sent to you off', async () => {
  const d = load(), m = d.createModel({transport: async () => reply(), clock: () => NOW});
  await m.set({sentToYou: true, text: 'seat'}); m.clear();
  assert.equal(m.filters.sentToYou, false);
  await m.set({sentToYou: true});
  await m.reveal(RID);
  assert.equal(m.filters.sentToYou, false);
  assert.equal(m.filters.since, 'one');
});

test('behavioral red: the text filter finds words that exist only in the report lead', () => {
  const d = load(), r = {...fixture.rulings[0], report: {state: 'landed', lead: 'A telescope for the question background.'}};
  assert.equal(d.matches(r, filters({text: 'telescope background'})), true);
  assert.equal(d.matches({report: {lead: 123}}, filters({text: '123'})), false);
});

test('preserved green: ordinary saved choices survive and filtering alone asks nothing', async () => {
  const d = load(), asked = [], kept = {outcomes: ['parked'], state: 'active', text: 'seat'};
  const m = d.createModel({storage: {getItem: () => JSON.stringify(kept)}, transport: async body => {asked.push(body); return reply();}});
  assert.equal(m.filters.state, 'active'); assert.equal(m.filters.text, 'seat');
  assert.deepEqual(copy(m.filters.outcomes), ['parked']);
  await m.set({text: 'new words', outcomes: ['settled']}); m.clear();
  assert.equal(asked.length, 0);
});

test('behavioral red: Help explains the truthful icons, sent filter and collapsed explanation', () => {
  const entry = helpEntry(); assert.ok(entry);
  const text = JSON.stringify(entry);
  for (const word of ['☑️', 'ℹ️', '✋', 'Sent to you', 'What is being asked']) assert.ok(text.includes(word), word);
});

test('behavioral red: Help says the orange information ring still asks for no decision', () => {
  const text = JSON.stringify(helpEntry());
  assert.match(text, /orange ring/);
  assert.match(text, /no decision needed/);
  assert.match(text, /three lines/);
});
