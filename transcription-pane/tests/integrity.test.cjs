// Offline VM/DOM doubles only. No browser, keys, upstream requests or paid calls.
const assert = require('node:assert/strict');
const test = require('node:test');
const vm = require('node:vm');
const { pane } = require('./pane-fixture.cjs');
const original = 'Start\n\n' + 'brain dump with detail '.repeat(10000) + '\nTAIL: 你好 👩🏽‍💻 e\u0301';
// The subscription writer answers only a completed native call with its text; anything partial is not a reply.
function anth() { return { schemaVersion: 1, text: 'cleaned' }; }
function chat(reason = 'stop') { return { choices: [{ finish_reason: reason, message: { content: 'cleaned' } }] }; }
const userText = body => body.messages ? body.messages.at(-1).content : body.user;
// Claude Refine requires a selected history target or an explicit no-context choice; these cases do not exercise context.
const noContext = p => { p.storage.set('pane_claude_no_context_v1', 'true'); return p; };

test('every provider rejects limit/incomplete/refusal/unknown/missing statuses without retry or overwrite', async () => {
  for (const provider of ['anthropic', 'openrouter', 'deepinfra']) {
    const reasons = provider === 'anthropic' ? null : ['length', 'max_tokens', 'content_filter', 'tool_calls', 'cancelled', 'error', 'unexpected', null];
    // The subscription route accepts exactly one completed call shape: schemaVersion 1 and non-empty text.
    const bad = provider === 'anthropic'
      ? [{ schemaVersion: 1 }, { schemaVersion: 1, text: '  ' }, { schemaVersion: 1, text: 5 }, { schemaVersion: 2, text: 'cleaned' },
        { text: 'cleaned' }]
      : reasons.map(r => chat(r));
    bad.push({ ...(provider === 'anthropic' ? anth() : chat()), status: 'incomplete' });
    bad.push({ ...(provider === 'anthropic' ? anth() : chat()), incomplete_details: { reason: 'max_output_tokens' } });
    bad.push({ ...(provider === 'anthropic' ? anth() : chat()), error: provider === 'anthropic' ? 'provider failed' : { message: 'provider failed' } });
    if (provider !== 'anthropic') {
      bad.push({ choices: [{ finish_reason: 'stop', message: { content: 'partial', refusal: 'refused' } }] });
      bad.push({ choices: [{ finish_reason: 'stop', message: { content: '  ' } }] });
      bad.push({ choices: [{ finish_reason: 'stop', native_finish_reason: 'max_tokens', message: { content: 'partial' } }] });
    }
    for (const response of bad) {
      const p = noContext(pane({ provider, response })); p.box.value = original;
      await p.api.refine();
      assert.equal(p.box.value, original, JSON.stringify(response));
      assert.equal(p.api.readOriginals()[0].text, original);
      assert.equal(p.requests.length, 1, 'semantic rejection must not trigger paid retries');
      assert.match(p.el('status').textContent, /refine failed.*not accepted/);
      assert.equal(p.box.readOnly, false); assert.equal(p.api.state.refineAbort, null);
    }
  }
});

test('normal subscription success applies its exact text and retains the full selection original when clipboard rejects', async () => {
  const p = noContext(pane({ clipboardFails: true, response: { schemaVersion: 1, text: 'one\ntwo' } }));
  p.box.value = 'prefix ORIGINAL suffix'; p.box.selectionStart = 7; p.box.selectionEnd = 15;
  await p.api.refine();
  assert.equal(p.box.value, 'prefix one\ntwo suffix');
  assert.equal(p.api.readOriginals()[0].text, 'prefix ORIGINAL suffix');
  assert.match(p.el('status').textContent, /refined ✓.*original in recovery.*clipboard unavailable/);
  // Selection only is the target; unselected body is not folded into transcription.
  assert.match(userText(p.requests[0][1]), /ORIGINAL/);
  assert.doesNotMatch(userText(p.requests[0][1]), /prefix ORIGINAL suffix/);
});

test('normal provider output applies; the saved allowance reaches the same writer while routers keep max_tokens', async () => {
  for (const provider of ['anthropic', 'openrouter', 'deepinfra']) {
    const p = noContext(pane({ provider, response: provider === 'anthropic' ? anth() : chat() }));
    p.storage.set('pane_refine_output_tokens', '16384'); p.box.value = 'original';
    await p.api.refine(); assert.equal(p.box.value, 'cleaned');
    assert.equal(p.requests[0][1][provider === 'anthropic' ? 'outputTokens' : 'max_tokens'], 16384);
  }
  const p = noContext(pane({ response: anth() })); p.box.value = 'original';
  p.storage.set('refine_anthropic_model', 'claude-haiku-4-5');
  await p.api.refine(); assert.equal(p.requests[0][1].outputTokens, 8192); assert.equal(p.requests[0][1].model, 'claude-haiku-4-5');
});

test('PC max/xhigh thinking reaches the request; an unknown stored level falls back to medium', async () => {
  for (const [lvl, sentAs] of [['max', 'max'], ['xhigh', 'xhigh'], ['high', 'high'], ['huge', 'medium']]) {
    const p = noContext(pane({ response: anth() }));
    p.storage.set('refine_think_level', lvl); p.box.value = 'original';
    await p.api.refine(); assert.equal(p.box.value, 'cleaned');
    assert.equal(p.requests[0][1].effort, sentAs);
  }
});

test('cancellation during provider and a pre-aborted controller keep original; cancel does not apply late success', async () => {
  const p = noContext(pane({ response: anth(), fetchHook: ctx => { ctx.api.state.refineAbort.reason_ = 'user'; ctx.api.state.refineAbort.abort(); } }));
  p.box.value = original; await p.api.refine();
  assert.equal(p.box.value, original); assert.match(p.el('status').textContent, /canceled/);
  assert.equal(p.requests.length, 1);
  const q = noContext(pane({ response: anth() })); q.box.value = original;
  const ctrl = new AbortController(); ctrl.abort();
  q.api.state.refineAbort = ctrl;
  const out = await q.api.refine();
  assert.equal(out, 'cancelled');
  assert.equal(q.box.value, original); assert.equal(q.requests.length, 0);
});

test('provider stop/error keeps original and releases controls', async () => {
  const p = noContext(pane({ response: anth(), fetchHook: ctx => { ctx.api.state.refineAbort.reason_ = 'timeout'; ctx.api.state.refineAbort.abort(); } }));
  p.box.value = original; await p.api.refine();
  assert.equal(p.box.value, original); assert.match(p.el('status').textContent, /refine failed.*Refine stopped/i);
  assert.equal(p.requests.length, 1); assert.equal(p.api.readOriginals()[0].text, original);
  const q = noContext(pane({ response: anth() })); q.box.value = original;
  vm.runInContext('callWithRetry = async () => { const e = new Error("fixture HTTP 400"); e.status = 400; throw e; };', q.ctx);
  await q.api.refine(); assert.equal(q.box.value, original); assert.match(q.el('status').textContent, /refine failed.*HTTP 400/);
  assert.equal(q.box.readOnly, false); assert.equal(q.el('send-btn').disabled, false);
});

test('quota failure after successful Send is not misreported as send failure; recovered original remains', async () => {
  let p; p = pane({ fetchHook: (ctx, url) => { if (url === '/api/send') p.failWrites(); } });
  p.box.value = original; p.api.state.target = { id: 'ses_fixture', title: 'fixture' };
  await p.api.send();
  assert.equal(p.box.value, original); assert.equal(p.api.readOriginals()[0].text, original);
  assert.equal(p.storage.get(p.api.K.draft),original);
  assert.match(p.el('status').textContent, /sent.*last-sent shortcut not saved.*draft NOT cleared/);
  assert.doesNotMatch(p.el('status').textContent, /send failed/);
});

test('input edits during Refine are never overwritten, including outside selection', async () => {
  let p; p = noContext(pane({ response: anth(), fetchHook: () => { p.box.value = 'new prefix ORIGINAL suffix'; } }));
  p.box.value = 'prefix ORIGINAL suffix'; p.box.selectionStart = 7; p.box.selectionEnd = 15;
  await p.api.refine(); assert.equal(p.box.value, 'new prefix ORIGINAL suffix');
  assert.match(p.el('status').textContent, /input changed/);
});

test('long Send preserves internal text and Unicode/tail, trims only boundary whitespace; history keeps untrimmed original', async () => {
  for (const text of ['x'.repeat(25000) + 'END', original, '汉字👩🏽‍💻\n\n'.repeat(20000) + 'END']) {
    const p = pane({ clipboardFails: true }); p.box.value = ' \n' + text + '\n ';
    await p.api.send();
    const sendRequest = p.requests.find(r => r[0] === '/api/send');
    assert.ok(sendRequest, 'one POST /api/send');
    assert.equal(sendRequest[1].submitted, text);
    assert.equal(sendRequest[1].original, ' \n' + text + '\n ');
    assert.equal(sendRequest[1].target, 'role:primary');
    assert.equal(p.api.readOriginals()[0].text, ' \n' + text + '\n ');
    assert.equal(p.box.value, ''); assert.match(p.el('status').textContent, /sent.*clipboard unavailable/);
  }
});

test('recovery quota/corruption/oversize failure blocks Refine and Send, never crops or loses previous history', async () => {
  for (const op of ['refine', 'send']) for (const failure of ['quota', 'oversize', 'corrupt']) {
    const p = noContext(pane({ response: anth() })); assert.ok(p.api.retainOriginal('previous original', 'Refine'));
    const before = p.storage.get('pane_originals_v1');
    p.box.value = failure === 'oversize' ? 'x'.repeat(2 * 1024 * 1024) : original;
    if (failure === 'quota') p.failWrites();
    if (failure === 'corrupt') p.storage.set('pane_originals_v1', '{}');
    const full = p.box.value; await p.api[op]();
    assert.equal(p.box.value, full);
    assert.equal(p.requests.length, 0);
    assert.match(p.el('status').textContent, /original NOT saved.*blocked/);
    if (failure !== 'corrupt') assert.equal(p.storage.get('pane_originals_v1'), before);
  }
});

test('unverified recovery write blocks request; draft quota failure is visible', async () => {
  const p = noContext(pane({ response: anth() })); p.box.value = original;
  p.ctx.localStorage.setItem = () => {}; // unavailable store falsely appears to accept writes
  await p.api.refine(); assert.equal(p.requests.length, 0); assert.equal(p.box.value, original);
  assert.match(p.el('status').textContent, /original NOT saved: .*(readback failed|could not be verified).*blocked/);
  p.failWrites();
  // Restore the throwing storage stub explicitly after the no-op fixture above.
  p.ctx.localStorage.setItem = () => { throw new Error('fixture quota'); };
  assert.equal(p.api.saveDraft(), false); assert.match(p.el('status').textContent, /draft NOT saved/);
});

test('history survives new page, bounded eviction/dedupe, recovery preview/restore protects displaced input', () => {
  const p = pane();
  for (let i = 0; i < 15; i++) assert.ok(p.api.retainOriginal('original ' + i, 'Refine'));
  assert.equal(p.api.readOriginals().length, 10); assert.equal(p.api.readOriginals().at(-1).text, 'original 5');
  assert.ok(p.api.retainOriginal('original 14', 'Send')); assert.equal(p.api.readOriginals().length, 10);
  const q = pane({ storage: p.storage }); q.box.value = 'displaced';
  q.api.showRecovery(); assert.equal(q.el('recovery-text').value, 'original 14');
  q.el('recovery-restore').onclick(); assert.equal(q.box.value, 'original 14');
  assert.equal(q.api.readOriginals()[0].text, 'displaced');
  for (let i = 0; i < 10; i++) assert.ok(q.api.retainOriginal('x'.repeat(200000) + i, 'Send'));
  assert.ok(q.storage.get('pane_originals_v1').length * 2 <= 2 * 1024 * 1024);
  assert.equal(q.api.readOriginals()[0].text, 'x'.repeat(200000) + 9);
});

test('separate context budget never truncates target; one prose history turn stays inside the 50 KiB budget', async () => {
  const ref = c => c.repeat(32);
  const target = { source: 'host', backend: 'claude', scope: 'main', targetRef: ref('T'), storeRef: ref('S'),
    sessionRef: ref('J'), scopeRef: ref('M'), leafRef: ref('L'), fileEpoch: ref('E'),
    uuid: '11111111-1111-4111-8111-111111111111', leafUuid: null, executionId: 'cc-11111111-1111-4111-8111-111111111111',
    generation: 1, role: 'Manager', title: 'Host Manager', lifecycle: 'live',
    capabilities: { nativeInput: true, controls: true } };
  const p = pane({ response: anth() }); p.box.value = original;
  p.storage.set('refine_history_mode', 'budgeted');
  p.api.state.claudeTarget = target;
  const contextText = '[USER]\n' + '你好 👩🏽‍💻 context '.repeat(1000) + '\n\n---\n\n[ASSISTANT]\nprose';
  const bytes = Buffer.byteLength(contextText, 'utf8');
  const contextIdentity = ref('C');
  const originalFetch = p.ctx.fetch;
  p.ctx.fetch = async (url, options) => {
    const u = new URL(url, 'http://fixture');
    if (u.pathname === '/api/claude/context') {
      const payload = { schemaVersion: 1, backend: 'claude', status: 'stored', source: 'host', historyMode: 'budgeted', targetRevision: 0,
        targetRef: target.targetRef, storeRef: target.storeRef, sessionRef: target.sessionRef, scopeRef: target.scopeRef,
        scope: 'main', leafRef: target.leafRef, fileEpoch: target.fileEpoch, contextIdentity,
        executionId: target.executionId, generation: target.generation, leafUuid: null,
        text: contextText, bytes, users: 1, turns: 2, readAt: Math.floor(Date.now() / 1000), historyBoundaries: [] };
      return { ok: true, status: 200, text: async () => JSON.stringify(payload) }; }
    if (u.pathname === '/api/claude/events') return { ok: true, status: 200, text: async () => JSON.stringify({
      schemaVersion: 1, backend: 'claude', status: 'complete', source: 'host', events: [],
      targetRef: target.targetRef, sessionRef: target.sessionRef, scopeRef: target.scopeRef,
      leafRef: target.leafRef, fileEpoch: target.fileEpoch,
      targetInfo: { ...target, schemaVersion: 1, targetRef: target.targetRef, scope: 'main', contextIdentity } }) };
    return originalFetch(url, options);
  };
  await p.api.refine();
  const request = p.requests.find(r => r[0] === '/api/note-writer');
  assert.ok(request, 'one subscription writer request');
  const user = userText(request[1]);
  assert.ok(user.includes(original)); assert.ok(user.includes('prose'));
  assert.ok(p.api.state.ctx.bytes <= 50 * 1024);
  assert.equal(p.api.state.ctx.bytes, bytes);
  assert.equal(user.includes('NEVER_INCLUDE_TOOL_INPUT'), false, 'only server-admitted prose is sent');
});
