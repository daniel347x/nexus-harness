'use strict';
// A background Refine is bound at submit time to its origin and delivers there, whatever Dan does next (Manager-Session-305,
// [ap:SBOX9J]). The worked case: Ctrl+Alt+Shift+R (RA&S) on the main box of Manager-Session-305, a switch to its sub-session
// 305-a, ＋ for a new message and dictation there; the first draft must still be refined with 305's conversation and sent to
// 305, never to 305-a and never stopped with a red !. Runs the actual app.js (desktop) and m.js (phone) of this tree with
// drafts.js, inert provider and host transports. On the code before the origin fix the switch cancels or discards the
// background Refine (desktop: invalidateTarget aborts every job; phone: the selection check discards it), so these fail.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const __u13Reader = fs.readFileSync(path.join(__dirname, '../static/conversation-reader.js'), 'utf8');
const { pane, streamResponse, messageEvents } = require('./pane-fixture.cjs');
const read = name => fs.readFileSync(path.join(__dirname, '../static', name), 'utf8');

const ref = c => c.repeat(32);
const turn = () => new Promise(resolve => setImmediate(resolve));
async function until(fn, what) { for (let i = 0; i < 400; i++) { if (fn()) return; await turn(); } throw new Error('not reached: ' + what); }

// Two registered Claude host Managers: 305 and its sub-session 305-a.
function hostManager(letter, title) {
  const uuid = (letter.repeat(8) + '-' + letter.repeat(4) + '-4' + letter.repeat(3) + '-8' + letter.repeat(3) + '-' + letter.repeat(12));
  return {schemaVersion:1, backend:'claude', targetRef:ref(letter.toUpperCase()), storeRef:ref('S' + letter).slice(0, 32), sessionRef:ref('J' + letter).slice(0, 32),
    scopeRef:ref('M' + letter).slice(0, 32), leafRef:ref('L' + letter).slice(0, 32), fileEpoch:ref('E' + letter).slice(0, 32), uuid, leafUuid:null,
    source:'host', scope:'main', title, executionId:'cc-' + uuid, generation:1, role:'Manager', capabilities:{nativeInput:true, controls:true}};
}

// ---- Desktop: the actual app.js with drafts, Claude host Managers, the provider held until the test releases it.
function desktop() {
  const A = hostManager('a', 'Manager-Session-305'), B = hostManager('b', 'Manager-Session-305-a');
  const managers = [A, B], byRef = r => managers.find(m => m.targetRef === r);
  const f = pane();
  vm.runInContext(read('edit-records.js'), f.ctx);
  vm.runInContext(read('drafts.js'), f.ctx);
  f.box.style.setProperty = () => {};
  f.run = code => vm.runInContext(code, f.ctx);
  f.run("drafts = opcDrafts.create({prefix:'pane_drafts_v1', page:state.pageEpoch}); shownDraft = drafts.load($('transcript').value).id;");
  f.api.state.backend = 'claude'; f.api.state.claudeTarget = A;
  const gates = [], contexts = [], posts = [], receipts = new Map();
  const json = (data, status = 200) => ({ok: status < 400, status, text: async () => JSON.stringify(data), json: async () => data});
  const env = (t, body) => ({schemaVersion:1, backend:'claude', targetRef:t.targetRef, executionId:t.executionId, generation:t.generation, uuid:t.uuid, ...body});
  f.ctx.fetch = async (url, options) => {
    url = String(url);
    const q = new URLSearchParams(url.split('?')[1] || '');
    if (url.startsWith('/api/claude/context?')) {
      const t = byRef(q.get('targetRef')), text = '[USER]\nConversation of ' + t.title;
      contexts.push(t.title);
      return json({...t, status:'stored', targetRevision:Number(q.get('targetRevision')), contextIdentity:ref('C'), text, bytes:Buffer.byteLength(text),
        turns:1, users:1, readAt:10, historyMode:q.get('historyMode'), historyBoundaries:[{id:'m1', end:text.length}]});
    }
    if (url.startsWith('/api/claude/events?') || url.startsWith('/api/claude/target?')) {
      const t = byRef(q.get('targetRef'));
      return json({...t, contextIdentity:ref('C'), status:'complete', targetInfo:{...t, contextIdentity:ref('C')}});
    }
    if (url.startsWith('/api/claude/state?')) return json(env(byRef(q.get('targetRef')), {liveState:{state:'ready', owner:'live', pending_message_uuids:[]}}));
    if (url === '/api/claude/send') {
      const body = JSON.parse(options.body), t = byRef(body.targetRef);
      const receipt = {execution_id:t.executionId, generation:t.generation, message_uuid:body.messageUuid, original:body.original, submitted:body.submitted,
        durable:true, acknowledged:false, started:false, completed:false, status:'accepted'};
      posts.push({to:t.title, submitted:body.submitted, messageUuid:body.messageUuid}); receipts.set(body.messageUuid, receipt);
      return json(env(t, {receipt}));
    }
    if (url.startsWith('/api/claude/receipt?')) {
      const t = byRef(q.get('targetRef'));
      return json(env(t, {receipt:receipts.get(q.get('messageUuid')) || null}));
    }
    if (url.startsWith('https://')) {
      const user = JSON.stringify(JSON.parse(options.body).messages);
      return new Promise(resolve => gates.push({user, release: text => resolve(streamResponse(messageEvents({stop_reason:'end_turn', content:[{type:'text', text}]})))}));
    }
    throw new Error('unexpected offline request ' + url);
  };
  f.A = A; f.B = B; f.gates = gates; f.contexts = contexts; f.posts = posts; f.receipts = receipts;
  f.type = text => { f.box.value = text; f.api.draftChanged(); };
  f.id = () => f.run('drafts.activeId()');
  f.draft = id => f.run(`drafts.get('${id}')`);
  f.live = id => f.run(`drafts.live('${id}')`);
  // Dan picks 305-a in Programs: the sessions frame's target message, as handleTargetMessage applies it (revoke, then the
  // validated new authority through acceptClaudeTarget, which runs invalidateTarget).
  f.switchTo = async t => {
    f.run('revokeManagerAuthority()');
    await f.api.acceptClaudeTarget(t.targetRef, f.api.state.targetRevision, () => true);
  };
  f.provider = async n => until(() => gates.length >= n, 'provider call ' + n);
  return f;
}

test('desktop · worked case: RA&S on 305, switch to 305-a, ＋ and dictate; 305’s Refine finishes and is sent to 305', async () => {
  const f = desktop();
  f.type('Um, the first message for 305, refine and send it.');
  const first = f.id();
  const chain = f.run("refineAndSend('refine')");
  await f.provider(1);
  assert.match(f.gates[0].user, /Conversation of Manager-Session-305\b/, 'Refine reads its origin’s conversation');
  await f.switchTo(f.B);
  assert.equal(f.api.state.claudeTarget.title, 'Manager-Session-305-a', 'the selection moved to 305-a');
  f.run('switchDraft(null)'); f.type('A new message for 305-a, still dictating.');
  const second = f.id();
  assert.notEqual(second, first);
  f.gates[0].release('The first message for 305.');
  await chain;
  assert.deepEqual(f.posts.map(p => [p.to, p.submitted]), [['Manager-Session-305', 'The first message for 305.']],
    'sent once, to the Manager it began on, never to 305-a');
  assert.notEqual(f.draft(first)?.mark, 'failed', 'no red ! on the first draft');
  assert.equal(f.live(first)?.mark, 'sending', 'its chip shows it on its way');
  assert.equal(f.box.value, 'A new message for 305-a, still dictating.', 'the box and the new draft are untouched');
  assert.equal(f.api.state.claudeTarget.title, 'Manager-Session-305-a', 'the selection stays where Dan put it');
  // Its exact replay ACK clears the sent draft by id, though 305-a is selected now.
  f.receipts.get(f.posts[0].messageUuid).acknowledged = true;
  await f.api.pollClaudeManager();
  assert.equal(f.storage.has('pane_drafts_v1:' + first), false, 'the delivered draft is cleared, not left looking unsent');
  assert.equal(f.draft(second).text, 'A new message for 305-a, still dictating.');
});

test('desktop · a plain background Refine across a switch lands in its own draft with its origin’s context', async () => {
  const f = desktop();
  f.type('Raw words for 305.');
  const first = f.id();
  const refining = f.api.refine();
  await f.provider(1);
  await f.switchTo(f.B);
  f.run('switchDraft(null)'); f.type('Other words.');
  f.gates[0].release('Clean words for 305.');
  assert.equal(await refining, 'applied');
  assert.equal(f.draft(first).text, 'Clean words for 305.');
  assert.equal(f.draft(first).mark, 'refined');
  assert.equal(f.posts.length, 0, 'Refine alone sends nothing');
});

test('desktop · two scopes refine at once on two Managers; the second finishes first and each goes to its own origin', async () => {
  const f = desktop();
  f.type('Message one for 305.');
  const one = f.id();
  const chainOne = f.run("refineAndSend('refine')");
  await f.provider(1);
  await f.switchTo(f.B);
  f.run('switchDraft(null)'); f.type('Message two for 305-a.');
  const two = f.id();
  const chainTwo = f.run("refineAndSend('refine')");
  await f.provider(2);
  assert.match(f.gates[1].user, /Conversation of Manager-Session-305-a/);
  f.gates[1].release('Two, clean, for 305-a.');
  await chainTwo;
  f.gates[0].release('One, clean, for 305.');
  await chainOne;
  assert.deepEqual(f.posts.map(p => [p.to, p.submitted]),
    [['Manager-Session-305-a', 'Two, clean, for 305-a.'], ['Manager-Session-305', 'One, clean, for 305.']]);
  assert.notEqual(f.draft(one)?.mark, 'failed'); assert.notEqual(f.draft(two)?.mark, 'failed');
});

test('desktop · RA&S on 305 waits for a Send in flight on 305-a instead of stopping, then sends to 305', async () => {
  const f = desktop();
  f.type('Background message for 305.');
  const first = f.id();
  const chain = f.run("refineAndSend('refine')");
  await f.provider(1);
  await f.switchTo(f.B);
  f.run('switchDraft(null)'); f.type('Quick message for 305-a.');
  // 305-a's ordinary Send is held in its POST while 305's Refine finishes.
  const fetch = f.ctx.fetch; let hold;
  f.ctx.fetch = async (url, options) => { if (url === '/api/claude/send' && !hold) await new Promise(resolve => { hold = resolve; }); return fetch(url, options); };
  const manual = f.api.send();
  await until(() => hold, 'ordinary Send held');
  f.gates[0].release('Background message, clean.');
  await until(() => f.draft(first)?.note, 'RA&S notices the Send in flight');
  assert.notEqual(f.draft(first).mark, 'failed', 'it waits; no red !');
  hold(); await manual; await chain;
  assert.deepEqual(f.posts.map(p => [p.to, p.submitted]),
    [['Manager-Session-305-a', 'Quick message for 305-a.'], ['Manager-Session-305', 'Background message, clean.']]);
});

test('desktop · the session-start box’s Refine (↳ / ＋ New Manager) keeps its origin across a switch', async () => {
  const f = desktop();
  // The ↳ form's box, as index.html / sessions.html have it (the frame is the editor document in this fixture).
  const box = f.el('claude-new-sub-added'); box.value = 'Um, extra words for the new sub-session.';
  const refining = f.run("refineAdded('sub', 'refine')");
  await f.provider(1);
  assert.match(f.gates[0].user, /Conversation of Manager-Session-305\b/);
  await f.switchTo(f.B);
  f.gates[0].release('Extra words for the new sub-session.');
  assert.equal(await refining, 'applied');
  assert.equal(box.value, 'Extra words for the new sub-session.');
});

// ---- Phone: the actual m.js with drafts, the same two Managers, the provider held until the test releases it.
function memoryStorage() {
  const m = new Map();
  return { map: m, get length() { return m.size; }, key: i => [...m.keys()][i] ?? null,
    getItem: k => (m.has(k) ? m.get(k) : null), setItem: (k, v) => { m.set(k, String(v)); }, removeItem: k => { m.delete(k); } };
}
function phone() {
  const A = {...hostManager('a', 'Manager-Session-305'), lifecycle:'live'}, B = {...hostManager('b', 'Manager-Session-305-a'), lifecycle:'live'};
  const managers = [A, B], byRef = r => managers.find(m => m.targetRef === r);
  const elements = new Map(), ls = memoryStorage();
  ls.setItem('refine_anthropic_api_key', 'offline-not-a-key');
  const el = id => {
    if (!elements.has(id)) elements.set(id, { id, value: '', dataset: {}, style: { setProperty() {}, removeProperty() {} }, textContent: '',
      hidden: false, disabled: false, selectionStart: 0, selectionEnd: 0, scrollTop: 0, scrollHeight: 0, clientHeight: 0, childElementCount: 0,
      children: [], classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
      setAttribute(n, v) { this[n] = String(v); }, getAttribute(n) { return this[n] ?? null; }, removeAttribute(n) { delete this[n]; }, toggleAttribute(name, force) { const on = force === undefined ? this.getAttribute(name) == null : !!force; on ? this.setAttribute(name, '') : this.removeAttribute(name); return on; },
      setSelectionRange(a, b) { this.selectionStart = a; this.selectionEnd = b; }, querySelector() { return null; }, querySelectorAll() { return []; },
      replaceChildren() {}, append() {}, prepend() {}, remove() {}, insertBefore() {}, appendChild() {}, focus() {}, blur() {},
      addEventListener() {}, removeEventListener() {}, closest() { return null; }, scrollIntoView() {},
      getBoundingClientRect() { return { top: 0, bottom: 0, left: 0, right: 0, width: 0, height: 0 }; } });
    return elements.get(id);
  };
  const gates = [], posts = [], receipts = new Map();
  const json = (data, status = 200) => ({ ok: status < 400, status, text: async () => JSON.stringify(data) });
  const env = (t, body) => ({schemaVersion:1, backend:'claude', targetRef:t.targetRef, executionId:t.executionId, generation:t.generation, uuid:t.uuid, ...body});
  const ctx = { TextEncoder, TextDecoder, AbortController, DOMException, URLSearchParams, crypto: require('node:crypto').webcrypto,
    document: { getElementById: el, addEventListener() {}, removeEventListener() {}, hidden: false, querySelector: () => null,
      querySelectorAll: () => [], createElement: () => el('created-' + elements.size) },
    navigator: {}, window: { matchMedia: () => ({ matches: true, addEventListener() {} }), addEventListener() {} },
    localStorage: ls, setTimeout: () => 1, clearTimeout() {}, setInterval() { return 1; }, clearInterval() {},
    fetch: async (url, options) => {
      url = String(url);
      const q = new URLSearchParams(url.split('?')[1] || '');
      if (url.startsWith('/api/claude/context?')) {
        const t = byRef(q.get('targetRef')), text = '[USER]\nConversation of ' + t.title;
        return json({ ...t, leafRef:t.leafRef, fileEpoch:t.fileEpoch, contextIdentity:ref('C'), schemaVersion: 1, backend: 'claude', status: 'stored',
          targetRevision: Number(q.get('targetRevision')), historyMode: q.get('historyMode'), text, historyBoundaries: [], leafUuid: null });
      }
      if (url.startsWith('/api/claude/events?')) {
        const t = byRef(q.get('targetRef')), info = { ...t, contextIdentity:ref('C'), leafUuid: null, schemaVersion: 1, backend: 'claude' };
        return json({ ...info, status: 'complete', events: [], targetInfo: info });
      }
      if (url.startsWith('/api/claude/state?')) {
        const t = byRef(q.get('targetRef'));
        return json(env(t, {source:'host', role:'Manager', lifecycle:'live', capabilities:t.capabilities, liveState:{state:'ready', pending_message_uuids:[]}}));
      }
      if (url === '/api/claude/send') {
        const body = JSON.parse(options.body), t = byRef(body.targetRef);
        const receipt = {execution_id:t.executionId, generation:t.generation, message_uuid:body.messageUuid, original:body.original, submitted:body.submitted,
          durable:true, acknowledged:false, started:false, completed:false, status:'accepted'};
        posts.push({to:t.title, submitted:body.submitted, messageUuid:body.messageUuid}); receipts.set(body.messageUuid, receipt);
        return json(env(t, {receipt}));
      }
      if (url.startsWith('/api/claude/receipt?')) return json(env(byRef(q.get('targetRef')), {receipt:receipts.get(q.get('messageUuid')) || null}));
      if (url.startsWith('https://')) {
        const user = JSON.stringify(JSON.parse(options.body).messages);
        return new Promise(resolve => gates.push({user, release: text => resolve(streamResponse(messageEvents({ stop_reason: 'end_turn', content: [{ type: 'text', text }] })))}));
      }
      return json({schemaVersion:1, backend:'claude', events:[], sessions:[]});
    } };
  vm.createContext(ctx);
  vm.runInContext(__u13Reader+'\n'+read('edit-records.js') + '\n' + read('drafts.js') + '\n' + read('refine-defaults.js') + '\n' + read('refine-core.js') + '\n' +
    read('refine-settings.js') + '\n' + read('m.js').replace(/phoneManager\.start\(\);\s*$/, '') + '\nthis.phone=phoneManager;', ctx);
  const p = ctx.phone, drafts = p.drafts();
  drafts.load('');
  p.state.managers = managers.map(m => ({...m}));
  p.state.target = {...A, backend:'claude', scope:'main'}; p.state.selected = A.executionId;
  const box = el('m-draft');
  const f = { ctx, p, el, drafts, box, A, B, gates, posts, receipts,
    // Dictation lands in the box as input does (changedDraft): the active draft's text and its revision.
    type: text => { box.value = text; drafts.setText(drafts.activeId(), text); },
    id: () => drafts.activeId(),
    // A chip tap on 305-a: selectManager's own state change before its reads (they run against the inert host).
    select: t => { void p.selectManager(t.executionId).catch(() => {}); },
    provider: n => until(() => gates.length >= n, 'provider call ' + n) };
  return f;
}

test('phone · worked case: RA&S on 305, tap 305-a, ＋ and dictate; 305’s Refine finishes and is sent to 305', async () => {
  const f = phone();
  f.type('Um, the first message for 305.');
  const first = f.id();
  const chain = f.p.refineSend('refine');
  await f.provider(1);
  assert.match(f.gates[0].user, /Conversation of Manager-Session-305\b/);
  f.select(f.B);
  assert.equal(f.p.state.selected, f.B.executionId, 'the selection moved to 305-a');
  f.p.switchDraft(null); f.type('A new message for 305-a.');
  f.gates[0].release('The first message for 305.');
  await chain;
  assert.deepEqual(f.posts.map(p => [p.to, p.submitted]), [['Manager-Session-305', 'The first message for 305.']]);
  assert.notEqual(f.drafts.get(first)?.mark, 'failed', 'no red ! on the first draft');
  assert.equal(f.box.value, 'A new message for 305-a.');
  assert.equal(f.p.state.selected, f.B.executionId, 'the selection stays on 305-a');
  f.receipts.get(f.posts[0].messageUuid).acknowledged = true;
  await f.p.pollReceipts();
  assert.equal(f.drafts.live(first)?.mark, 'sent', 'the delivered draft is cleared by id (its key gone, ✓ a moment), though 305-a is selected');
  assert.equal([...f.ctx.localStorage.map.keys()].some(k => k.endsWith(':' + first)), false);
});

test('phone · a plain background Refine across a Manager switch lands in its own draft', async () => {
  const f = phone();
  f.type('Raw words for 305.');
  const first = f.id();
  const refining = f.p.refine();
  await f.provider(1);
  f.select(f.B);
  f.p.switchDraft(null); f.type('Other words.');
  f.gates[0].release('Clean words for 305.');
  assert.equal(await refining, 'applied');
  assert.equal(f.drafts.get(first).text, 'Clean words for 305.');
  assert.equal(f.drafts.get(first).mark, 'refined');
});

test('phone · two Managers refine at once, the second finishes first; each RA&S reaches its own origin', async () => {
  const f = phone();
  f.type('Message one for 305.');
  const chainOne = f.p.refineSend('refine');
  await f.provider(1);
  f.select(f.B);
  f.p.switchDraft(null); f.type('Message two for 305-a.');
  const chainTwo = f.p.refineSend('refine');
  await f.provider(2);
  assert.match(f.gates[1].user, /Conversation of Manager-Session-305-a/);
  f.gates[1].release('Two, clean.');
  await chainTwo;
  f.gates[0].release('One, clean.');
  await chainOne;
  assert.deepEqual(f.posts.map(p => [p.to, p.submitted]), [['Manager-Session-305-a', 'Two, clean.'], ['Manager-Session-305', 'One, clean.']]);
});
