// Neon (Antigravity) Manager App JS contract tests across shared modules, desktop app.js and phone m.js.
// Offline VM / real module imports only; no live server, browser window, or native process.
'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const delivery = require('../static/composer-delivery.js');
const phoneComposer = require('../static/phone-composer.js');
const selection = require('../static/conversation-selection.js');
const {pane} = require('./pane-fixture.cjs');

const ORDER = fs.readFileSync(path.join(__dirname, '../static/manager-order.js'), 'utf8');
const M_SOURCE = fs.readFileSync(path.join(__dirname, '../static/m.js'), 'utf8');
const STARS_SOURCE = fs.readFileSync(path.join(__dirname, '../static/item-stars.js'), 'utf8');
const CONTEXT_SERVICE_SOURCE = fs.readFileSync(path.join(__dirname, '../static/context-service.js'), 'utf8');
const contextService = (() => {
  const ctx = {globalThis: {}, URLSearchParams, TextEncoder, console};
  ctx.globalThis = ctx;
  vm.runInNewContext(CONTEXT_SERVICE_SOURCE, ctx);
  return ctx.opcContextService;
})();

const ref = c => c.repeat(32);
const AGY_UUID = '11111111-2222-4333-8444-555555555555';
const AGY_EXEC = 'agy-' + AGY_UUID;
const CC_UUID = 'aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee';
const CC_EXEC = 'cc-' + CC_UUID;
const settle = async () => { for (let i = 0; i < 20; i++) await new Promise(resolve => setImmediate(resolve)); };
const response = (data, status = 200) => ({ok: status < 400, status, text: async () => JSON.stringify(data)});

function agyTarget(overrides = {}) {
  return {
    schemaVersion: 1, backend: 'antigravity',
    targetRef: ref('A'), storeRef: ref('S'), sessionRef: ref('J'), scopeRef: ref('M'),
    leafRef: ref('L'), fileEpoch: 'agy1_' + 'a'.repeat(32),
    uuid: AGY_UUID, leafUuid: null, scope: 'main', source: 'host',
    title: 'Manager-Session-401', cwd: '/w', executionId: AGY_EXEC, generation: 1,
    role: 'Manager', lifecycle: 'live',
    capabilities: {nativeInput: true, controls: false, reconnect: true, subagents: false, inspect: false},
    ...overrides,
  };
}

test('composer-delivery: Neon idle Send omits steer even when busy(), retries lost reply once, and rejects consumption_unknown', async () => {
  const sendId = '00000000-0000-4000-8000-000000000010';
  const target = agyTarget();
  const requests = [];
  let polls = 0, loseFirst = true;
  const adapter = delivery.create({
    delay: async () => {},
    claudeReady: async to => ({...to, liveState: {busy: true}}),
    busy: () => true,
    async claudeRequest(url, body) {
      requests.push({url, body});
      if (url === '/api/claude/send') {
        assert.equal(body.backend, 'antigravity');
        assert.equal(body.executionId, AGY_EXEC);
        assert.equal('steer' in body, false, 'Neon Send must never set steer:true');
        if (loseFirst) { loseFirst = false; throw new Error('lost reply after durable write'); }
        return {receipt: {execution_id: AGY_EXEC, generation: 1, message_uuid: sendId,
          original: body.original, submitted: body.submitted, durable: true, accepted: true, consumed: false, acknowledged: false}};
      }
      if (url.startsWith('/api/claude/receipt?')) {
        polls += 1;
        return {receipt: {execution_id: AGY_EXEC, generation: 1, message_uuid: sendId,
          original: '  Idle words  ', submitted: 'Idle words', durable: true, accepted: true,
          consumed: true, acknowledged: true}};
      }
      throw new Error('unexpected url ' + url);
    },
  });
  const ctx = {pill: 'p1', text: '  Idle words  ', sendId, to: target, job: {id: 'j1', kind: 'send'}};
  await assert.rejects(adapter.send(ctx), /lost reply/);
  const result = await adapter.send(ctx);
  assert.equal(result.acknowledged, true);
  assert.equal(result.sendId, sendId);
  assert.equal(polls, 1);

  // consumption_unknown must NEVER clear the pill
  assert.throws(() => delivery.claudeAcknowledgement(
    {target, messageUuid: sendId, original: 'a', submitted: 'a', steer: false},
    {receipt: {execution_id: AGY_EXEC, generation: 1, message_uuid: sendId, original: 'a', submitted: 'a',
      durable: true, accepted: true, consumed: false, acknowledged: false, status: 'consumption_unknown'}}
  ), /did not acknowledge/);

  // queued flag on Antigravity must NOT count as acknowledged without acknowledged:true
  assert.deepEqual(delivery.claudeAcknowledgement(
    {target, messageUuid: sendId, original: 'a', submitted: 'a', steer: true},
    {receipt: {execution_id: AGY_EXEC, generation: 1, message_uuid: sendId, original: 'a', submitted: 'a',
      durable: true, accepted: true, queued: true, consumed: false, acknowledged: false}}
  ), {acknowledged: false, queued: false});
});

test('context-service, phone-composer, conversation-selection and item-stars accept antigravity:agy- targets', async () => {
  const target = agyTarget({contextIdentity: ref('C')});
  const seenUrls = [];
  const svc = contextService.create({
    claude: async (url) => {
      seenUrls.push(url);
      if (url.startsWith('/api/claude/context?')) {
        return {schemaVersion: 1, backend: 'antigravity', status: 'stored', source: 'host',
          targetRef: target.targetRef, targetRevision: 1, storeRef: target.storeRef,
          sessionRef: target.sessionRef, scopeRef: target.scopeRef, scope: 'main',
          executionId: target.executionId, generation: target.generation,
          leafRef: target.leafRef, leafUuid: null, fileEpoch: target.fileEpoch,
          contextIdentity: ref('C'), text: '[USER]\nhi', bytes: 9, users: 1, turns: 1,
          historyMode: 'budgeted', historyBoundaries: []};
      }
      if (url.startsWith('/api/claude/events?')) {
        return {schemaVersion: 1, backend: 'antigravity', targetRef: target.targetRef, sessionRef: target.sessionRef,
          scopeRef: target.scopeRef, leafRef: target.leafRef, fileEpoch: target.fileEpoch, status: 'complete',
          events: [], targetInfo: target};
      }
      throw new Error('unexpected ' + url);
    },
  });
  const ctx = await svc.readConversation({backend: 'antigravity', target, targetRevision: 1}, {mode: 'budgeted', budgetBytes: 8192});
  assert.equal(ctx.text, '[USER]\nhi');
  assert.ok(seenUrls[0].startsWith('/api/claude/context?'));
  await svc.validateSnapshot(ctx, target);

  // Mismatched backend in context response must reject
  const badSvc = contextService.create({
    claude: async () => ({schemaVersion: 1, backend: 'claude', status: 'stored', source: 'host', text: 'wrong', bytes: 5, users: 1, historyBoundaries: []}),
  });
  await assert.rejects(badSvc.readConversation({backend: 'antigravity', target, targetRevision: 1}, {mode: 'budgeted', budgetBytes: 8192}), /mismatch/);

  // phone-composer refine port validates native pin and passes cacheKey antigravity:agy-...
  const seenCacheKeys = [];
  let pinChecks = 0;
  const adapter = phoneComposer.create({
    resolve: () => ({provider: 'anthropic', model: 'm', thinking: 'low', outputTokens: 1024}),
    target: () => target,
    noContext: () => false,
    key: () => 'fixture-key',
    context: async () => ctx,
    validatePin: async (t, h) => { assert.equal(t.backend, 'antigravity'); assert.equal(h, ctx); pinChecks += 1; },
    parts: () => ({}),
    boundaries: () => [],
    refineRequest: () => ({system: 's', user: 'u'}),
    call: async (opts) => { seenCacheKeys.push(opts.cacheKey); return {text: 'refined words'}; },
  }, {refine: {doubtedWords: () => '', unmarkDoubted: t => t}});
  const refined = await adapter.refine({to: target, job: {passage: 'raw', region: 'raw'}, signal: new AbortController().signal});
  assert.equal(refined, 'refined words');
  assert.equal(pinChecks, 2);
  assert.deepEqual(seenCacheKeys, ['antigravity:' + AGY_EXEC]);

  // conversation-selection recognizes bare UUID of antigravity:agy-<uuid> so mergeDescriptor keeps a real title
  const merged = selection.mergeDescriptor(
    selection.describe({descriptor: {projection: 'host', sessionKey: `antigravity:${AGY_EXEC}`, title: 'Manager-Session-401'}}),
    selection.describe({descriptor: {projection: 'host', sessionKey: `antigravity:${AGY_EXEC}`, title: AGY_UUID}})
  );
  assert.equal(merged.title, 'Manager-Session-401');

  // item-stars starReadingKey parses item:antigravity:agy-<uuid>@<row_uuid> and rejects wrong prefix
  const rowUuid = '33333333-4444-4555-8666-777777777777';
  const starKey = `item:antigravity:${AGY_EXEC}@${rowUuid}`;
  const fnStart = STARS_SOURCE.indexOf('    function starReadingKey(key) {');
  const fnEnd = STARS_SOURCE.indexOf('    // The entry alone:', fnStart);
  assert.ok(fnStart > 0 && fnEnd > fnStart);
  const starReadingKey = vm.runInNewContext(STARS_SOURCE.slice(fnStart, fnEnd) + '\nstarReadingKey;', {});
  assert.deepEqual({...starReadingKey(starKey)}, {backend: 'antigravity', conversation: AGY_UUID, message: rowUuid, part: 'text'});
  assert.equal(starReadingKey(`item:antigravity:${CC_EXEC}@${rowUuid}`), null);
});

test('desktop app.js: Neon launch, sub-session, decoupled controls, idle Send, SendBusy draft retention and explicit reconnect', async () => {
  const f = pane();
  vm.runInContext(ORDER, f.ctx);
  vm.runInContext('Object.assign(this.api,{openNewSub,launchNewSub,validatedClaudeTarget,renderClaudeManager,sendClaude,controlClaude,reconnectableManager,newManagerRuntime})', f.ctx);
  f.api.state.backend = 'claude';
  f.api.state.claudeTarget = agyTarget({title: 'Manager-Session-400', uuid: CC_UUID, executionId: CC_EXEC, backend: 'claude',
    capabilities: {nativeInput: true, controls: true, reconnect: true}});
  f.el('claude-sessions-frame').contentWindow = {
    postMessage: () => {},
    opcManagerOrder: f.ctx.opcManagerOrder,
    opcSidebar: {managerNames: () => [['Manager-Session-401']]},
  };

  const server = {calls: [], launched: null, generation: 1, lifecycle: 'live', busy: false, consumed: true, sends: []};
  const liveInfo = (uid = server.launched || AGY_UUID) => agyTarget({
    uuid: uid, executionId: 'agy-' + uid, title: server.name || 'Manager-Session-401',
    generation: server.generation, targetRef: ref(server.generation === 1 ? 'N' : 'R'),
    lifecycle: server.lifecycle,
    capabilities: {nativeInput: server.lifecycle === 'live', controls: false, reconnect: true, subagents: false, inspect: false},
  });

  f.ctx.fetch = async (url, options) => {
    const body = options?.body && JSON.parse(options.body);
    server.calls.push({url, body});
    if (url === '/api/claude/launch-defaults') {
      return response({schemaVersion: 1, backend: 'claude', name: 'Manager-Session-402', managerSession: '402',
        model: 'claude-opus-5-5', effort: 'xhigh',
        antigravity: {model: 'gemini-4-neon', effort: 'xhigh', models: ['gemini-4-neon'], efforts: ['low', 'medium', 'high', 'xhigh']}});
    }
    if (url === '/api/claude/first-messages') {
      return response({schemaVersion: 1, backend: 'claude',
        manager: 'Greetings · Manager-Session-{N}.', subSession: 'Greetings · sub-session {N}-{letter}.', defaults: {}, custom: {}});
    }
    if (url === '/api/claude/launch-manager') {
      server.launched = body.nativeUuid; server.name = body.name;
      return response({schemaVersion: 1, backend: 'antigravity', executionId: 'agy-' + body.nativeUuid,
        uuid: body.nativeUuid, name: body.name, generation: 1, state: 'initializing', hostStarted: false, sent: false});
    }
    if (url.startsWith('/api/claude/sessions')) {
      const t = liveInfo();
      return response({schemaVersion: 1, backend: 'claude', sessions: [{
        backend: 'antigravity', source: 'host', uuid: t.uuid, role: 'Manager', executionId: t.executionId,
        generation: t.generation, state: server.lifecycle === 'live' ? 'ready' : 'exited', lifecycle: server.lifecycle,
        capabilities: t.capabilities, sessionRef: t.sessionRef, scopes: [{label: 'main', scopeRef: t.scopeRef}],
      }], hasMore: false});
    }
    if (/^\/api\/claude\/(events|target)\?/.test(url)) {
      const t = liveInfo();
      return response({schemaVersion: 1, backend: 'antigravity', targetRef: t.targetRef, status: 'complete',
        sessionRef: t.sessionRef, scopeRef: t.scopeRef, leafRef: t.leafRef, fileEpoch: t.fileEpoch, events: [], targetInfo: t});
    }
    if (url.startsWith('/api/claude/state?')) {
      const t = liveInfo();
      return response({schemaVersion: 1, backend: 'antigravity', targetRef: t.targetRef, executionId: t.executionId,
        generation: t.generation, uuid: t.uuid, lifecycle: t.lifecycle, state: server.lifecycle === 'live' ? 'ready' : 'exited',
        capabilities: t.capabilities,
        liveState: {busy: server.busy, state: server.lifecycle === 'live' ? 'ready' : 'exited'},
        targetInfo: t});
    }
    if (url === '/api/claude/send') {
      server.sends.push(body);
      if (server.busy) return response({status: 'refused', errorCode: 'send_busy', error: 'Neon Manager is busy; draft kept'}, 409);
      const t = liveInfo();
      return response({schemaVersion: 1, backend: 'antigravity', targetRef: t.targetRef, executionId: t.executionId,
        generation: t.generation, uuid: t.uuid, status: 'accepted',
        receipt: {execution_id: t.executionId, generation: t.generation, message_uuid: body.messageUuid,
          original: body.original, submitted: body.submitted, durable: true, accepted: true,
          consumed: server.consumed, acknowledged: server.consumed}});
    }
    if (url === '/api/claude/reconnect') {
      const prev = server.generation;
      server.generation += 1;
      server.lifecycle = 'live';
      const t = liveInfo();
      return response({schemaVersion: 1, backend: 'antigravity', targetRef: t.targetRef, executionId: t.executionId,
        previousGeneration: prev, generation: t.generation, uuid: t.uuid, role: 'Manager',
        lifecycle: t.lifecycle, state: 'ready', capabilities: t.capabilities,
        sessionRef: t.sessionRef, scopeRef: t.scopeRef, liveState: {busy: false, state: 'ready'}});
    }
    throw new Error('unexpected desktop fetch ' + url);
  };

  // 1. Switch runtime picker to Neon (antigravity), launch & adopt
  f.el('manager-new-runtime').value = 'antigravity';
  await f.api.openNewManager();
  assert.equal(f.el('claude-new-model').value, 'gemini-4-neon');
  assert.equal(f.el('claude-new-effort').value, 'xhigh');
  await f.api.launchNewManager();
  await settle();

  const launchPost = server.calls.find(c => c.url === '/api/claude/launch-manager').body;
  assert.equal(launchPost.backend, 'antigravity');
  assert.equal(launchPost.model, 'gemini-4-neon');
  assert.equal(launchPost.managerSession, '402');
  assert.equal(f.api.state.backend, 'claude'); // ONE host page mode
  assert.equal(f.api.state.claudeTarget.backend, 'antigravity');
  assert.equal(f.api.state.claudeTarget.executionId, 'agy-' + launchPost.nativeUuid);
  assert.equal(f.api.isClaudeManager(), true);
  assert.equal(f.api.state.claudeTarget.capabilities.controls, false);
  assert.equal(f.api.state.claudeTarget.capabilities.nativeInput, true);

  // 2. Decoupled controls: controls disabled while Send remains usable, controlClaude refuses locally
  f.api.renderClaudeManager();
  assert.equal(f.el('claude-model-apply').disabled, true);
  assert.equal(f.el('claude-effort-apply').disabled, true);
  assert.equal(f.el('claude-interrupt-now').disabled, true);
  assert.equal(f.el('claude-interrupt-now').hidden, true);
  assert.equal(f.el('claude-model').disabled, true);
  assert.equal(f.el('claude-effort').disabled, true);
  const callsBeforeCtrl = server.calls.length;
  await f.api.controlClaude('interrupt');
  assert.equal(server.calls.length, callsBeforeCtrl, 'controlClaude must not hit server when controls:false');

  // 3. Validated target rejects controls:true on antigravity
  const bad = liveInfo();
  bad.capabilities = {nativeInput: true, controls: true, reconnect: true};
  assert.throws(() => f.api.validatedClaudeTarget({
    schemaVersion: 1, backend: 'antigravity', targetRef: bad.targetRef, status: 'complete',
    sessionRef: bad.sessionRef, scopeRef: bad.scopeRef, leafRef: bad.leafRef, fileEpoch: bad.fileEpoch, targetInfo: bad,
  }, bad.targetRef), /capabilities mismatch/);

  // 4. Busy Send refuses with SendBusy and retains draft
  server.busy = true;
  f.box.value = 'Keep my words when Neon is busy';
  await f.api.sendClaude();
  assert.equal(f.box.value, 'Keep my words when Neon is busy');
  assert.equal(server.sends.at(-1).steer, undefined);

  // 5. Explicit Send on ended Neon Manager triggers /api/claude/reconnect -> gen 2 -> Send on gen 2
  server.busy = false;
  server.lifecycle = 'ended';
  f.api.state.claudeTarget = liveInfo();
  assert.equal(f.api.reconnectableManager(), true);
  f.box.value = 'Wake Neon on explicit Send';
  await f.api.sendClaude();
  await settle();
  assert.ok(server.calls.some(c => c.url === '/api/claude/reconnect'));
  assert.equal(f.api.state.claudeTarget.generation, 2);
  assert.equal(server.sends.at(-1).generation, 2);
  assert.equal(server.sends.at(-1).submitted, 'Wake Neon on explicit Send');

  // 6. Sub-session with Neon runtime sends backend:'antigravity' + managerSession:'401-a'
  await f.api.openNewSub();
  f.el('claude-new-sub-added').value = 'side investigation';
  await f.api.launchNewSub();
  const subLaunch = server.calls.filter(c => c.url === '/api/claude/launch-manager').at(-1).body;
  assert.equal(subLaunch.backend, 'antigravity');
  assert.equal(subLaunch.managerSession, '401-a');
});

test('phone m.js: backendOf, writable/hasControls decoupling, and phoneLoadManagers preserve Neon rows alongside Claude', async () => {
  function sliceBetween(startNeedle, endNeedle) {
    const start = M_SOURCE.indexOf(startNeedle);
    assert.ok(start >= 0, startNeedle);
    const end = M_SOURCE.indexOf(endNeedle, start);
    assert.ok(end > start, endNeedle);
    return M_SOURCE.slice(start, end);
  }
  const helpers = sliceBetween('  function isHostBackend(', '  // A Manager\'s last activity')
    + '\n' + sliceBetween('  function registered(', '  function identity(');
  const loader = sliceBetween('  async function phoneLoadManagers(', '  // The exact manager state');
  const state = {managers: [], nextList: 0, claudeListVersion: null, ocManagersNext: 0, listBusy: false};
  const agyRow = {backend: 'antigravity', source: 'host', role: 'Manager', executionId: AGY_EXEC, uuid: AGY_UUID,
    generation: 1, title: 'Manager-Session-401', targetRef: ref('A'), scopes: [{label: 'main', scopeRef: 'scope-agy'}],
    capabilities: {nativeInput: true, controls: false, reconnect: true}};
  const ccRow = {backend: 'claude', source: 'host', role: 'Manager', executionId: CC_EXEC, uuid: CC_UUID,
    generation: 1, title: 'Manager-Session-400', targetRef: ref('C'), scopes: [{label: 'main', scopeRef: 'scope-cc'}],
    capabilities: {nativeInput: true, controls: true, reconnect: true}};
  const ctx = {
    state, URLSearchParams, Map, Set, Date,
    UUID: /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/,
    OC_SID: /^ses_[A-Za-z0-9]{12,}$/,
    setting: (_, d) => d, KEYS: {noContext: 'nc'},
    request: async () => ({sessions: [ccRow, agyRow], hasMore: false, version: 'v1', delta: false, status: 'complete', host: {state: 'ok', rowsAsOf: 100}}),
    renderList() {}, notice() {},
    ocApi: null, bindManager() {}, bindOpenCode() {}, adoptOcLaunched() {}, adoptLaunched() {},
    clockTime: () => '00:00:00',
    ls: {get: () => '', set() {}, del() {}},
    K: {managerNames: 'mn'},
    ocManager: () => null,
    encodeURIComponent,
  };
  vm.runInNewContext(helpers + '\n' + loader + '\nglobalThis.out={backendOf,writable,hasControls,registered,phoneLoadManagers};', ctx);
  assert.equal(ctx.out.backendOf(agyRow), 'antigravity');
  assert.equal(ctx.out.backendOf(ccRow), 'claude');
  assert.equal(ctx.out.backendOf({executionId: AGY_EXEC}), 'antigravity');
  assert.equal(ctx.out.registered(agyRow), true);
  assert.equal(ctx.out.writable(agyRow), true);
  assert.equal(ctx.out.hasControls(agyRow), false);
  assert.equal(ctx.out.hasControls(ccRow), true);
  await ctx.out.phoneLoadManagers();
  const loaded = Object.fromEntries(state.managers.map(r => [r.executionId, r]));
  assert.equal(loaded[AGY_EXEC].backend, 'antigravity');
  assert.equal(loaded[CC_EXEC].backend, 'claude');
});
