// Reuse the existing viewer fixture's setup without registering or changing its frozen acceptance tests.
// All application modules are loaded verbatim by that fixture. Browser coverage owns actual DOM adoption and geometry.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const fixtureFile = path.join(__dirname, 'claude-live-sessions.test.cjs');
const fixtureSource = fs.readFileSync(fixtureFile, 'utf8'), end = fixtureSource.indexOf('\nfunction assertRenewalObserved(');
if (end < 0) throw Error('The shared viewer fixture boundary was not found');
const setup = fixtureSource.slice(0, end);
if (!setup.includes('function fixture(')) throw Error('The shared viewer fixture setup was not found');
const shared = {exports: {}};
vm.runInNewContext(setup + '\nmodule.exports = fixture;', {require, __dirname, module: shared, TextEncoder, TextDecoder, AbortController, URL, URLSearchParams, Response,
  setImmediate, queueMicrotask, setTimeout, clearTimeout, setInterval, clearInterval});
const makeFixture = shared.exports;
const clone = value => JSON.parse(JSON.stringify(value));
async function fixture() {
  const now = Date.now() / 1000, posts = [], seals = {sealed: {}, reopened: [], queue: {paused: null, entries: []}};
  const row = (core, i) => ({source: 'host', role: 'conductor', displayRole: 'conductor', roleSource: 'host',
    uuid: String(i).padStart(8, '0') + '-0000-4000-8000-000000000000', executionId: 'cc-' + i, sessionRef: 'ref-' + i, generation: 1,
    title: core, cwd: '/fixture', state: 'ready', lifecycle: 'live', createdAt: now - 100,
    scopes: [{scopeRef: 'main', label: 'main'}], capabilities: {nativeInput: false},
    liveState: {primary_turn_open: true, background_tasks: {}}, lineage: {program: core, kind: 'conductor', conductorN: 1, quickProgram: true}});
  const rows = [row('FULLAA', 1), row('QUICKA', 2)];
  const f = makeFixture(async (url, options) => {
    if (url.startsWith('/api/claude/sessions')) return {schemaVersion: 1, backend: 'claude', sessions: rows, status: 'complete', hasMore: false};
    if (url === '/api/program-seal' && options?.method === 'POST') {
      const body = JSON.parse(options.body); posts.push(body);
      const queued = (body.items || []).map((item, i) => ({...item, action: 'seal', id: 'seal-' + i, state: 'queued', batch: body.batch ? 'batch-1' : null}));
      seals.queue.entries.push(...queued); return {schemaVersion: 1, ...seals, queued};
    }
  });
  // Extend only the DOM double for the selection bar; the production menu callbacks and state stay untouched.
  const prototype = Object.getPrototypeOf(f.el('fixture-root'));
  Object.defineProperty(prototype, 'className', {get() { return this._className || ''; }, set(value) {
    this._className = value; for (const cls of value.split(/\s+/).filter(Boolean)) this.classList.add(cls);
  }});
  prototype.contains = function (node) { for (let at = node; at; at = at.parentNode) if (at === this) return true; return false; };
  prototype.querySelector = function (selector) {
    const matches = node => selector.startsWith('.') && node.className.split(' ').includes(selector.slice(1));
    for (const child of this.children) { if (matches(child)) return child; const found = child.querySelector(selector); if (found) return found; }
    return null;
  };
  prototype.after = function (node) { if (this.parentNode) this.parentNode.insertBefore(node, this.parentNode.children[this.parentNode.children.indexOf(this) + 1]); };
  await f.api.list(); await f.api.loadStars(); await f.api.loadShowcase();
  f.api.state.seals.data = seals;
  f.api.state.cards.byCore.set('FULLAA', {result: {state: 'done'}, owed: {items: []}});
  const host = f.doc.createElement('div'); host.dataset.sealVia = 'app:phone';
  return {...f, host, posts, seals};
}

test('Running program controls come from the existing seal and selection owners, with no worker seal', async () => {
  const f = await fixture(), entry = f.api.runningEntry('p:FULLAA');
  assert.equal(entry.core, 'FULLAA'); assert.equal(entry.canSelect, true);
  const controls = f.api.runningControls('p:FULLAA', 'menu', f.host);
  assert.deepEqual(Array.from(controls, node => node.dataset.sealAction || node.className), ['program-seal', 'program-release', 'program-seal-accept', 'program-pause', 'program-select-item']);
  assert.equal(f.api.runningControls('p:missing', 'line', f.host), null);
  await assert.rejects(() => f.api.runningAction('p:missing', 'star'), {message: 'That entry is not listed any more'});
});

test('Running single seal delegates the existing control and preserves the actual phone origin', async () => {
  const f = await fixture();
  assert.equal(await f.api.runningAction('p:FULLAA', 'program-seal-accept', null, f.host), true);
  assert.deepEqual(clone(f.posts), [{schemaVersion: 1, action: 'seal', via: 'app:phone', items: [{core: 'FULLAA', outcome: 'completed', clear_star: false}]}]);
  assert.equal(f.api.runningControls('p:FULLAA', 'menu', f.host).some(node => node.dataset.sealAction), false, 'the same queue facts withhold a second seal');
});

test('Running hosts the original selection and bulk planner rather than a second action implementation', async () => {
  const f = await fixture();
  await f.api.runningAction('p:FULLAA', 'select', null, f.host);
  await f.api.runningAction('p:QUICKA', 'select', null, f.host);
  assert.equal(f.api.runningSelection(f.host, ['p:FULLAA', 'p:QUICKA']).on, true);
  assert.deepEqual([...f.api.state.select.cores].sort(), ['FULLAA', 'QUICKA']);
  assert.equal(f.api.state.select.bar.parentNode, f.host);
  assert.deepEqual(clone(f.api.bulkPlan().accept), [{core: 'FULLAA', outcome: 'completed'}]);
  await f.api.bulkRun('accept');
  assert.deepEqual(clone(f.posts), [{schemaVersion: 1, action: 'seal', via: 'app:phone', batch: true,
    items: [{core: 'FULLAA', outcome: 'completed', clear_star: false}]}]);
  assert.equal(f.api.state.select.batch, 'batch-1');
  f.api.selectMode(false);
  assert.equal(f.api.state.select.cores.size, 0); assert.equal(f.api.state.select.bar, null);
});

// U03: a program's pause rides the one cards answer's pauses map, so the shared fixture's rows drive every state here.
const PAUSE = (extra = {}) => ({since: 1796400000, by: 'Dan', via: 'app:desktop', why: null, underlying: 'halted', ...extra});
const pauseOf = (f, core) => f.api.runningControls('p:' + core, 'menu', f.host).find(node => node.dataset.sealAction === 'program-pause');
const unpauseOf = (f, core) => f.api.runningControls('p:' + core, 'menu', f.host).find(node => node.dataset.sealAction === 'program-unpause');
const quiet = f => { f.api.state.inventory.find(row => row.title === 'FULLAA').liveState.primary_turn_open = false; f.api.inventory(); };

test('an unsealed program ends its ⋯ with Pause, disabled while a member works and enabled with the contract\'s words once quiet', async () => {
  const f = await fixture();
  const busy = pauseOf(f, 'FULLAA');
  assert.equal(busy.disabled, true);
  assert.equal(busy.dataset.menuLabel, 'Pause');
  assert.equal(busy.title, 'Working now: pause it once its work stops');
  quiet(f);
  const offered = pauseOf(f, 'FULLAA');
  assert.equal(offered.disabled, false);
  assert.equal(offered.dataset.menuLabel, 'Pause');
  assert.equal(offered.title, 'Set this program aside: it is never sealed by age or offered for seal, and nothing it waits on you for is closed. Release still works on a full program; your own Seal ends the pause.');
});

test('Pause is disabled once the record has left Workflowy, and an UNKNOWN status still offers it', async () => {
  const f = await fixture();
  quiet(f);
  f.api.state.seals.scanRows.set('FULLAA', {core: 'FULLAA', archived: true});
  const archived = pauseOf(f, 'FULLAA');
  assert.equal(archived.disabled, true);
  assert.equal(archived.title, 'Its record has left Workflowy: new work is a new program');
  f.api.state.seals.scanRows.delete('FULLAA');
  f.api.state.cards.byCore.delete('FULLAA'); // no card, no scan verdict: the status is UNKNOWN
  const controls = f.api.runningControls('p:FULLAA', 'menu', f.host);
  assert.equal(controls.find(node => node.dataset.sealAction === 'program-pause')?.disabled, false, 'an UNKNOWN status may be paused');
  assert.equal(controls.some(node => node.dataset.sealAction === 'program-seal-accept'), false, 'nothing offers Seal and accept on an UNKNOWN status');
});

test('Pause is one press: the ⋯ control posts the pause action with the host\'s device and no confirmation', async () => {
  const f = await fixture();
  quiet(f);
  assert.equal(await f.api.runningAction('p:FULLAA', 'program-pause', null, f.host), true);
  assert.deepEqual(clone(f.posts), [{schemaVersion: 1, action: 'pause', via: 'app:phone', items: [{core: 'FULLAA'}]}]);
});

test('a paused quick program\'s ⋯ offers Unpause first and Seal, never Release or Seal and accept; Unpause is one press', async () => {
  const f = await fixture();
  f.api.state.cards.pauses = new Map([['FULLAA', PAUSE()]]);
  const controls = f.api.runningControls('p:FULLAA', 'menu', f.host);
  assert.deepEqual(Array.from(controls, node => node.dataset.sealAction || node.className),
    ['program-unpause', 'program-seal', 'program-select-item']);
  assert.equal(controls[0].dataset.menuLabel, 'Unpause');
  assert.equal(controls[0].title, 'Lift the pause: it starts nothing; the program reads as it did before.');
  assert.equal(controls.some(node => ['program-release', 'program-release-revoke', 'program-seal-accept', 'program-pause'].includes(node.dataset.sealAction)), false,
    'a paused quick program sheds nothing, and a pause is never offered to seal and accept');
  assert.equal(await f.api.runningAction('p:FULLAA', 'program-unpause', null, f.host), true);
  assert.deepEqual(clone(f.posts), [{schemaVersion: 1, action: 'unpause', via: 'app:phone', items: [{core: 'FULLAA'}]}]);
});

test('a paused full program keeps Unpause first, Keep, Seal and Release with its receipt\'s Revoke; never Seal and accept', async () => {
  const f = await fixture();
  f.api.state.seals.scanRows.set('FULLAA', {core: 'FULLAA', kind: 'full'});
  f.api.state.stars['program:FULLAA'] = {mark: 'keep'};
  f.api.state.seals.data.queue.entries.push({core: 'FULLAA', action: 'release', state: 'done', reply: {ok: true}, ended_at: 1797000000000});
  f.api.state.cards.pauses = new Map([['FULLAA', PAUSE({via: 'cli', why: 'back later', underlying: 'done'})]]);
  const controls = f.api.runningControls('p:FULLAA', 'menu', f.host);
  assert.deepEqual(Array.from(controls, node => node.dataset.sealAction || node.className),
    ['program-unpause', 'program-keep', 'program-seal', 'program-release', 'program-release-revoke', 'program-select-item']);
  assert.equal(controls.some(node => ['program-seal-accept', 'program-pause'].includes(node.dataset.sealAction)), false);
});

test('a sealed program and one with a pause press in flight are unchanged: no Pause, no Unpause', async () => {
  const f = await fixture();
  f.api.state.seals.data.sealed.FULLAA = {sealed_at: 1796000000000, outcome: 'stopped'};
  const sealed = f.api.runningControls('p:FULLAA', 'menu', f.host);
  assert.equal(sealed.some(node => ['program-pause', 'program-unpause'].includes(node.dataset.sealAction)), false);
  assert.equal(sealed.some(node => node.dataset.sealAction === 'program-unseal'), true, 'the sealed menu keeps its way out');
  delete f.api.state.seals.data.sealed.FULLAA;
  f.api.state.seals.data.queue.entries.push({core: 'FULLAA', action: 'pause', state: 'queued', id: 'press-1'});
  assert.deepEqual(Array.from(f.api.runningControls('p:FULLAA', 'menu', f.host), node => node.dataset.sealAction || node.className), ['program-select-item'], 'Keep alone, no seal action');
});

test('bulk: a paused program is never Seal and accept; a paused quick program is not released; Seal and Keep are unchanged; no bulk pause kind', async () => {
  const f = await fixture();
  f.api.state.cards.pauses = new Map([['FULLAA', PAUSE({underlying: 'done'})]]);
  f.api.state.stars['program:FULLAA'] = {};
  await f.api.runningAction('p:FULLAA', 'select', null, f.host);
  await f.api.runningAction('p:QUICKA', 'select', null, f.host);
  const plan = f.api.bulkPlan();
  assert.deepEqual(clone(plan.accept), [], 'a paused done card is never offered Seal and accept in bulk');
  assert.deepEqual(clone(plan.release.map(item => item.core)), ['QUICKA'], 'the paused quick program sheds nothing; the unpaused quick one is unchanged');
  assert.deepEqual(clone(plan.seal.map(item => item.core).sort()), ['FULLAA', 'QUICKA'], 'Seal is unchanged');
  assert.deepEqual(clone(plan.keep), ['FULLAA'], 'Keep is unchanged');
  assert.equal('pause' in plan, false); assert.equal('unpause' in plan, false);
  f.api.runningSelection(f.host, ['p:FULLAA', 'p:QUICKA']);
  const bar = f.api.state.select.bar;
  assert.equal(bar.querySelector('.select-bulk-accept'), null, 'the selection bar offers no Seal and accept for it');
  assert.equal(bar.querySelector('.select-bulk-pause'), null, 'there is no bulk Pause');
  assert.equal(bar.querySelector('.select-bulk-release').dataset.menuLabel, 'Release 1 of 2');
});

test('bulk: a paused full program is still released and sealed, never offered Seal and accept', async () => {
  const f = await fixture();
  f.api.state.seals.scanRows.set('FULLAA', {core: 'FULLAA', kind: 'full'});
  f.api.state.cards.pauses = new Map([['FULLAA', PAUSE({underlying: 'done'})]]);
  await f.api.runningAction('p:FULLAA', 'select', null, f.host);
  const plan = f.api.bulkPlan();
  assert.deepEqual(clone(plan.release), [{core: 'FULLAA'}], 'a full program may still be released while paused');
  assert.deepEqual(clone(plan.seal), [{core: 'FULLAA', outcome: 'stopped'}], 'Seal stays Dan\'s own act');
  assert.deepEqual(clone(plan.accept), []);
});
