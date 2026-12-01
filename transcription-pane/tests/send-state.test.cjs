// The desktop's Send state on the text box, through the actual app.js with drafts.js and status-toast.js's own cue (offline VM;
// inert Claude host, OpenCode Manager and provider): the routine Refine and Send notes reach the status line marked quiet (Status
// messages; since 2026-11-18 no note pops up, quiet or not: status-toast.test.cjs), errors and kept drafts never quiet, and the
// costly-thinking reminder (xhigh/max) never un-quiets the line it sits beneath; the box wears
// data-send-state="sending" from the press until the Send's acknowledgement (or a busy Manager's queued steer; not once the host
// says it withheld it or cannot tell), then "delivered" until its timer, then nothing, and the draft's colour ring is never touched. On the code before it: no quiet mark
// and no data-send-state at all.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { pane } = require('./pane-fixture.cjs');
const read = name => fs.readFileSync(path.join(__dirname, '../static', name), 'utf8');
const toastSrc = read('status-toast.js'), recordsSrc = read('edit-records.js'), draftsSrc = read('drafts.js');
const tick = async () => { for (let i = 0; i < 8; i++) await new Promise(r => setImmediate(r)); };

// The page's own modules in the VM: status-toast.js (its toast needs a DOM, so its auto-mount is skipped; its cue is real) and
// drafts.js, with every status write recorded as the toast's observer would read it.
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
  // The draft ring is the active draft's colour, untouched by the cue.
  f.ring = () => ({ color: f.box.style['--dr-box'], name: f.box.dataset.draftColor, refining: f.box.dataset.draftRefining,
    keys: Object.keys(f.box.style).filter(k => typeof f.box.style[k] !== 'function').sort().join(',') });
  f.activeRing = () => Array.from(f.run('[drafts.colorOf(drafts.activeId()), drafts.nameOf(drafts.activeId())]'));
  return f;
}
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

function claude({ manualTimers = true } = {}) {
  const f = page(pane({ manualTimers }));
  const uuid = '11111111-1111-4111-8111-111111111111', ref = c => c.repeat(32);
  const t = { schemaVersion: 1, backend: 'claude', targetRef: ref('T'), storeRef: ref('S'), sessionRef: ref('J'), scopeRef: ref('M'), leafRef: ref('L'),
    fileEpoch: ref('E'), uuid, leafUuid: null, source: 'host', scope: 'main', title: 'Registered Manager', executionId: 'cc-' + uuid, generation: 1,
    role: 'Manager', capabilities: { nativeInput: true, controls: true } };
  f.api.state.backend = 'claude'; f.api.state.claudeTarget = t;
  const live = { state: 'ready', owner: 'live', controls_effective: { model: 'claude-sonnet-5-5', effort: 'high' }, pending_message_uuids: [] };
  const receipts = new Map(), calls = [];
  const env = body => ({ schemaVersion: 1, backend: 'claude', targetRef: t.targetRef, executionId: t.executionId, generation: t.generation, uuid: t.uuid, ...body });
  const response = (data, status = 200) => ({ ok: status < 400, status, text: async () => JSON.stringify(data) });
  const server = { live, receipts, calls, sendStatus: 200, losePost: false };
  f.ctx.fetch = async (url, options) => {
    const body = options?.body && JSON.parse(options.body); calls.push({ url, body });
    if (url.startsWith('/api/claude/state?')) return response(env({ liveState: live }));
    if (url === '/api/claude/send') {
      if (server.sendStatus !== 200) return response({ error: 'refused by the fixture host' }, server.sendStatus);
      const receipt = { execution_id: t.executionId, generation: t.generation, message_uuid: body.messageUuid, original: body.original, submitted: body.submitted,
        durable: true, acknowledged: false, started: false, completed: false, status: 'accepted' };
      receipts.set(body.messageUuid, receipt);
      if (server.losePost) throw new Error('lost POST response');
      return response(env({ receipt }));
    }
    if (url.startsWith('/api/claude/receipt?')) return response(env({ receipt: receipts.get(new URLSearchParams(url.split('?')[1]).get('messageUuid')) || null }));
    if (url.startsWith('/api/claude/control-receipt?')) return response(env({ controlReceipt: null }));
    throw new Error('unexpected ' + url);
  };
  f.server = server;
  f.receipt = () => receipts.get(f.api.state.claudeSend.messageUuid);
  f.posts = () => calls.filter(c => c.url === '/api/claude/send');
  return f;
}

test('Claude Manager Send: quiet notes, the box shows it on its way until the exact ACK, then delivered a moment, the ring untouched', async () => {
  const f = claude(); f.type('Hello, Manager.');
  const ring = f.ring();
  assert.deepEqual([ring.color, ring.name], f.activeRing());
  await f.api.send();
  assert.equal(f.posts().length, 1);
  assert.equal(f.cue(), 'sending', 'durably accepted, no ACK yet: the box shows the Send on its way');
  assert.match(f.el('status').textContent, /durably accepted; draft kept until exact replay ACK/);
  assert.ok(f.writes.length && f.writes.every(w => w.quiet), 'every routine note of the Send is quiet: ' + JSON.stringify(f.writes));
  assert.deepEqual(f.ring(), ring, 'the draft ring is untouched while it waits');
  await f.api.pollClaudeManager();
  assert.equal(f.cue(), 'sending', 'polls without the ACK keep waiting: no timer ends it');
  f.receipt().acknowledged = true; await f.api.pollClaudeManager();
  assert.equal(f.cue(), 'delivered');
  assert.match(f.el('status').textContent, /Manager Send delivered: .* the sent draft was cleared/);
  assert.equal(f.writes.at(-1).quiet, true);
  assert.equal(f.box.value, '', 'the delivered draft cleared as ever');
  assert.deepEqual([f.box.style['--dr-box'], f.box.dataset.draftColor], f.activeRing(), 'the ring is the box’s own draft’s, as paintDraftBox left it');
  await f.api.pollClaudeManager();
  assert.equal(f.cue(), 'delivered', 'the Send that lit it cannot repaint it as sending');
  await f.fireTimers();
  assert.equal(f.cue(), undefined, 'then nothing');
  f.type('Next thought.'); await f.api.send();
  assert.equal(f.cue(), 'sending', 'the next Send shows again');
});

test('Claude Manager Send: a refusal and an uncertain reply toast; the uncertain one stays on its way until its receipt', async () => {
  const refused = claude(); refused.server.sendStatus = 409; refused.type('Refuse me.');
  await refused.api.send();
  assert.equal(refused.cue(), undefined, 'a refused Send is not on its way');
  assert.equal(refused.writes.at(-1).quiet, false); assert.match(refused.writes.at(-1).kind, /err/);
  const lost = claude(); lost.server.losePost = true; lost.type('Lose my reply.');
  await lost.api.send();
  assert.equal(lost.cue(), 'sending', 'its receipt is still awaited');
  assert.equal(lost.writes.at(-1).quiet, false, 'the uncertain reply is Dan’s to see: ' + lost.writes.at(-1).text);
  lost.receipt().acknowledged = true; await lost.api.pollClaudeManager();
  assert.equal(lost.cue(), 'delivered');
});

test('Claude Manager busy: the queued steer is where it waits, so the box says delivered then; a kept draft toasts', async () => {
  const f = claude(); Object.assign(f.server.live, { pending_message_uuids: ['busy'], native_session_state: 'running' });
  f.type('Steer me.'); await f.api.send();
  assert.equal(f.posts()[0].body.steer, true); assert.equal(f.cue(), 'sending');
  assert.equal(f.writes.at(-1).quiet, true, 'queued for the busy Manager, its draft kept until queued: routine');
  f.receipt().queued = true; await f.api.pollClaudeManager();
  assert.equal(f.cue(), 'delivered'); assert.match(f.el('status').textContent, /Queued for the Manager/); assert.equal(f.writes.at(-1).quiet, true);
  await f.fireTimers(); assert.equal(f.cue(), undefined);
  Object.assign(f.receipt(), { acknowledged: true, delivered: true, status: 'delivered' }); await f.api.pollClaudeManager();
  assert.equal(f.cue(), undefined, 'one cue per Send');
  const kept = claude(); kept.type('Edited after Send.'); await kept.api.send();
  kept.type('Edited after Send, and more.'); kept.receipt().acknowledged = true; await kept.api.pollClaudeManager();
  assert.equal(kept.cue(), 'delivered');
  assert.match(kept.el('status').textContent, /the retained draft WAS sent/); assert.equal(kept.writes.at(-1).quiet, false);
});

// Item 108: after a host crash the host answers that a Send it had accepted never reached the Manager (withheld: it wrote
// nothing to it and never sends it later) or may not have (uncertain: it cannot tell), and the facade passes that on
// (claude_live.py: a withheld receipt is not accepted). The box stops showing it on its way, the line says so in red, the
// hold and the draft stay, and nothing is resent; an uncertain one whose echo arrives after all is delivered as ever.
test('Claude Manager Send the host withheld or cannot vouch for: off the box, said in red, held and never resent', async () => {
  const cases = {
    withheld: { answer: { status: 'withheld', withheld: true, accepted: false, uncertain: false },
      line: /^Not delivered: message [0-9a-f]{8} never reached the Manager \(the host withheld it\) and was not resent · Release held Send…, then send it again · draft retained$/,
      note: /^not delivered: the host withheld it, so nothing reached the Manager; never resent · Release held Send…, then send it again$/ },
    uncertain: { answer: { status: 'uncertain', accepted: true, uncertain: true },
      line: /^May not have reached the Manager: message [0-9a-f]{8} \(the host cannot tell\) was not resent · check the conversation; if it is not there, Release held Send…, then send it again · draft retained$/,
      note: /^may not have reached the Manager: the host cannot tell; never resent$/ },
  };
  for (const [name, { answer, line, note }] of Object.entries(cases)) {
    const f = claude(); f.type('Hello, Manager.');
    await f.api.send();
    assert.equal(f.cue(), 'sending', name + ': accepted, on its way');
    Object.assign(f.receipt(), answer); await f.api.pollClaudeManager();
    assert.equal(f.cue(), undefined, name + ': nothing more is on its way, so the box stops showing it');
    assert.match(f.el('status').textContent, line);
    assert.match(f.writes.at(-1).kind, /err/, name + ': Status turns red'); assert.equal(f.writes.at(-1).quiet, false);
    assert.match(f.api.state.claudeSend.note, note);
    assert.equal(f.api.stuckClaudeSend()?.messageUuid, f.api.state.claudeSend.messageUuid, name + ': the hold stays, its way out beside Send');
    assert.equal(f.box.value, 'Hello, Manager.', name + ': the draft stays');
    await f.api.pollClaudeManager(); await f.api.send();
    assert.equal(f.posts().length, 1, name + ': never resent, and the held conversation posts nothing new');
    assert.equal(f.cue(), undefined);
    if (name !== 'uncertain') continue;
    Object.assign(f.receipt(), { acknowledged: true, status: 'acknowledged', uncertain: false }); await f.api.pollClaudeManager();
    assert.equal(f.cue(), 'delivered', 'it reached the Manager after all: its echo delivers it as ever');
    assert.match(f.el('status').textContent, /Manager Send delivered: .* the sent draft was cleared/);
    assert.equal(f.box.value, '');
  }
  // The facade's own passing doubt (the session's infrastructure error or unknown ownership; the host's receipt still
  // accepted) is not the host's answer: the Send stays on its way and reads accepted, as before.
  const f = claude(); f.type('Hello, Manager.'); await f.api.send();
  Object.assign(f.receipt(), { accepted: true, uncertain: true }); await f.api.pollClaudeManager();
  assert.equal(f.cue(), 'sending');
  assert.match(f.el('status').textContent, /^Manager Send accepted by the host \(durable receipt\); awaiting its replay ACK · draft retained$/);
});

function opencode() {
  const f = page(pane({ manualTimers: true, response: { content: [{ type: 'text', text: 'Refined fixture' }], stop_reason: 'end_turn' } }));
  const provider = f.ctx.fetch, sid = 'ses_managerAAAA', records = new Map(), calls = [], server = { defer: false, release: null };
  const state = { schemaVersion: 1, backend: 'opencode', sessionId: sid, target: { backend: 'opencode', sessionId: sid, witness: 'a'.repeat(64) },
    title: 'Manager A', agent: 'manager', model: { providerID: 'openai', id: 'gpt-fixture', variant: 'high' }, busy: false,
    capabilities: { send: true, control: true, context: true }, context: null };
  const response = data => { const raw = JSON.stringify(data); return { ok: true, status: 200, json: async () => JSON.parse(raw), text: async () => raw }; };
  let serial = 0;
  f.ctx.fetch = async (url, opts = {}) => {
    if (url.startsWith('https://')) return provider(url, opts);
    const u = new URL(url, 'http://fixture'), body = opts.body && JSON.parse(opts.body); calls.push({ path: u.pathname, body });
    if (u.pathname === '/api/opencode/manager') return response(state);
    if (u.pathname === '/api/opencode/manager-models' || u.pathname === '/api/opencode/launch-defaults')
      return response({ schemaVersion: 1, backend: 'opencode', agents: ['manager'], models: [{ ...state.model, variants: { high: {} } }], mcp: [] });
    if (u.pathname === '/api/opencode/context') { const text = '[USER]\nEarlier.'; return response({ schemaVersion: 1, backend: 'opencode', target: state.target, text,
      bytes: text.length, historyMode: 'whole', users: 1, historyBoundaries: [] }); }
    if (u.pathname === '/api/opencode/intent') {
      const record = { schemaVersion: 1, backend: 'opencode', operationId: body.operationId, kind: body.kind, intent: body,
        nativeId: 'msg_' + (++serial).toString(16).padStart(12, '0') + 'ABCDEFGHIJKLMN', state: 'prepared', acknowledged: false };
      records.set(body.operationId, record); return response(record);
    }
    if (u.pathname === '/api/opencode/send') {
      const record = records.get(body.operationId);
      if (server.defer) await new Promise(r => { server.release = r; });
      Object.assign(record, { state: 'delivered', acknowledged: true }); return response(record);
    }
    if (u.pathname === '/api/opencode/receipt') return response(records.get(u.searchParams.get('operationId')));
    throw new Error('unexpected ' + url);
  };
  f.api.state.backend = 'claude';
  f.server = server; f.calls = calls; f.sid = sid;
  return f;
}

test('OpenCode Manager RA&S: quiet Refine and Send notes, the box on its way until the exact native evidence, then delivered', async () => {
  const f = opencode(); await f.api.acceptOpenCodeManager(f.sid); await tick();
  f.type('rough dictation, um, for the OpenCode Manager');
  const ring = f.ring(); f.writes.length = 0; f.server.defer = true;
  const chain = f.run("refineAndSend('refine')");
  for (let i = 0; i < 50 && !f.server.release; i++) await tick();
  assert.equal(typeof f.server.release, 'function', 'the refined Send is posted and held');
  assert.equal(f.cue(), 'sending');
  assert.ok(f.writes.length >= 3 && f.writes.every(w => w.quiet), 'reading, refining and refined: quiet ' + JSON.stringify(f.writes.map(w => [w.text.slice(0, 40), w.quiet])));
  assert.deepEqual(f.ring(), ring);
  f.server.release(); await chain;
  assert.equal(f.cue(), 'delivered');
  assert.match(f.el('status').textContent, /^OpenCode Exact delivered receipt .* unchanged draft cleared/);
  assert.equal(f.writes.at(-1).quiet, true);
  assert.equal(f.calls.filter(c => c.path === '/api/opencode/send').length, 1);
  await f.fireTimers(); assert.equal(f.cue(), undefined);
});

test('Refine: its progress and a clean result are quiet; a failure and a cancel are not', async () => {
  const failed = page(pane({ response: { error: { type: 'overloaded_error', message: 'fixture provider down' } } }));
  failed.api.state.target = { id: 'ses_offline', title: 'Offline Manager', agent: 'manager' };
  vm.runInContext('refreshContext = async () => ({text:"[USER]\\nEarlier.", bytes:16, turns:1});', failed.ctx);
  failed.type('Fail me'); await failed.api.refine();
  assert.match(failed.writes.at(-1).text, /^refine failed/); assert.equal(failed.writes.at(-1).quiet, false);
  assert.ok(failed.writes.slice(0, -1).every(w => w.quiet), 'its progress notes before were quiet');
  const cleaned = { stop_reason: 'end_turn', content: [{ type: 'text', text: 'Cleaned.' }] };
  const ok = page(pane({ response: cleaned }));
  ok.api.state.target = { id: 'ses_offline', title: 'Offline Manager', agent: 'manager' };
  vm.runInContext('refreshContext = async () => ({text:"[USER]\\nEarlier.", bytes:16, turns:1});', ok.ctx);
  ok.type('Refine me'); await ok.api.refine();
  assert.match(ok.writes.at(-1).text, /✨ refined ✓/); assert.ok(ok.writes.every(w => w.quiet), 'a clean Refine is quiet throughout');
  const cancelled = page(pane({ response: cleaned }));
  cancelled.api.state.target = { id: 'ses_offline', title: 'Offline Manager', agent: 'manager' };
  vm.runInContext('refreshContext = async () => ({text:"[USER]\\nEarlier.", bytes:16, turns:1});', cancelled.ctx);
  const fetch = cancelled.ctx.fetch;
  cancelled.ctx.fetch = async (url, options) => { if (url.startsWith('https://')) await vm.runInContext('refine()', cancelled.ctx); return fetch(url, options); };
  cancelled.type('Cancel me'); await cancelled.api.refine();
  assert.match(cancelled.writes.at(-1).text, /refine canceled/); assert.equal(cancelled.writes.at(-1).quiet, false);
});

// Refine at a costly thinking level (Dan's max): the status line gains a real append (the fixture's has none, so remindThinking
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
const offline = f => {
  f.api.state.target = { id: 'ses_offline', title: 'Offline Manager', agent: 'manager' };
  vm.runInContext('refreshContext = async () => ({text:"[USER]\\nEarlier.", bytes:16, turns:1});', f.ctx);
  return f;
};

test('Refine at max thinking: the reminder beneath a clean refined note is quiet with it; beneath a caveat or an error it toasts', async () => {
  const cleaned = { stop_reason: 'end_turn', content: [{ type: 'text', text: 'Cleaned.' }] };
  const ok = costly(offline(page(pane({ response: cleaned }))), 'max');
  ok.type('Refine me'); await ok.api.refine();
  assert.deepEqual(ok.reminded.map(r => [r.text, r.cls, r.quiet]), [['Reminder: you are currently set to max', 'think-warn', true]],
    'one reminder, beneath a quiet line');
  assert.match(ok.el('status').textContent, /^✨ refined ✓.*Reminder: you are currently set to max$/);
  assert.equal(ok.el('status').dataset.toast, 'quiet', 'the line stays quiet with its reminder: Status messages, no toast');
  assert.ok(ok.writes.every(w => w.quiet), 'nothing un-quiets it: ' + JSON.stringify(ok.writes.map(w => [w.text.slice(0, 30), w.quiet])));
  const caveat = costly(offline(page(pane({ response: cleaned, clipboardFails: true }))), 'xhigh');
  caveat.type('Refine me'); await caveat.api.refine();
  assert.match(caveat.el('status').textContent, /clipboard unavailable.*Reminder: you are currently set to extra high$/);
  assert.equal(caveat.el('status').dataset.toast, '', 'a caveat toasts, its reminder with it'); assert.equal(caveat.reminded[0].quiet, false);
  let edited;
  edited = costly(offline(page(pane({ response: cleaned, fetchHook: (ctx, url) => { if (url.startsWith('https://')) edited.type('Edited meanwhile'); } }))), 'max');
  edited.type('Refine me'); await edited.api.refine();
  assert.match(edited.writes.at(-1).text, /^input changed meanwhile/); assert.match(edited.writes.at(-1).kind, /err/);
  assert.deepEqual(edited.reminded.map(r => [r.under.slice(0, 22), r.quiet]), [['input changed meanwhil', false]], 'beneath the error, in its toast');
});

test('OpenCode Manager RA&S at max thinking: the reminder beneath the refined note pops no toast; the Send goes on as ever', async () => {
  const f = costly(opencode(), 'max'); await f.api.acceptOpenCodeManager(f.sid); await tick();
  f.type('rough dictation at max, um, for the OpenCode Manager');
  f.writes.length = 0; f.server.defer = true;
  const chain = f.run("refineAndSend('refine')");
  for (let i = 0; i < 50 && !f.server.release; i++) await tick();
  assert.equal(typeof f.server.release, 'function', 'the refined Send is posted and held');
  assert.equal(f.cue(), 'sending');
  assert.deepEqual(f.reminded.map(r => [r.text, r.quiet]), [['Reminder: you are currently set to max', true]]);
  assert.match(f.reminded[0].under, /✨ refined ✓/);
  assert.ok(f.writes.every(w => w.quiet), 'no write un-quiets a note: ' + JSON.stringify(f.writes.map(w => [w.text.slice(0, 30), w.quiet])));
  f.server.release(); await chain;
  assert.equal(f.cue(), 'delivered'); assert.equal(f.writes.at(-1).quiet, true);
  assert.equal(f.calls.filter(c => c.path === '/api/opencode/send').length, 1);
});
