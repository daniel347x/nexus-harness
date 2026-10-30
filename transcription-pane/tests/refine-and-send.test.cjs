// Desktop Refine and Send through the actual app.js (offline VM; inert provider stream and /api/send): one
// refine('send') of the selection or everything, and only an applied result goes on to the ordinary send() of the
// whole box. The phone's R&S is the refine-and-send browser suite.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { pane } = require('./pane-fixture.cjs');

function fixture(response = { stop_reason: 'end_turn', content: [{ type: 'text', text: 'Cleaned whole.' }] }) {
  const f = pane({ response });
  f.api.state.target = { id: 'ses_offline', title: 'Offline Manager', agent: 'manager' };
  vm.runInContext('refreshContext = async () => ({text:"[USER]\\nEarlier.", bytes:16, turns:1});', f.ctx);
  f.api.wire();
  return f;
}
const sends = f => f.requests.filter(([url]) => url === '/api/send').map(([, body]) => body);
const calls = f => f.requests.filter(([url]) => url.startsWith('https://'));
const press = f => f.el('refine-send-btn').onclick();  // the actual button's handler, as wire() set it
const statusText = f => f.el('status').textContent;
// The provider call, with something happening while it is out (the box edited, a cancel, the target changed).
function during(f, act) {
  const fetch = f.ctx.fetch;
  f.ctx.fetch = async (url, options) => { if (url.startsWith('https://')) await act(); return fetch(url, options); };
}

test('the button sits beside 📤 Send and is wired to Refine and Send', () => {
  const html = fs.readFileSync(path.join(__dirname, '../static/index.html'), 'utf8');
  assert.match(html, /<button id="send-btn"[^>]*>📤 Send<\/button>\s*<button id="refine-send-btn" class="btn btn-send"[^>]*>✨📤 Refine &amp; Send<\/button>/);
  assert.equal(typeof fixture().el('refine-send-btn').onclick, 'function');
});

test('Refine and Send refines everything, then sends exactly the refined box once', async () => {
  const f = fixture(); f.box.value = 'raw dictated words';
  await press(f);
  assert.equal(calls(f).length, 1);
  assert.deepEqual(sends(f).map(body => body.text), ['Cleaned whole.']);
  assert.equal(f.api.state.refineAbort, null); assert.equal(f.api.state.sending, false);
});

test('a selection is refined alone and the whole box is sent', async () => {
  const f = fixture({ stop_reason: 'end_turn', content: [{ type: 'text', text: 'Cleaned middle.' }] });
  f.box.value = 'Keep this. RAW MIDDLE. Keep that.'; f.box.setSelectionRange(11, 22);
  await press(f);
  assert.deepEqual(sends(f).map(body => body.text), ['Keep this. Cleaned middle. Keep that.']);
});

test('a failed Refine sends nothing, keeps the text and says so', async () => {
  const f = fixture({ error: { type: 'overloaded_error', message: 'fixture provider down' } }); f.box.value = 'Fail me';
  await press(f);
  assert.equal(sends(f).length, 0); assert.equal(f.box.value, 'Fail me');
  assert.match(statusText(f), /^refine failed: .* · Refine & Send: nothing sent$/);
});

test('a cancel during Refine sends nothing', async () => {
  const f = fixture(); f.box.value = 'Cancel me';
  during(f, () => vm.runInContext('refine()', f.ctx));  // Cancel (or Alt+R) while it runs: the same re-entry
  await press(f);
  assert.equal(sends(f).length, 0); assert.equal(f.box.value, 'Cancel me');
  assert.equal(statusText(f), 'refine canceled · Refine & Send: nothing sent');
});

test('the text edited during Refine: nothing applied, nothing sent', async () => {
  const f = fixture(); f.box.value = 'Before Wispr';
  during(f, () => { f.box.value = 'Before Wispr, and words typed meanwhile'; });
  await press(f);
  assert.equal(sends(f).length, 0); assert.equal(f.box.value, 'Before Wispr, and words typed meanwhile');
  assert.match(statusText(f), /^input changed meanwhile: .* · Refine & Send: nothing sent$/);
});

test('the target changing during Refine sends nothing', async () => {
  const f = fixture(); f.box.value = 'Switch target';
  during(f, () => vm.runInContext('invalidateTarget()', f.ctx));
  await press(f);
  assert.equal(sends(f).length, 0); assert.equal(f.box.value, 'Switch target');
  assert.match(statusText(f), /Refine & Send: nothing sent$/);
});

test('Refine alone and Send alone are unchanged: no Send after Refine, no Refine before Send', async () => {
  const f = fixture(); f.box.value = 'refine only';
  await f.el('refine-btn').onclick();
  assert.equal(f.box.value, 'Cleaned whole.'); assert.equal(sends(f).length, 0);
  assert.doesNotMatch(statusText(f), /nothing sent/);
  f.requests.length = 0; f.box.value = 'send as typed';
  await f.el('send-btn').onclick();
  assert.deepEqual(sends(f).map(body => body.text), ['send as typed']); assert.equal(calls(f).length, 0);
});

test('the button follows Send: unavailable whenever Send is', () => {
  const f = fixture();
  for (const sending of [true, false]) {
    f.api.state.sending = sending; f.api.renderTarget();
    assert.equal(f.el('refine-send-btn').disabled, f.el('send-btn').disabled);
    assert.equal(f.el('send-btn').disabled, sending);
  }
});
