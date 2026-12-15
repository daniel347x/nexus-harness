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
const __u29Model = (fs.existsSync(path.join(__dirname, '../static/conversation.js')) ? fs.readFileSync(path.join(__dirname, '../static/conversation.js'), 'utf8') : '');
const __u23Selection = (fs.existsSync(path.join(__dirname, '../static/conversation-selection.js')) ? fs.readFileSync(path.join(__dirname, '../static/conversation-selection.js'), 'utf8') : '');
const { pane } = require('./pane-fixture.cjs');
const read = name => fs.readFileSync(path.join(__dirname, '../static', name), 'utf8');
// The shared context service's real bytes, loaded right after the resolver when the asset exists and nothing before it.
const CONTEXT_SERVICE = (() => { const file = path.join(__dirname, '../static/context-service.js'); return fs.existsSync(file) ? fs.readFileSync(file, 'utf8') : ''; })();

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
    if (url === '/api/note-writer' || url.startsWith('https://')) {
      const sent = JSON.parse(options.body);
      const user = sent.messages ? JSON.stringify(sent.messages) : String(sent.user ?? '');
      return new Promise(resolve => gates.push({user, release: text => resolve(json({schemaVersion:1, text}))}));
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

// ---- Phone: the actual m.js on the one shared composer and its real view, the same two Managers, the
// provider held until the test releases it. Words live on core pills only; the box is the view of the
// shown pill. There is no phone drafts store, journal or second words owner.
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
  const gates = [], posts = [], receipts = new Map(), timers = new Map();
  let timerId = 0;
  const json = (data, status = 200) => ({ ok: status < 400, status, text: async () => JSON.stringify(data) });
  const env = (t, body) => ({schemaVersion:1, backend:'claude', targetRef:t.targetRef, executionId:t.executionId, generation:t.generation, uuid:t.uuid, ...body});
  const ctx = { TextEncoder, TextDecoder, AbortController, DOMException, URLSearchParams, crypto: require('node:crypto').webcrypto,
    document: { getElementById: el, addEventListener() {}, removeEventListener() {}, hidden: false, querySelector: () => null,
      querySelectorAll: () => [], createElement: () => el('created-' + elements.size) },
    navigator: {}, window: { matchMedia: () => ({ matches: true, addEventListener() {} }), addEventListener() {} },
    localStorage: ls,
    // The delivery adapter's exact-ACK wait is the fixture clock: the test observes the real POST, releases the
    // existing receipt at its existing ACK step, then fires that one wait. No test sleeps and no timer fires itself.
    setTimeout: (fn, ms) => { const id = ++timerId; timers.set(id, { fn, ms }); return id; },
    clearTimeout: id => timers.delete(id), setInterval: () => 1, clearInterval() {},
    fetch: async (url, options) => {
      url = String(url);
      const q = new URLSearchParams(url.split('?')[1] || '');
      if (url.startsWith('/api/claude/context?')) {
        const t = byRef(q.get('targetRef')), text = '[USER]\nConversation of ' + t.title;
        return json({ ...t, leafRef:t.leafRef, fileEpoch:t.fileEpoch, contextIdentity:ref('C'), schemaVersion: 1, backend: 'claude', status: 'stored',
          targetRevision: Number(q.get('targetRevision')), historyMode: q.get('historyMode'), text, bytes: new TextEncoder().encode(text).length,
          historyBoundaries: [], leafUuid: null });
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
      if (url === '/api/note-writer' || url.startsWith('https://')) {
        const sent = JSON.parse(options.body);
        const user = sent.messages ? JSON.stringify(sent.messages) : String(sent.user ?? '');
        return new Promise((resolve, reject) => {
          gates.push({user, release: text => resolve(json({schemaVersion:1, text}))});
          // The real provider transport aborts with Cancel; the inert model rejects the one held call and posts nothing.
          const abort = () => reject(Object.assign(new DOMException('Aborted', 'AbortError')));
          if (options.signal?.aborted) abort(); else options.signal?.addEventListener('abort', abort, { once: true });
        });
      }
      return json({schemaVersion:1, backend:'claude', events:[], sessions:[]});
    } };
  vm.createContext(ctx);
  vm.runInContext(__u29Model+'\n'+__u13Reader+'\n'+read('edit-records.js') + '\n' + read('drafts.js') + '\n' + read('refine-defaults.js') + '\n' + read('refine-core.js') + '\n' +
    read('refine-settings.js') + '\n' + read('dictation-flow.js') + (CONTEXT_SERVICE ? '\n' + CONTEXT_SERVICE : '') + '\n' + __u23Selection + '\n' + read('structure-pass.js') + '\n' + read('dictation.js') + '\n' + read('composer-core.js') + '\n' + read('composer.js') + '\n' + read('composer-view.js') + '\n' + read('phone-composer.js') + '\n' + read('composer-delivery.js') + '\n' + read('m.js').replace(/phoneManager\.start\(\);\s*$/, '') + '\nthis.phone=phoneManager;', ctx);
  // The real shared composer and its real phone view: the box is a view of the shown pill, never a second words store.
  const composer = ctx.opcComposer.get();
  ctx.opcComposerView.mount({composer, box:'main', textarea:el('m-draft'), document:ctx.document});
  const p = ctx.phone;
  p.state.managers = managers.map(m => ({...m}));
  p.state.target = {...A, backend:'claude', scope:'main'}; p.state.selected = A.executionId;
  const box = el('m-draft');
  const f = { ctx, p, composer, el, box, A, B, gates, posts, receipts, timers,
    // Words enter only through the core's ordinary type event; the real view paints the box.
    type: text => composer.type(composer.state().shown.main, text),
    id: () => composer.state().shown.main,
    pill: id => composer.state().pills[id],
    saved: id => { const raw = ls.getItem('pane_composer_v1'); const saved = raw ? JSON.parse(raw).snapshot : null; return (saved?.pills || []).find(row => row.id === id); },
    // A chip tap on 305-a, at the composer's own boundary: the global selection and target move with a new revision,
    // exactly the handoff selectManager publishes (the selection UI itself is exercised by the phone-selection tests).
    select: t => { p.state.selected = t.executionId; p.state.target = {...t, backend:'claude', scope:'main'}; p.state.selectionRevision = (p.state.selectionRevision || 0) + 1; },
    provider: n => until(() => gates.length >= n, 'provider call ' + n),
    until: (fn, what) => until(fn, what),
    fireTimers: () => { const rows = [...timers.values()]; timers.clear(); for (const row of rows) row.fn(); },
    // Observe the real POST first, then release the existing receipt at its existing ACK step and fire its one wait.
    releaseReceipt: async n => {
      await until(() => posts.length >= n, 'accepted POST ' + n);
      const uuid = posts[n - 1].messageUuid;
      receipts.get(uuid).acknowledged = true;
      const stillSending = () => Object.values(composer.state().pills).some(p => p.sendId === uuid && p.phase === 'sending');
      await until(() => [...timers.values()].some(t => t.ms === 2000) || !stillSending(), 'the receipt wait');
      f.fireTimers();
    },
    failReceipt: async n => {
      await until(() => posts.length >= n, 'accepted POST ' + n);
      const uuid = posts[n - 1].messageUuid;
      receipts.get(uuid).uncertain = true;
      const stillSending = () => Object.values(composer.state().pills).some(p => p.sendId === uuid && p.phase === 'sending');
      await until(() => [...timers.values()].some(t => t.ms === 2000) || !stillSending(), 'the receipt wait');
      f.fireTimers();
    } };
  return f;
}

test('phone · worked case: RA&S on 305, tap 305-a, ＋ and dictate; 305’s Refine finishes and is sent to 305', async () => {
  const f = phone();
  f.type('Um, the first message for 305.');
  const first = f.id();
  const chain = f.p.refineSend('refine');
  await f.provider(1);
  assert.match(f.gates[0].user, /Conversation of Manager-Session-305\b/, 'Refine reads its origin’s conversation');
  f.select(f.B);
  assert.equal(f.p.state.selected, f.B.executionId, 'the selection moved to 305-a');
  // The accepted Send already advanced the box to a fresh pill; typing lands there, on 305-a.
  const second = f.id();
  assert.notEqual(second, first);
  f.type('A new message for 305-a.');
  f.gates[0].release('The first message for 305.');
  await f.until(() => f.posts.length === 1, 'the accepted POST');
  assert.deepEqual([f.posts[0].to, f.posts[0].submitted], ['Manager-Session-305', 'The first message for 305.'],
    'sent once, to the Manager it began on, never to 305-a');
  assert.equal(f.pill(first)?.phase, 'sending', 'its pill is on its way; no red !');
  assert.equal(f.pill(first).sendId, f.posts[0].messageUuid, 'the retained id is its message id');
  assert.equal(f.pill(first).to.title, 'Manager-Session-305', 'the captured destination is 305');
  await f.releaseReceipt(1);
  await chain;
  assert.equal(f.posts.length, 1);
  assert.equal(f.pill(first), undefined, 'the acknowledged pill is removed');
  assert.equal(f.saved(first), undefined, 'the one snapshot no longer carries it');
  const sent = f.composer.state().recent[0];
  assert.equal(sent.id, first); assert.equal(sent.sendId, f.posts[0].messageUuid);
  assert.equal(sent.to.title, 'Manager-Session-305'); assert.equal(sent.box, 'main');
  assert.equal(f.pill(second).text, 'A new message for 305-a.');
  assert.equal(f.box.value, 'A new message for 305-a.', 'the box and the new pill are untouched');
  assert.equal(f.p.state.selected, f.B.executionId, 'the selection stays where Dan put it');
});

test('phone · a plain background Refine lands in its own pill with its captured context; a Manager switch does not redirect it', async () => {
  const f = phone();
  f.type('Raw words for 305.');
  const first = f.id();
  f.p.refine();
  await f.provider(1);
  assert.match(f.gates[0].user, /Conversation of Manager-Session-305\b/, 'Refine reads its origin’s conversation');
  f.select(f.B);
  assert.equal(f.p.state.selected, f.B.executionId, 'the selection moved to 305-a');
  f.composer.plus('main');
  const second = f.id();
  assert.notEqual(second, first);
  f.type('Other words.');
  f.gates[0].release('Clean words for 305.');
  await f.composer.settled();
  const p = f.pill(first);
  assert.equal(p.text, 'Clean words for 305.', 'the answer lands on the pill the Refine began on');
  assert.equal(p.undo, 'Raw words for 305.', 'the core Undo holds that pill’s pre-apply words');
  assert.equal(f.pill(second).text, 'Other words.', 'the newer pill keeps its own words');
  assert.equal(f.box.value, 'Other words.');
  assert.equal(f.posts.length, 0, 'Refine alone sends nothing');
});

test('phone · two Managers refine at once; the second finishes first, the one page Send slot waits, and each RA&S reaches its own origin', async () => {
  const f = phone();
  f.type('Message one for 305.');
  const one = f.id();
  const chainOne = f.p.refineSend('refine');
  await f.provider(1);
  f.select(f.B);
  f.type('Message two for 305-a.');
  const two = f.id();
  const chainTwo = f.p.refineSend('refine');
  await f.provider(2);
  assert.match(f.gates[1].user, /Conversation of Manager-Session-305-a/);
  f.gates[1].release('Two, clean.');
  await f.until(() => f.posts.length === 1, '305-a’s accepted POST');
  assert.deepEqual([f.posts[0].to, f.posts[0].submitted], ['Manager-Session-305-a', 'Two, clean.']);
  // 305’s Refine finishes behind 305-a’s Send, but its own Send waits for the one page slot.
  f.gates[0].release('One, clean.');
  await f.until(() => f.pill(one)?.undo === 'Message one for 305.', '305’s Refine applied');
  assert.equal(f.pill(one).phase, 'waiting');
  assert.equal(f.pill(one).work[0]?.kind, 'send');
  assert.equal(f.pill(one).work[0]?.stage, 'queued');
  assert.equal(f.posts.length, 1, 'no second POST while the page Send slot is held');
  await f.releaseReceipt(1);
  await chainTwo;
  await f.until(() => f.posts.length === 2, '305’s accepted POST');
  assert.deepEqual([f.posts[1].to, f.posts[1].submitted], ['Manager-Session-305', 'One, clean.']);
  await f.releaseReceipt(2);
  await chainOne;
  assert.deepEqual(f.posts.map(p => [p.to, p.submitted]),
    [['Manager-Session-305-a', 'Two, clean.'], ['Manager-Session-305', 'One, clean.']]);
});

// Same-draft editing while Refine runs (Manager-Session-335). The browser fixture checks native textarea behavior;
// this VM matrix schedules the provider, context reads, storage and both adapters independently.
const RAW = 'This is the first long paragraph that Dan asked to refine while he keeps dictating the next section of his message.';
const CLEAN = 'The first paragraph, refined.';
function editedFixture(kind) {
  const f = kind === 'desktop' ? desktop() : phone(), listeners = new Map();
  f.store = kind === 'desktop' ? f.run('drafts') : f.drafts;
  f.state = kind === 'desktop' ? f.api.state : f.p.state;
  f.start = () => kind === 'desktop' ? f.api.refine() : f.p.refine();
  f.chain = () => kind === 'desktop' ? f.run("refineAndSend('refine')") : f.p.refineSend('refine');
  f.switch = id => kind === 'desktop' ? f.run(`switchDraft(${id === null ? 'null' : JSON.stringify(id)})`) : f.p.switchDraft(id);
  f.box.selectionDirection = 'none'; f.box.scrollTop = 0; f.box.scrollLeft = 0; f.rangeWrites = 0; f.focuses = 0;
  f.box.addEventListener = (name, fn) => { if (!listeners.has(name)) listeners.set(name, new Set()); listeners.get(name).add(fn); };
  f.box.removeEventListener = (name, fn) => listeners.get(name)?.delete(fn);
  f.fire = name => { for (const fn of [...(listeners.get(name) || [])]) fn(); };
  f.box.addEventListener('compositionstart', () => { f.state.draftComposing = true; });
  f.box.addEventListener('compositionend', () => { f.state.draftComposing = false; });
  f.box.setSelectionRange = function (a, b, direction = 'none') { this.selectionStart = a; this.selectionEnd = b; this.selectionDirection = direction; };
  f.box.focus = () => { f.focuses++; f.ctx.document.activeElement = f.box; };
  f.box.setRangeText = function (text, start, end, mode) {
    assert.equal(mode, 'preserve');
    const a = this.selectionStart, b = this.selectionEnd, delta = text.length - (end - start);
    this.value = this.value.slice(0, start) + text + this.value.slice(end);
    // The HTML native preserve rule: an inside selection start goes to start, its end to the replacement end.
    this.setSelectionRange(a > end ? a + delta : a > start ? start : a, b > end ? b + delta : b > start ? start + text.length : b);
    this.scrollTop = 0; this.scrollLeft = 0; f.rangeWrites++;
  };
  f.pinMode = 'match';
  const fetch = f.ctx.fetch;
  f.ctx.fetch = async (url, options) => {
    if (String(url).startsWith('/api/claude/events?')) {
      if (f.holdPin) await f.holdPin();
      if (f.pinMode === 'outage') return {ok:false, status:502, text:async () => '{"error":"offline pin outage"}', json:async () => ({error:'offline pin outage'})};
      if (f.pinMode === 'changed') {
        const info = {...f.A, contextIdentity:ref('D')}, data = {...info, status:'complete', targetInfo:info};
        return {ok:true, status:200, text:async () => JSON.stringify(data), json:async () => data};
      }
    }
    return fetch(url, options);
  };
  return f;
}

for (const kind of ['desktop']) {
  test(kind + ' · plain whole-draft Refine lands beside later dictation, saves the exact pre-apply text for Undo and sends nothing', async () => {
    const f = editedFixture(kind);
    f.type(RAW); const id = f.id(), pending = f.start();
    await f.provider(1);
    const before = RAW + '\n\n---\n\nWords dictated while the first paragraph was being refined.';
    f.type(before); f.box.focus(); f.box.setSelectionRange(before.length, before.length);
    f.box.scrollTop = 137; f.box.scrollLeft = 9; f.focuses = 0;
    f.gates[0].release(CLEAN);
    assert.equal(await pending, 'applied');
    const next = CLEAN + before.slice(RAW.length), d = f.store.get(id);
    assert.equal(f.box.value, next); assert.equal(d.text, next); assert.equal(d.mark, 'refined');
    assert.equal(d.alt.kind, 'original'); assert.equal(d.alt.text, before);
    assert.equal(f.box.selectionStart, next.length); assert.equal(f.box.selectionEnd, next.length);
    assert.equal(f.box.scrollTop, 137); assert.equal(f.box.scrollLeft, 9); assert.equal(f.focuses, 0);
    assert.equal(f.rangeWrites, 1); assert.equal(f.posts.length, 0);
    assert.match(f.el(kind === 'desktop' ? 'status' : 'm-status').textContent, /later edits were kept/);
    assert.equal(f.store.swapAlt(id).text, before, 'Undo includes every later word, not just the submitted snapshot');
  });

  for (const where of ['before', 'after', 'inside', 'selection after', 'selection crossing', 'selection inside']) {
    test(kind + ' · edited selection maps the current ' + where + ' caret or selection and keeps a newer focus', async () => {
      const f = editedFixture(kind), prefix = 'Earlier draft.\n\n', tail = '\n\nLater draft.';
      f.type(prefix + RAW + tail); f.box.setSelectionRange(prefix.length, prefix.length + RAW.length);
      const id = f.id(), landed = [];
      if (kind === 'desktop') { f.ctx.landed = landed; f.run('structure = {landed: id => landed.push(id)}'); }
      const pending = f.start(); await f.provider(1);
      const before = 'Edited ' + prefix + RAW + tail + ' More dictation.', at = before.indexOf(RAW), end = at + RAW.length;
      f.type(before);
      const positions = {before:[2,2], after:[end+3,end+3], inside:[at+20,at+20],
        'selection after':[end+1,before.length], 'selection crossing':[2,end+4], 'selection inside':[at+3,at+30]};
      const [a,b] = positions[where], map = p => p <= at ? p : p >= end ? p + CLEAN.length - RAW.length : at + CLEAN.length;
      f.box.setSelectionRange(a,b,'backward'); f.box.scrollTop = 91; f.box.scrollLeft = 5;
      const newer = {}; f.ctx.document.activeElement = newer; f.focuses = 0;
      f.gates[0].release(CLEAN);
      assert.equal(await pending, 'applied');
      assert.equal(f.box.value, before.slice(0,at) + CLEAN + before.slice(end));
      assert.deepEqual([f.box.selectionStart,f.box.selectionEnd,f.box.selectionDirection], [map(a),map(b),'backward']);
      assert.equal(f.box.scrollTop, 91); assert.equal(f.box.scrollLeft, 5);
      assert.equal(f.ctx.document.activeElement, newer); assert.equal(f.focuses, 0);
      assert.equal(f.store.get(id).alt.text, before);
      if (kind === 'desktop') assert.deepEqual(landed, [id], 'an applied region still schedules its structure pass');
    });
  }

  for (const reason of ['missing', 'repeated', 'short characters', 'short words', 'overlapping']) {
    test(kind + ' · ' + reason + ' passage keeps today’s parked result and all current words', async () => {
      const f = editedFixture(kind);
      const orig = reason === 'short characters' ? 'one two three four five six seven eight nine ten eleven twelve' :
        reason === 'short words' ? 'extraordinarily '.repeat(7) :
        reason === 'overlapping' ? 'the ordinary passage '.repeat(12) : RAW;
      f.type(orig); const id = f.id(), pending = f.start(); await f.provider(1);
      const before = reason === 'missing' ? orig.replace('first','altered') + ' Added.' :
        reason === 'repeated' ? orig + '\n\n' + orig :
        reason === 'overlapping' ? orig + 'the ordinary passage ' : orig + '\n\nMore.';
      f.type(before); f.box.setSelectionRange(before.length,before.length);
      f.gates[0].release(CLEAN);
      assert.equal(await pending, 'discarded');
      assert.equal(f.box.value, before); assert.equal(f.store.get(id).text, before);
      assert.equal(f.store.get(id).alt.kind, 'refined'); assert.equal(f.store.get(id).alt.text, CLEAN);
      assert.equal(f.rangeWrites, 0); assert.equal(f.posts.length, 0);
    });
  }

  test(kind + ' · an edited RA&S still parks a unique long passage and sends nothing', async () => {
    const f = editedFixture(kind); f.type(RAW); const id = f.id(), pending = f.chain();
    await f.provider(1); const before = RAW + '\n\nNew words.'; f.type(before);
    f.gates[0].release(CLEAN); await pending;
    assert.equal(f.box.value, before); assert.equal(f.store.get(id).alt.kind, 'refined');
    assert.equal(f.store.get(id).alt.text, CLEAN); assert.equal(f.posts.length, 0); assert.equal(f.rangeWrites, 0);
  });

  for (const pinMode of ['changed', 'outage']) {
    test(kind + ' · a unique long match with a ' + pinMode + ' final pin check still parks', async () => {
      const f = editedFixture(kind); f.type(RAW); const id = f.id(), pending = f.start(); await f.provider(1);
      const before = RAW + '\n\nNew words.'; f.type(before); f.pinMode = pinMode;
      f.gates[0].release(CLEAN);
      assert.equal(await pending, 'discarded');
      assert.equal(f.store.get(id).text, before); assert.equal(f.box.value, before);
      assert.equal(f.store.get(id).alt.kind, 'refined'); assert.equal(f.rangeWrites, 0);
    });
  }

  test(kind + ' · a changed Manager generation still parks an edited result', async () => {
    const f = editedFixture(kind); f.type(RAW); const id = f.id(), pending = f.start(); await f.provider(1);
    const before = RAW + '\n\nNew words.'; f.type(before); f.A.generation++;
    f.gates[0].release(CLEAN);
    assert.equal(await pending, 'discarded'); assert.equal(f.store.get(id).text, before);
    assert.equal(f.store.get(id).alt.kind, 'refined'); assert.equal(f.posts.length, 0);
  });

  test(kind + ' · an edited draft off screen receives the same exact-span replacement and Undo tuple', async () => {
    const f = editedFixture(kind); f.type(RAW); const id = f.id(), pending = f.start(); await f.provider(1);
    const before = RAW + '\n\nLater words on the first draft.'; f.type(before);
    f.switch(null); f.type('Unrelated draft on screen.'); const active = f.id();
    f.gates[0].release(CLEAN);
    assert.equal(await pending, 'applied');
    assert.equal(f.store.get(id).text, CLEAN + before.slice(RAW.length));
    assert.equal(f.store.get(id).alt.text, before); assert.equal(f.store.get(id).mark, 'refined');
    assert.equal(f.box.value, 'Unrelated draft on screen.'); assert.equal(f.id(), active); assert.equal(f.rangeWrites, 0);
  });

  test(kind + ' · words pasted while the final pin read is in flight are included in the synchronous apply and Undo', async () => {
    const f = editedFixture(kind); f.type(RAW); const id = f.id(), pending = f.start(); await f.provider(1);
    let release; f.holdPin = () => new Promise(resolve => { release = resolve; });
    f.gates[0].release(CLEAN); await until(() => release, 'held final pin read');
    const before = RAW + '\n\nWispr pasted these words during revalidation.'; f.type(before); f.box.setSelectionRange(before.length,before.length);
    release(); f.holdPin = null;
    assert.equal(await pending, 'applied'); assert.equal(f.box.value, CLEAN + before.slice(RAW.length));
    assert.equal(f.store.get(id).alt.text, before); assert.equal(f.box.selectionStart, f.box.value.length);
  });

  test(kind + ' · dictation during the initial context read does not stop a plain Refine of the frozen passage', async () => {
    const f = editedFixture(kind), fetch = f.ctx.fetch;
    let release;
    f.ctx.fetch = async (url,options) => {
      if (String(url).startsWith('/api/claude/context?')) await new Promise(resolve => { release = resolve; });
      return fetch(url,options);
    };
    f.type(RAW); const id = f.id(), pending = f.start();
    await until(() => release, 'initial context read');
    const before = RAW + '\n\nWords added while reading context.'; f.type(before); release();
    await f.provider(1); assert.ok(f.gates[0].user.includes(RAW), 'the submitted passage did not change');
    f.gates[0].release(CLEAN);
    assert.equal(await pending, 'applied'); assert.equal(f.store.get(id).text, CLEAN + before.slice(RAW.length));
    assert.equal(f.store.get(id).alt.text, before);
  });

  test(kind + ' · a match added again during the final pin read is checked anew and parks', async () => {
    const f = editedFixture(kind); f.type(RAW); const id = f.id(), pending = f.start(); await f.provider(1);
    f.type(RAW + '\n\nNew words.');
    let release; f.holdPin = () => new Promise(resolve => { release = resolve; });
    f.gates[0].release(CLEAN); await until(() => release, 'held final pin read');
    const before = RAW + '\n\nNew words.\n\n' + RAW; f.type(before);
    release(); f.holdPin = null;
    assert.equal(await pending, 'discarded'); assert.equal(f.box.value, before);
    assert.equal(f.store.get(id).alt.kind, 'refined'); assert.equal(f.rangeWrites, 0);
  });

  test(kind + ' · composition beginning during revalidation waits too, and a stale pin after its end still parks', async () => {
    const f = editedFixture(kind); f.type(RAW); const id = f.id(), pending = f.start(); await f.provider(1);
    f.type(RAW + '\n\nNew words.');
    let release; f.holdPin = () => new Promise(resolve => { release = resolve; });
    f.gates[0].release(CLEAN); await until(() => release, 'held final pin read');
    f.fire('compositionstart'); release(); f.holdPin = null;
    for (let i = 0; i < 8; i++) await turn();
    assert.equal(f.rangeWrites, 0); assert.equal(f.store.get(id).mark, 'refining');
    const before = RAW + '\n\nNew words, committed.'; f.type(before); f.pinMode = 'changed'; f.fire('compositionend');
    assert.equal(await pending, 'discarded'); assert.equal(f.box.value, before);
    assert.equal(f.store.get(id).alt.kind, 'refined'); assert.equal(f.rangeWrites, 0);
  });

  for (const length of [79,80]) test(kind + ' · the 12-word match threshold is inclusive at 80 characters, not 79', async () => {
    const f = editedFixture(kind), words = Array(12).fill('word').join(' '), orig = words + 'x'.repeat(length-words.length);
    assert.equal(orig.length,length); assert.equal(orig.split(/\s+/).length,12);
    f.type(orig); const id = f.id(), pending = f.start(); await f.provider(1);
    const before = orig + '\n\nAdded words.'; f.type(before); f.gates[0].release(CLEAN);
    assert.equal(await pending, length === 80 ? 'applied' : 'discarded');
    assert.equal(f.store.get(id).text, length === 80 ? CLEAN + before.slice(orig.length) : before);
    assert.equal(f.store.get(id).alt.kind, length === 80 ? 'original' : 'refined');
  });

  test(kind + ' · active composition defers apply until its end, then includes the committed words', async () => {
    const f = editedFixture(kind); f.type(RAW); const id = f.id(), pending = f.start(); await f.provider(1);
    f.fire('compositionstart'); f.type(RAW + '\n\nComposing');
    f.gates[0].release(CLEAN); for (let i = 0; i < 8; i++) await turn();
    assert.equal(f.rangeWrites, 0); assert.equal(f.store.get(id).mark, 'refining');
    const before = RAW + '\n\nComposing words committed.'; f.type(before); f.box.setSelectionRange(before.length,before.length);
    f.fire('compositionend');
    assert.equal(await pending, 'applied'); assert.equal(f.box.value, CLEAN + before.slice(RAW.length));
    assert.equal(f.store.get(id).alt.text, before); assert.equal(f.box.selectionStart, f.box.value.length);
  });

  test(kind + ' · Cancel during composition wait finishes without touching the composing words', async () => {
    const f = editedFixture(kind); f.type(RAW); const pending = f.start(); await f.provider(1);
    const before = RAW + '\n\nUncommitted words.'; f.fire('compositionstart'); f.type(before);
    f.gates[0].release(CLEAN); for (let i = 0; i < 8; i++) await turn();
    f.state.refineAbort.abort();
    assert.equal(await pending, 'cancelled'); assert.equal(f.box.value, before); assert.equal(f.rangeWrites, 0);
    f.fire('compositionend'); await turn(); assert.equal(f.box.value, before);
  });
}

// The accepted phone core owns one pill and one visible box. Unlike the desktop's drafts store, it applies a
// result only while that pill's text is exactly what the job started with: changed words drop the answer and
// stay. These checks replace the shared drafts loop's phone half, its parked copies and its exact-span map.
function phoneEdited() {
  const f = phone();
  f.box.selectionDirection = 'none'; f.box.scrollTop = 0; f.box.scrollLeft = 0; f.focuses = 0;
  f.box.setSelectionRange = function (a, b, direction = 'none') { this.selectionStart = a; this.selectionEnd = b; this.selectionDirection = direction; };
  f.box.focus = () => { f.focuses++; f.ctx.document.activeElement = f.box; };
  f.pinMode = 'match';
  const fetch = f.ctx.fetch;
  f.ctx.fetch = async (url, options) => {
    if (String(url).startsWith('/api/claude/events?')) {
      if (f.holdPin) await f.holdPin();
      if (f.pinMode === 'outage') return { ok: false, status: 502, text: async () => '{"error":"offline pin outage"}', json: async () => ({ error: 'offline pin outage' }) };
      if (f.pinMode === 'changed') {
        const info = { ...f.A, contextIdentity: ref('D') }, data = { ...info, status: 'complete', targetInfo: info };
        return { ok: true, status: 200, text: async () => JSON.stringify(data), json: async () => data };
      }
    }
    return fetch(url, options);
  };
  return f;
}

test('phone · an unchanged whole-draft Refine lands on its pill, keeps the exact pre-apply words as Undo and sends nothing', async () => {
  const f = phone();
  f.type(RAW);
  const id = f.id();
  f.p.refine();
  await f.provider(1);
  assert.match(f.gates[0].user, /Conversation of Manager-Session-305\b/, 'Refine reads its captured Manager’s conversation');
  f.box.focus(); f.box.setSelectionRange(RAW.length, RAW.length); f.box.scrollTop = 137; f.box.scrollLeft = 9; f.focuses = 0;
  f.gates[0].release(CLEAN);
  await f.composer.settled();
  const p = f.pill(id), saved = f.saved(id);
  assert.equal(p.text, CLEAN, 'the answer lands on the one pill');
  assert.equal(p.undo, RAW, 'the core Undo holds the words this Refine replaced');
  assert.equal(f.box.value, CLEAN, 'the real view paints the applied pill');
  assert.equal(f.box.selectionStart, CLEAN.length); assert.equal(f.box.selectionEnd, CLEAN.length);
  assert.equal(f.box.scrollTop, 137); assert.equal(f.box.scrollLeft, 9); assert.equal(f.focuses, 0);
  assert.equal(f.posts.length, 0, 'Refine alone sends nothing');
  assert.equal(saved.text, CLEAN); assert.equal(saved.undo, RAW); assert.equal(saved.alt, undefined, 'no parked second copy exists');
});

test('phone · an unchanged selection Refine replaces only that passage and keeps the whole pre-apply pill as Undo', async () => {
  const f = phone(), prefix = 'Earlier draft.\n\n', tail = '\n\nLater draft.';
  f.type(prefix + RAW + tail);
  const id = f.id(), at = prefix.length;
  f.box.setSelectionRange(at, at + RAW.length);
  f.p.refine();
  await f.provider(1);
  f.box.scrollTop = 91; f.box.scrollLeft = 5;
  f.gates[0].release(CLEAN);
  await f.composer.settled();
  const p = f.pill(id), next = prefix + CLEAN + tail;
  assert.equal(p.text, next, 'only the selected passage changed');
  assert.equal(p.undo, prefix + RAW + tail, 'the core Undo holds the whole pre-apply pill');
  assert.equal(f.box.value, next);
  assert.deepEqual([f.box.selectionStart, f.box.selectionEnd], [at, at + CLEAN.length], 'the caret maps through the applied passage');
  assert.equal(f.box.scrollTop, 91); assert.equal(f.box.scrollLeft, 5);
  assert.equal(f.posts.length, 0);
});

for (const [what, edit] of [
  ['appended', text => text + '\n\nWords dictated while the answer was running.'],
  ['rewritten', text => text.replace('first', 'altered')],
  ['repeated', text => text + '\n\n' + text],
]) test('phone · ' + what + ' words drop the Refine answer and keep every current word, with no Send', async () => {
  const f = phone();
  f.type(RAW);
  const id = f.id();
  f.p.refine();
  await f.provider(1);
  const before = edit(RAW);
  f.type(before); f.box.setSelectionRange(before.length, before.length);
  f.gates[0].release(CLEAN);
  await f.composer.settled();
  const p = f.pill(id), saved = f.saved(id);
  assert.equal(p.text, before, 'the one pill keeps the changed words');
  assert.equal(p.undo, null, 'a dropped answer leaves no Undo');
  assert.equal(f.box.value, before, 'the real view keeps showing the current words');
  assert.match(p.note, /did not apply|dropped/i);
  assert.equal(f.posts.length, 0);
  assert.equal(saved.text, before); assert.equal(saved.undo, null); assert.equal(saved.alt, undefined, 'the snapshot keeps no parked answer');
  assert.equal(p.sendId, null); assert.equal(p.to, null);
});

for (const mode of ['changed', 'outage', 'generation']) test('phone · a ' + mode + ' final pin check keeps the words and sends nothing', async () => {
  const f = phoneEdited();
  f.type(RAW);
  const id = f.id();
  f.p.refine();
  await f.provider(1);
  if (mode === 'generation') f.p.state.target = {...f.p.state.target, generation: f.p.state.target.generation + 1};
  else f.pinMode = mode;
  f.gates[0].release(CLEAN);
  await f.composer.settled();
  const p = f.pill(id);
  assert.equal(p.text, RAW, 'the words are kept');
  assert.equal(p.undo, null, 'no answer was applied');
  assert.match(p.note, /failed|did not apply/i);
  assert.equal(f.box.value, RAW);
  assert.equal(f.posts.length, 0);
  assert.equal(f.saved(id).text, RAW, 'the one snapshot keeps the words');
});

test('phone · words changed while the final pin read is in flight drop the answer and stay in the pill', async () => {
  const f = phoneEdited();
  f.type(RAW);
  const id = f.id();
  f.p.refine();
  await f.provider(1);
  let release; f.holdPin = () => new Promise(resolve => { release = resolve; });
  f.gates[0].release(CLEAN);
  await f.until(() => release, 'held final pin read');
  const before = RAW + '\n\nWispr pasted these words during revalidation.';
  f.type(before); f.box.setSelectionRange(before.length, before.length);
  release(); f.holdPin = null;
  await f.composer.settled();
  const p = f.pill(id);
  assert.equal(p.text, before); assert.equal(p.undo, null);
  assert.match(p.note, /did not apply/i);
  assert.equal(f.box.value, before); assert.equal(f.posts.length, 0);
});

test('phone · words added during the initial context read still send the original passage; the answer then drops', async () => {
  const f = phone(), fetch = f.ctx.fetch;
  let release;
  f.ctx.fetch = async (url, options) => {
    if (String(url).startsWith('/api/claude/context?')) await new Promise(resolve => { release = resolve; });
    return fetch(url, options);
  };
  f.type(RAW);
  const id = f.id();
  f.p.refine();
  await f.until(() => release, 'initial context read');
  const before = RAW + '\n\nWords added while reading context.';
  f.type(before); release();
  await f.provider(1);
  assert.ok(f.gates[0].user.includes(RAW), 'the submitted passage did not change');
  f.gates[0].release(CLEAN);
  await f.composer.settled();
  const p = f.pill(id);
  assert.equal(p.text, before); assert.equal(p.undo, null);
  assert.match(p.note, /did not apply/i);
  assert.equal(f.box.value, before); assert.equal(f.posts.length, 0);
});

test('phone · Cancel keeps every word, drops the answer and sends nothing', async () => {
  const f = phone();
  f.type(RAW);
  const id = f.id();
  f.p.refine();
  await f.provider(1);
  const before = RAW + '\n\nUncommitted words.';
  f.type(before);
  f.p.refine();
  await f.composer.settled();
  const p = f.pill(id);
  assert.equal(p.text, before); assert.equal(p.undo, null);
  assert.match(p.note, /cancelled/i);
  assert.equal(p.work.length, 0);
  assert.equal(f.box.value, before);
  assert.equal(f.posts.length, 0);
});

test('phone · an off-screen pill keeps its own changed words and drops its answer; the shown pill is untouched', async () => {
  const f = phone();
  f.type(RAW);
  const id = f.id();
  f.p.refine();
  await f.provider(1);
  f.composer.plus('main');
  f.type('Unrelated draft on screen.');
  const shown = f.id();
  const before = RAW + '\n\nLater words on the first pill.';
  f.composer.type(id, before);
  f.gates[0].release(CLEAN);
  await f.composer.settled();
  assert.equal(f.pill(id).text, before); assert.equal(f.pill(id).undo, null);
  assert.match(f.pill(id).note, /did not apply/i);
  assert.equal(f.pill(shown).text, 'Unrelated draft on screen.');
  assert.equal(f.box.value, 'Unrelated draft on screen.');
  assert.equal(f.posts.length, 0);
});

test('phone · a failed Send keeps the words, its retained id and its captured destination on its own pill', async () => {
  const f = phone();
  f.type('Words to send.');
  const id = f.id();
  const sending = f.p.send();
  const shown = f.id();
  assert.notEqual(shown, id, 'the accepted box advances on Send');
  assert.equal(f.box.value, '');
  await f.until(() => f.posts.length === 1, 'the accepted POST');
  assert.deepEqual([f.posts[0].to, f.posts[0].submitted], ['Manager-Session-305', 'Words to send.']);
  assert.equal(f.pill(id).phase, 'sending');
  assert.equal(f.pill(id).sendId, f.posts[0].messageUuid);
  assert.equal(f.pill(id).to.title, 'Manager-Session-305');
  await f.failReceipt(1);
  const outcome = await sending;
  assert.equal(f.pill(id).phase, 'failed');
  assert.equal(f.pill(id).text, 'Words to send.', 'the words stay on the failed pill');
  assert.equal(f.pill(id).sendId, f.posts[0].messageUuid, 'the retained id stays');
  assert.equal(f.pill(id).to.title, 'Manager-Session-305', 'the captured destination stays');
  assert.equal(f.pill(id).work.length, 0);
  assert.match(f.pill(id).note, /did not acknowledge|uncertain/i);
  assert.equal(outcome.retainedId, f.posts[0].messageUuid);
  assert.equal(outcome.uncertain, true);
  assert.equal(f.posts.length, 1, 'no automatic retry POST');
  assert.equal(f.box.value, '');
  assert.match(f.el('m-status').textContent, /Send failed or uncertain/);
  const saved = f.saved(id);
  assert.equal(saved.text, 'Words to send.'); assert.equal(saved.sendId, f.posts[0].messageUuid);
  assert.equal(saved.to.title, 'Manager-Session-305');
});

// [ap:ZUEMFQ]: a frozen RA&S pill is not privately editable. Later typing
// belongs to the fresh pill; the original continuation still owns its words.
test('phone · later words stay on the fresh pill while the captured RA&S clears only on its exact acknowledgement', async () => {
  const f = phone();
  f.type(RAW);
  const id = f.id();
  const chain = f.p.refineSend('refine');
  await f.provider(1);
  const before = RAW + '\n\nNew words.';
  const fresh = f.id();
  assert.notEqual(fresh, id);
  f.type(before);
  f.gates[0].release(CLEAN);
  await f.until(() => f.posts.length === 1, 'the original RA&S POST');
  assert.match(f.gates[0].user, /Conversation of Manager-Session-305\b/);
  assert.equal(f.posts[0].to, 'Manager-Session-305');
  assert.equal(f.posts[0].submitted, CLEAN);
  assert.equal(f.pill(id).phase, 'sending');
  assert.equal(f.pill(id).sendId, f.posts[0].messageUuid);
  assert.equal(f.saved(id).sendId, f.posts[0].messageUuid);
  assert.equal(f.pill(fresh).text, before);
  await f.releaseReceipt(1);
  await chain;
  await f.composer.settled();
  assert.equal(f.pill(id), undefined);
  assert.equal(f.saved(id), undefined);
  assert.equal(f.posts.length, 1);
  assert.equal(f.pill(fresh).text, before);
  assert.equal(f.box.value, before);
  assert.equal(f.p.state.selected, f.A.executionId);
});

test('phone · the public Refine Cancel stops its queued RA&S Send and keeps both pills with no POST', async () => {
  const f = phone();
  f.type(RAW);
  const id = f.id(), chain = f.p.refineSend('refine');
  await f.provider(1);
  const fresh = f.id();
  f.type('A new unsent message.');
  f.select(f.B);
  await f.p.refine(); // The same public page action reads Cancel for this running job.
  const outcome = await chain;
  await f.composer.settled();
  assert.equal(f.pill(id).text, RAW);
  assert.equal(f.pill(id).undo, null);
  assert.equal(f.pill(id).sendId, null);
  assert.equal(f.pill(id).work.length, 0);
  assert.equal(f.pill(fresh).text, 'A new unsent message.');
  assert.equal(f.box.value, 'A new unsent message.');
  assert.equal(f.p.state.selected, f.B.executionId);
  assert.equal(f.posts.length, 0);
  assert.match(f.el('m-status').textContent, /Nothing sent/);
  assert.match(outcome.reason, /cancelled/i);
});

for (const length of [79,80]) test('phone · an unchanged ' + length + '-character whole draft refines (no phone passage-length gate)', async () => {
  const f = phone(), words = Array(12).fill('word').join(' '), orig = words + 'x'.repeat(length-words.length);
  assert.equal(orig.length,length); assert.equal(orig.split(/\s+/).length,12);
  f.type(orig);
  const id = f.id();
  f.p.refine();
  await f.provider(1);
  f.gates[0].release(CLEAN);
  await f.composer.settled();
  assert.equal(f.pill(id).text, CLEAN);
  assert.equal(f.pill(id).undo, orig);
  assert.equal(f.posts.length, 0);
});
