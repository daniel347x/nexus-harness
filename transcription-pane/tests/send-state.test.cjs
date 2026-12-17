// The desktop's Send state on the text box, through the actual app.js with drafts.js and status-toast.js's own cue
// (offline VM; inert transport): routine Refine notes reach the status line marked quiet (Status messages), errors
// and kept drafts never quiet, the costly-thinking reminder never un-quiets the line it sits beneath, the box wears
// data-send-state="sending" while one POST /api/send is in flight, then "delivered" until its timer, then nothing, and
// the draft's colour ring is never touched.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { pane } = require('./pane-fixture.cjs');
const read = name => fs.readFileSync(path.join(__dirname, '../static', name), 'utf8');
const toastSrc = read('status-toast.js'), recordsSrc = read('edit-records.js'), draftsSrc = read('drafts.js');
const tick = async () => { for (let i = 0; i < 8; i++) await new Promise(r => setImmediate(r)); };

// The page's own modules in the VM: status-toast.js (its DOM toast mount is skipped; its cue is real) and drafts.js,
// with every status write recorded as the toast's observer would read it.
function page(f) {
  const doc = f.ctx.document; f.ctx.document = { getElementById: () => null };
  vm.runInContext(toastSrc, f.ctx); f.ctx.document = doc;
  vm.runInContext(recordsSrc, f.ctx);
  vm.runInContext(draftsSrc, f.ctx);
  f.box.style.setProperty = (name, value) => { f.box.style[name] = value; };
  f.run = code => vm.runInContext(code, f.ctx);
  f.run("drafts = opcDrafts.create({prefix:'pane_drafts_v1', page:state.pageEpoch}); shownDraft = drafts.load($('transcript').value).id; paintDraftBox();");
  const node = f.el('status'), writes = [];
  node.dataset = new Proxy({}, { set(t, k, v) { t[k] = v; if (k === 'toast') writes.push({ text: node.textContent, kind: node.className, quiet: v === 'quiet' }); return true; } });
  f.writes = writes;
  f.type = text => { f.box.value = text; f.run('draftChanged()'); };
  f.cue = () => f.box.dataset.sendState;
  f.ring = () => ({ color: f.box.style['--dr-box'], name: f.box.dataset.draftColor, refining: f.box.dataset.draftRefining });
  f.activeRing = () => Array.from(f.run('[drafts.colorOf(drafts.activeId()), drafts.nameOf(drafts.activeId())]'));
  f.noContext = () => { f.storage.set('pane_claude_no_context_v1', 'true'); return f; };
  return f;
}
const jsonReply = (data, status = 200) => ({ ok: status >= 200 && status < 300, status,
  text: async () => JSON.stringify(data), json: async () => data });

test('desktop status keeps identical polling text mounted while receipt subjects and marks still update',()=>{
  const f=page(pane({manualTimers:true})),node=f.el('status');let text='',writes=0;
  Object.defineProperty(node,'textContent',{configurable:true,get:()=>text,set:value=>{text=value;writes++;}});
  f.run("status('A complete polling message.','info','send:first',true); status('A complete polling message.','info','send:second',true);");
  assert.equal(writes,1);
  f.run("resolveStatus('send:first','Wrong operation.');");
  assert.equal(text,'A complete polling message.');
  f.run("resolveStatus('send:second','The exact acknowledgement.','ok');");
  assert.equal(writes,2);assert.equal(text,'The exact acknowledgement.');
  assert.equal(node.className,'status ok');assert.equal(node.dataset.toast,'');
});

function sendHarness({ defer = false, responder = null } = {}) {
  const f = page(pane({ manualTimers: true }));
  const original = f.ctx.fetch, posts = [];
  let release = null;
  const gate = new Promise(resolve => { release = resolve; });
  f.ctx.fetch = async (url, options = {}) => {
    if (String(url) === '/api/send') {
      const body = JSON.parse(options.body); posts.push(body);
      if (defer) await gate;
      if (responder) return responder(body);
      return jsonReply({ schemaVersion: 1, message: { id: 'm-1', key: 'm-1' } });
    }
    return original(url, options);
  };
  f.posts = posts; f.releaseSend = () => release();
  return f;
}

test('Send: the box shows sending until the one POST /api/send acknowledges, then delivered a moment; the ring is untouched', async () => {
  const f = sendHarness({ defer: true }); f.type('Hello, Manager.');
  const ring = f.ring();
  assert.deepEqual([ring.color, ring.name], f.activeRing());
  const pending = f.api.send();
  for (let i = 0; i < 20 && f.posts.length === 0; i++) await tick();
  assert.equal(f.posts.length, 1);
  assert.equal(f.cue(), 'sending', 'one POST is in flight: the box shows it on its way');
  assert.deepEqual(f.posts[0], { target: 'role:primary', messageUuid: f.posts[0].messageUuid,
    original: 'Hello, Manager.', submitted: 'Hello, Manager.', reply_segments: null });
  assert.equal(typeof f.posts[0].messageUuid, 'string');
  assert.deepEqual(f.ring(), ring, 'the draft ring is untouched while it waits');
  f.releaseSend(); await pending; await tick();
  assert.equal(f.cue(), 'delivered', 'the 200 reply is the acknowledgement: delivered a moment');
  assert.match(f.el('status').textContent, /^📤 sent → role:primary  m-1 · original in recovery/);
  assert.equal(f.box.value, '', 'the sent draft cleared');
  assert.deepEqual([f.box.style['--dr-box'], f.box.dataset.draftColor], f.activeRing());
  assert.equal(f.posts.length, 1, 'never retried or posted twice');
  await f.fireTimers();
  assert.equal(f.cue(), undefined, 'then nothing after its timer');
});

test('Send: a 409 refusal and a lost reply keep the words and surface a red status, never a delivered cue', async () => {
  for (const responder of [
    () => jsonReply({ error: 'refused by the fixture host' }, 409),
    () => { throw new Error('network down'); },
  ]) {
    const f = sendHarness({ responder }); f.type('Keep my words.');
    await f.api.send(); await tick();
    assert.equal(f.posts.length, 1);
    assert.equal(f.box.value, 'Keep my words.', 'the draft stays on any failure');
    assert.equal(f.cue(), undefined, 'a refused or failed Send is not delivered');
    assert.equal(f.writes.at(-1).quiet, false); assert.match(f.writes.at(-1).kind, /err/);
    assert.match(f.writes.at(-1).text, /^send failed: /);
  }
});

test('Send: a newer external selection during the POST does not receive the words; the explicit role target is honoured', async () => {
  const f = sendHarness({ defer: true }); f.type('Direct words.');
  const pending = f.api.send(); await tick(); await tick();
  assert.equal(f.cue(), 'sending');
  f.releaseSend(); await pending; await tick();
  assert.deepEqual(f.posts[0].target, 'role:primary');
  assert.equal(f.box.value, '');
  assert.equal(f.cue(), 'delivered');
});

test('Refine: its progress and a clean result are quiet; a failure and a cancel are not', async () => {
  const failed = page(pane({ response: { schemaVersion: 1, error: 'fixture provider down' } })).noContext();
  failed.type('Fail me'); await failed.api.refine();
  assert.match(failed.writes.at(-1).text, /^refine failed/); assert.equal(failed.writes.at(-1).quiet, false);
  assert.ok(failed.writes.slice(0, -1).every(w => w.quiet), 'its progress notes before were quiet');
  const ok = page(pane({ response: { schemaVersion: 1, text: 'Cleaned.' } })).noContext();
  ok.type('Refine me'); const out = await ok.api.refine();
  assert.equal(out, 'applied');
  assert.match(ok.writes.at(-1).text, /✨ refined ✓/); assert.ok(ok.writes.every(w => w.quiet), 'a clean Refine is quiet throughout');
  const cancelled = page(pane({ response: { schemaVersion: 1, text: 'Cleaned.' } })).noContext();
  const fetch = cancelled.ctx.fetch;
  cancelled.ctx.fetch = async (url, options) => { if (url === '/api/note-writer' || url.startsWith('https://')) await vm.runInContext('refine()', cancelled.ctx); return fetch(url, options); };
  cancelled.type('Cancel me'); const result = await cancelled.api.refine();
  assert.equal(result, 'cancelled');
  assert.match(cancelled.writes.at(-1).text, /refine canceled/); assert.equal(cancelled.writes.at(-1).quiet, false);
});

// Refine at a costly thinking level: the status line gains a real append (the fixture's has none, so remindThinking
// would skip it), and each reminder is recorded with the line it sits beneath and that line's toast class at that moment.
function costly(f, level) {
  f.storage.set('refine_think_level', level);
  const node = f.el('status'); let text = ''; f.reminded = []; node.appended = [];
  Object.defineProperty(node, 'textContent', { configurable: true, get: () => text + node.appended.map(n => n.textContent).join(''),
    set: value => { text = String(value); node.appended = []; } });
  node.append = child => { node.appended.push(child); f.reminded.push({ under: text, text: child.textContent, cls: child.className, quiet: node.dataset.toast === 'quiet' }); };
  f.ctx.document.createElement = tag => ({ tagName: tag, className: '', textContent: '' });
  return f;
}

test('Refine at max thinking: the reminder beneath a clean refined note is quiet with it; beneath a caveat or an error it toasts', async () => {
  const cleaned = { schemaVersion: 1, text: 'Cleaned.' };
  const ok = costly(page(pane({ response: cleaned })).noContext(), 'max');
  ok.type('Refine me'); await ok.api.refine();
  assert.deepEqual(ok.reminded.map(r => [r.text, r.cls, r.quiet]), [['Reminder: you are currently set to max', 'think-warn', true]],
    'one reminder, beneath a quiet line');
  assert.match(ok.el('status').textContent, /^✨ refined ✓.*Reminder: you are currently set to max$/);
  assert.equal(ok.el('status').dataset.toast, 'quiet', 'the line stays quiet with its reminder: Status messages, no toast');
  assert.ok(ok.writes.every(w => w.quiet), 'nothing un-quiets it: ' + JSON.stringify(ok.writes.map(w => [w.text.slice(0, 30), w.quiet])));
  const caveat = costly(page(pane({ response: cleaned, clipboardFails: true })).noContext(), 'xhigh');
  caveat.type('Refine me'); await caveat.api.refine();
  assert.match(caveat.el('status').textContent, /clipboard unavailable.*Reminder: you are currently set to extra high$/);
  assert.equal(caveat.el('status').dataset.toast, '', 'a caveat toasts, its reminder with it'); assert.equal(caveat.reminded[0].quiet, false);
  let edited;
  edited = costly(page(pane({ response: cleaned, fetchHook: (ctx, url) => { if (url === '/api/note-writer' || url.startsWith('https://')) edited.type('Edited meanwhile'); } })).noContext(), 'max');
  edited.type('Refine me'); await edited.api.refine();
  assert.match(edited.writes.at(-1).text, /^input changed meanwhile/); assert.match(edited.writes.at(-1).kind, /err/);
  assert.deepEqual(edited.reminded.map(r => [r.under.slice(0, 22), r.quiet]), [['input changed meanwhil', false]], 'beneath the error, in its toast');
});

// An explicit selected host Manager gives RA&S its Send destination (session:<targetRef>) while its Refine runs
// with the explicit no-context choice; the one POST /api/send is held so the Send's cue and notes can be observed.
function chainHarness(level = null) {
  const f = page(pane({ manualTimers: true, response: { schemaVersion: 1, text: 'Cleaned words.' } }));
  f.noContext();
  if (level) costly(f, level);
  const uuid = '11111111-1111-4111-8111-111111111111', ref = c => c.repeat(32);
  f.api.state.claudeTarget = { schemaVersion: 1, backend: 'claude', source: 'host', scope: 'main',
    targetRef: ref('T'), storeRef: ref('S'), sessionRef: ref('J'), scopeRef: ref('M'), leafRef: ref('L'), fileEpoch: ref('E'),
    uuid, leafUuid: null, executionId: 'cc-' + uuid, generation: 1, role: 'Manager', title: 'Registered Manager',
    capabilities: { nativeInput: true, controls: true } };
  const original = f.ctx.fetch, posts = [];
  let release = null; const gate = new Promise(r => { release = r; }); let defer = true;
  f.ctx.fetch = async (url, options = {}) => {
    if (String(url) === '/api/send') {
      const body = JSON.parse(options.body); posts.push(body);
      if (defer) await gate;
      return jsonReply({ schemaVersion: 1, message: { id: 'm-chain', key: 'm-chain' } });
    }
    return original(url, options);
  };
  f.posts = posts; f.releaseSend = () => { defer = false; release(); };
  return f;
}

test('RA&S on the selected host Manager: the box shows sending from the one POST, and the chain delivers the refined words', async () => {
  const f = chainHarness();
  f.type('rough dictation, um, to clean');
  const ring = f.ring(); f.writes.length = 0;
  const chain = f.run("refineAndSend('refine')");
  for (let i = 0; i < 60 && !f.posts.length; i++) await tick();
  assert.equal(f.posts.length, 1, 'the refined Send is posted and held');
  assert.equal(f.cue(), 'sending');
  assert.ok(f.writes.filter(w => /✨ refined ✓|refining/.test(w.text)).length >= 2, 'Refine progress and result are recorded');
  assert.ok(f.writes.filter(w => /✨ refined ✓|refining/.test(w.text)).every(w => w.quiet), 'Refine notes are quiet');
  assert.deepEqual(f.ring(), ring, 'the box ring is not touched by the cue');
  f.releaseSend(); await chain; await tick();
  assert.equal(f.cue(), 'delivered');
  assert.equal(f.posts[0].target, 'session:' + 'T'.repeat(32));
  assert.equal(f.posts[0].submitted, 'Cleaned words.');
  assert.equal(f.box.value, '');
  assert.equal(f.posts.filter(p => p.submitted === 'Cleaned words.').length, 1);
  await f.fireTimers(); assert.equal(f.cue(), undefined);
});

test('RA&S at max thinking: the reminder beneath the refined note stays quiet and the Send goes on as ever', async () => {
  const f = chainHarness('max'); f.type('rough dictation at max, um, to clean');
  f.writes.length = 0;
  const chain = f.run("refineAndSend('refine')");
  for (let i = 0; i < 60 && !f.posts.length; i++) await tick();
  assert.equal(f.posts.length, 1);
  assert.equal(f.cue(), 'sending');
  assert.deepEqual(f.reminded.map(r => [r.text, r.quiet]), [['Reminder: you are currently set to max', true]]);
  assert.match(f.reminded[0].under, /✨ refined ✓/);
  assert.ok(f.writes.filter(w => /✨ refined ✓|refining/.test(w.text)).every(w => w.quiet),
    'no write un-quiets a Refine note: ' + JSON.stringify(f.writes.map(w => [w.text.slice(0, 30), w.quiet])));
  f.releaseSend(); await chain; await tick();
  assert.equal(f.cue(), 'delivered');
  assert.equal(f.posts.length, 1);
});
