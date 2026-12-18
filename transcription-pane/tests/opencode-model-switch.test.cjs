'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');

const { pane } = require('./pane-fixture.cjs');

const SID_OC = 'ses_ocmgr000001';
const SID_OC_OTHER = 'ses_ocmgr000002';
const SID_CLAUDE = 'cc-11111111-1111-4111-8111-111111111111';

const MODELS_REPLY = {
  schemaVersion: 1,
  backend: 'opencode',
  models: [
    {
      providerID: 'openai',
      id: 'gpt-6.1-sol',
      ref: 'openai/gpt-6.1-sol',
      name: 'GPT-6.1 Sol',
      variants: ['low', 'medium', 'high', 'xhigh'],
    },
    {
      providerID: 'openrouter',
      id: 'anthropic/claude-opus-5.5',
      ref: 'openrouter/anthropic/claude-opus-5.5',
      name: 'Claude Opus 5.5',
      variants: ['high', 'minimal'],
    },
    {
      providerID: 'openrouter',
      id: 'zai-org/glm-5.3',
      ref: 'openrouter/zai-org/glm-5.3',
      name: 'GLM 5.3',
      variants: [],
    },
  ],
};

function jsonReply(body, status = 200) {
  return {
    ok: status >= 200 && status < 300,
    status,
    text: async () => JSON.stringify(body),
    json: async () => body,
  };
}

function flush() { return new Promise(resolve => setImmediate(resolve)); }

function buildRealOpenCodePane({ modelsHandler, switchHandler, roomSessions }) {
  const f = pane();
  // Exact index.html:168-169 initial controls: EMPTY #opencode-model and Default-only #opencode-variant.
  // ZERO manually injected model <option>s!
  f.el('opencode-model').replaceChildren();
  f.el('opencode-variant').replaceChildren(new f.ctx.Option('Default', ''));
  f.el('opencode-model-apply').disabled = false;

  const calls = [];
  f.ctx.fetch = async (url, options = {}) => {
    const parsedBody = options.body ? JSON.parse(options.body) : undefined;
    calls.push({ method: options.method || 'GET', url, body: parsedBody, signal: options.signal });
    if (url === '/api/opencode/models') {
      return modelsHandler(options);
    }
    if (url === '/api/opencode/model') {
      return switchHandler(parsedBody, options);
    }
    if (url === '/api/v2/managers') {
      return jsonReply({ ok: true, available: true, managers: [] });
    }
    if (url.startsWith('/api/v2/sessions/')) {
      const sid = decodeURIComponent(url.slice('/api/v2/sessions/'.length).split('?')[0]);
      const sess = roomSessions.get(sid);
      if (!sess) return jsonReply({ ok: false, status: 'no_session_row', error: 'missing ' + sid }, 404);
      return jsonReply({ ok: true, session: sess, context: null, source: 'room', copy: 'live' });
    }
    throw new Error('unexpected fetch ' + url);
  };

  const extra = vm.runInContext(
    '({ loadAppModelCatalog, renderModelsFromCatalog, refreshSelectedSession, revokeManagerAuthority })',
    f.ctx,
  );
  f.api.wire();
  return { f, calls, extra };
}

for (const surface of ['opencode-effective', 'dictation-details-model']) {
  test(`Historical NULL effort is not a Default fact on #${surface}`, async () => {
    const roomSessions = new Map([
      [SID_OC, {
        id: SID_OC, runtime: 'opencode', role: 'manager', is_manager: true,
        seat: 'role:primary', holds_seat: true, is_primary: true, state: 'open',
        model: null, requested_model: 'openai/gpt-6.1-sol', effort: null,
        close_requested_at: null, title: 'Historical OpenCode Manager', display_name: 'Historical OpenCode Manager',
      }],
    ]);
    const { f, calls, extra } = buildRealOpenCodePane({
      roomSessions,
      modelsHandler: async () => jsonReply(MODELS_REPLY),
      switchHandler: async () => { throw new Error('Historical readback must not switch models'); },
    });

    await extra.loadAppModelCatalog();
    await f.api.acceptOpenCodeManager(SID_OC);
    await flush();
    await flush();

    const text = f.el(surface).textContent;
    assert.match(text, /openai\/gpt-6\.1-sol · requested \(not engine-confirmed\)/);
    assert.doesNotMatch(text, /thinking Default/);
    assert.doesNotMatch(text, / · thinking /, 'An unrecorded effort is omitted, not inferred');
    assert.equal(f.el('dictation-details').dataset.state, 'recorded');
    assert.equal(calls.some(c => c.url === '/api/opencode/model'), false);
    assert.ok(calls.some(c => c.url === '/api/v2/sessions/' + SID_OC));
  });
}

test('Real desktop OpenCode picker: lazy discovery from blank selects, per-model canonical variants, switch + truthful requested readback', async () => {
  const roomSessions = new Map([
    [SID_OC, {
      id: SID_OC, runtime: 'opencode', role: 'manager', is_manager: true,
      seat: 'role:primary', holds_seat: true, is_primary: true, state: 'open',
      model: null, requested_model: null, effort: null,
      close_requested_at: null, title: 'OpenCode Manager', display_name: 'OpenCode Manager',
    }],
  ]);

  let modelsCount = 0;
  const switchPosts = [];
  const { f, calls, extra } = buildRealOpenCodePane({
    roomSessions,
    modelsHandler: async () => {
      modelsCount += 1;
      return jsonReply(MODELS_REPLY);
    },
    switchHandler: async (body) => {
      switchPosts.push(body);
      // Update Room session state to match server Tx2 on 2xx.
      roomSessions.set(SID_OC, {
        ...roomSessions.get(SID_OC),
        model: null,
        requested_model: body.model,
        effort: body.variant || null,
      });
      return jsonReply({
        schemaVersion: 1, ok: true, status: 'switched',
        model: body.model, effort: body.variant || null, nativeStatus: 204, result: null,
      });
    },
  });

  // Boot metadata loads real models.efforts from app_metadata.py — ZERO /api/opencode/models call yet.
  await extra.loadAppModelCatalog();
  assert.equal(modelsCount, 0, 'Page boot must NOT fetch /api/opencode/models before OpenCode Manager selection');

  // Selecting OpenCode Manager triggers non-blocking GET /api/opencode/models.
  await f.api.acceptOpenCodeManager(SID_OC);
  await flush();
  await flush();

  assert.equal(modelsCount, 1, 'acceptOpenCodeManager must trigger live GET /api/opencode/models');
  const modelSel = f.el('opencode-model');
  const variantSel = f.el('opencode-variant');
  assert.deepEqual(
    modelSel.options.map(o => o.value),
    ['openai/gpt-6.1-sol', 'openrouter/anthropic/claude-opus-5.5', 'openrouter/zai-org/glm-5.3'],
  );

  // Selected model openai/gpt-6.1-sol has variants ['low','medium','high','xhigh'] (NOT 'max'!).
  assert.equal(modelSel.value, 'openai/gpt-6.1-sol');
  assert.deepEqual(variantSel.options.map(o => o.value), ['', 'low', 'medium', 'high', 'xhigh']);
  assert.match(f.el('opencode-effective').textContent, /Model readback unknown/);
  assert.equal(f.el('dictation-details-model').textContent, 'Model readback unknown');
  assert.equal(f.el('dictation-details').dataset.state, 'pending');

  // Firing #opencode-model onchange to openrouter/anthropic/claude-opus-5.5 filters out non-canonical 'minimal'.
  modelSel.value = 'openrouter/anthropic/claude-opus-5.5';
  assert.equal(typeof modelSel.onchange, 'function', '#opencode-model onchange must be wired');
  modelSel.onchange();
  assert.deepEqual(variantSel.options.map(o => o.value), ['', 'high']);

  // Firing onchange to zero-variant model resets #opencode-variant to Default ('') only.
  variantSel.value = 'high';
  modelSel.value = 'openrouter/zai-org/glm-5.3';
  modelSel.onchange();
  assert.deepEqual(variantSel.options.map(o => o.value), ['']);
  assert.equal(variantSel.value, '');

  // Select openai/gpt-6.1-sol + xhigh and submit via controlOpenCodeManager('model').
  modelSel.value = 'openai/gpt-6.1-sol';
  modelSel.onchange();
  variantSel.value = 'xhigh';
  await f.api.controlOpenCodeManager('model');
  await flush();

  assert.deepEqual(switchPosts[0], {
    targetRef: SID_OC,
    model: 'openai/gpt-6.1-sol',
    variant: 'xhigh',
  });
  // Truthful requested-vs-confirmed readback on BOTH #opencode-effective and #dictation-details-model!
  assert.match(f.el('opencode-effective').textContent, /openai\/gpt-6\.1-sol · thinking xhigh · requested \(not engine-confirmed\)/);
  assert.equal(f.el('dictation-details-model').textContent, 'openai/gpt-6.1-sol · thinking xhigh · requested (not engine-confirmed)');
  assert.equal(f.el('dictation-details').dataset.state, 'recorded', 'Requested OpenCode state must be recorded, NEVER applied');

  // Submitting Default ('') omits variant field from POST /api/opencode/model.
  variantSel.value = '';
  await f.api.controlOpenCodeManager('model');
  await flush();
  assert.deepEqual(switchPosts[1], { targetRef: SID_OC, model: 'openai/gpt-6.1-sol' });
  assert.equal('variant' in switchPosts[1], false);
  assert.match(f.el('status').textContent, /OpenCode model switch requested: openai\/gpt-6\.1-sol · thinking Default/);
  assert.match(f.el('opencode-effective').textContent, /openai\/gpt-6\.1-sol · requested \(not engine-confirmed\)/);
  assert.equal(f.el('dictation-details-model').textContent, 'openai/gpt-6.1-sol · requested (not engine-confirmed)');
  assert.doesNotMatch(f.el('opencode-effective').textContent, / · thinking /);
  assert.doesNotMatch(f.el('dictation-details-model').textContent, / · thinking /);
  assert.equal(f.el('dictation-details').dataset.state, 'recorded');

  // Tower clarification #3: another session's late Room reply must not leak into either surface.
  f.api.state.roomSession = {
    id: SID_OC_OTHER, runtime: 'opencode', model: 'wrong/other-model', requested_model: 'wrong/other-model', effort: 'low',
  };
  f.api.renderTarget();
  f.api.paintDetailsSummary();
  assert.doesNotMatch(f.el('opencode-effective').textContent, /wrong\/other-model/);
  assert.match(f.el('opencode-effective').textContent, /openai\/gpt-6\.1-sol · requested \(not engine-confirmed\)/);
  assert.doesNotMatch(f.el('dictation-details-model').textContent, /wrong\/other-model/);
  assert.match(f.el('dictation-details-model').textContent, /openai\/gpt-6\.1-sol/);
  assert.equal(f.el('dictation-details').dataset.state, 'recorded');

  // Confirmed model readback remains distinct, with optional effort on the same Room path.
  for (const effort of [null, 'high']) {
    roomSessions.set(SID_OC, {
      ...roomSessions.get(SID_OC),
      model: 'openai/gpt-6.1-sol',
      effort,
    });
    await f.api.refreshRoomState(SID_OC);
    const expected = 'openai/gpt-6.1-sol' + (effort ? ' · thinking ' + effort : '') + ' · confirmed model';
    assert.equal(f.el('dictation-details-model').textContent, expected);
    assert.equal(f.el('opencode-effective').textContent, expected + ' · affects future calls, not a running call');
    assert.equal(f.el('dictation-details').dataset.state, 'applied');
  }
});

test('Real desktop OpenCode picker: 503 outage recovery via Refresh, empty 200 [], metadata error, error switch, and leaving OpenCode abort', async () => {
  const roomSessions = new Map([
    [SID_OC, {
      id: SID_OC, runtime: 'opencode', role: 'manager', is_manager: true,
      seat: 'role:primary', holds_seat: true, is_primary: true, state: 'open',
      model: null, requested_model: null, effort: null,
      close_requested_at: null, title: 'OpenCode Manager', display_name: 'OpenCode Manager',
    }],
  ]);

  let mode = '503';
  let holdResolve = null;
  let capturedSignal = null;
  const { f, calls, extra } = buildRealOpenCodePane({
    roomSessions,
    modelsHandler: async (options) => {
      capturedSignal = options.signal;
      if (mode === '503') {
        return jsonReply({ schemaVersion: 1, ok: false, status: 'opencode_models_unavailable', error: 'daemon down' }, 503);
      }
      if (mode === 'empty') {
        return jsonReply({ schemaVersion: 1, backend: 'opencode', models: [] }, 200);
      }
      if (mode === 'hold') {
        return await new Promise((resolve) => { holdResolve = resolve; });
      }
      return jsonReply(MODELS_REPLY, 200);
    },
    switchHandler: async () => jsonReply({
      schemaVersion: 1, ok: false, status: 'opencode_switch_failed', error: 'Native 404 SessionNotFoundError',
    }, 404),
  });

  await extra.loadAppModelCatalog();
  await f.api.acceptOpenCodeManager(SID_OC);
  await flush();
  await flush();

  // 1. 503 outage renders honest unavailable state and disables Apply.
  assert.equal(f.el('opencode-model').options[0].text, 'OpenCode models unavailable');
  assert.equal(f.el('opencode-model').value, '');
  assert.equal(f.el('opencode-model-apply').disabled, true);
  assert.match(f.el('opencode-observation').textContent, /OpenCode models unavailable/i);

  // 2. Refresh state recovers on 200.
  mode = 'ok';
  await extra.refreshSelectedSession();
  await flush();
  await flush();
  assert.equal(f.el('opencode-model').value, 'openai/gpt-6.1-sol');
  assert.equal(f.el('opencode-model-apply').disabled, false);

  // 3. Failed POST /api/opencode/model surfaces error visibly without claiming success.
  const resErr = await f.api.controlOpenCodeManager('model');
  assert.equal(resErr, undefined);
  assert.match(f.el('status').textContent, /OpenCode model switch failed/i);

  // 4. Legitimate 200 [] renders 'No OpenCode models available' and disables Apply.
  mode = 'empty';
  await extra.refreshSelectedSession();
  await flush();
  await flush();
  assert.equal(f.el('opencode-model').options[0].text, 'No OpenCode models available');
  assert.equal(f.el('opencode-model').value, '');
  assert.equal(f.el('opencode-model-apply').disabled, true);

  // 5. Tower clarification #2: metadata error return still renders honest Default-only variant state + notice.
  mode = 'ok';
  await extra.refreshSelectedSession();
  await flush();
  await flush();
  f.api.state.modelCatalog = null;
  f.api.state.modelCatalogError = 'metadata endpoint failed';
  extra.renderModelsFromCatalog();
  assert.deepEqual(f.el('opencode-variant').options.map(o => o.value), ['']);
  assert.match(f.el('opencode-observation').textContent, /Thinking levels unavailable/i);

  // 6. Tower clarification #1: leaving OpenCode aborts/invalidates pending discovery so late reply cannot clobber state.
  mode = 'hold';
  const pendingRefresh = extra.refreshSelectedSession();
  await flush();
  await flush();
  assert.ok(capturedSignal && capturedSignal.aborted === false, 'discovery fetch in flight');
  extra.revokeManagerAuthority();
  assert.equal(capturedSignal.aborted, true, 'leaving OpenCode must abort in-flight model discovery');
  if (holdResolve) holdResolve(jsonReply(MODELS_REPLY, 200));
  await pendingRefresh;
  await flush();
  assert.equal(f.api.state.ocManagerTarget, null);
});

test('Selecting a Claude Manager triggers ZERO /api/opencode/models fetches', async () => {
  const roomSessions = new Map([
    [SID_CLAUDE, {
      id: SID_CLAUDE, runtime: 'claude', role: 'manager', is_manager: true,
      seat: 'role:primary', holds_seat: true, is_primary: true, state: 'open',
      model: 'anthropic/claude-opus-5-5', requested_model: 'anthropic/claude-opus-5-5', effort: 'high',
      close_requested_at: null, title: 'Claude Manager', display_name: 'Claude Manager',
    }],
  ]);
  const { f, calls, extra } = buildRealOpenCodePane({
    roomSessions,
    modelsHandler: async () => jsonReply(MODELS_REPLY, 200),
    switchHandler: async () => jsonReply({ ok: true }, 200),
  });
  await extra.loadAppModelCatalog();
  await f.api.acceptClaudeTarget(SID_CLAUDE, f.api.state.targetRevision, () => true);
  await flush();
  await flush();
  assert.equal(calls.filter(c => c.url === '/api/opencode/models').length, 0);
});
