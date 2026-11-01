// The desktop's Send state on the text box, through the actual app.js with drafts.js and status-toast.js's own cue (offline VM;
// inert Claude host, OpenCode Manager and provider): the routine Refine and Send notes reach the status line marked quiet (Status
// messages, no toast; status-toast.test.cjs shows the toast honouring it), errors and kept drafts never quiet; the box wears
// data-send-state="sending" from the press until the Send's acknowledgement (or a busy Manager's queued steer), then
// "delivered" until its timer, then nothing, and the draft's colour ring is never touched. On the code before it: no quiet mark
// and no data-send-state at all.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { pane } = require('./pane-fixture.cjs');
const read = name => fs.readFileSync(path.join(__dirname, '../static', name), 'utf8');
const toastSrc = read('status-toast.js'), draftsSrc = read('drafts.js');
const tick = async () => { for (let i = 0; i < 8; i++) await new Promise(r => setImmediate(r)); };

// The page's own modules in the VM: status-toast.js (its toast needs a DOM, so its auto-mount is skipped; its cue is real) and
// drafts.js, with every status write recorded as the toast's observer would read it.
function page(f) {
  const doc = f.ctx.document; f.ctx.document = { getElementById: () => null };
  vm.runInContext(toastSrc, f.ctx); f.ctx.document = doc;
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
