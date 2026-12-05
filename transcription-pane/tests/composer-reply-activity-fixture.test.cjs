/* Exercise the page's exact inert IO declaration, not a second copy of it.
 * No browser, product-function replacement or composer substitute is used.
 * These setup/response checks do not certify the page's geometry or scenarios.
 */
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {webcrypto} = require('node:crypto');
const root = path.join(__dirname, '../static');
const html = fs.readFileSync(path.join(__dirname, 'reply-send-activity.html'), 'utf8');
const plain = value => JSON.parse(JSON.stringify(value));

function fixture({protocol = null} = {}) {
  const declarations = html.slice(html.indexOf('  const manager=n=>'), html.indexOf('  // One Reply box'));
  const begin = html.indexOf('      document.getElementById(\'pane\')?.remove();');
  const end = html.indexOf('      const loaderPhoneDeps=', begin);
  assert.ok(begin > 0 && end > begin, 'the actual page factory is located');
  const make = vm.createContext({window: {}, document: {getElementById: () => null}});
  vm.runInContext(declarations + '\nfunction setup(device,backend,{storage=null,protocol=null}={}){\n' +
    html.slice(begin, end) + '\nreturn {fx,mock};}\nglobalThis.setup=setup;', make);
  const {fx, mock} = make.setup('phone', 'claude', {protocol});
  const events = {};
  const ctx = vm.createContext({
    console, Response, URL, crypto: webcrypto, AbortController,
    parent: {activityFixture: fx, location: {href: 'http://fixture.invalid/tests/reply-send-activity.html'}},
    navigator: {}, addEventListener: (kind, fn) => { (events[kind] ||= []).push(fn); },
  });
  ctx.window = ctx; ctx.globalThis = ctx;
  vm.runInContext(mock, ctx);
  vm.runInContext(fs.readFileSync(path.join(root, 'composer-core.js'), 'utf8') + '\n' +
    fs.readFileSync(path.join(root, 'composer.js'), 'utf8'), ctx);
  ctx.opcComposer.get();
  const post = (url, body) => ctx.fetch(url, {body: JSON.stringify(body)}).then(r => r.json());
  const target = fx.managers[0];
  const words = 'Exact inert message.';
  const body = {executionId: target.executionId, generation: target.generation,
    targetRef: target.targetRef, messageUuid: '11111111-2222-4333-8444-555555555555', original: words, submitted: words};
  return {fx, ctx, post, body, target};
}

test('Reply activity boots both original Manager rows and retains the real desktop store and main-box bindings', () => {
  const f = fixture();
  assert.equal(f.fx.managers.length, 2);
  assert.notEqual(f.fx.managers[0].executionId, f.fx.managers[1].executionId);
  assert.match(html, /return \{w,d,fx,core,legacyMain,store:legacyMain,isPhone,box,/);
  assert.match(html, /\{w,d,store,fx,core,box\}=e,name=device\+' · main draft delete'/);
});

test('Reply activity original Claude accepted pending queued and refused response bodies stay exact', async () => {
  for (const queued of [false, true]) {
    const {fx, post, body, target} = fixture();
    fx.ack = false; fx.queued = queued;
    const expected = {schemaVersion: 1, backend: 'claude', ...plain(target), generation: body.generation, targetRef: body.targetRef,
      receipt: {execution_id: target.executionId, generation: body.generation, message_uuid: body.messageUuid,
        original: body.original, submitted: body.submitted, durable: true, acknowledged: false,
        queued, status: queued ? 'queued' : 'accepted'}};
    assert.deepEqual(plain(await post('/api/claude/send', body)), expected);
    assert.equal(fx.onceOnly, false);
    assert.equal(fx.delivered.size, 0, 'the original case is not the new semantic-delivery model');
    fx.refuseSend = true;
    assert.deepEqual(plain(await post('/api/claude/send', body)),
      {schemaVersion: 1, backend: 'claude', ...plain(target), status: 'refused', error: 'Fixture refused the Send'});
  }
});

test('Reply activity original OpenCode pending response stays accepted and unacknowledged until its existing ACK step', async () => {
  const {fx, post, ctx} = fixture();
  fx.ack = false;
  const intent = {operationId: 'retained-operation', kind: 'message', target: {backend: 'opencode', sessionId: 'inert'},
    original: 'Exact OpenCode words.', submitted: 'Exact OpenCode words.'};
  const prepared = await post('/api/opencode/intent', intent);
  const result = await post('/api/opencode/send', {operationId: intent.operationId});
  assert.deepEqual(plain(result), {...plain(prepared), state: 'accepted', acknowledged: false});
  Object.assign(fx.ops.get(intent.operationId), {acknowledged: true, state: 'delivered'});
  assert.deepEqual(plain(await (await ctx.fetch('/api/opencode/receipt?operationId=' + intent.operationId)).json()),
    {...plain(prepared), state: 'delivered', acknowledged: true});
});

test('Reply activity new uncertainty model separates repeated HTTP attempts from its one semantic delivery per retained id', async () => {
  const protocol = {receipts: new Map(), delivered: new Set()};
  const {fx, post, body} = fixture({protocol});
  fx.uncertainSend = true;
  const uncertain = await post('/api/claude/send', body);
  assert.equal(uncertain.status, 'uncertain');
  assert.equal(uncertain.receipt.acknowledged, false);
  assert.equal(protocol.delivered.size, 1);
  fx.uncertainSend = false;
  const retry = await post('/api/claude/send', body);
  assert.equal(retry.receipt.already, true);
  assert.equal(retry.receipt.acknowledged, true);
  assert.equal(fx.posts.length, 2);
  assert.equal(protocol.delivered.size, 1);
  await assert.rejects(post('/api/claude/send', {...body, original: 'Different words.'}), /different words/);
});

test('Reply activity new reload case shares the declared host ledger rather than losing it with the old document', async () => {
  const protocol = {receipts: new Map(), delivered: new Set()};
  const first = fixture({protocol});
  await first.post('/api/claude/send', first.body);
  const next = fixture({protocol});
  const retry = await next.post('/api/claude/send', first.body);
  assert.equal(retry.receipt.already, true);
  assert.equal(protocol.delivered.size, 1);
  assert.equal(next.fx.posts.length, 1);
});

test('Reply activity main Refine uses the real context service and its pin request, not a Reply context or generic events reply', async t => {
  const f = fixture(), requests = [], fetch = f.ctx.fetch;
  f.ctx.TextEncoder = TextEncoder;
  f.ctx.URLSearchParams = URLSearchParams;
  vm.runInContext(fs.readFileSync(path.join(root, 'context-service.js'), 'utf8'), f.ctx);
  const service = f.ctx.opcContextService.create({claude: async (url, options) => {
    requests.push(String(url));
    const response = await fetch(url, options);
    assert.equal(response.ok, true);
    return response.json();
  }});
  const slice = await service.readConversation({backend: 'claude', target: plain(f.target), targetRevision: 0},
    {mode: 'whole', budgetBytes: 51200}, {});
  assert.equal(slice.text, '[USER]\nEarlier words.');
  assert.equal(slice.bytes, Buffer.byteLength(slice.text, 'utf8'));
  assert.equal(slice.sourceWitness.kind, 'claude-host');
  assert.match(slice.sourceWitness.leafRef, /^[A-Za-z0-9_-]{32}$/);
  assert.match(slice.sourceWitness.contextIdentity, /^[A-Za-z0-9_-]{32}$/);
  await service.validateSnapshot(slice, plain(f.target), {});
  assert.deepEqual(requests.map(url => new URL(url, 'http://fixture.invalid').pathname),
    ['/api/claude/context', '/api/claude/events']);
  assert.ok(new URL(requests[1], 'http://fixture.invalid').searchParams.has('leafRef'));
  assert.equal(f.fx.providers.length, 0);
  assert.equal(f.fx.posts.length, 0);
  t.diagnostic('New main Refine forms only: ' + JSON.stringify(requests));
});

test('Reply activity ordinary events still use the exact existing generic response', async t => {
  const {ctx, target} = fixture(), url = '/api/claude/events?sessionRef=' + target.sessionRef;
  const data = plain(await (await ctx.fetch(url)).json());
  assert.deepEqual(data, {schemaVersion: 1, backend: 'claude', ...plain(target),
    fileEpoch: 'epoch', events: [], eventUpdates: [], deltaCursor: 'delta', hasMore: false, status: 'complete'});
  t.diagnostic('Existing generic route, with no pin: ' + url);
});
