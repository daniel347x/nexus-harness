// Neon (Antigravity) Manager App JS contract tests across shared modules and both shells.
// Offline VM / real module imports only; no live server, browser window or native process.
'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const delivery = require('../static/composer-delivery.js');
const phoneComposer = require('../static/phone-composer.js');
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
const tick = async () => { for (let i = 0; i < 20; i++) await new Promise(resolve => setImmediate(resolve)); };
const jsonReply = (data, status = 200) => ({ ok: status >= 200 && status < 300, status,
  text: async () => JSON.stringify(data), json: async () => JSON.parse(JSON.stringify(data)) });
const response = (data, status = 200) => jsonReply(data, status);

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

test('composer-delivery sends an antigravity target through one POST /api/send with no steer field', async () => {
  const target = agyTarget();
  const requests = [];
  const adapter = delivery.create({fetch: async (url, options) => {
    requests.push({url, body: JSON.parse(options.body)});
    if (url !== '/api/send') throw new Error('unexpected ' + url);
    return response({schemaVersion: 1, message: {id: 'msg_neon', key: 'msg_neon'}});
  }});
  const sendId = '00000000-0000-4000-8000-000000000010';
  const result = await adapter.send({pill: 'p1', text: '  Idle words  ', sendId, to: target, job: {id: 'j1', kind: 'send'}});
  assert.equal(result.acknowledged, true);
  assert.equal(result.sendId, sendId);
  assert.equal(requests.length, 1);
  assert.equal(requests[0].url, '/api/send');
  assert.deepEqual(requests[0].body, {target, messageUuid: sendId, original: '  Idle words  ', submitted: 'Idle words',
    reply_segments: null, delivery: null});
  assert.equal('steer' in requests[0].body, false, 'the one Send protocol carries no steer flag');
  assert.equal(requests[0].body.target.backend, 'antigravity');
  assert.equal(requests[0].body.target.executionId, AGY_EXEC);
  // A non-OK answer throws visibly and never acknowledges or resends.
  const refused = delivery.create({fetch: async () => response({error: 'manager busy'}, 409)});
  await assert.rejects(refused.send({pill: 'p1', text: 'Keep these words', sendId, to: target}), /manager busy/);
});

test('context-service, phone-composer and item-stars accept antigravity:agy- targets', async () => {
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

  // phone-composer refine port validates the native pin and hands no browser cache key (native caching owns placement)
  const seenCalls = [];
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
    call: async (opts) => { seenCalls.push(opts); return {text: 'refined words'}; },
  }, {refine: {doubtedWords: () => '', unmarkDoubted: t => t}});
  const refined = await adapter.refine({to: target, job: {passage: 'raw', region: 'raw'}, signal: new AbortController().signal});
  assert.equal(refined, 'refined words');
  assert.equal(pinChecks, 2);
  assert.equal(seenCalls.length, 1);
  assert.equal(Object.hasOwn(seenCalls[0], 'cacheKey'), false, 'the subscription route places its own cache breakpoint');

  // item-stars starReadingKey parses item:antigravity:agy-<uuid>@<row_uuid> and rejects wrong prefix
  const rowUuid = '33333333-4444-4555-8666-777777777777';
  const starKey = `item:antigravity:${AGY_EXEC}@${rowUuid}`;
  const fnStart = STARS_SOURCE.indexOf('    function starReadingKey(key) {');
  const fnEnd = STARS_SOURCE.indexOf('\n    }\n', fnStart) + '\n    }\n'.length;
  assert.ok(fnStart > 0 && fnEnd > fnStart);
  const starReadingKey = vm.runInNewContext(STARS_SOURCE.slice(fnStart, fnEnd) + '\nstarReadingKey;', {});
  assert.deepEqual({...starReadingKey(starKey)}, {backend: 'antigravity', conversation: AGY_UUID, message: rowUuid, part: 'text'});
  assert.equal(starReadingKey(`item:antigravity:${CC_EXEC}@${rowUuid}`), null);
});

test('desktop app.js: Neon launch uses POST /api/launch-manager with the antigravity engine, and controls stay decoupled from Send', async () => {
  const f = pane();
  const models = JSON.parse(fs.readFileSync(path.join(__dirname, '../../config/models.json'), 'utf8'));
  f.ctx.opcModelDescriptors = {state: {models}, ready: async () => models};
  const calls = [];
  f.ctx.fetch = async (url, options = {}) => {
    const body = options.body && JSON.parse(options.body);
    calls.push({url, body});
    if (url === '/api/claude/launch-defaults') return response({schemaVersion: 1, backend: 'claude', name: 'Manager-Session-402', managerSession: '402',
      model: 'claude-opus-5-5', effort: 'xhigh',
      antigravity: {model: 'gemini-4-neon', effort: 'xhigh', models: ['gemini-4-neon'], efforts: ['low', 'medium', 'high', 'xhigh']}});
    if (url === '/api/claude/first-messages') return response({schemaVersion: 1, backend: 'claude',
      manager: 'Greetings · Manager-Session-{N}.', subSession: 'Greetings · sub-session {N}-{letter}.', defaults: {}, custom: {}});
    if (url === '/api/launch-manager') return response({schemaVersion: 1, sid: 'ses_neon000000001', session: {id: 'ses_neon000000001'}});
    if (url === '/api/v2/sessions/ses_neon000000001') return response({schemaVersion: 1, session: {id: 'ses_neon000000001', engine: 'antigravity', title: 'Neon Manager', state: 'open'}});
    if (url === '/api/v2/managers') return response({schemaVersion: 1, managers: []});
    if (url === '/api/send') return response({schemaVersion: 1, message: {id: 'msg_neon', key: 'msg_neon'}});
    throw new Error('unexpected desktop fetch ' + url);
  };

  // The runtime picker fills Neon's model and thinking suggestions from launch-defaults and the catalog.
  f.el('manager-new-runtime').value = 'antigravity';
  f.el('claude-new-opening').checked = false;
  await f.api.openNewManager();
  assert.equal(f.el('claude-new-model').value, 'gemini-4-neon');
  assert.equal(f.el('claude-new-effort').value, 'xhigh');
  f.el('claude-new-name').value = 'Neon Manager';
  assert.equal(await f.api.launchNewManager(), true);
  await tick();
  const launchPost = calls.find(c => c.url === '/api/launch-manager').body;
  assert.equal(launchPost.engine, 'antigravity');
  assert.equal(launchPost.model, 'gemini-4-neon');
  assert.equal(launchPost.effort, 'xhigh');
  assert.equal(typeof launchPost.operationId, 'string');
  assert.ok(calls.every(c => !c.url.startsWith('/api/claude/send')), 'no retired journal or Claude send route');
  assert.equal(f.api.state.claudeLaunch, null);

  // Decoupled controls: a Neon Manager target (controls:false) disables runtime controls while Send stays usable.
  const target = agyTarget({title: 'Manager-Session-401'});
  f.api.state.claudeTarget = target;
  f.api.renderTarget(); f.api.renderClaudeManager();
  assert.equal(f.api.isClaudeManager(), true);
  assert.equal(f.el('claude-model-apply').disabled, true);
  assert.equal(f.el('claude-effort-apply').disabled, true);
  assert.equal(f.el('claude-interrupt-now').disabled, true);
  assert.equal(f.el('claude-interrupt-now').hidden, true);
  assert.equal(f.el('claude-model').disabled, true);
  assert.equal(f.el('claude-effort').disabled, true);
  assert.match(f.el('claude-effective').textContent, /confirmed at setup/);
  assert.equal(f.el('send-btn').disabled, false, 'Send is the explicit-target POST and stays usable');
  // A sleeping Neon Manager with reconnect:true is reconnectable; a live one is not.
  assert.equal(f.api.reconnectableManager({...target, lifecycle: 'sleeping', capabilities: {...target.capabilities, reconnect: true}}), true);
  assert.equal(f.api.reconnectableManager({...target, lifecycle: 'live'}), false);

  // Validated target rejects controls:true on antigravity.
  const bad = agyTarget();
  bad.capabilities = {nativeInput: true, controls: true, reconnect: true};
  const identity = {storeRef: bad.storeRef, sessionRef: bad.sessionRef, scopeRef: bad.scopeRef, leafRef: bad.leafRef, fileEpoch: bad.fileEpoch};
  assert.throws(() => f.api.validatedClaudeTarget({
    schemaVersion: 1, backend: 'antigravity', status: 'complete', targetRef: bad.targetRef, ...identity,
    events: [], targetInfo: bad,
  }, bad.targetRef), /capabilities mismatch/);
});

test('phone m.js Room rules: engine is explicit, Neon rows map alongside Claude, and model labels say confirmed at setup', () => {
  // The shipped rules inside m.js's phoneManager closure, exercised as a small VM module (no DOM, no live Room).
  const extract = name => {
    const at = M_SOURCE.indexOf('  function ' + name + '(');
    assert.ok(at >= 0, name + ' exists in m.js');
    let depth = 0;
    for (let i = M_SOURCE.indexOf('{', at); i < M_SOURCE.length; i++) {
      if (M_SOURCE[i] === '{') depth++;
      else if (M_SOURCE[i] === '}' && !--depth) return M_SOURCE.slice(at, i + 1);
    }
    throw new Error('unterminated ' + name);
  };
  const names = ['engineOf', 'engineLabel', 'isHost', 'mid', 'formatModelLabel', 'epochMs', 'createdMs', 'managerNames', 'managerOrder', 'managerRow', 'sessionTarget'];
  const box = vm.createContext({Date, Number, String, Array, Object, Math, isNaN});
  vm.runInNewContext(names.map(extract).join('\n') + '\nglobalThis.rules={' + names.join(',') + '};', box);
  const {rules} = box;

  assert.equal(rules.engineOf({runtime: 'antigravity'}), 'antigravity');
  assert.equal(rules.engineOf({backend: 'claude'}), 'claude');
  assert.equal(rules.engineOf({id: 'ses_agy_shaped_id'}), null, 'an id shape never states an engine');
  assert.equal(rules.formatModelLabel('gemini-4-neon-xhigh', 'antigravity'), 'gemini-4-neon-xhigh (confirmed at setup)');
  assert.equal(rules.formatModelLabel('claude-opus-5-5', 'claude'), 'claude-opus-5-5');

  const rows = [
    {id: 'ses_neon00000001', runtime: 'antigravity', display_name: 'Manager-Session-401', tenure_title: 'Manager-Session-401',
      manager_session: '401', state: 'open', generation: 1, turn_live: false, is_primary: true, recency: 1792000600,
      context: {state: 'measured', occupancy_tokens: 120000, window_tokens: 1000000, measured_at: 1792000600, model: 'gemini-4-neon-xhigh'},
      display: {actual_model: 'gemini-4-neon-xhigh'}},
    {id: 'ses_claude000001', backend: 'claude', title: 'Manager-Session-400', state: 'open', turn_live: true, generation: 2,
      recency: 1792000500, context: {state: 'measured', occupancy_tokens: 40000, window_tokens: 200000, measured_at: 1792000500, model: 'claude-opus-5-5'}},
  ];
  const neon = rules.managerRow(rows[0]), claude = rules.managerRow(rows[1]);
  assert.equal(neon.engine, 'antigravity');
  assert.equal(neon.title, 'Manager-Session-401');
  assert.equal(neon.context.occupancy_tokens, 120000);
  assert.equal(neon.context.window_tokens, 1000000);
  assert.equal(neon.model, 'gemini-4-neon-xhigh');
  assert.equal(claude.engine, 'claude');
  assert.equal(claude.context.occupancy_tokens, 40000);
  assert.equal(claude.model, 'claude-opus-5-5');
  assert.ok(rules.managerOrder(claude, neon) > 0, 'Manager-Session-401 sorts before 400 by number');

  const session = rules.sessionTarget({id: 'ses_neon00000001', runtime: 'antigravity', title: 'Manager-Session-401', state: 'open',
    generation: 1, turn_live: true, role: 'manager', is_manager: true,
    context: {state: 'measured', occupancy_tokens: 120000, window_tokens: 1000000, measured_at: 1792000600, model: 'gemini-4-neon-xhigh'},
    model: 'gemini-4-neon-xhigh'});
  assert.equal(session.engine, 'antigravity');
  assert.equal(session.id, 'ses_neon00000001');
  assert.equal(session.isManager, true);
  assert.equal(session.context.occupancy_tokens, 120000);
  assert.equal(rules.mid(session), 'ses_neon00000001');
});
