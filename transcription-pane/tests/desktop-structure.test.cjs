// 🧱 The desktop's background structure pass (app.js desktopStructure, Leg 10) through the actual app.js offline (inert
// provider stream and /api/send, a fake clock through startStructure): a pass about 9 s after a region Refine (a selection
// or After ---) that applied, none after a whole-box Refine; Send waiting for a running pass in #structure, with Send now
// (a second Send) and ✕ Cancel send; the pass landing before a waiting Send; the wording guard; ↶.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { pane, streamResponse, messageEvents } = require('./pane-fixture.cjs');
const structureJs = fs.readFileSync(path.join(__dirname, '../static/structure-pass.js'), 'utf8');
const settle = async (n = 40) => { for (let i = 0; i < n; i++) await new Promise(setImmediate); };

const DRAFT = ['So the first thing I want to talk about is the cache and whether it is read on every call, and it is.',
  'The second thing is the keyboard button, which should stay big when nothing is recording at all.',
  'And the third thing is the menu under my thumb, which must never pick an item by itself, ever.',
  'RAW MIDDLE words to refine here.'].join('\n\n');
const HEADING = [{ op: 'heading', find: 'The second thing is the keyboard button', replace: '## The keyboard\n\nThe second thing is the keyboard button' }];

function clock() {
  const c = { t: 1000, list: [], seq: 0 };
  c.setTimeout = (fn, ms = 0) => { const id = ++c.seq; c.list.push({ id, at: c.t + ms, fn }); return id; };
  c.clearTimeout = id => { c.list = c.list.filter(x => x.id !== id); };
  c.setInterval = (fn, ms) => { const id = ++c.seq; c.list.push({ id, at: c.t + ms, fn, every: ms }); return id; };
  c.clearInterval = c.clearTimeout;
  c.advance = async ms => {
    const end = c.t + ms;
    for (;;) {
      c.list.sort((a, b) => a.at - b.at); const x = c.list[0];
      if (!x || x.at > end) break;
      c.t = x.at; if (x.every) x.at += x.every; else c.list.shift();
      x.fn(); await settle();
    }
    c.t = end; await settle();
  };
  return c;
}
function fixture({ ops = HEADING, hold = false } = {}) {
  const calls = { refine: 0, structure: 0 }, held = [];
  const answer = text => streamResponse(messageEvents({ stop_reason: 'end_turn', content: [{ type: 'text', text }] }));
  const f = pane({ coreHook: ctx => vm.runInContext(structureJs, ctx), responseHook: async (ctx, url, options) => {
    if (String(options?.body || '').includes('STRUCTURE MODE')) {
      calls.structure++;
      if (hold) await new Promise(resolve => held.push(resolve));
      return answer(JSON.stringify(ops));
    }
    calls.refine++;
    return answer('Cleaned middle.');
  } });
  f.api.state.target = { id: 'ses_offline', title: 'Offline Manager', agent: 'manager' };
  vm.runInContext('refreshContext = async () => ({text:"[USER]\\nEarlier.", bytes:16, turns:1});', f.ctx);
  f.el('ras-menu').hidden = true;  // as index.html has it
  f.api.wire();
  const c = clock();
  vm.runInContext('startStructure', f.ctx)({ now: () => c.t, timers: c });
  return Object.assign(f, { calls, clock: c, release: () => { for (const r of held.splice(0)) r(); },
    sends: () => f.requests.filter(([url]) => url === '/api/send').map(([, body]) => body.text),
    bar: () => f.el('structure').hidden ? null : f.el('structure-text').textContent });
}
// A region Refine of the last paragraph (a selection), applied: the pass is scheduled from that moment.
async function regionRefine(f) {
  f.box.value = DRAFT; const at = DRAFT.indexOf('RAW MIDDLE'); f.box.setSelectionRange(at, DRAFT.length);
  assert.equal(await f.api.refine(), 'applied');
  assert.ok(f.box.value.endsWith('Cleaned middle.'));
}

test('the page carries the bar between the box and the buttons, and loads structure-pass.js before app.js', () => {
  const html = fs.readFileSync(path.join(__dirname, '../static/index.html'), 'utf8');
  assert.match(html, /<textarea id="transcript"[^]*?<div id="structure" class="structure-bar"[^>]*hidden><span id="structure-text"><\/span><button id="structure-now"[^>]*hidden>Send now<\/button><button id="structure-cancel"[^>]*hidden>✕ Cancel send<\/button><button id="structure-undo"[^>]*hidden>↶<\/button><\/div>\s*<section class="row buttons">/);
  assert.ok(html.indexOf('src="refine-core.js"') < html.indexOf('src="structure-pass.js"') && html.indexOf('src="structure-pass.js"') < html.indexOf('src="app.js"'));
});

test('a region Refine that applied is followed by one pass about 9 s later; it lands, flashes, says what changed and offers ↶', async () => {
  const f = fixture();
  await regionRefine(f);
  await f.clock.advance(8000);
  assert.equal(f.calls.structure, 0, 'not before the idle time');
  await f.clock.advance(1500);
  assert.equal(f.calls.structure, 1, 'one pass after it');
  assert.match(f.box.value, /\n\n## The keyboard\n\nThe second thing is the keyboard button/);
  assert.ok(f.box.value.endsWith('Cleaned middle.'), 'the refined passage kept');
  assert.equal(f.bar(), '🧱 1 heading (The keyboard)'); assert.equal(f.el('structure-undo').hidden, false);
  assert.match(f.el('status').textContent, /🧱 Structure pass: 1 heading \(The keyboard\)\./);
  f.el('structure-undo').onclick();
  assert.doesNotMatch(f.box.value, /## The keyboard/, '↶ restores the text from before the pass');
  assert.ok(f.box.value.endsWith('Cleaned middle.'));
});

test('a whole-box Refine triggers no pass', async () => {
  const f = fixture();
  f.box.value = DRAFT; f.box.setSelectionRange(0, 0);
  assert.equal(await f.api.refine(), 'applied');
  await f.clock.advance(30000);
  assert.equal(f.calls.structure, 0);
});

test('Send waits for the running pass in the bar, with Send now and ✕ Cancel send; the pass lands first, then the structured draft is sent', async () => {
  const f = fixture({ hold: true });
  await regionRefine(f); await f.clock.advance(9500);
  assert.equal(f.calls.structure, 1, 'the pass is out');
  f.el('send-btn').onclick(); await settle();
  assert.match(f.bar(), /^🧱 Structuring the draft … ~\d+ s$/);
  assert.equal(f.el('structure-now').hidden, false); assert.equal(f.el('structure-cancel').hidden, false);
  assert.deepEqual(f.sends(), [], 'nothing sent while it waits');
  f.release(); await settle(); await f.clock.advance(1000);
  assert.equal(f.sends().length, 1);
  assert.match(f.sends()[0], /## The keyboard\n\nThe second thing is the keyboard button/, 'the pass landed before the Send');
  assert.equal(f.el('structure-cancel').hidden, true);
});

test('a second Send while it waits is Send now: sent at once, the pass dropped', async () => {
  const f = fixture({ hold: true });
  await regionRefine(f); await f.clock.advance(9500);
  f.el('send-btn').onclick(); await settle();
  f.el('send-btn').onclick(); await settle();
  assert.equal(f.sends().length, 1);
  assert.doesNotMatch(f.sends()[0], /## The keyboard/, 'sent as it stood');
  f.release(); await f.clock.advance(1000);
  assert.equal(f.sends().length, 1, 'once');
  assert.doesNotMatch(f.box.value, /## The keyboard/, 'nothing lands on a draft being sent');
});

test('✕ Cancel send ends the wait with nothing sent; the draft stays and the pass still lands', async () => {
  const f = fixture({ hold: true });
  await regionRefine(f); await f.clock.advance(9500);
  f.el('send-btn').onclick(); await settle();
  f.el('structure-cancel').onclick(); await settle();
  assert.equal(f.bar() !== null, true, 'a press in its first half second is ignored');
  await f.clock.advance(600);
  f.el('structure-cancel').onclick(); await settle();
  assert.deepEqual(f.sends(), []);
  assert.match(f.el('status').textContent, /Send cancelled: nothing was sent/);
  f.release(); await f.clock.advance(1000);
  assert.match(f.box.value, /## The keyboard/, 'the pass still lands');
  assert.deepEqual(f.sends(), []);
});

test('the wording guard: a pass whose edit would change his words changes nothing', async () => {
  const f = fixture({ ops: [{ op: 'format', find: 'The second thing is the keyboard button', replace: 'The second thing is the big blue button' }] });
  await regionRefine(f); const before = f.box.value;
  await f.clock.advance(9500);
  assert.equal(f.calls.structure, 1);
  assert.equal(f.box.value, before);
  assert.match(f.el('status').textContent, /Structure pass: nothing to change \(1 skipped\)/);
});
