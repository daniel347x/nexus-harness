// The grand total under the Refine tab (refine_total_cost, shown in #cost-info) counts every billed Refine on the desktop:
// the main box's through showCost, the Reply view's and the note windows' through note-editor.js spent onto app.js
// opcRefineTotal (a session note's window in the sessions frame reaches it as its parent's; the phone keeps none). A
// Claude Max subscription Refine reports no API charge, so it adds nothing. Also the windows' shared Refine key. Offline
// VMs; the actual pages run the same in note-editor.html, reply.html and reply-desktop.html.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { pane } = require('./pane-fixture.cjs');
const read = file => fs.readFileSync(path.join(__dirname, '../static', file), 'utf8');

test('opcRefineTotal.add puts a window\'s cost on the total and repaints the line, keeping the main box\'s last call', async () => {
  const f = pane({ response: { schemaVersion: 1, text: 'Cleaned.' } });
  f.storage.set('refine_total_cost', '1.5');
  vm.runInContext('opcRefineTotal.add(0.25)', f.ctx);
  assert.equal(f.storage.get('refine_total_cost'), '1.75');
  assert.equal(f.el('cost-info').textContent, 'total: $1.75', 'no main-box call yet: the total alone');
  f.api.state.ocManagerTarget = { backend: 'opencode', sessionId: 'ses_offline', witness: 'w-offline', title: 'Offline Manager', agent: 'manager' };
  f.plainContext('ses_offline', '[USER]\nEarlier.');
  f.box.value = 'raw words';
  await f.api.refine();
  const line = f.el('cost-info').textContent, total = parseFloat(f.storage.get('refine_total_cost'));
  assert.match(line, /^last: — · \d+\.\ds · cache: read — · wrote —   total: \$1\.75$/, 'a subscription Refine has no API charge to add');
  assert.equal(total, 1.75, 'the Max subscription call leaves the dollar total alone');
  vm.runInContext('opcRefineTotal.add(0.5)', f.ctx);
  assert.equal(parseFloat(f.storage.get('refine_total_cost')), total + 0.5);
  assert.equal(f.el('cost-info').textContent, line.replace(/total: \$[\d.]+$/, 'total: $' + (total + 0.5).toFixed(2)));
  vm.runInContext('opcRefineTotal.add(null); opcRefineTotal.add(undefined); opcRefineTotal.add(NaN); opcRefineTotal.add("0.3")', f.ctx);
  assert.equal(parseFloat(f.storage.get('refine_total_cost')), total + 0.5, 'nothing without a reported cost');
});

// note-editor.js's engine (the reply view's too) in a page of its own; script runs inside that page's realm.
function page(script = '') {
  const ctx = { TextEncoder, console, added: [] };
  vm.createContext(ctx);
  vm.runInContext(read('refine-defaults.js') + '\n' + read('refine-core.js') + '\n' + read('refine-settings.js') + '\n' + read('context-service.js') + '\n' + read('edit-records.js') + '\n' + read('block-planner.js') + '\n' + read('note-editor.js') + '\n' + script, ctx);
  return ctx;
}
const spent = (ctx, result) => vm.runInContext('opcNoteEditor.engine.spent(' + JSON.stringify(result) + ')', ctx);
const BILLED = { text: 'x', cost: 0.0042, estimated: true, cache: { read: 0, write: 12345 } };

test('spent adds a billed call once to this page\'s total and says it in the main box\'s words', () => {
  const ctx = page('globalThis.opcRefineTotal = { add: cost => added.push(cost) };');
  assert.equal(spent(ctx, BILLED), ' · ~$0.00420 · cache: read 0 · wrote 12.3K');
  assert.deepEqual(ctx.added, [0.0042]);
  assert.equal(spent(ctx, { text: 'x', cost: 0.05, estimated: false }), ' · $0.0500');
  assert.equal(spent(ctx, { text: 'x', cost: null, cache: { read: 900, write: null } }), ' · cache: read 900 · wrote —', 'unpriced: cache counts only');
  assert.equal(spent(ctx, { text: 'x' }), '');
  assert.deepEqual(ctx.added, [0.0042, 0.05], 'an unpriced call adds nothing');
});

test('a session note\'s window in the sessions frame adds to its parent\'s total; the phone, with none, adds nothing', () => {
  const parentAdded = [], frame = page();
  frame.parent = { opcRefineTotal: { add: cost => parentAdded.push(cost) } };
  assert.equal(spent(frame, BILLED), ' · ~$0.00420 · cache: read 0 · wrote 12.3K');
  assert.deepEqual(parentAdded, [0.0042]);
  const phone = page('globalThis.parent = globalThis;');
  assert.equal(spent(phone, BILLED), ' · ~$0.00420 · cache: read 0 · wrote 12.3K', 'the completion line still shows the cost');
  const foreign = page();
  Object.defineProperty(foreign, 'parent', { get() { return { get opcRefineTotal() { throw new Error('SecurityError: another origin'); } }; } });
  assert.equal(spent(foreign, BILLED), ' · ~$0.00420 · cache: read 0 · wrote 12.3K', 'another origin\'s parent: nothing added, no throw');
  const broken = page('globalThis.opcRefineTotal = { add() { throw new Error("storage full"); } };');
  assert.equal(spent(broken, BILLED), ' · ~$0.00420 · cache: read 0 · wrote 12.3K', 'a failing total never fails the Refine');
});

test('a window\'s Refine key: Alt+R (Shift and Caps Lock too) and the page\'s RA&S key Ctrl+Alt+Shift+R, nothing else', () => {
  const ctx = page();
  const is = event => vm.runInContext('opcNoteEditor.engine.refineKey(' + JSON.stringify({ ctrlKey: false, altKey: false, shiftKey: false, metaKey: false, ...event }) + ')', ctx);
  for (const event of [{ key: 'r', altKey: true }, { key: 'R', altKey: true }, { key: 'R', altKey: true, shiftKey: true },
    { key: 'R', code: 'KeyR', ctrlKey: true, altKey: true, shiftKey: true }, { key: 'r', ctrlKey: true, altKey: true, shiftKey: true },
    { key: '®', code: 'KeyR', ctrlKey: true, altKey: true, shiftKey: true }]) assert.equal(is(event), true, JSON.stringify(event));
  for (const event of [{ key: 'r' }, { key: 'r', ctrlKey: true, altKey: true }, { key: 'R', ctrlKey: true, shiftKey: true },
    { key: 'R', code: 'KeyR', ctrlKey: true, altKey: true, shiftKey: true, metaKey: true }, { key: 't', code: 'KeyT', altKey: true }]) assert.equal(is(event), false, JSON.stringify(event));
});
